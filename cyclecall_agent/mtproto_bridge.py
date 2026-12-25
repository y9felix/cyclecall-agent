import base64
from collections.abc import Mapping
import dataclasses
from datetime import date, datetime, timedelta, timezone
from enum import Enum
import inspect
from io import BytesIO
import os
from pathlib import Path, PurePath
import re
from typing import Any

from aiohttp import web
from pyrogram import Client, raw
from pyrogram.types import (
    InputMediaAnimation,
    InputMediaAudio,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    ReplyParameters,
)


_SPECIAL_METHODS = (
    "inline_send",
    "module_list",
    "module_load",
    "module_unload",
    "module_activate",
    "module_deactivate",
    "raw_invoke",
)
_MODULE_METHODS = frozenset(
    {"module_list", "module_load", "module_unload", "module_activate", "module_deactivate"}
)
_DEFAULT_STREAM_LIMIT = 100
_MSG_REF_RE = re.compile(r"^[-0-9]+:[0-9]+$")

_INPUT_MEDIA_MAP = {
    "photo": InputMediaPhoto,
    "video": InputMediaVideo,
    "document": InputMediaDocument,
    "audio": InputMediaAudio,
    "animation": InputMediaAnimation,
}


def _coerce_input_media(item: Any) -> Any:
    if not isinstance(item, dict):
        return item
    params = dict(item)
    media_type = params.pop("type", None)
    if media_type is None:
        for key in _INPUT_MEDIA_MAP:
            if key in params:
                media_type = key
                params["media"] = params.pop(key)
                break
        if media_type is None:
            media_type = "photo"
    cls = _INPUT_MEDIA_MAP.get(str(media_type).lower())
    if cls is None:
        raise TypeError(f"Unsupported media type: {media_type}")
    return cls(**params)


def _coerce_datetime(value: Any) -> Any:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str) and value.strip():
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return value


def _coerce_kwargs(method: str, kwargs: dict[str, Any]) -> dict[str, Any]:
    out = dict(kwargs)
    if method == "send_media_group" and isinstance(out.get("media"), list):
        out["media"] = [_coerce_input_media(item) for item in out["media"]]
    if method == "edit_message_media" and isinstance(out.get("media"), dict):
        out["media"] = _coerce_input_media(out["media"])
    if isinstance(out.get("reply_parameters"), dict):
        out["reply_parameters"] = ReplyParameters(**out["reply_parameters"])
    if method == "send_media_group" and out.get("reply_to_message_id") is not None:
        rid = out.pop("reply_to_message_id")
        out.setdefault("reply_parameters", ReplyParameters(message_id=rid))
    if "schedule_date" in out and out["schedule_date"] is not None:
        out["schedule_date"] = _coerce_datetime(out["schedule_date"])
    return out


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
            if not key.startswith("_")
            and not inspect.ismethod(attr_value)
            and not inspect.isfunction(attr_value)
        }
    if hasattr(value, "__slots__"):
        out: dict[str, Any] = {}
        for slot in value.__slots__:
            if isinstance(slot, str) and not slot.startswith("_") and hasattr(value, slot):
                attr_value = getattr(value, slot)
                if not inspect.ismethod(attr_value) and not inspect.isfunction(attr_value):
                    out[slot] = _serialize(attr_value, next_ancestors)
        if hasattr(value, "QUALNAME"):
            out["_type"] = value.QUALNAME
        return out
    return str(value)


def _resolve_raw_function(fn_name: str) -> Any:
    if "." in fn_name:
        ns_name, cls_name = fn_name.split(".", 1)
        container = getattr(raw.functions, ns_name, None)
    else:
        cls_name = fn_name
        container = raw.functions
    if container is None:
        return None
    return getattr(container, cls_name, None)


def _describe_method(client: Any, name: str) -> dict[str, str]:
    if name == "raw_invoke":
        return {
            "signature": "(fn: str, kwargs: dict | None = None)",
            "doc": "Invoke a raw MTProto TL function (e.g. 'messages.GetSavedGifs').",
        }
    if name == "inline_send":
        return {
            "signature": "(chat_id: int | str, bot: str, query: str, index: int = 0, reply_to_message_id: int | None = None, message_thread_id: int | None = None, offset: str = '')",
            "doc": "Query an inline bot and immediately send the selected result.",
        }
    if name == "module_list":
        return {"signature": "()", "doc": "List discovered/loaded userbot modules and their state."}
    if name in _MODULE_METHODS:
        return {"signature": "(name: str)", "doc": f"{name.replace('_', ' ').title()} a module without restart."}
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


def _discover_methods(client: Any) -> list[str]:
    names = {
        name
        for name in dir(client)
        if not name.startswith("_") and callable(getattr(client, name, None))
    }
    names.update(_SPECIAL_METHODS)
    return sorted(names)


def _ok(result: Any) -> web.Response:
    return web.json_response({"ok": True, "result": _serialize(result)})


