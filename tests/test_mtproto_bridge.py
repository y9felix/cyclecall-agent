import asyncio
import base64
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from io import BytesIO
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace

import aiohttp
from pyrogram import types

from cyclecall_agent.mtproto_bridge import ALLOWED_METHODS, MtprotoBridge


class _FakeChatType(Enum):
    PRIVATE = "private"
    SUPERGROUP = "supergroup"


@dataclass
class _FakeChat:
    id: int
    title: str
    type: _FakeChatType
    updated_at: datetime
    avatar_bytes: bytes
    cache_path: Path
    _client: object | None = None


class _FakeMessage:
    def __init__(self, id: int, text: str, date: datetime) -> None:
        self.id = id
        self.text = text
        self.date = date
        self._raw_state = "secret"


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def invoke(self, query):
        self.calls.append(("invoke", {"query": getattr(query, "QUALNAME", type(query).__name__)}))
        return {"gifs": []}

    async def send_media_group(self, chat_id: int | str, media: list):
        self.calls.append(("send_media_group", {"chat_id": chat_id, "media": media}))
        return media

    async def edit_message_media(self, chat_id: int | str, message_id: int, media):
        self.calls.append(("edit_message_media", {"chat_id": chat_id, "message_id": message_id, "media": media}))
        return media

    async def get_chat(self, chat_id: int | str, force_full: bool = True):
        self.calls.append(("get_chat", {"chat_id": chat_id, "force_full": force_full}))
        return _FakeChat(
            id=int(chat_id),
            title="Test Chat",
            type=_FakeChatType.PRIVATE,
            updated_at=datetime(2026, 12, 17, 1, 2, 3, tzinfo=timezone.utc),
            avatar_bytes=b"hello",
            cache_path=Path("/tmp/avatar.png"),
            _client=self,
        )

    async def get_chat_history(self, chat_id: int | str, limit: int = 0):
        self.calls.append(("get_chat_history", {"chat_id": chat_id, "limit": limit}))
        for idx in range(1, 10):
            yield _FakeMessage(
                id=idx,
                text=f"msg-{idx}",
                date=datetime(2026, 12, 17, 0, 0, idx, tzinfo=timezone.utc),
            )

    async def get_me(self):
        self.calls.append(("get_me", {}))
        return types.User(id=67840493, is_self=True, first_name="Cycle", username="cyclebot")

    async def download_media(self, message, in_memory: bool = False):
        self.calls.append(("download_media", {"message": message, "in_memory": in_memory}))
        if in_memory:
            return BytesIO(b"media-bytes")
        return "/tmp/downloaded.bin"

    def log_out(self):
        self.calls.append(("log_out", {}))
        return True

    def delete_account(self):
        self.calls.append(("delete_account", {}))
        return True


def _unix_session(socket_path: Path) -> aiohttp.ClientSession:
    return aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(socket_path)))


async def test_lists_curated_methods(tmp_path: Path):
    socket_path = tmp_path / "b.sock"
    client = _FakeClient()
    bridge = MtprotoBridge(client=client, socket_path=socket_path)
    await bridge.start()
    try:
        async with _unix_session(socket_path) as session:
            async with session.get("http://localhost/methods") as resp:
                assert resp.status == 200
                data = await resp.json()

        methods = data["methods"]
        expected = {
            "get_me",
            "get_dialogs",
            "get_chat",
            "get_chat_history",
            "search_messages",
            "get_messages",
            "send_message",
            "send_document",
            "send_photo",
            "edit_message_text",
            "delete_messages",
            "forward_messages",
            "send_reaction",
            "get_chat_members",
            "get_chat_member",
            "join_chat",
            "leave_chat",
            "download_media",
            "get_inline_bot_results",
            "send_inline_bot_result",
            "request_callback_answer",
            "send_audio",
            "send_video",
            "get_users",
            "get_forum_topics",
        }
        assert expected.issubset(set(ALLOWED_METHODS))
        assert "log_out" not in ALLOWED_METHODS
        assert set(methods.keys()) == set(ALLOWED_METHODS)
        assert "chat_id" in methods["get_chat"]["signature"]
        assert methods["get_chat"]["doc"]
    finally:
        await bridge.stop()


