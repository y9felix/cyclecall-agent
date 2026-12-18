import base64
from collections import OrderedDict
from collections.abc import Mapping
import dataclasses
from datetime import date, datetime, timedelta
from enum import Enum
import inspect
from io import BytesIO
import os
from pathlib import Path, PurePath
from typing import Any
from uuid import uuid4

from aiohttp import web
from pyrogram import Client, raw
from pyrogram.types import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaAnimation,
    InputMediaAudio,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
)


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
    "get_favorite_stickers",
    "get_recent_stickers",
    "get_sticker_set",
    "search_stickers",
    "search_sticker_sets",
    "get_custom_emoji_stickers",
    "get_media_group",
    "get_scheduled_messages",
    "get_chat_history_count",
    "get_chat_members_count",
    "get_chat_photos",
    "get_similar_channels",
    "search_contacts",
    "search_posts",
    "translate_text",
    "translate_message_text",
    "summarize_message",
    "send_dice",
    "send_location",
    "send_contact",
    "send_venue",
    "send_web_page",
    "send_cached_media",
    "edit_message_caption",
    "edit_message_media",
    "edit_message_reply_markup",
    "forward_media_group",
    "stop_poll",
    "retract_vote",
    "read_mentions",
    "read_reactions",
    "archive_chats",
    "unarchive_chats",
    "add_to_gifs",
    "get_top_chats",
    "get_all_stories",
    "get_chat_stories",
    "get_stories",
    "view_stories",
    "view_messages",
    "send_chat_action",
    "get_dialogs_count",
    "get_chat_photos_count",
    "get_chat_audios",
    "get_chat_audios_count",
    "get_chat_settings",
    "get_contacts_count",
    "get_discussion_replies_count",
    "get_forum_topics_by_id",
    "search_messages_count",
    "search_global_count",
    "search_posts_count",
    "get_send_as_chats",
    "get_personal_channels",
    "get_boosts_status",
    "get_boosts",
    "get_available_effects",
    "get_default_emoji_statuses",
    "get_app_config",
    "get_chat_invite_link",
    "get_chat_invite_link_joiners",
    "get_chat_invite_link_joiners_count",
    "get_chat_join_requests",
    "get_chat_admins_with_invite_links",
    "get_chat_admin_invite_links",
    "get_chat_admin_invite_links_count",
    "send_live_photo",
    "send_checklist",
    "add_checklist_tasks",
    "mark_checklist_tasks_as_done",
    "edit_message_checklist",
    "add_poll_option",
    "delete_poll_option",
    "compose_text_with_ai",
    "fix_text_with_ai",
    "mark_chat_unread",
    "unpin_all_chat_messages",
    "unpin_all_forum_topic_messages",
    "delete_message_reaction",
    "delete_all_message_reactions",
    "start_bot",
    "add_chat_members",
    "edit_forum_topic",
    "pin_forum_topic",
    "close_general_forum_topic",
    "reopen_general_forum_topic",
    "hide_general_forum_topic",
    "unhide_general_forum_topic",
    "toggle_forum_topics",
    "set_slow_mode",
    "set_administrator_title",
    "set_chat_member_tag",
    "set_chat_permissions",
    "set_chat_photo",
    "delete_chat_photo",
    "set_chat_ttl",
    "set_chat_protected_content",
    "set_send_as_chat",
    "approve_chat_join_request",
    "decline_chat_join_request",
    "approve_all_chat_join_requests",
    "decline_all_chat_join_requests",
    "edit_chat_invite_link",
    "revoke_chat_invite_link",
    "delete_chat_invite_link",
    "add_favorite_sticker",
    "remove_favorite_sticker",
    "add_recent_sticker",
    "remove_recent_sticker",
    "clear_recent_stickers",
    "get_owned_sticker_sets",
    "create_new_sticker_set",
    "add_sticker_to_set",
    "replace_sticker_in_set",
    "delete_sticker_from_set",
    "set_sticker_set_title",
    "set_sticker_set_thumbnail",
    "upload_sticker_file",
    "add_contact",
    "delete_contacts",
    "import_contacts",
    "set_contact_note",
    "block_user",
    "unblock_user",
    "get_blocked_message_senders",
    "get_archived_stories",
    "get_pinned_stories",
    "get_story_views",
    "read_chat_stories",
    "can_post_stories",
    "send_story",
    "forward_story",
    "copy_story",
    "edit_story_caption",
    "pin_chat_stories",
    "unpin_chat_stories",
    "hide_chat_stories",
    "show_chat_stories",
    "create_folder",
    "edit_folder",
    "delete_folder",
    "join_folder",
    "leave_folder",
    "reorder_folders",
    "create_folder_invite_link",
    "get_folder_invite_links",
    "check_chat_folder_invite_link",
    "get_chats_for_folder_invite_link",
    "update_profile",
    "set_profile_photo",
    "delete_profile_photos",
    "set_emoji_status",
    "update_status",
    "enable_stealth_mode",
    "check_username",
    "set_username",
    "inline_send",
    "bot_inline_send",
    "bot_call",
    "module_list",
    "module_load",
    "module_unload",
    "module_activate",
    "module_deactivate",
    "raw_invoke",
)

