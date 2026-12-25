import asyncio
import logging
from pathlib import Path
import re
import textwrap
from typing import Any
from uuid import uuid4

from pyrogram import Client, idle
from pyrogram.enums import ChatAction, MessageEntityType, ParseMode
from pyrogram.errors import FloodWait
from pyrogram.handlers import MessageHandler
from pyrogram.parser import Parser
from pyrogram.types import MessageEntity

from cyclecall_agent.agy_runner import AgyRunner
from cyclecall_agent.config import Config, load_config
from cyclecall_agent.module_manager import ModuleManager
from cyclecall_agent.mtproto_bridge import MtprotoBridge
from cyclecall_agent.store import ConversationStore
from cyclecall_agent.triggers import TriggeredMessage, parse_trigger


_MAX_FLOOD_RETRIES = 5
logger = logging.getLogger(__name__)


def _format_history_sender(msg: Any) -> str:
    user = getattr(msg, "from_user", None)
    if user is not None:
        username = getattr(user, "username", None)
        if username:
            return f"@{username}"
        first = getattr(user, "first_name", None)
        if first:
            return str(first)
        uid = getattr(user, "id", None)
        if uid is not None:
            return str(uid)
    sender_chat = getattr(msg, "sender_chat", None)
    if sender_chat is not None:
        title = getattr(sender_chat, "title", None) or getattr(sender_chat, "username", None)
        if title:
            return str(title)
    return "unknown"


def _format_history_entry(msg: Any, max_chars: int = 200) -> str | None:
    msg_id = getattr(msg, "id", None)
    raw_text = getattr(msg, "text", None) or getattr(msg, "caption", None) or ""
    body = " ".join(str(raw_text).split())
    if len(body) > max_chars:
        body = f"{body[:max_chars]}..."
    has_media = getattr(msg, "media", None) is not None
    if not body and not has_media:
        return None
    if body and has_media:
        content = f"{body} [media]"
    elif has_media:
        content = "[media]"
    else:
        content = body
    return f"[{msg_id}] {_format_history_sender(msg)}: {content}"


async def _fetch_recent_messages(
    client: Any,
    chat_id: int,
    exclude_message_id: int,
    limit: int = 15,
) -> list[str]:
    get_history = getattr(client, "get_chat_history", None)
    if not callable(get_history):
        return []
    entries: list[str] = []
    try:
        async for msg in get_history(chat_id, limit=limit + 1):
            if getattr(msg, "id", None) == exclude_message_id:
                continue
            formatted = _format_history_entry(msg)
            if formatted is not None:
                entries.append(formatted)
                if len(entries) >= limit:
                    break
    except Exception as exc:
        logger.warning("get_chat_history failed: %s", exc)
        return []
    entries.reverse()
    return entries


def _build_prompt(
    triggered: TriggeredMessage,
    downloaded_path: str | None,
    recent_messages: list[str] | None = None,
) -> str:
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

    if recent_messages:
        lines.append("- recent_messages:")
        for entry in recent_messages:
            lines.append(f"  - {entry}")

    return "\n".join(lines).strip()


def _is_silent_reply(text: str) -> bool:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return not lines or lines[-1] == "NO_REPLY"


def _format_final_text(status: str, text: str, error: str | None) -> str:
    stripped = text.strip()
    if status == "SUCCESS":
        return stripped or "(empty response)"
    detail = error or f"status={status}"
    if stripped:
        return f"{stripped}\n\n[Error: {detail}]"
    return f"Error: {detail}"


_RAW_ENTITY_TYPES: dict[str, MessageEntityType] = {
    "MessageEntityBold": MessageEntityType.BOLD,
    "MessageEntityItalic": MessageEntityType.ITALIC,
    "MessageEntityCode": MessageEntityType.CODE,
    "MessageEntityStrike": MessageEntityType.STRIKETHROUGH,
    "MessageEntityUnderline": MessageEntityType.UNDERLINE,
    "MessageEntitySpoiler": MessageEntityType.SPOILER,
    "MessageEntityTextUrl": MessageEntityType.TEXT_LINK,
    "MessageEntityBlockquote": MessageEntityType.BLOCKQUOTE,
    "MessageEntityPre": MessageEntityType.PRE,
}


def _visual_line_count(text: str, width: int = 40) -> int:
    return sum(len(textwrap.wrap(line, width=width)) or 1 for line in text.splitlines())