async def test_executes_allowed_method_and_serializes_result(tmp_path: Path):
    socket_path = tmp_path / "b.sock"
    client = _FakeClient()
    bridge = MtprotoBridge(client=client, socket_path=socket_path)
    await bridge.start()
    try:
        async with _unix_session(socket_path) as session:
            async with session.post(
                "http://localhost/call",
                json={"method": "get_chat", "kwargs": {"chat_id": 6323172}},
            ) as resp:
                assert resp.status == 200
                payload = await resp.json()

            assert payload["ok"] is True
            result = payload["result"]
            assert result == {
                "id": 6323172,
                "title": "Test Chat",
                "type": "private",
                "updated_at": "2026-12-17T01:02:03+00:00",
                "avatar_bytes": base64.b64encode(b"hello").decode("ascii"),
                "cache_path": "/tmp/avatar.png",
            }
            assert "_client" not in result

            async with session.post(
                "http://localhost/call",
                json={"method": "get_chat_history", "kwargs": {"chat_id": 6323172, "limit": 3}},
            ) as resp:
                assert resp.status == 200
                history_payload = await resp.json()

            assert history_payload["ok"] is True
            items = history_payload["result"]
            assert len(items) == 3
            assert [item["id"] for item in items] == [1, 2, 3]
            assert [item["text"] for item in items] == ["msg-1", "msg-2", "msg-3"]
            assert items[0]["date"] == "2026-12-17T00:00:01+00:00"
            assert "_raw_state" not in items[0]

            async with session.post(
                "http://localhost/call",
                json={"method": "get_me", "kwargs": {}},
            ) as resp:
                assert resp.status == 200
                me_payload = await resp.json()
            assert me_payload["result"]["id"] == 67840493
            assert me_payload["result"]["username"] == "cyclebot"
            assert "_client" not in me_payload["result"]

            async with session.post(
                "http://localhost/call",
                json={"method": "download_media", "kwargs": {"message": "file_id", "in_memory": True}},
            ) as resp:
                assert resp.status == 200
                media_payload = await resp.json()
            assert media_payload["result"] == base64.b64encode(b"media-bytes").decode("ascii")

            async with session.post(
                "http://localhost/call",
                json={"method": "get_chat", "kwargs": ["bad"]},
            ) as resp:
                assert resp.status == 400
    finally:
        await bridge.stop()


async def test_rejects_unlisted_method_with_403(tmp_path: Path):
    socket_path = tmp_path / "b.sock"
    client = _FakeClient()
    bridge = MtprotoBridge(client=client, socket_path=socket_path)
    await bridge.start()
    try:
        async with _unix_session(socket_path) as session:
            for forbidden in ("log_out", "delete_account", "__class__"):
                async with session.post(
                    "http://localhost/call",
                    json={"method": forbidden, "kwargs": {}},
                ) as resp:
                    assert resp.status == 403
                    body = await resp.json()
                    assert "error" in body
        assert client.calls == []
    finally:
        await bridge.stop()


async def test_socket_permissions_are_0600(tmp_path: Path):
    socket_path = tmp_path / "nested" / "b.sock"
    client = _FakeClient()
    bridge = MtprotoBridge(client=client, socket_path=socket_path)
    await bridge.start()
    try:
        mode = stat.S_IMODE(os.stat(socket_path).st_mode)
        assert mode == 0o600
    finally:
        await bridge.stop()
    assert not socket_path.exists()


async def _run_cli(*args: str, env: dict[str, str]) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "/home/felix/.local/bin/cyclecall-tg",
        *args,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    return proc.returncode or 0, stdout.decode("utf-8"), stderr.decode("utf-8")


async def test_cli_methods_and_call(tmp_path: Path):
    socket_path = tmp_path / "b.sock"
    client = _FakeClient()
    bridge = MtprotoBridge(client=client, socket_path=socket_path)
    await bridge.start()
    try:
        env = {**os.environ, "CYCLECALL_SOCKET_PATH": str(socket_path)}

        rc_methods, out_methods, err_methods = await _run_cli("methods", env=env)
        assert rc_methods == 0, err_methods
        methods_json = json.loads(out_methods)
        assert "get_chat" in methods_json["methods"]

        rc_call, out_call, err_call = await _run_cli(
            "call", "get_chat", '{"chat_id": 6323172}', env=env
        )
        assert rc_call == 0, err_call
        call_json = json.loads(out_call)
        assert call_json["result"]["id"] == 6323172

        rc_forbidden, _, _ = await _run_cli("call", "log_out", env=env)
        assert rc_forbidden != 0
    finally:
        await bridge.stop()


