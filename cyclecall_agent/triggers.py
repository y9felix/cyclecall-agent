from dataclasses import dataclass
import re
from typing import Any

from cyclecall_agent.config import DEFAULT_ALLOWED_USER_ID, DEFAULT_SELF_USER_ID


_TRIGGER_RE = re.compile(
    r"^(?:(?P<topic>[A-Za-zА-Яа-яЁё0-9_-]+)\s+)?(?:раб|slave)\b[\s,:;-]*(?P<body>.*)$",
    re.IGNORECASE | re.DOTALL,
)

_MEDIA_ATTRS = (
    "document",
    "photo",
    "video",
    "audio",
    "voice",
    "animation",
    "sticker",
    "video_note",
    "paid_media",
)

_FILE_NAME_ATTRS = ("document", "video", "audio", "animation", "sticker")


@dataclass(frozen=True)
class ReplyContext:
    chat_id: int
    message_id: int
    sender_id: int | None
    sender_username: str | None
    text: str | None
    has_media: bool
    file_name: str | None


@dataclass(frozen=True)
class TriggeredMessage:
    chat_id: int
    message_id: int
    thread_id: int | None
    prompt: str
    is_reply_to_self: bool
    reply_to_message_id: int | None
    reply_context: ReplyContext | None
    is_clear: bool = False


def _extract_file_name(message: Any) -> str | None:
    for attr in _FILE_NAME_ATTRS:
        media_obj = getattr(message, attr, None)
        if media_obj is not None:
            file_name = getattr(media_obj, "file_name", None)
            if file_name:
                return file_name
    return None


def _has_media(message: Any) -> bool:
    if getattr(message, "media", None) is not None:
        return True
    return any(getattr(message, attr, None) is not None for attr in _MEDIA_ATTRS)


def _extract_reply_context(reply_msg: Any, fallback_chat_id: int) -> ReplyContext:
    reply_chat = getattr(reply_msg, "chat", None)
    reply_chat_id = reply_chat.id if reply_chat is not None else fallback_chat_id
    reply_from = getattr(reply_msg, "from_user", None)
    reply_text = getattr(reply_msg, "text", None) or getattr(reply_msg, "caption", None) or None

    return ReplyContext(
        chat_id=reply_chat_id,
        message_id=reply_msg.id,
        sender_id=getattr(reply_from, "id", None) if reply_from is not None else None,
        sender_username=getattr(reply_from, "username", None) if reply_from is not None else None,
        text=reply_text,
        has_media=_has_media(reply_msg),
        file_name=_extract_file_name(reply_msg),
    )


def _is_private_chat(chat: Any) -> bool:
    chat_type = getattr(chat, "type", None)
    if chat_type is None:
        return False
    name = getattr(chat_type, "name", None)
    if isinstance(name, str):
        return name.upper() == "PRIVATE"
    return str(chat_type).lower().endswith("private")


def parse_trigger(
    message: Any,
    allowed_user_id: int = DEFAULT_ALLOWED_USER_ID,
    self_user_id: int = DEFAULT_SELF_USER_ID,
) -> TriggeredMessage | None:
    if getattr(message, "outgoing", False) or getattr(message, "service", False):
        return None

    from_user = getattr(message, "from_user", None)
    if from_user is None or getattr(from_user, "id", None) != allowed_user_id:
        return None

    chat = getattr(message, "chat", None)
    if chat is None:
        return None

    raw_text = (getattr(message, "text", None) or getattr(message, "caption", None) or "").strip()
    thread_id = getattr(message, "message_thread_id", None)
    if raw_text == "/clear":
        return TriggeredMessage(
            chat_id=chat.id,
            message_id=message.id,
            thread_id=thread_id,
            prompt="",
            is_reply_to_self=False,
            reply_to_message_id=None,
            reply_context=None,
            is_clear=True,
        )

    match = _TRIGGER_RE.match(raw_text)
    reply_to_message_id = getattr(message, "reply_to_message_id", None)
    reply_msg = getattr(message, "reply_to_message", None)
    if reply_to_message_id is None and reply_msg is not None:
        reply_to_message_id = getattr(reply_msg, "id", None)

    if reply_msg is not None and (
        getattr(reply_msg, "service", False)
        or (getattr(message, "topic_message", False) and thread_id is not None and reply_to_message_id == thread_id)
    ):
        reply_msg = None
        reply_to_message_id = None

    reply_from = getattr(reply_msg, "from_user", None) if reply_msg is not None else None
    is_reply_to_self = bool(
        reply_msg is not None
        and (
            getattr(reply_msg, "outgoing", False)
            or (reply_from is not None and getattr(reply_from, "id", None) == self_user_id)
        )
    )

    is_private = _is_private_chat(chat)

    if match is None and not is_reply_to_self and not is_private:
        return None

    if match is not None:
        topic = match.group("topic")
        body = match.group("body").strip()
        if topic:
            prompt = f"Use skill/topic '{topic}': {body}" if body else f"Use skill/topic '{topic}'"
        else:
            prompt = body
    else:
        prompt = raw_text

    reply_context = _extract_reply_context(reply_msg, chat.id) if reply_msg is not None else None

    return TriggeredMessage(
        chat_id=chat.id,
        message_id=message.id,
        thread_id=thread_id,
        prompt=prompt,
        is_reply_to_self=is_reply_to_self,
        reply_to_message_id=reply_to_message_id,
        reply_context=reply_context,
    )
