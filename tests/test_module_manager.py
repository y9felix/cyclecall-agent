import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from cyclecall_agent.config import Config
from cyclecall_agent.mtproto_bridge import InlineCardStore
from cyclecall_agent.store import ConversationStore


def _make_config(tmp_path: Path) -> Config:
    modules_dir = tmp_path / "modules"
    modules_dir.mkdir(parents=True, exist_ok=True)
    return Config(
        api_id=12345,
        api_hash="hash",
        allowed_user_id=6323172,
        self_user_id=67840493,
        session_path=tmp_path / "session",
        socket_path=tmp_path / "mtproto.sock",
        db_path=tmp_path / "state.db",
        workspace_dir=tmp_path,
        scratch_dir=tmp_path / "scratch",
        modules_dir=modules_dir,
    )


class _FakeClient:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text, kwargs))
        return SimpleNamespace(id=len(self.sent), chat_id=chat_id, text=text)


def _msg(text: str, user_id: int = 6323172, outgoing: bool = False, chat_id: int = 100, msg_id: int = 1):
    return SimpleNamespace(
        id=msg_id,
        chat=SimpleNamespace(id=chat_id),
        from_user=SimpleNamespace(id=user_id),
        outgoing=outgoing,
        text=text,
        caption=None,
    )


async def test_load_unload_activate_deactivate_and_reload(tmp_path: Path):
    from cyclecall_agent.module_manager import ModuleManager

    cfg = _make_config(tmp_path)
    store = ConversationStore(cfg.db_path)
    client = _FakeClient()
    mod_file = cfg.modules_dir / "greeter.py"
    mod_file.write_text(
        "events = []\n"
        "def setup(ctx):\n"
        "    events.append(('setup', ctx.name))\n"
        "    @ctx.command('hi')\n"
        "    async def _hi(client, message, args):\n"
        "        await client.send_message(message.chat.id, f'v1:{args}')\n"
        "def teardown(ctx):\n"
        "    events.append(('teardown', ctx.name))\n",
        encoding="utf-8",
    )

    mgr = ModuleManager(config=cfg, client=client, store=store, card_store=InlineCardStore())
    info = await mgr.load("greeter")
    assert info["active"] is True
    assert info["loaded"] is True
    assert "cyclecall_modules.greeter" in sys.modules

    assert await mgr.dispatch_message(client, _msg(".hi world")) is True
    assert client.sent[-1][1] == "v1:world"

    await mgr.deactivate("greeter")
    assert store.get_module_active("greeter") is False
    assert await mgr.dispatch_message(client, _msg(".hi world")) is False

    await mgr.activate("greeter")
    assert store.get_module_active("greeter") is True
    assert await mgr.dispatch_message(client, _msg(".hi back")) is True
    assert client.sent[-1][1] == "v1:back"

    mod_file.write_text(
        "def setup(ctx):\n"
        "    @ctx.command('hi')\n"
        "    async def _hi(client, message, args):\n"
        "        await client.send_message(message.chat.id, f'v2:{args}')\n",
        encoding="utf-8",
    )
    await mgr.load("greeter")
    assert await mgr.dispatch_message(client, _msg(".hi fresh")) is True
    assert client.sent[-1][1] == "v2:fresh"

    await mgr.unload("greeter")
    assert "cyclecall_modules.greeter" not in sys.modules
    assert await mgr.dispatch_message(client, _msg(".hi gone")) is False