async def test_cli_uses_xdg_runtime_dir_default(tmp_path: Path):
    socket_path = tmp_path / "cyclecall" / "mtproto.sock"
    client = _FakeClient()
    bridge = MtprotoBridge(client=client, socket_path=socket_path)
    await bridge.start()
    try:
        env = {k: v for k, v in os.environ.items() if k != "CYCLECALL_SOCKET_PATH"}
        env["XDG_RUNTIME_DIR"] = str(tmp_path)
        rc, out, err = await _run_cli("call", "get_me", env=env)
        assert rc == 0, err
        assert json.loads(out)["result"]["id"] == 67840493
    finally:
        await bridge.stop()


async def test_raw_invoke_allowed_and_blocked(tmp_path: Path):
    socket_path = tmp_path / "b.sock"
    client = _FakeClient()
    bridge = MtprotoBridge(client=client, socket_path=socket_path)
    await bridge.start()
    try:
        async with _unix_session(socket_path) as session:
            async with session.post(
                "http://localhost/call",
                json={
                    "method": "raw_invoke",
                    "kwargs": {"fn": "messages.GetSavedGifs", "kwargs": {"hash": 0}},
                },
            ) as resp:
                assert resp.status == 200
                payload = await resp.json()
                assert payload["result"] == {"gifs": []}

            for blocked in ("auth.LogOut", "account.DeleteAccount", "payments.SendPaymentForm"):
                async with session.post(
                    "http://localhost/call",
                    json={"method": "raw_invoke", "kwargs": {"fn": blocked, "kwargs": {}}},
                ) as resp:
                    assert resp.status == 403
    finally:
        await bridge.stop()


def test_serialize_preserves_tl_core_list():
    from io import BytesIO
    from pyrogram.raw import types
    from pyrogram.raw.core import TLObject
    from cyclecall_agent.mtproto_bridge import _serialize

    raw_bytes = types.messages.SavedGifs(
        hash=123,
        gifs=[types.DocumentEmpty(id=456)],
    ).write()
    decoded = TLObject.read(BytesIO(raw_bytes))
    serialized = _serialize(decoded)
    assert serialized["hash"] == 123
    assert serialized["gifs"] == [{"id": 456, "_type": "types.DocumentEmpty"}]


async def test_coerces_input_media_dicts_for_media_group_and_edit(tmp_path: Path):
    socket_path = tmp_path / "b.sock"
    client = _FakeClient()
    bridge = MtprotoBridge(client=client, socket_path=socket_path)
    await bridge.start()
    try:
        async with _unix_session(socket_path) as session:
            async with session.post(
                "http://localhost/call",
                json={
                    "method": "send_media_group",
                    "kwargs": {
                        "chat_id": -100123,
                        "media": [
                            {"type": "photo", "media": "/tmp/a.jpg", "caption": "first"},
                            {"video": "/tmp/b.mp4"},
                            {"media": "/tmp/c.jpg"},
                        ],
                    },
                },
            ) as resp:
                assert resp.status == 200
                sent_media = client.calls[-1][1]["media"]
                assert isinstance(sent_media[0], types.InputMediaPhoto)
                assert sent_media[0].media == "/tmp/a.jpg"
                assert sent_media[0].caption == "first"
                assert isinstance(sent_media[1], types.InputMediaVideo)
                assert sent_media[1].media == "/tmp/b.mp4"
                assert isinstance(sent_media[2], types.InputMediaPhoto)
                assert sent_media[2].media == "/tmp/c.jpg"

            async with session.post(
                "http://localhost/call",
                json={
                    "method": "edit_message_media",
                    "kwargs": {
                        "chat_id": -100123,
                        "message_id": 10,
                        "media": {"type": "document", "media": "/tmp/doc.pdf"},
                    },
                },
            ) as resp:
                assert resp.status == 200
                edited_media = client.calls[-1][1]["media"]
                assert isinstance(edited_media, types.InputMediaDocument)
                assert edited_media.media == "/tmp/doc.pdf"

            async with session.post(
                "http://localhost/call",
                json={
                    "method": "send_media_group",
                    "kwargs": {
                        "chat_id": -100123,
                        "media": [{"type": "bogus", "media": "/tmp/x"}],
                    },
                },
            ) as resp:
                assert resp.status == 400
    finally:
        await bridge.stop()


def test_expanded_methods_present_in_allowlist():
    for name in ("compose_text_with_ai", "set_slow_mode", "get_owned_sticker_sets", "send_story", "send_checklist", "inline_send"):
        assert name in ALLOWED_METHODS


