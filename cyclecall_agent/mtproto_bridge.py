import base64
from collections.abc import Mapping
import dataclasses
from datetime import date, datetime, timedelta
from enum import Enum
import inspect
from io import BytesIO
import os
from pathlib import Path, PurePath
from typing import Any

from aiohttp import web
from pyrogram import Client


ALLOWED_METHODS: tuple[str, ...] = (
    "get_me",
    "get_dialogs",
    "get_chat",
    "get_chat_history",
    "search_messages",
    "search_global",
    "get_messages",
    "get_discussion_message",
    "get_discussion_replies",
    "send_message",
    "send_document",
    "send_photo",
    "send_audio",
    "send_video",
    "send_voice",
    "send_video_note",
    "send_animation",
    "send_sticker",
    "send_media_group",
    "send_poll",
    "vote_poll",
    "copy_message",
    "copy_media_group",
    "edit_message_text",
    "delete_messages",
    "forward_messages",
    "send_reaction",
    "pin_chat_message",
    "unpin_chat_message",
    "read_chat_history",
    "get_inline_bot_results",
    "send_inline_bot_result",
    "request_callback_answer",
    "get_users",
    "resolve_peer",
    "get_common_chats",
    "get_contacts",
    "get_folders",
    "get_chat_members",
    "get_chat_member",
    "get_chat_online_count",
    "get_chat_event_log",
    "get_forum_topics",
    "create_forum_topic",
    "close_forum_topic",
    "reopen_forum_topic",
    "ban_chat_member",
    "unban_chat_member",
    "restrict_chat_member",
    "promote_chat_member",
    "set_chat_title",
    "set_chat_description",
    "create_chat_invite_link",
    "export_chat_invite_link",
    "join_chat",
    "leave_chat",
    "download_media",
)

_ALLOWED_METHOD_SET = frozenset(ALLOWED_METHODS)
_DEFAULT_STREAM_LIMIT = 100


def _serialize(value: Any, ancestors: frozenset[int] = frozenset()) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, Enum):
        return _serialize(value.value, ancestors)
    if isinstance(value, BytesIO):
        return base64.b64encode(value.getvalue()).decode("ascii")
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, PurePath):
        return str(value)

    obj_id = id(value)
    if obj_id in ancestors:
        return None
    next_ancestors = ancestors | {obj_id}

    if isinstance(value, Mapping):
        return {str(k): _serialize(v, next_ancestors) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_serialize(v, next_ancestors) for v in value]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _serialize(getattr(value, field.name), next_ancestors)
            for field in dataclasses.fields(value)
            if not field.name.startswith("_")
        }
    if hasattr(value, "__dict__"):
        return {
            key: _serialize(attr_value, next_ancestors)
            for key, attr_value in vars(value).items()
            if not key.startswith("_") and not callable(attr_value)
        }
    return str(value)


def _describe_method(client: Any, name: str) -> dict[str, str]:
    fn = getattr(client, name, None)
    kurigram_fn = getattr(Client, name, None)
    target = fn if fn is not None else kurigram_fn
    if target is None:
        return {"signature": "()", "doc": ""}

    sig = inspect.signature(target)
    params = list(sig.parameters.values())
    if params and params[0].name == "self":
        sig = sig.replace(parameters=params[1:])
    doc = inspect.getdoc(target) or (inspect.getdoc(kurigram_fn) if kurigram_fn is not None else "") or ""
    summary = doc.splitlines()[0].strip() if doc else ""
    return {"signature": str(sig), "doc": summary}


class MtprotoBridge:
    def __init__(self, client: Any, socket_path: Path) -> None:
        self._client = client
        self._socket_path = Path(socket_path)
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        if self._runner is not None:
            return
        self._socket_path.parent.mkdir(parents=True, exist_ok=True)
        self._socket_path.unlink(missing_ok=True)

        app = web.Application()
        app.router.add_get("/methods", self._handle_methods)
        app.router.add_post("/call", self._handle_call)

        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            site = web.UnixSite(runner, str(self._socket_path))
            await site.start()
            os.chmod(self._socket_path, 0o600)
        except BaseException:
            await runner.cleanup()
            raise
        self._runner = runner

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
        self._socket_path.unlink(missing_ok=True)

    async def _handle_methods(self, _request: web.Request) -> web.Response:
        methods = {name: _describe_method(self._client, name) for name in ALLOWED_METHODS}
        return web.json_response({"methods": methods})

    async def _handle_call(self, request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON body"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"error": "Request body must be a JSON object"}, status=400)

        method = payload.get("method")
        if not isinstance(method, str) or not method:
            return web.json_response({"error": "Missing or invalid 'method'"}, status=400)

        if method not in _ALLOWED_METHOD_SET:
            return web.json_response({"error": f"Method '{method}' is not allowed"}, status=403)

        kwargs = payload.get("kwargs")
        if kwargs is None:
            kwargs = {}
        if not isinstance(kwargs, dict):
            return web.json_response({"error": "'kwargs' must be a JSON object"}, status=400)

        fn = getattr(self._client, method, None)
        if not callable(fn):
            return web.json_response({"error": f"Client does not implement '{method}'"}, status=501)

        try:
            result = fn(**kwargs)
            if inspect.isawaitable(result):
                result = await result
            if inspect.isasyncgen(result) or hasattr(result, "__aiter__"):
                raw_limit = kwargs.get("limit")
                max_items = (
                    raw_limit
                    if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) and raw_limit > 0
                    else _DEFAULT_STREAM_LIMIT
                )
                items: list[Any] = []
                try:
                    async for item in result:
                        items.append(item)
                        if len(items) >= max_items:
                            break
                finally:
                    aclose = getattr(result, "aclose", None)
                    if callable(aclose):
                        await aclose()
                result = items
        except TypeError as exc:
            return web.json_response({"error": f"TypeError: {exc}"}, status=400)
        except Exception as exc:
            return web.json_response({"error": f"{type(exc).__name__}: {exc}"}, status=500)

        return web.json_response({"ok": True, "result": _serialize(result)})