def _err(message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": message}, status=status)


async def _run_json(coro: Any) -> web.Response:
    try:
        return _ok(await coro)
    except TypeError as exc:
        return _err(f"TypeError: {exc}", 400)
    except Exception as exc:
        return _err(f"{type(exc).__name__}: {exc}", 500)


def _copy_opt_keys(src: Mapping[str, Any], dst: dict[str, Any]) -> None:
    for opt_key in ("reply_to_message_id", "message_thread_id"):
        if src.get(opt_key) is not None:
            dst[opt_key] = src[opt_key]


class MtprotoBridge:
    def __init__(
        self,
        client: Any,
        socket_path: Path,
        module_manager: Any = None,
    ) -> None:
        self._client = client
        self._socket_path = Path(socket_path)
        self._module_manager = module_manager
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
        methods = {name: _describe_method(self._client, name) for name in _discover_methods(self._client)}
        return web.json_response({"methods": methods})

    async def _handle_call(self, request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:
            return _err("Invalid JSON body")

        if not isinstance(payload, dict):
            return _err("Request body must be a JSON object")

        method = payload.get("method")
        if not isinstance(method, str) or not method or method.startswith("_"):
            return _err("Missing or invalid 'method'")

        kwargs = payload.get("kwargs")
        if kwargs is None:
            kwargs = {}
        if not isinstance(kwargs, dict):
            return _err("'kwargs' must be a JSON object")

        if method == "inline_send":
            return await self._handle_inline_send(kwargs)
        if method in _MODULE_METHODS:
            return await self._handle_module_method(method, kwargs)
        if method == "raw_invoke":
            return await self._handle_raw_invoke(kwargs)

        fn = getattr(self._client, method, None)
        if not callable(fn):
            return _err(f"Client does not implement '{method}'", 501)

        async def _exec() -> Any:
            call_kwargs = _coerce_kwargs(method, kwargs)
            if method == "download_media" and isinstance(kwargs.get("message"), str):
                val = kwargs["message"]
                if _MSG_REF_RE.match(val):
                    chat_id, msg_id = map(int, val.split(":", 1))
                    call_kwargs["message"] = await self._client.get_messages(chat_id, msg_id)
            result = fn(**call_kwargs)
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
                return items
            return result

        return await _run_json(_exec())

    async def _handle_raw_invoke(self, kwargs: dict[str, Any]) -> web.Response:
        fn_name = kwargs.get("fn")
        if not isinstance(fn_name, str) or not fn_name:
            return _err("Missing or invalid 'fn'")
        tl_cls = _resolve_raw_function(fn_name)
        if tl_cls is None:
            return _err(f"Unknown raw function '{fn_name}'")
        tl_kwargs = kwargs.get("kwargs")
        if tl_kwargs is None:
            tl_kwargs = {}
        if not isinstance(tl_kwargs, dict):
            return _err("'kwargs' must be a JSON object")

        async def _exec() -> Any:
            resolved_kwargs = dict(tl_kwargs)
            for key in ("peer", "channel", "from_peer", "to_peer", "user_id"):
                val = resolved_kwargs.get(key)
                if isinstance(val, (int, str)) and not isinstance(val, bool):
                    resolved_kwargs[key] = await self._client.resolve_peer(val)
            if isinstance(resolved_kwargs.get("schedule_date"), str):
                resolved_kwargs["schedule_date"] = int(_coerce_datetime(resolved_kwargs["schedule_date"]).timestamp())
            return await self._client.invoke(tl_cls(**resolved_kwargs))

        return await _run_json(_exec())

    async def _handle_inline_send(self, kwargs: dict[str, Any]) -> web.Response:
        chat_id = kwargs.get("chat_id")
        bot = kwargs.get("bot")
        query = kwargs.get("query")
        if chat_id is None or not isinstance(bot, str) or not bot or not isinstance(query, str):
            return _err("Missing or invalid 'chat_id', 'bot', or 'query'")

        index = kwargs.get("index", 0)
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            return _err("'index' must be a non-negative integer")

        offset = kwargs.get("offset", "")
        if not isinstance(offset, str):
            return _err("'offset' must be a string")

        try:
            inline_res = await self._client.get_inline_bot_results(bot=bot, query=query, offset=offset)
            results = inline_res.get("results") if isinstance(inline_res, Mapping) else getattr(inline_res, "results", None)
            if not results:
                return _err("No inline results", 404)
            if index >= len(results):
                return _err(f"Result index {index} out of range")
            chosen = results[index]
            query_id = inline_res.get("query_id") if isinstance(inline_res, Mapping) else getattr(inline_res, "query_id", None)
            result_id = chosen.get("id") if isinstance(chosen, Mapping) else getattr(chosen, "id", None)
            send_kwargs: dict[str, Any] = {"chat_id": chat_id, "query_id": query_id, "result_id": result_id}
            _copy_opt_keys(kwargs, send_kwargs)
            return _ok(await self._client.send_inline_bot_result(**send_kwargs))
        except TypeError as exc:
            return _err(f"TypeError: {exc}")
        except Exception as exc:
            return _err(f"{type(exc).__name__}: {exc}", 500)

    async def _handle_module_method(self, method: str, kwargs: dict[str, Any]) -> web.Response:
        if self._module_manager is None:
            return _err("ModuleManager is not configured", 503)
        try:
            if method == "module_list":
                return _ok(self._module_manager.list_modules())
            name = kwargs.get("name")
            if not isinstance(name, str) or not name:
                return _err("Missing or invalid 'name'")
            action = method.removeprefix("module_")
            return _ok(await getattr(self._module_manager, action)(name))
        except ValueError as exc:
            return _err(str(exc))
        except (FileNotFoundError, KeyError) as exc:
            return _err(str(exc), 404)