async def test_inline_send_success_and_errors(tmp_path):
    class InlineClient:
        def __init__(self):
            self.calls = []
            self.results = [SimpleNamespace(id="res-0"), SimpleNamespace(id="res-1")]

        async def get_inline_bot_results(self, **kwargs):
            self.calls.append(("get_inline_bot_results", kwargs))
            return SimpleNamespace(query_id=98765, results=self.results)

        async def send_inline_bot_result(self, **kwargs):
            self.calls.append(("send_inline_bot_result", kwargs))
            return SimpleNamespace(id=555, chat_id=kwargs["chat_id"])

    client = InlineClient()
    sock = tmp_path / "mtproto.sock"
    bridge = MtprotoBridge(client=client, socket_path=sock)
    await bridge.start()
    try:
        connector = aiohttp.UnixConnector(path=str(sock))
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.post(
                "http://localhost/call",
                json={
                    "method": "inline_send",
                    "kwargs": {
                        "chat_id": -100123,
                        "bot": "nowtrackbot",
                        "query": "on sight",
                        "index": 1,
                        "reply_to_message_id": 42,
                    },
                },
            ) as resp:
                assert resp.status == 200
                body = await resp.json()
                assert body["ok"] is True
                assert body["result"]["id"] == 555
                assert client.calls == [
                    ("get_inline_bot_results", {"bot": "nowtrackbot", "query": "on sight", "offset": ""}),
                    (
                        "send_inline_bot_result",
                        {
                            "chat_id": -100123,
                            "query_id": 98765,
                            "result_id": "res-1",
                            "reply_to_message_id": 42,
                        },
                    ),
                ]

            async with session.post(
                "http://localhost/call",
                json={
                    "method": "inline_send",
                    "kwargs": {"chat_id": -100123, "bot": "nowtrackbot", "query": "x", "index": 9},
                },
            ) as resp:
                assert resp.status == 400

            async with session.post(
                "http://localhost/call",
                json={
                    "method": "inline_send",
                    "kwargs": {"chat_id": -100123, "bot": "nowtrackbot"},
                },
            ) as resp:
                assert resp.status == 400

            client.results = []
            async with session.post(
                "http://localhost/call",
                json={
                    "method": "inline_send",
                    "kwargs": {"chat_id": -100123, "bot": "nowtrackbot", "query": "missing"},
                },
            ) as resp:
                assert resp.status == 404
    finally:
        await bridge.stop()



async def test_bot_inline_send_and_bot_call(tmp_path):
    from cyclecall_agent.mtproto_bridge import InlineCardStore

    class _UserClient:
        def __init__(self):
            self.calls = []

        async def get_inline_bot_results(self, **kwargs):
            self.calls.append(("get_inline_bot_results", kwargs))
            return SimpleNamespace(query_id=444, results=[SimpleNamespace(id="art-0")])

        async def send_inline_bot_result(self, **kwargs):
            self.calls.append(("send_inline_bot_result", kwargs))
            return SimpleNamespace(id=777, chat_id=kwargs["chat_id"])

    class _BotClient:
        def __init__(self):
            self.calls = []

        async def edit_inline_text(self, **kwargs):
            self.calls.append(("edit_inline_text", kwargs))
            return True

    user_client = _UserClient()
    bot_client = _BotClient()
    card_store = InlineCardStore()

    sock_no_bot = tmp_path / "nobot.sock"
    bridge_no_bot = MtprotoBridge(client=user_client, socket_path=sock_no_bot)
    await bridge_no_bot.start()
    try:
        connector = aiohttp.UnixConnector(path=str(sock_no_bot))
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.post(
                "http://localhost/call",
                json={"method": "bot_inline_send", "kwargs": {"chat_id": 1, "text": "hi", "buttons": [[{"text": "ok", "callback_data": "go"}]]}},
            ) as resp:
                assert resp.status == 503
            async with session.post(
                "http://localhost/call",
                json={"method": "bot_call", "kwargs": {"method": "get_me", "kwargs": {}}},
            ) as resp:
                assert resp.status == 503
    finally:
        await bridge_no_bot.stop()

    sock = tmp_path / "bot.sock"
    bridge = MtprotoBridge(
        client=user_client,
        socket_path=sock,
        bot_client=bot_client,
        bot_username="cyclecall_helper_bot",
        card_store=card_store,
    )
    await bridge.start()
    try:
        connector = aiohttp.UnixConnector(path=str(sock))
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.post(
                "http://localhost/call",
                json={
                    "method": "bot_inline_send",
                    "kwargs": {
                        "chat_id": -100123,
                        "text": "Pick one",
                        "buttons": [[{"text": "Go", "callback_data": "act:go"}, {"text": "Docs", "url": "https://example.com"}]],
                        "reply_to_message_id": 9,
                    },
                },
            ) as resp:
                assert resp.status == 200
                body = await resp.json()
                assert body["ok"] is True
                assert body["result"]["id"] == 777
                query_arg = user_client.calls[0][1]["query"]
                assert query_arg.startswith("__cc:")
                token = query_arg.split(":", 1)[1]
                card = card_store.pop(token)
                assert card is not None
                assert card["text"] == "Pick one"
                assert card["buttons"][0][0]["callback_data"] == "act:go"

            async with session.post(
                "http://localhost/call",
                json={
                    "method": "bot_inline_send",
                    "kwargs": {"chat_id": -100123, "text": "bad", "buttons": [[{"text": "broken"}]]},
                },
            ) as resp:
                assert resp.status == 400

            async with session.post(
                "http://localhost/call",
                json={
                    "method": "bot_call",
                    "kwargs": {
                        "method": "edit_inline_text",
                        "kwargs": {
                            "inline_message_id": "imsg-1",
                            "text": "Updated",
                            "reply_markup": [[{"text": "Done", "callback_data": "done"}]],
                        },
                    },
                },
            ) as resp:
                assert resp.status == 200
                called_method, called_kwargs = bot_client.calls[-1]
                assert called_method == "edit_inline_text"
                assert isinstance(called_kwargs["reply_markup"], types.InlineKeyboardMarkup)

            async with session.post(
                "http://localhost/call",
                json={"method": "bot_call", "kwargs": {"method": "log_out", "kwargs": {}}},
            ) as resp:
                assert resp.status == 403
    finally:
        await bridge.stop()