async def test_validation_broken_module_and_builtin_commands(tmp_path: Path):
    from cyclecall_agent.module_manager import ModuleManager

    cfg = _make_config(tmp_path)
    store = ConversationStore(cfg.db_path)
    client = _FakeClient()
    (cfg.modules_dir / "broken.py").write_text("def setup(ctx):\n    raise RuntimeError('boom')\n", encoding="utf-8")
    (cfg.modules_dir / "ping.py").write_text(
        "def setup(ctx):\n"
        "    @ctx.command('ping')\n"
        "    async def _ping(client, message, args):\n"
        "        await client.send_message(message.chat.id, 'pong')\n",
        encoding="utf-8",
    )

    mgr = ModuleManager(config=cfg, client=client, store=store, card_store=InlineCardStore())
    with pytest.raises(ValueError):
        await mgr.load("../evil")
    with pytest.raises(ValueError):
        await mgr.load("_private")
    with pytest.raises(RuntimeError):
        await mgr.load("broken")
    assert "cyclecall_modules.broken" not in sys.modules

    assert await mgr.dispatch_message(client, _msg(".load ping", user_id=67840493, outgoing=True)) is True
    assert "ping" in client.sent[-1][1]
    assert await mgr.dispatch_message(client, _msg(".ping", user_id=999999, outgoing=False)) is False
    assert await mgr.dispatch_message(client, _msg(".ping")) is True
    assert client.sent[-1][1] == "pong"
    assert await mgr.dispatch_message(client, _msg(".modules")) is True
    modules_out = client.sent[-1][1]
    assert modules_out.startswith("<blockquote expandable>")
    assert modules_out.endswith("</blockquote>")
    assert "<b>System</b>" in modules_out
    assert "<code>.modules</code>" in modules_out
    assert "<code>.load</code>" in modules_out
    assert "&lt;name&gt;" in modules_out
    assert "<code>.unload</code>" in modules_out
    assert "<code>.activate</code>" in modules_out
    assert "<code>.deactivate</code>" in modules_out
    assert "<b>Modules</b>" in modules_out
    assert "<b>ping</b> <i>(active)</i>\n  <code>.ping</code>" in modules_out
    assert await mgr.dispatch_message(client, _msg(".deactivate ping")) is True
    assert await mgr.dispatch_message(client, _msg(".ping")) is False
    assert await mgr.dispatch_message(client, _msg(".activate ping")) is True
    assert await mgr.dispatch_message(client, _msg(".unload ping")) is True


async def test_module_metadata_docs_watchers_and_detail_view(tmp_path: Path):
    from cyclecall_agent.module_manager import ModuleManager

    cfg = _make_config(tmp_path)
    store = ConversationStore(cfg.db_path)
    client = _FakeClient()
    (cfg.modules_dir / "meta.py").write_text(
        "__description__ = 'sample metadata module'\n"
        "__version__ = '1.2'\n"
        "__author__ = '@tester'\n"
        "def setup(ctx):\n"
        "    @ctx.command('hello', doc='say hi <name>')\n"
        "    async def _hello(client, message, args):\n"
        "        await client.send_message(message.chat.id, 'hi')\n"
        "    @ctx.command('doccmd')\n"
        "    async def _doccmd(client, message, args):\n"
        "        '''from handler docstring'''\n"
        "        await client.send_message(message.chat.id, 'ok')\n"
        "    @ctx.on_message(doc='watches messages')\n"
        "    async def _watch(client, message):\n"
        "        return None\n",
        encoding="utf-8",
    )
    (cfg.modules_dir / "moddoc.py").write_text(
        "'''docstring summary'''\n"
        "def setup(ctx):\n"
        "    @ctx.command('x')\n"
        "    async def _x(client, message, args):\n"
        "        return None\n",
        encoding="utf-8",
    )

    mgr = ModuleManager(config=cfg, client=client, store=store, card_store=InlineCardStore())
    await mgr.load("meta")
    await mgr.load("moddoc")

    assert await mgr.dispatch_message(client, _msg(".modules")) is True
    index_text = client.sent[-1][1]
    assert "<b>meta</b> <i>(active)</i> — sample metadata module" in index_text
    assert "\n  <code>.hello</code> — say hi &lt;name&gt;" in index_text
    assert "\n  <code>.doccmd</code> — from handler docstring" in index_text
    assert "\n  <i>watcher</i> — watches messages" in index_text
    assert "\n\n<b>moddoc</b> <i>(active)</i> — docstring summary" in index_text

    assert await mgr.dispatch_message(client, _msg(".modules meta")) is True
    detail_text = client.sent[-1][1]
    assert "<b>meta</b> <i>(active)</i>" in detail_text
    assert "sample metadata module" in detail_text
    assert "<i>version: 1.2 | author: @tester</i>" in detail_text
    assert "  <code>.hello</code> — say hi &lt;name&gt;" in detail_text
    assert "  <code>.doccmd</code> — from handler docstring" in detail_text
    assert "  <i>watcher</i> — watches messages" in detail_text

    assert await mgr.dispatch_message(client, _msg(".modules missing")) is True
    assert "Error:" in client.sent[-1][1]


