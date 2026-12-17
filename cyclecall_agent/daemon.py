import asyncio
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

from pyrogram import Client, idle
from pyrogram.enums import MessageEntityType, ParseMode
from pyrogram.errors import FloodWait, MessageNotModified
from pyrogram.handlers import MessageHandler
from pyrogram.parser import Parser
from pyrogram.types import MessageEntity

from cyclecall_agent.agy_runner import AgyRunner
from cyclecall_agent.config import Config, load_config
from cyclecall_agent.mtproto_bridge import MtprotoBridge
from cyclecall_agent.store import ConversationStore
from cyclecall_agent.triggers import TriggeredMessage, parse_trigger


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

    return "\n".join(lines).strip()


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

    async def _download_reply_media(self, client: Any, message: Any, triggered: TriggeredMessage) -> str | None:
        reply_ctx = triggered.reply_context
        if reply_ctx is None or not reply_ctx.has_media:
            return None
        reply_msg = getattr(message, "reply_to_message", None)
        if reply_msg is None:
            return None

        turn_dir = self.config.scratch_dir / uuid4().hex
        turn_dir.mkdir(parents=True, exist_ok=True)
        if reply_ctx.file_name:
            target = str(turn_dir / Path(reply_ctx.file_name).name)
        else:
            target = f"{turn_dir}/"

        try:
            downloaded = await client.download_media(reply_msg, file_name=target)
        except ValueError as exc:
            logger.warning("Skipping non-downloadable reply media: %s", exc)
            return None
        return str(downloaded) if downloaded else None

    async def handle_message(self, client: Any, message: Any) -> None:
        triggered = parse_trigger(
            message,
            allowed_user_id=self.config.allowed_user_id,
            self_user_id=self.config.self_user_id,
        )
        if triggered is None:
            return

        conversation_id: str | None = None
        if triggered.is_reply_to_self and triggered.reply_to_message_id is not None:
            conversation_id = self.store.get_conversation_id(
                triggered.chat_id,
                triggered.reply_to_message_id,
            )

        downloaded_path = await self._download_reply_media(client, message, triggered)
        full_prompt = _build_prompt(triggered, downloaded_path)

        send_kwargs: dict[str, Any] = {"reply_to_message_id": triggered.message_id}
        if triggered.thread_id is not None:
            send_kwargs["message_thread_id"] = triggered.thread_id

        placeholder = await _call_with_floodwait(
            lambda: client.send_message(chat_id=triggered.chat_id, text="...", **send_kwargs)
        )

        loop = asyncio.get_running_loop()
        edit_lock = asyncio.Lock()
        last_edit_at = 0.0
        flood_until = 0.0
        last_sent_text = "..."

        async def on_text(accumulated_text: str) -> None:
            nonlocal last_edit_at, flood_until, last_sent_text
            preview = accumulated_text[:4096]
            if not preview or preview == last_sent_text:
                return
            now = loop.time()
            if now < flood_until or (now - last_edit_at) < self._edit_interval:
                return
            async with edit_lock:
                now = loop.time()
                if now < flood_until or (now - last_edit_at) < self._edit_interval:
                    return
                if preview == last_sent_text:
                    return
                try:
                    await client.edit_message_text(
                        chat_id=triggered.chat_id,
                        message_id=placeholder.id,
                        text=preview,
                    )
                except FloodWait as exc:
                    wait_seconds = float(getattr(exc, "value", 0) or 0)
                    flood_until = loop.time() + wait_seconds
                except MessageNotModified:
                    return
                except Exception:
                    return
                else:
                    last_edit_at = loop.time()
                    last_sent_text = preview

        edit_kwargs: dict[str, Any] = {}
        try:
            result = await self.runner.run_turn(
                prompt=full_prompt,
                conversation_id=conversation_id,
                on_text=on_text,
            )
        except Exception as exc:
            logger.exception("run_turn failed")
            final_text = f"Error: {exc}"
            result = None
        else:
            raw_final = _format_final_text(result.status, result.text, result.error)
            if result.status == "SUCCESS":
                final_text, edit_kwargs = await _prepare_final_message(client, raw_final)
            else:
                final_text = raw_final

        chunks = split_telegram_text(final_text, limit=4096)

        if chunks[0] != last_sent_text or edit_kwargs:
            try:
                await _call_with_floodwait(
                    lambda: client.edit_message_text(
                        chat_id=triggered.chat_id,
                        message_id=placeholder.id,
                        text=chunks[0],
                        **edit_kwargs,
                    )
                )
            except MessageNotModified:
                pass

        sent_message_ids = [placeholder.id]
        for chunk in chunks[1:]:
            sent_msg = await _call_with_floodwait(
                lambda text_chunk=chunk: client.send_message(
                    chat_id=triggered.chat_id,
                    text=text_chunk,
                    **send_kwargs,
                )
            )
            if sent_msg is not None:
                sent_message_ids.append(sent_msg.id)

        if result is not None and result.conversation_id:
            for msg_id in sent_message_ids:
                self.store.save_mapping(triggered.chat_id, msg_id, result.conversation_id)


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
