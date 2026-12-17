import asyncio
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

from pyrogram import Client, idle, raw, utils
from pyrogram.enums import ChatAction, MessageEntityType, ParseMode
from pyrogram.errors import FloodWait, MessageNotModified
from pyrogram.handlers import MessageHandler, RawUpdateHandler
from pyrogram.parser import Parser
from pyrogram.types import MessageEntity

from cyclecall_agent.agy_runner import AgyRunner
from cyclecall_agent.config import Config, load_config
from cyclecall_agent.mtproto_bridge import MtprotoBridge
from cyclecall_agent.store import ConversationStore
from cyclecall_agent.triggers import (
    TriggeredMessage,
    _extract_file_name,
    _extract_reply_context,
    _has_media,
    parse_trigger,
)


_MAX_FLOOD_RETRIES = 5
logger = logging.getLogger(__name__)


def split_telegram_text(text: str, limit: int = 4096) -> list[str]:
    if limit <= 0:
        raise ValueError("limit must be positive")
    if not text:
        return [""]

    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break

        split_at = remaining.rfind("\n", 0, limit)
        if split_at > 0:
            cut = split_at + 1
        else:
            split_at = remaining.rfind(" ", 0, limit)
            cut = split_at + 1 if split_at > 0 else limit

        chunks.append(remaining[:cut])
        remaining = remaining[cut:]

    return chunks


def _build_prompt(triggered: TriggeredMessage, downloaded_path: str | None) -> str:
    lines = [
        triggered.prompt,
        "",
        "Telegram context:",
        f"- chat_id: {triggered.chat_id}",
        f"- message_id: {triggered.message_id}",
    ]
    if triggered.thread_id is not None:
        lines.append(f"- thread_id: {triggered.thread_id}")

    reply_ctx = triggered.reply_context
    if reply_ctx is not None:
        lines.extend(
            [
                "- reply_context:",
                f"  - chat_id: {reply_ctx.chat_id}",
                f"  - message_id: {reply_ctx.message_id}",
                f"  - sender_id: {reply_ctx.sender_id}",
                f"  - sender_username: {reply_ctx.sender_username}",
                f"  - text: {reply_ctx.text}",
                f"  - has_media: {reply_ctx.has_media}",
                f"  - file_name: {reply_ctx.file_name}",
            ]
        )
        if downloaded_path is not None:
            lines.append(f"  - downloaded_path: {downloaded_path}")
    elif downloaded_path is not None:
        lines.append(f"- downloaded_path: {downloaded_path}")

    return "\n".join(lines).strip()


def _is_zap_emoji(reaction: Any) -> bool:
    return (
        isinstance(reaction, raw.types.ReactionEmoji)
        and reaction.emoticon.rstrip("\ufe0f") == "⚡"
    )


def _peer_reactions_have_zap(reactions: list[Any], allowed_user_id: int) -> bool:
    return any(
        not getattr(rxn, "my", False)
        and utils.get_peer_id(rxn.peer_id) == allowed_user_id
        and _is_zap_emoji(rxn.reaction)
        for rxn in reactions
    )


async def _has_allowed_zap_reaction(
    client: Any,
    update: raw.types.UpdateMessageReactions,
    chat_id: int,
    allowed_user_id: int,
) -> bool:
    recent = getattr(update.reactions, "recent_reactions", None)
    if recent is not None:
        return _peer_reactions_have_zap(recent, allowed_user_id)

    results = getattr(update.reactions, "results", None) or []
    has_other_zap = any(
        getattr(cnt, "chosen_order", None) is None and _is_zap_emoji(cnt.reaction)
        for cnt in results
    )
    if not has_other_zap:
        return False

    can_see_list = bool(getattr(update.reactions, "can_see_list", False))
    logger.info(
        "zap reaction update chat=%s msg=%s recent=None can_see_list=%s",
        chat_id,
        update.msg_id,
        can_see_list,
    )
    if chat_id == allowed_user_id:
        return True
    if not can_see_list:
        return False
    try:
        peer = await client.resolve_peer(chat_id)
        res = await client.invoke(
            raw.functions.messages.GetMessageReactionsList(
                peer=peer,
                id=update.msg_id,
                reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                limit=20,
            )
        )
    except Exception as exc:
        logger.warning("GetMessageReactionsList failed: %s", exc)
        return False
    return _peer_reactions_have_zap(getattr(res, "reactions", None) or [], allowed_user_id)


def _format_final_text(status: str, text: str, error: str | None) -> str:
    stripped = text.strip()
    if status == "SUCCESS":
        return stripped or "(empty response)"
    detail = error or f"status={status}"
    if stripped:
        return f"{stripped}\n\n[Error: {detail}]"
    return f"Error: {detail}"