async def test_watchers_skip_outgoing_run_in_background_and_cancel_on_unload(tmp_path: Path):
    from cyclecall_agent.module_manager import ModuleManager

    cfg = _make_config(tmp_path)
    store = ConversationStore(cfg.db_path)
    client = _FakeClient()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    (cfg.modules_dir / "watch.py").write_text(
        "import asyncio\n"
        "seen = []\n"
        "hooks = {}\n"
        "def setup(ctx):\n"
        "    @ctx.on_message()\n"
        "    async def _watch(client, message):\n"
        "        seen.append(message.text)\n"
        "        hooks['started'].set()\n"
        "        try:\n"
        "            await asyncio.sleep(10)\n"
        "        except asyncio.CancelledError:\n"
        "            hooks['cancelled'].set()\n"
        "            raise\n",
        encoding="utf-8",
    )

    mgr = ModuleManager(config=cfg, client=client, store=store, card_store=InlineCardStore())
    await mgr.load("watch")
    mod = sys.modules["cyclecall_modules.watch"]
    mod.hooks["started"] = started
    mod.hooks["cancelled"] = cancelled

    assert await mgr.dispatch_message(client, _msg("self echo", user_id=67840493, outgoing=True)) is False
    await asyncio.sleep(0.01)
    assert mod.seen == []

    assert await mgr.dispatch_message(client, _msg("hello", user_id=6323172, outgoing=False)) is False
    await asyncio.wait_for(started.wait(), timeout=1.0)
    assert mod.seen == ["hello"]

    await mgr.unload("watch")
    assert cancelled.is_set()


async def test_callback_dispatch_auth_and_prefix(tmp_path: Path):
    from cyclecall_agent.module_manager import ModuleManager

    cfg = _make_config(tmp_path)
    store = ConversationStore(cfg.db_path)
    client = _FakeClient()
    (cfg.modules_dir / "cb.py").write_text(
        "def setup(ctx):\n"
        "    @ctx.on_callback(prefix='mod:')\n"
        "    async def _cb(bot_client, callback_query):\n"
        "        await bot_client.answer_callback_query(callback_query.id, text='mod-ok')\n",
        encoding="utf-8",
    )

    class _Bot:
        def __init__(self):
            self.answers = []

        async def answer_callback_query(self, qid, text="", show_alert=False):
            self.answers.append((qid, text, show_alert))

    mgr = ModuleManager(config=cfg, client=client, store=store, card_store=InlineCardStore())
    await mgr.load("cb")
    bot = _Bot()

    other_cb = SimpleNamespace(id="1", from_user=SimpleNamespace(id=999), data="mod:go")
    assert await mgr.dispatch_callback(bot, other_cb) is False

    non_matching = SimpleNamespace(id="2", from_user=SimpleNamespace(id=6323172), data="agent:go")
    assert await mgr.dispatch_callback(bot, non_matching) is False

    matching = SimpleNamespace(id="3", from_user=SimpleNamespace(id=6323172), data="mod:go")
    assert await mgr.dispatch_callback(bot, matching) is True
    assert bot.answers == [("3", "mod-ok", False)]


async def test_activate_deactivate_missing_and_teardown_exception(tmp_path: Path):
    from cyclecall_agent.module_manager import ModuleManager

    cfg = _make_config(tmp_path)
    store = ConversationStore(cfg.db_path)
    client = _FakeClient()
    (cfg.modules_dir / "bad_td.py").write_text(
        "def setup(ctx):\n"
        "    @ctx.command('2fa')\n"
        "    async def _cmd(client, message, args):\n"
        "        await client.send_message(message.chat.id, '2fa-ok')\n"
        "def teardown(ctx):\n"
        "    raise RuntimeError('td boom')\n",
        encoding="utf-8",
    )

    mgr = ModuleManager(config=cfg, client=client, store=store, card_store=InlineCardStore())
    with pytest.raises(FileNotFoundError):
        await mgr.activate("missing")
    with pytest.raises(FileNotFoundError):
        await mgr.deactivate("missing")
    assert store.get_module_active("missing") is None

    await mgr.load("bad_td")
    assert await mgr.dispatch_message(client, _msg(".2fa")) is True
    assert client.sent[-1][1] == "2fa-ok"

    await mgr.deactivate("bad_td")
    assert store.get_module_active("bad_td") is False
    assert await mgr.dispatch_message(client, _msg(".2fa")) is False