_BLOCKED_RAW_PREFIXES = ("auth.", "payments.")
_BLOCKED_RAW_FUNCTIONS = frozenset(
    {
        "account.DeleteAccount",
        "account.ResetAuthorizations",
        "account.SetAccountTTL",
        "account.ChangeAuthorizationSettings",
        "account.UpdatePasswordSettings",
        "account.ResetPassword",
        "account.ConfirmPhone",
        "account.SendConfirmPhoneCode",
    }
)

_ALLOWED_METHOD_SET = frozenset(ALLOWED_METHODS)
_BOT_ALLOWED_METHODS = frozenset(
    {
        "get_me",
        "send_message",
        "edit_message_text",
        "edit_message_caption",
        "edit_message_reply_markup",
        "edit_inline_text",
        "edit_inline_caption",
        "edit_inline_reply_markup",
        "delete_messages",
        "answer_callback_query",
        "set_bot_commands",
        "get_bot_commands",
        "delete_bot_commands",
        "send_photo",
        "send_document",
    }
)
_DEFAULT_STREAM_LIMIT = 100


class InlineCardStore:
    def __init__(self, max_items: int = 256) -> None:
        self._max_items = max_items
        self._cards: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def put(self, card: dict[str, Any]) -> str:
        token = uuid4().hex[:12]
        self._cards[token] = card
        while len(self._cards) > self._max_items:
            self._cards.popitem(last=False)
        return token

    def pop(self, token: str) -> dict[str, Any] | None:
        return self._cards.pop(token, None)


def build_inline_keyboard(rows: Any) -> InlineKeyboardMarkup:
    if not isinstance(rows, list) or not rows:
        raise ValueError("'buttons' must be a non-empty list of button rows")
    keyboard: list[list[InlineKeyboardButton]] = []
    for row in rows:
        if not isinstance(row, list) or not row:
            raise ValueError("Each button row must be a non-empty list")
        btn_row: list[InlineKeyboardButton] = []
        for item in row:
            if not isinstance(item, Mapping):
                raise ValueError("Each button must be a JSON object")
            text = item.get("text")
            if not isinstance(text, str) or not text:
                raise ValueError("Each button requires non-empty 'text'")
            url = item.get("url")
            callback_data = item.get("callback_data")
            has_url = isinstance(url, str) and bool(url)
            has_cb = isinstance(callback_data, str) and bool(callback_data)
            if has_url and has_cb:
                raise ValueError("Button cannot specify both 'url' and 'callback_data'")
            if has_url:
                btn_row.append(InlineKeyboardButton(text=text, url=url))
            elif has_cb:
                if len(callback_data.encode("utf-8")) > 64:
                    raise ValueError("'callback_data' must be at most 64 bytes")
                btn_row.append(InlineKeyboardButton(text=text, callback_data=callback_data))
            else:
                raise ValueError("Each button requires 'url' or 'callback_data'")
        keyboard.append(btn_row)
    return InlineKeyboardMarkup(keyboard)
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