async def test_bot_call_coerces_commands_empty_markup_and_validates_buttons(tmp_path):
    class _UserClient:
        pass

    class _BotClient:
        def __init__(self):
            self.calls = []

        async def set_bot_commands(self, **kwargs):
            self.calls.append(("set_bot_commands", kwargs))
            return True

        async def edit_inline_reply_markup(self, **kwargs):
            self.calls.append(("edit_inline_reply_markup", kwargs))
            return True

    bot_client = _BotClient()
    sock = tmp_path / "bot2.sock"
    bridge = MtprotoBridge(
        client=_UserClient(),
        socket_path=sock,
        bot_client=bot_client,
        bot_username="helper_bot",
    )
    await bridge.start()
    try:
        connector = aiohttp.UnixConnector(path=str(sock))
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.post(
                "http://localhost/call",
                json={
                    "method": "bot_call",
                    "kwargs": {
                        "method": "set_bot_commands",
                        "kwargs": {"commands": [{"command": "ping", "description": "Check"}]},
                    },
                },
            ) as resp:
                assert resp.status == 200
                cmds = bot_client.calls[-1][1]["commands"]
                assert isinstance(cmds[0], types.BotCommand)
                assert cmds[0].command == "ping"

            async with session.post(
                "http://localhost/call",
                json={
                    "method": "bot_call",
                    "kwargs": {
                        "method": "edit_inline_reply_markup",
                        "kwargs": {"inline_message_id": "im-1", "reply_markup": []},
                    },
                },
            ) as resp:
                assert resp.status == 200
                rm = bot_client.calls[-1][1]["reply_markup"]
                assert isinstance(rm, types.InlineKeyboardMarkup)
                assert rm.inline_keyboard == []

            async with session.post(
                "http://localhost/call",
                json={
                    "method": "bot_inline_send",
                    "kwargs": {
                        "chat_id": 1,
                        "text": "hi",
                        "buttons": [[{"text": "Both", "url": "https://a.com", "callback_data": "x"}]],
                    },
                },
            ) as resp:
                assert resp.status == 400

            async with session.post(
                "http://localhost/call",
                json={
                    "method": "bot_inline_send",
                    "kwargs": {
                        "chat_id": 1,
                        "text": "hi",
                        "buttons": [[{"text": "Long", "callback_data": "a" * 65}]],
                    },
                },
            ) as resp:
                assert resp.status == 400
    finally:
        await bridge.stop()