async def _prepare_final_message(
    client: Any,
    text: str,
    max_lines: int = 15,
    limit: int = 4096,
) -> tuple[str, dict[str, Any], bool]:
    if text.startswith("**>") or text.startswith(">"):
        return text, {}, len(text) > limit
    text = re.sub(r"\[([^\]]+)\]\(file:///[^)]+\)", r"`\1`", text)
    try:
        parsed = await Parser(client).parse(text, ParseMode.MARKDOWN)
    except Exception:
        return text, {}, len(text) > limit

    plain_text = parsed.get("message", text)
    raw_entities = parsed.get("entities") or []
    entities: list[MessageEntity] = []
    has_blockquote = False
    for ent in raw_entities:
        if isinstance(ent, MessageEntity):
            if ent.type == MessageEntityType.BLOCKQUOTE:
                has_blockquote = True
            entities.append(ent)
        else:
            ent_type = _RAW_ENTITY_TYPES.get(type(ent).__name__)
            if ent_type is None:
                continue
            if ent_type == MessageEntityType.BLOCKQUOTE:
                has_blockquote = True
            entities.append(
                MessageEntity(
                    type=ent_type,
                    offset=ent.offset,
                    length=ent.length,
                    expandable=getattr(ent, "collapsed", None),
                    url=getattr(ent, "url", None),
                )
            )

    visual_lines = _visual_line_count(plain_text)
    max_entities = 99 if (not has_blockquote and visual_lines > max_lines) else 100
    if len(plain_text) > limit or len(entities) > max_entities:
        return text, {}, True

    if visual_lines <= max_lines:
        return text, {}, False

    if not has_blockquote and plain_text:
        utf16_len = len(plain_text.encode("utf-16-le")) // 2
        entities.insert(
            0,
            MessageEntity(
                type=MessageEntityType.BLOCKQUOTE,
                offset=0,
                length=utf16_len,
                expandable=True,
            ),
        )

    return plain_text, {"parse_mode": ParseMode.DISABLED, "entities": entities}, False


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
        module_manager: ModuleManager | None = None,
    ) -> None:
        self.config = config
        self.client = client
        self.store = store
        self.runner = runner
        self.module_manager = module_manager
        self._action_interval = 4.0
        self._chat_locks: dict[int, asyncio.Lock] = {}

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
        if self.module_manager is not None:
            if await self.module_manager.dispatch_message(client, message):
                return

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

        conversation_id = self.store.get_chat_conversation_id(triggered.chat_id)

        downloaded_path = await self._download_reply_media(client, message, triggered)
        recent_messages = await _fetch_recent_messages(client, triggered.chat_id, triggered.message_id)
        full_prompt = _build_prompt(triggered, downloaded_path, recent_messages)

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
        send_as_md = False
        silent = False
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
                if result.status == "SUCCESS" and _is_silent_reply(result.text):
                    silent = True
                    final_text = ""
                else:
                    raw_final = _format_final_text(result.status, result.text, result.error)
                    if result.status == "SUCCESS":
                        final_text, extra_kwargs, send_as_md = await _prepare_final_message(client, raw_final)
                    else:
                        final_text = raw_final
                        send_as_md = len(final_text) > 4096

            if silent:
                pass
            elif send_as_md:
                self.config.scratch_dir.mkdir(parents=True, exist_ok=True)
                md_path = self.config.scratch_dir / f"reply-{triggered.chat_id}-{triggered.message_id}.md"
                md_path.write_text(final_text, encoding="utf-8")
                await _call_with_floodwait(
                    lambda p=str(md_path): client.send_document(
                        chat_id=triggered.chat_id,
                        document=p,
                        caption="Response attached (.md)",
                        **send_kwargs,
                    )
                )
            else:
                await _call_with_floodwait(
                    lambda: client.send_message(
                        chat_id=triggered.chat_id,
                        text=final_text,
                        **send_kwargs,
                        **extra_kwargs,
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
            try:
                await client.send_chat_action(chat_id=triggered.chat_id, action=ChatAction.CANCEL)
            except Exception as exc:
                logger.warning("send_chat_action cancel failed: %s", exc)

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
    module_manager = ModuleManager(config=config, client=client, store=store)
    daemon = CyclecallDaemon(
        config=config,
        client=client,
        store=store,
        runner=runner,
        module_manager=module_manager,
    )
    client.add_handler(MessageHandler(daemon.handle_message))

    bridge: MtprotoBridge | None = None
    client_started = False
    try:
        await runner.start()
        await client.start()
        client_started = True
        await module_manager.load_all()
        bridge = MtprotoBridge(
            client=client,
            socket_path=config.socket_path,
            module_manager=module_manager,
        )
        await bridge.start()
        await idle()
    finally:
        try:
            await module_manager.shutdown()
        except Exception:
            logger.exception("module_manager shutdown failed")
        if bridge is not None:
            try:
                await bridge.stop()
            except Exception:
                logger.exception("bridge stop failed")
        if client_started:
            try:
                await client.stop()
            except Exception:
                logger.exception("client stop failed")
        try:
            await runner.stop()
        except Exception:
            logger.exception("runner stop failed")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    config = load_config()
    asyncio.run(run_daemon(config))


if __name__ == "__main__":
    main()