def _coerce_kwargs(method: str, kwargs: dict[str, Any]) -> dict[str, Any]:
    if method == "send_media_group" and isinstance(kwargs.get("media"), list):
        return {**kwargs, "media": [_coerce_input_media(item) for item in kwargs["media"]]}
    if method == "edit_message_media" and isinstance(kwargs.get("media"), dict):
        return {**kwargs, "media": _coerce_input_media(kwargs["media"])}
    return kwargs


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


def _is_raw_blocked(fn_name: str) -> bool:
    if fn_name in _BLOCKED_RAW_FUNCTIONS:
        return True
    return any(fn_name.startswith(prefix) for prefix in _BLOCKED_RAW_PREFIXES)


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
    if name == "bot_inline_send":
        return {
            "signature": "(chat_id: int | str, text: str, buttons: list[list[dict]], title: str = 'Menu', description: str = '', reply_to_message_id: int | None = None, message_thread_id: int | None = None)",
            "doc": "Send an interactive inline-button card as the user account via the companion bot.",
        }
    if name == "bot_call":
        allowed_list = ", ".join(sorted(_BOT_ALLOWED_METHODS))
        return {
            "signature": "(method: str, kwargs: dict | None = None)",
            "doc": f"Invoke an allowlisted Bot API method ({allowed_list}).",
        }
    if name == "module_list":
        return {"signature": "()", "doc": "List discovered/loaded userbot modules and their state."}
    if name in {"module_load", "module_unload", "module_activate", "module_deactivate"}:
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