async def test_bridge_module_lifecycle_methods(tmp_path):
    from cyclecall_agent.config import Config
    from cyclecall_agent.module_manager import ModuleManager
    from cyclecall_agent.store import ConversationStore

    modules_dir = tmp_path / "modules"
    modules_dir.mkdir(parents=True, exist_ok=True)
    (modules_dir / "sample.py").write_text(
        "def setup(ctx):\n"
        "    @ctx.command('sample')\n"
        "    async def _sample(client, message, args):\n"
        "        pass\n",
        encoding="utf-8",
    )
    cfg = Config(
        api_id=1,
        api_hash="x",
        session_path=tmp_path / "s",
        socket_path=tmp_path / "m.sock",
        db_path=tmp_path / "d.db",
        workspace_dir=tmp_path,
        scratch_dir=tmp_path / "sc",
        modules_dir=modules_dir,
    )
    mgr = ModuleManager(config=cfg, client=SimpleNamespace(), store=ConversationStore(cfg.db_path))
    sock = tmp_path / "mods.sock"
    bridge = MtprotoBridge(client=SimpleNamespace(), socket_path=sock, module_manager=mgr)
    await bridge.start()
    try:
        connector = aiohttp.UnixConnector(path=str(sock))
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.post("http://localhost/call", json={"method": "module_load", "kwargs": {"name": "sample"}}) as resp:
                assert resp.status == 200
                assert (await resp.json())["result"]["active"] is True

            async with session.post("http://localhost/call", json={"method": "module_list", "kwargs": {}}) as resp:
                assert resp.status == 200
                mods = (await resp.json())["result"]
                assert mods[0]["name"] == "sample"

            async with session.post("http://localhost/call", json={"method": "module_deactivate", "kwargs": {"name": "sample"}}) as resp:
                assert resp.status == 200
                assert (await resp.json())["result"]["active"] is False

            async with session.post("http://localhost/call", json={"method": "module_activate", "kwargs": {"name": "sample"}}) as resp:
                assert resp.status == 200
                assert (await resp.json())["result"]["active"] is True

            async with session.post("http://localhost/call", json={"method": "module_unload", "kwargs": {"name": "sample"}}) as resp:
                assert resp.status == 200
                assert (await resp.json())["result"]["loaded"] is False

            async with session.post("http://localhost/call", json={"method": "module_load", "kwargs": {"name": "../bad"}}) as resp:
                assert resp.status == 400

            async with session.post("http://localhost/call", json={"method": "module_load", "kwargs": {"name": "missing"}}) as resp:
                assert resp.status == 404
    finally:
        await bridge.stop()


async def test_coerces_schedule_date_and_raw_invoke_peer(tmp_path):
    class _ScheduleClient:
        def __init__(self):
            self.calls = []

        async def send_message(self, **kwargs):
            self.calls.append(("send_message", kwargs))
            return SimpleNamespace(id=1)

        async def resolve_peer(self, peer):
            self.calls.append(("resolve_peer", peer))
            return SimpleNamespace(user_id=peer, access_hash=0)

        async def invoke(self, tl_obj):
            self.calls.append(("invoke", tl_obj))
            return SimpleNamespace(ok=True)

    client = _ScheduleClient()
    sock = tmp_path / "sched.sock"
    bridge = MtprotoBridge(client=client, socket_path=sock)
    await bridge.start()
    try:
        connector = aiohttp.UnixConnector(path=str(sock))
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.post(
                "http://localhost/call",
                json={
                    "method": "send_message",
                    "kwargs": {
                        "chat_id": 6323172,
                        "text": "later",
                        "schedule_date": "2026-12-20T01:23:00+07:00",
                    },
                },
            ) as resp:
                assert resp.status == 200
                sd = client.calls[-1][1]["schedule_date"]
                assert isinstance(sd, datetime)

            async with session.post(
                "http://localhost/call",
                json={
                    "method": "send_message",
                    "kwargs": {
                        "chat_id": 6323172,
                        "text": "later-ts",
                        "schedule_date": 1797698580,
                    },
                },
            ) as resp:
                assert resp.status == 200
                sd_ts = client.calls[-1][1]["schedule_date"]
                assert isinstance(sd_ts, datetime)

            async with session.post(
                "http://localhost/call",
                json={
                    "method": "raw_invoke",
                    "kwargs": {
                        "fn": "messages.SendMessage",
                        "kwargs": {
                            "peer": 6323172,
                            "message": "hi",
                            "random_id": 12345,
                            "schedule_date": "2026-12-20T01:23:00+07:00",
                        },
                    },
                },
            ) as resp:
                assert resp.status == 200
                assert ("resolve_peer", 6323172) in client.calls
                tl_obj = client.calls[-1][1]
                assert isinstance(tl_obj.schedule_date, int)
    finally:
        await bridge.stop()