async def _prepare_final_message(
    client: Any,
    text: str,
    max_lines: int = 15,
    limit: int = 4096,
) -> tuple[str, dict[str, Any]]:
    if text.startswith("**>") or text.startswith(">"):
        return text, {}
    try:
        parsed = await Parser(client).parse(text, ParseMode.MARKDOWN)
    except Exception:
        return text, {}

    plain_text = parsed.get("message", text)
    if len(plain_text.splitlines()) <= max_lines or len(plain_text) > limit:
        return text, {}

    raw_entities = parsed.get("entities") or []
    entities: list[MessageEntity] = []
    has_blockquote = False
    for ent in raw_entities:
        ent_type = getattr(ent, "type", None)
        if isinstance(ent, MessageEntity):
            if ent_type == MessageEntityType.PRE:
                entities.append(
                    MessageEntity(
                        type=MessageEntityType.CODE,
                        offset=ent.offset,
                        length=ent.length,
                    )
                )
            else:
                if ent_type == MessageEntityType.BLOCKQUOTE:
                    has_blockquote = True
                entities.append(ent)
            continue

        cls_name = type(ent).__name__
        if cls_name == "MessageEntityPre":
            entities.append(
                MessageEntity(
                    type=MessageEntityType.CODE,
                    offset=ent.offset,
                    length=ent.length,
                )
            )
        else:
            mapped_type = _raw_entity_to_type(cls_name)
            if mapped_type is not None:
                if mapped_type == MessageEntityType.BLOCKQUOTE:
                    has_blockquote = True
                entities.append(
                    MessageEntity(
                        type=mapped_type,
                        offset=ent.offset,
                        length=ent.length,
                        expandable=getattr(ent, "collapsed", None),
                        url=getattr(ent, "url", None),
                    )
                )

    if not has_blockquote and plain_text:
        entities.append(
            MessageEntity(
                type=MessageEntityType.BLOCKQUOTE,
                offset=0,
                length=len(plain_text),
                expandable=True,
            )
        )

    return plain_text, {"parse_mode": ParseMode.DISABLED, "entities": entities}


def _raw_entity_to_type(cls_name: str) -> MessageEntityType | None:
    mapping = {
        "MessageEntityBold": MessageEntityType.BOLD,
        "MessageEntityItalic": MessageEntityType.ITALIC,
        "MessageEntityCode": MessageEntityType.CODE,
        "MessageEntityStrike": MessageEntityType.STRIKETHROUGH,
        "MessageEntityUnderline": MessageEntityType.UNDERLINE,
        "MessageEntitySpoiler": MessageEntityType.SPOILER,
        "MessageEntityTextUrl": MessageEntityType.TEXT_LINK,
        "MessageEntityBlockquote": MessageEntityType.BLOCKQUOTE,
    }
    return mapping.get(cls_name)


async def _call_with_floodwait(coro_factory: Any) -> Any:
    for attempt in range(_MAX_FLOOD_RETRIES):
        try:
            return await coro_factory()
        except FloodWait as exc:
            if attempt >= _MAX_FLOOD_RETRIES - 1:
                raise
            wait_seconds = float(getattr(exc, "value", 0) or 0)
            if wait_seconds > 0:
                await asyncio.sleep(wait_seconds)
    return None