class MtprotoBridge:
    def __init__(
        self,
        client: Any,
        socket_path: Path,
        bot_client: Any = None,
        bot_username: str | None = None,
        card_store: InlineCardStore | None = None,
        module_manager: Any = None,
    ) -> None:
        self._client = client
        self._socket_path = Path(socket_path)
        self._bot_client = bot_client
        self._bot_username = bot_username
        self._card_store = card_store if card_store is not None else InlineCardStore()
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

        if method == "inline_send":
            return await self._handle_inline_send(kwargs)

        if method == "bot_inline_send":
            return await self._handle_bot_inline_send(kwargs)

        if method == "bot_call":
            return await self._handle_bot_call(kwargs)

        if method in {"module_list", "module_load", "module_unload", "module_activate", "module_deactivate"}:
            return await self._handle_module_method(method, kwargs)

        if method == "raw_invoke":
            fn_name = kwargs.get("fn")
            if not isinstance(fn_name, str) or not fn_name:
                return web.json_response({"error": "Missing or invalid 'fn'"}, status=400)
            if _is_raw_blocked(fn_name):
                return web.json_response({"error": f"Raw function '{fn_name}' is not allowed"}, status=403)
            tl_cls = _resolve_raw_function(fn_name)
            if tl_cls is None:
                return web.json_response({"error": f"Unknown raw function '{fn_name}'"}, status=400)
            tl_kwargs = kwargs.get("kwargs")
            if tl_kwargs is None:
                tl_kwargs = {}
            if not isinstance(tl_kwargs, dict):
                return web.json_response({"error": "'kwargs' must be a JSON object"}, status=400)
            try:
                tl_obj = tl_cls(**tl_kwargs)
                result = await self._client.invoke(tl_obj)
            except TypeError as exc:
                return web.json_response({"error": f"TypeError: {exc}"}, status=400)
            except Exception as exc:
                return web.json_response({"error": f"{type(exc).__name__}: {exc}"}, status=500)
            return web.json_response({"ok": True, "result": _serialize(result)})

        fn = getattr(self._client, method, None)
        if not callable(fn):
            return web.json_response({"error": f"Client does not implement '{method}'"}, status=501)

        try:
            call_kwargs = _coerce_kwargs(method, kwargs)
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
                result = items
        except TypeError as exc:
            return web.json_response({"error": f"TypeError: {exc}"}, status=400)
        except Exception as exc:
            return web.json_response({"error": f"{type(exc).__name__}: {exc}"}, status=500)

        return web.json_response({"ok": True, "result": _serialize(result)})

    async def _handle_module_method(self, method: str, kwargs: dict[str, Any]) -> web.Response:
        if self._module_manager is None:
            return web.json_response({"error": "ModuleManager is not configured"}, status=503)
        try:
            if method == "module_list":
                return web.json_response({"ok": True, "result": self._module_manager.list_modules()})
            name = kwargs.get("name")
            if not isinstance(name, str) or not name:
                return web.json_response({"error": "Missing or invalid 'name'"}, status=400)
            action = method.removeprefix("module_")
            fn = getattr(self._module_manager, action)
            result = await fn(name)
            return web.json_response({"ok": True, "result": result})
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except (FileNotFoundError, KeyError) as exc:
            return web.json_response({"error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"error": f"{type(exc).__name__}: {exc}"}, status=500)

    async def _handle_inline_send(self, kwargs: dict[str, Any]) -> web.Response:
        chat_id = kwargs.get("chat_id")
        bot = kwargs.get("bot")
        query = kwargs.get("query")
        if chat_id is None or not isinstance(bot, str) or not bot or not isinstance(query, str):
            return web.json_response({"error": "Missing or invalid 'chat_id', 'bot', or 'query'"}, status=400)

        index = kwargs.get("index", 0)
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            return web.json_response({"error": "'index' must be a non-negative integer"}, status=400)

        offset = kwargs.get("offset", "")
        if not isinstance(offset, str):
            return web.json_response({"error": "'offset' must be a string"}, status=400)

        try:
            inline_res = await self._client.get_inline_bot_results(bot=bot, query=query, offset=offset)
            results = inline_res.get("results") if isinstance(inline_res, Mapping) else getattr(inline_res, "results", None)
            if not results:
                return web.json_response({"error": "No inline results"}, status=404)
            if index >= len(results):
                return web.json_response({"error": f"Result index {index} out of range"}, status=400)
            chosen = results[index]
            query_id = inline_res.get("query_id") if isinstance(inline_res, Mapping) else getattr(inline_res, "query_id", None)
            result_id = chosen.get("id") if isinstance(chosen, Mapping) else getattr(chosen, "id", None)
            send_kwargs: dict[str, Any] = {
                "chat_id": chat_id,
                "query_id": query_id,
                "result_id": result_id,
            }
            for opt_key in ("reply_to_message_id", "message_thread_id"):
                if kwargs.get(opt_key) is not None:
                    send_kwargs[opt_key] = kwargs[opt_key]
            sent = await self._client.send_inline_bot_result(**send_kwargs)
        except TypeError as exc:
            return web.json_response({"error": f"TypeError: {exc}"}, status=400)
        except Exception as exc:
            return web.json_response({"error": f"{type(exc).__name__}: {exc}"}, status=500)

        return web.json_response({"ok": True, "result": _serialize(sent)})

    async def _handle_bot_inline_send(self, kwargs: dict[str, Any]) -> web.Response:
        if self._bot_client is None or not self._bot_username:
            return web.json_response({"error": "Bot API is not configured (BOT_TOKEN unset)"}, status=503)

        chat_id = kwargs.get("chat_id")
        text = kwargs.get("text")
        buttons = kwargs.get("buttons")
        if chat_id is None or chat_id == "" or not isinstance(text, str) or not text:
            return web.json_response({"error": "Missing or invalid 'chat_id' or 'text'"}, status=400)

        try:
            build_inline_keyboard(buttons)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)

        card = {
            "text": text,
            "buttons": buttons,
            "title": str(kwargs.get("title") or "Menu"),
            "description": str(kwargs.get("description") or ""),
        }
        token = self._card_store.put(card)
        inline_kwargs: dict[str, Any] = {
            "chat_id": chat_id,
            "bot": self._bot_username,
            "query": f"__cc:{token}",
        }
        for opt_key in ("reply_to_message_id", "message_thread_id"):
            if kwargs.get(opt_key) is not None:
                inline_kwargs[opt_key] = kwargs[opt_key]
        return await self._handle_inline_send(inline_kwargs)

    async def _handle_bot_call(self, kwargs: dict[str, Any]) -> web.Response:
        if self._bot_client is None:
            return web.json_response({"error": "Bot API is not configured (BOT_TOKEN unset)"}, status=503)

        bot_method = kwargs.get("method")
        if not isinstance(bot_method, str) or not bot_method:
            return web.json_response({"error": "Missing or invalid 'method'"}, status=400)
        if bot_method not in _BOT_ALLOWED_METHODS:
            return web.json_response({"error": f"Bot method '{bot_method}' is not allowed"}, status=403)

        bot_kwargs = kwargs.get("kwargs")
        if bot_kwargs is None:
            bot_kwargs = {}
        if not isinstance(bot_kwargs, dict):
            return web.json_response({"error": "'kwargs' must be a JSON object"}, status=400)

        fn = getattr(self._bot_client, bot_method, None)
        if not callable(fn):
            return web.json_response({"error": f"Bot client does not implement '{bot_method}'"}, status=501)

        call_kwargs = dict(bot_kwargs)
        if "reply_markup" in call_kwargs and call_kwargs["reply_markup"] is not None:
            rm = call_kwargs["reply_markup"]
            if rm == []:
                call_kwargs["reply_markup"] = InlineKeyboardMarkup([])
            elif isinstance(rm, list):
                try:
                    call_kwargs["reply_markup"] = build_inline_keyboard(rm)
                except ValueError as exc:
                    return web.json_response({"error": str(exc)}, status=400)
            elif isinstance(rm, Mapping):
                rows = rm.get("inline_keyboard")
                if rows == []:
                    call_kwargs["reply_markup"] = InlineKeyboardMarkup([])
                elif isinstance(rows, list):
                    try:
                        call_kwargs["reply_markup"] = build_inline_keyboard(rows)
                    except ValueError as exc:
                        return web.json_response({"error": str(exc)}, status=400)
                else:
                    return web.json_response({"error": "Invalid 'reply_markup' dict"}, status=400)
            elif not isinstance(rm, InlineKeyboardMarkup):
                return web.json_response({"error": "Invalid 'reply_markup'"}, status=400)

        if bot_method == "set_bot_commands" and isinstance(call_kwargs.get("commands"), list):
            coerced_cmds: list[BotCommand] = []
            for cmd in call_kwargs["commands"]:
                if isinstance(cmd, BotCommand):
                    coerced_cmds.append(cmd)
                elif isinstance(cmd, Mapping) and isinstance(cmd.get("command"), str) and isinstance(cmd.get("description"), str):
                    coerced_cmds.append(BotCommand(command=cmd["command"], description=cmd["description"]))
                else:
                    return web.json_response({"error": "Each command requires 'command' and 'description'"}, status=400)
            call_kwargs["commands"] = coerced_cmds

        try:
            result = fn(**call_kwargs)
            if inspect.isawaitable(result):
                result = await result
        except TypeError as exc:
            return web.json_response({"error": f"TypeError: {exc}"}, status=400)
        except Exception as exc:
            return web.json_response({"error": f"{type(exc).__name__}: {exc}"}, status=500)

        return web.json_response({"ok": True, "result": _serialize(result)})

    async def _handle_module_method(self, method: str, kwargs: dict[str, Any]) -> web.Response:
        if self._module_manager is None:
            return web.json_response({"error": "ModuleManager is not configured"}, status=503)
        try:
            if method == "module_list":
                return web.json_response({"ok": True, "result": self._module_manager.list_modules()})
            name = kwargs.get("name")
            if not isinstance(name, str) or not name:
                return web.json_response({"error": "Missing or invalid 'name'"}, status=400)
            action = method.removeprefix("module_")
            fn = getattr(self._module_manager, action)
            result = await fn(name)
            return web.json_response({"ok": True, "result": result})
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except (FileNotFoundError, KeyError) as exc:
            return web.json_response({"error": str(exc)}, status=404)
        except Exception as exc:
            return web.json_response({"error": f"{type(exc).__name__}: {exc}"}, status=500)