class CyclecallDaemon:
    def __init__(
        self,
        config: Config,
        client: Any,
        store: ConversationStore,
        runner: AgyRunner,
    ) -> None:
        self.config = config
        self.client = client
        self.store = store
        self.runner = runner
        self._edit_interval = 1.5
        self._action_interval = 4.0
        self._chat_locks: dict[int, asyncio.Lock] = {}
        self._handled_zap_reactions: set[tuple[int, int]] = set()

    async def _download_media_from_message(
        self,
        client: Any,
        media_msg: Any,
        file_name: str | None,
    ) -> str | None:
        turn_dir = self.config.scratch_dir / uuid4().hex
        turn_dir.mkdir(parents=True, exist_ok=True)
        if file_name:
            target = str(turn_dir / Path(file_name).name)
        else:
            target = f"{turn_dir}/"

        try:
            downloaded = await client.download_media(media_msg, file_name=target)
        except ValueError as exc:
            logger.warning("Skipping non-downloadable media: %s", exc)
            return None
        return str(downloaded) if downloaded else None

    async def _download_reply_media(self, client: Any, message: Any, triggered: TriggeredMessage) -> str | None:
        reply_ctx = triggered.reply_context
        if reply_ctx is not None and reply_ctx.has_media:
            reply_msg = getattr(message, "reply_to_message", None)
            if reply_msg is None:
                return None
            return await self._download_media_from_message(client, reply_msg, reply_ctx.file_name)
        if reply_ctx is None and _has_media(message):
            return await self._download_media_from_message(client, message, _extract_file_name(message))
        return None

    async def handle_raw_update(self, client: Any, update: Any, users: dict, chats: dict) -> None:
        if not isinstance(update, raw.types.UpdateMessageReactions):
            return
        chat_id = utils.get_peer_id(update.peer)
        msg_id = update.msg_id
        key = (chat_id, msg_id)
        if not await _has_allowed_zap_reaction(client, update, chat_id, self.config.allowed_user_id):
            self._handled_zap_reactions.discard(key)
            return
        if key in self._handled_zap_reactions:
            return
        self._handled_zap_reactions.add(key)

        target_msg = await client.get_messages(chat_id, msg_id)
        if target_msg is None or getattr(target_msg, "empty", False) or getattr(target_msg, "service", False):
            return

        thread_id = getattr(target_msg, "message_thread_id", None)
        reply_to_message_id = getattr(target_msg, "reply_to_message_id", None)
        reply_msg = getattr(target_msg, "reply_to_message", None)
        if reply_msg is not None and (
            getattr(reply_msg, "service", False)
            or (getattr(target_msg, "topic_message", False) and thread_id is not None and reply_to_message_id == thread_id)
        ):
            reply_msg = None
            reply_to_message_id = None

        text = (getattr(target_msg, "text", None) or getattr(target_msg, "caption", None) or "").strip()
        triggered = TriggeredMessage(
            chat_id=chat_id,
            message_id=target_msg.id,
            thread_id=thread_id,
            prompt=text,
            is_reply_to_self=False,
            reply_to_message_id=reply_to_message_id,
            reply_context=_extract_reply_context(reply_msg, chat_id) if reply_msg is not None else None,
        )
        lock = self._chat_locks.setdefault(chat_id, asyncio.Lock())
        async with lock:
            await self._handle_triggered(client, target_msg, triggered)

    async def handle_message(self, client: Any, message: Any) -> None:
        triggered = parse_trigger(
            message,
            allowed_user_id=self.config.allowed_user_id,
            self_user_id=self.config.self_user_id,
        )
        if triggered is None:
            return

        lock = self._chat_locks.setdefault(triggered.chat_id, asyncio.Lock())
        async with lock:
            await self._handle_triggered(client, message, triggered)

    async def _handle_triggered(self, client: Any, message: Any, triggered: TriggeredMessage) -> None:

        send_kwargs: dict[str, Any] = {"reply_to_message_id": triggered.message_id}
        if triggered.thread_id is not None:
            send_kwargs["message_thread_id"] = triggered.thread_id

        if triggered.is_clear:
            self.store.clear_chat_conversation(triggered.chat_id)
            await _call_with_floodwait(
                lambda: client.send_message(
                    chat_id=triggered.chat_id,
                    text="Cleared",
                    **send_kwargs,
                )
            )
            return

        conversation_id = self.store.get_chat_conversation_id(triggered.chat_id)

        downloaded_path = await self._download_reply_media(client, message, triggered)
        full_prompt = _build_prompt(triggered, downloaded_path)

        try:
            await _call_with_floodwait(
                lambda: client.send_reaction(
                    chat_id=triggered.chat_id,
                    message_id=triggered.message_id,
                    emoji="🐳",
                )
            )
        except Exception as exc:
            logger.warning("send_reaction failed: %s", exc)

        action_task = asyncio.create_task(self._playing_loop(client, triggered.chat_id))
        extra_kwargs: dict[str, Any] = {}
        try:
            try:
                result = await self.runner.run_turn(
                    prompt=full_prompt,
                    conversation_id=conversation_id,
                )
            except Exception as exc:
                logger.exception("run_turn failed")
                final_text = f"Error: {exc}"
                result = None
            else:
                raw_final = _format_final_text(result.status, result.text, result.error)
                if result.status == "SUCCESS":
                    final_text, extra_kwargs = await _prepare_final_message(client, raw_final)
                else:
                    final_text = raw_final

            chunks = split_telegram_text(final_text, limit=4096)

            for idx, chunk in enumerate(chunks):
                chunk_kwargs = {**send_kwargs, **(extra_kwargs if idx == 0 else {})}
                await _call_with_floodwait(
                    lambda text_chunk=chunk, kw=chunk_kwargs: client.send_message(
                        chat_id=triggered.chat_id,
                        text=text_chunk,
                        **kw,
                    )
                )

            if result is not None and result.conversation_id:
                self.store.save_chat_conversation_id(triggered.chat_id, result.conversation_id)
        finally:
            action_task.cancel()
            try:
                await action_task
            except asyncio.CancelledError:
                pass

    async def _playing_loop(self, client: Any, chat_id: int) -> None:
        while True:
            try:
                await client.send_chat_action(chat_id=chat_id, action=ChatAction.PLAYING)
            except Exception as exc:
                logger.warning("send_chat_action failed: %s", exc)
                return
            await asyncio.sleep(self._action_interval)


async def run_daemon(config: Config) -> None:
    config.session_path.parent.mkdir(parents=True, exist_ok=True)
    config.scratch_dir.mkdir(parents=True, exist_ok=True)

    client = Client(
        name=config.session_path.name,
        api_id=config.api_id,
        api_hash=config.api_hash,
        workdir=str(config.session_path.parent),
    )
    store = ConversationStore(config.db_path)
    runner = AgyRunner(config.workspace_dir)
    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=runner)
    client.add_handler(MessageHandler(daemon.handle_message))
    client.add_handler(RawUpdateHandler(daemon.handle_raw_update))
    bridge = MtprotoBridge(client=client, socket_path=config.socket_path)

    await runner.start()
    await client.start()
    try:
        await bridge.start()
        await idle()
    finally:
        await bridge.stop()
        await client.stop()
        await runner.stop()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config = load_config()
    asyncio.run(run_daemon(config))


if __name__ == "__main__":
    main()
