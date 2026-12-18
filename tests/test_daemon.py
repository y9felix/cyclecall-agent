import asyncio
from pathlib import Path
from types import SimpleNamespace

from pyrogram.enums import ChatAction, MessageEntityType, ParseMode
from pyrogram.errors import FloodWait, MessageNotModified

from cyclecall_agent.agy_runner import AgyResult
from cyclecall_agent.config import Config, DEFAULT_ALLOWED_USER_ID, DEFAULT_SELF_USER_ID
from cyclecall_agent.daemon import CyclecallDaemon, _prepare_final_message, split_telegram_text
from cyclecall_agent.store import ConversationStore


def _make_config(tmp_path: Path) -> Config:
    return Config(
        api_id=12345,
        api_hash="hash",
        allowed_user_id=DEFAULT_ALLOWED_USER_ID,
        self_user_id=DEFAULT_SELF_USER_ID,
        session_path=tmp_path / "session",
        socket_path=tmp_path / "bridge.sock",
        db_path=tmp_path / "state.db",
        workspace_dir=tmp_path,
        scratch_dir=tmp_path / "scratch",
        modules_dir=tmp_path / "modules",
    )


def _make_message(
    *,
    message_id: int,
    chat_id: int = 1001,
    user_id: int = DEFAULT_ALLOWED_USER_ID,
    username: str | None = "felix",
    text: str | None = None,
    thread_id: int | None = None,
    reply_to_message: SimpleNamespace | None = None,
    document: SimpleNamespace | None = None,
    photo: SimpleNamespace | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=message_id,
        chat=SimpleNamespace(id=chat_id),
        from_user=SimpleNamespace(id=user_id, username=username),
        text=text,
        caption=None,
        message_thread_id=thread_id,
        reply_to_message=reply_to_message,
        reply_to_message_id=reply_to_message.id if reply_to_message is not None else None,
        document=document,
        photo=photo,
        video=None,
        audio=None,
        voice=None,
        animation=None,
        sticker=None,
        video_note=None,
        paid_media=None,
        media=True if (document is not None or photo is not None) else None,
    )


class _FakeClient:
    def __init__(self, send_side_effects: list[Exception | None] | None = None) -> None:
        self.sent: list[dict] = []
        self.edited: list[dict] = []
        self.reactions: list[dict] = []
        self.actions: list[dict] = []
        self.downloads: list[dict] = []
        self._next_id = 500
        self._send_side_effects = list(send_side_effects or [])

    async def send_chat_action(self, chat_id: int, action: ChatAction) -> bool:
        self.actions.append({"chat_id": chat_id, "action": action})
        return True

    async def send_reaction(self, chat_id: int, message_id: int, emoji: str) -> None:
        self.reactions.append({"chat_id": chat_id, "message_id": message_id, "emoji": emoji})

    async def send_message(self, chat_id: int, text: str, **kwargs) -> SimpleNamespace:
        if self._send_side_effects:
            effect = self._send_side_effects.pop(0)
            if effect is not None:
                raise effect
        self._next_id += 1
        msg = SimpleNamespace(
            id=self._next_id,
            chat=SimpleNamespace(id=chat_id),
            from_user=SimpleNamespace(id=DEFAULT_SELF_USER_ID, username="agent"),
            text=text,
        )
        self.sent.append({"chat_id": chat_id, "text": text, "message_id": msg.id, **kwargs})
        return msg

    async def edit_message_text(self, chat_id: int, message_id: int, text: str, **kwargs) -> SimpleNamespace:
        if self._edit_side_effects:
            effect = self._edit_side_effects.pop(0)
            if effect is not None:
                raise effect
        self.edited.append({"chat_id": chat_id, "message_id": message_id, "text": text, **kwargs})
        return SimpleNamespace(id=message_id, chat=SimpleNamespace(id=chat_id), text=text)

    async def download_media(self, message, file_name: str = "") -> str:
        target = Path(file_name)
        if file_name.endswith("/"):
            target.mkdir(parents=True, exist_ok=True)
            out_path = target / "downloaded.bin"
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            out_path = target
        out_path.write_bytes(b"media-bytes")
        self.downloads.append({"message": message, "file_name": file_name, "out_path": str(out_path)})
        return str(out_path)


def test_splits_long_output_at_4096_chars():
    text = ("word " * 1800).strip()
    assert len(text) >= 8999

    chunks = split_telegram_text(text, limit=4096)

    assert len(chunks) >= 3
    assert all(len(chunk) <= 4096 for chunk in chunks)
    reconstructed = "".join(chunks)
    assert reconstructed == text


async def test_reacts_with_whale_and_handles_floodwait_on_send(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient(send_side_effects=[FloodWait(value=0.01), None])

    class _Runner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            return AgyResult(conversation_id="conv-flood", text="final answer", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_Runner())
    msg = _make_message(message_id=10, text="раб stream this")

    await daemon.handle_message(client, msg)

    assert client.reactions == [{"chat_id": 1001, "message_id": 10, "emoji": "🐳"}]
    assert client.edited == []
    assert client.sent[0]["text"] == "final answer"
    assert store.get_chat_conversation_id(1001) == "conv-flood"


async def test_saves_new_and_resumed_conversation_mappings(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    runner_calls: list[tuple[str, str | None]] = []

    class _FakeRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            runner_calls.append((prompt, conversation_id))
            return AgyResult(
                conversation_id=conversation_id or "conv-123",
                text="ok",
                status="SUCCESS",
            )

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_FakeRunner())

    first_msg = _make_message(message_id=20, text="раб hello")
    await daemon.handle_message(client, first_msg)

    assert runner_calls[0][1] is None
    sent_id = client.sent[0]["message_id"]
    assert store.get_chat_conversation_id(1001) == "conv-123"

    replied_msg = SimpleNamespace(
        id=sent_id,
        chat=SimpleNamespace(id=1001),
        from_user=SimpleNamespace(id=DEFAULT_SELF_USER_ID, username="agent"),
        text="ok",
        caption=None,
        document=None,
        photo=None,
        video=None,
        audio=None,
        voice=None,
        animation=None,
        sticker=None,
        video_note=None,
        paid_media=None,
        media=None,
    )
    follow_up = _make_message(message_id=21, text="continue please", reply_to_message=replied_msg)
    await daemon.handle_message(client, follow_up)

    assert runner_calls[1][1] == "conv-123"


async def test_downloads_replied_media_and_passes_context(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    captured_prompts: list[str] = []

    class _CaptureRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            captured_prompts.append(prompt)
            return AgyResult(conversation_id="conv-media", text="done", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_CaptureRunner())

    replied_msg = _make_message(
        message_id=77,
        chat_id=1001,
        user_id=99999,
        username="alice",
        text="see attached report",
        document=SimpleNamespace(file_name="report.pdf"),
    )
    trigger_msg = _make_message(
        message_id=78,
        chat_id=1001,
        text="раб summarize this",
        reply_to_message=replied_msg,
    )

    await daemon.handle_message(client, trigger_msg)

    assert len(client.downloads) == 1
    downloaded_path = Path(client.downloads[0]["out_path"])
    assert downloaded_path.exists()
    assert config.scratch_dir in downloaded_path.parents

    prompt = captured_prompts[0]
    assert "1001" in prompt
    assert "77" in prompt
    assert "99999" in prompt
    assert "alice" in prompt
    assert "see attached report" in prompt
    assert str(downloaded_path) in prompt


async def test_handles_non_downloadable_reply_media_value_error(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)

    class _ValueErrorDownloadClient(_FakeClient):
        async def download_media(self, message, file_name: str = "") -> str:
            raise ValueError("This message doesn't contain any downloadable media")

    client = _ValueErrorDownloadClient()
    captured_prompts: list[str] = []

    class _CaptureRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            captured_prompts.append(prompt)
            return AgyResult(conversation_id="conv-web", text="ok", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_CaptureRunner())
    replied_msg = SimpleNamespace(
        id=90,
        chat=SimpleNamespace(id=1001),
        from_user=SimpleNamespace(id=99999, username="alice"),
        text="https://example.com",
        caption=None,
        document=None,
        photo=None,
        video=None,
        audio=None,
        voice=None,
        animation=None,
        sticker=None,
        video_note=None,
        paid_media=None,
        media="WEB_PAGE",
    )
    trigger_msg = _make_message(
        message_id=91,
        chat_id=1001,
        text="раб summarize link",
        reply_to_message=replied_msg,
    )

    await daemon.handle_message(client, trigger_msg)

    assert len(captured_prompts) == 1
    assert "downloaded_path" not in captured_prompts[0]
    assert client.sent[-1]["text"] == "ok"


async def test_sends_error_when_run_turn_raises(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()

    class _FailingRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            raise RuntimeError("subprocess crashed")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_FailingRunner())
    msg = _make_message(message_id=93, text="раб fail")

    await daemon.handle_message(client, msg)

    assert client.reactions == [{"chat_id": 1001, "message_id": 93, "emoji": "🐳"}]
    assert client.sent[-1]["text"] == "Error: subprocess crashed"
    assert store.get_chat_conversation_id(1001) is None


async def test_sends_playing_chat_action_while_running_turn(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()

    class _SlowRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            await asyncio.sleep(0.05)
            return AgyResult(conversation_id="conv-play", text="done", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_SlowRunner())
    daemon._action_interval = 0.015

    await daemon.handle_message(client, _make_message(message_id=70, chat_id=1001, text="раб play"))
    count_after = len(client.actions)
    await asyncio.sleep(0.04)

    assert count_after >= 2
    assert len(client.actions) == count_after
    assert all(a == {"chat_id": 1001, "action": ChatAction.PLAYING} for a in client.actions)


async def test_auto_collapses_replies_over_15_lines_and_converts_pre_to_code():
    short = "\n".join(f"line {i}" for i in range(10))
    text_short, kwargs_short = await _prepare_final_message(None, short)
    assert text_short == short
    assert kwargs_short == {}

    body = "\n".join(f"line {i}" for i in range(20))
    fenced = f"```markdown\n{body}\n```"
    text_long, kwargs_long = await _prepare_final_message(None, fenced)
    assert text_long == body
    assert kwargs_long["parse_mode"] == ParseMode.DISABLED
    types = [e.type for e in kwargs_long["entities"]]
    assert MessageEntityType.PRE not in types
    assert MessageEntityType.CODE in types
    assert MessageEntityType.BLOCKQUOTE in types
    bq = next(e for e in kwargs_long["entities"] if e.type == MessageEntityType.BLOCKQUOTE)
    assert bq.expandable is True
    assert bq.offset == 0
    assert bq.length == len(body)


async def test_persists_conversation_across_rab_calls_and_resets_on_clear(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    runner_calls: list[tuple[str, str | None]] = []
    counter = 0

    class _FakeRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            nonlocal counter
            runner_calls.append((prompt, conversation_id))
            if conversation_id is None:
                counter += 1
                conv = f"conv-{counter}"
            else:
                conv = conversation_id
            return AgyResult(conversation_id=conv, text=f"reply-{counter}", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_FakeRunner())

    await daemon.handle_message(client, _make_message(message_id=10, chat_id=1001, text="раб first", thread_id=1))
    await daemon.handle_message(client, _make_message(message_id=11, chat_id=1001, text="раб second", thread_id=2))

    assert runner_calls[0][1] is None
    assert runner_calls[1][1] == "conv-1"
    pre_clear_bot_msg_id = client.sent[0]["message_id"]

    await daemon.handle_message(client, _make_message(message_id=12, chat_id=1001, text="/clear", thread_id=2))
    assert client.sent[-1]["text"] == "Cleared"
    assert client.sent[-1]["message_thread_id"] == 2
    assert store.get_chat_conversation_id(1001) is None


async def test_sends_playing_chat_action_while_running_turn(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()

    class _SlowRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            await asyncio.sleep(0.05)
            return AgyResult(conversation_id="conv-play", text="done", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_SlowRunner())
    daemon._action_interval = 0.015

    await daemon.handle_message(client, _make_message(message_id=70, chat_id=1001, text="раб play"))
    count_after = len(client.actions)
    await asyncio.sleep(0.04)

    assert count_after >= 2
    assert len(client.actions) == count_after
    assert all(a == {"chat_id": 1001, "action": ChatAction.PLAYING} for a in client.actions)
    assert len(client.reactions) == 2

    replied_old = SimpleNamespace(
        id=pre_clear_bot_msg_id,
        chat=SimpleNamespace(id=1001),
        from_user=SimpleNamespace(id=DEFAULT_SELF_USER_ID, username="agent"),
        text="reply-1",
    )
    await daemon.handle_message(
        client,
        _make_message(message_id=13, chat_id=1001, text="follow up old", reply_to_message=replied_old),
    )
    assert runner_calls[2][1] is None
    assert store.get_chat_conversation_id(1001) == "conv-2"


async def test_clear_on_empty_chat_replies_cleared(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()

    class _NoopRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            raise AssertionError("run_turn must not be called on /clear")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_NoopRunner())
    await daemon.handle_message(client, _make_message(message_id=50, chat_id=2002, text="/clear"))

    assert client.sent[-1]["text"] == "Cleared"
    assert client.reactions == []


async def test_clear_does_not_get_overwritten_by_inflight_turn(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    turn_started = asyncio.Event()
    release_turn = asyncio.Event()

    class _SlowRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            turn_started.set()
            await release_turn.wait()
            return AgyResult(conversation_id="conv-stale", text="done", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_SlowRunner())
    turn_task = asyncio.create_task(
        daemon.handle_message(client, _make_message(message_id=60, chat_id=1001, text="раб slow"))
    )
    await turn_started.wait()

    clear_task = asyncio.create_task(
        daemon.handle_message(client, _make_message(message_id=61, chat_id=1001, text="/clear"))
    )
    await asyncio.sleep(0)
    release_turn.set()
    await asyncio.gather(turn_task, clear_task)

    assert store.get_chat_conversation_id(1001) is None


async def test_sends_playing_chat_action_while_running_turn(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()

    class _SlowRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            await asyncio.sleep(0.05)
            return AgyResult(conversation_id="conv-play", text="done", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_SlowRunner())
    daemon._action_interval = 0.015

    await daemon.handle_message(client, _make_message(message_id=70, chat_id=1001, text="раб play"))
    count_after = len(client.actions)
    await asyncio.sleep(0.04)

    assert count_after >= 2
    assert len(client.actions) == count_after
    assert all(a == {"chat_id": 1001, "action": ChatAction.PLAYING} for a in client.actions)


async def test_includes_recent_chat_history_in_prompt(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)

    class _HistoryClient(_FakeClient):
        async def get_chat_history(self, chat_id: int, limit: int = 15):
            msgs = [
                SimpleNamespace(
                    id=80,
                    from_user=SimpleNamespace(username="y9felix", first_name="felix", id=6323172),
                    text="раб what happened?",
                    caption=None,
                    media=None,
                ),
                SimpleNamespace(
                    id=79,
                    from_user=SimpleNamespace(username="alice", first_name="Alice", id=111),
                    text="x" * 250,
                    caption=None,
                    media=None,
                ),
                SimpleNamespace(
                    id=78,
                    from_user=SimpleNamespace(username=None, first_name="Bob", id=222),
                    text=None,
                    caption=None,
                    media=None,
                ),
                SimpleNamespace(
                    id=77,
                    from_user=SimpleNamespace(username="bob", first_name="Bob", id=222),
                    text=None,
                    caption="look at this",
                    media=object(),
                ),
            ]
            for m in msgs[:limit]:
                yield m

    class _CaptureRunner:
        def __init__(self):
            self.calls = []

        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            self.calls.append({"prompt": prompt, "conversation_id": conversation_id})
            return AgyResult(conversation_id="conv-h", text="summary", status="SUCCESS")

    client = _HistoryClient()
    runner = _CaptureRunner()
    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=runner)

    await daemon.handle_message(client, _make_message(message_id=80, chat_id=1001, text="раб what happened?"))

    prompt = runner.calls[0]["prompt"]
    assert "recent_messages:" in prompt
    idx_77 = prompt.index("[77] @bob: look at this [media]")
    idx_79 = prompt.index("[79] @alice: ")
    assert idx_77 < idx_79
    assert "[78]" not in prompt
    assert "[80]" not in prompt
    assert "..." in prompt


async def test_recent_chat_history_failure_degrades_gracefully(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)

    class _BrokenHistoryClient(_FakeClient):
        async def get_chat_history(self, chat_id: int, limit: int = 15):
            raise RuntimeError("history unavailable")
            yield

    class _CaptureRunner:
        def __init__(self):
            self.calls = []

        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            self.calls.append({"prompt": prompt})
            return AgyResult(conversation_id="conv-err", text="ok", status="SUCCESS")

    client = _BrokenHistoryClient()
    runner = _CaptureRunner()
    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=runner)

    await daemon.handle_message(client, _make_message(message_id=81, chat_id=1001, text="раб hi"))

    assert len(runner.calls) == 1
    assert "recent_messages:" not in runner.calls[0]["prompt"]


async def test_inline_query_handler_authorizes_and_renders_card(tmp_path: Path):
    from cyclecall_agent.mtproto_bridge import InlineCardStore
    from pyrogram.types import InlineKeyboardMarkup, InlineQueryResultArticle

    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    card_store = InlineCardStore()
    token = card_store.put(
        {
            "title": "Action",
            "description": "desc",
            "text": "Choose option",
            "buttons": [[{"text": "OK", "callback_data": "ok:1"}]],
        }
    )

    class _NoopRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            raise AssertionError("should not run")

    class _FakeBotClient:
        def __init__(self):
            self.answers = []

        async def answer_inline_query(self, inline_query_id, results, cache_time=0, is_personal=True):
            self.answers.append((inline_query_id, results, cache_time, is_personal))

    daemon = CyclecallDaemon(config=config, client=_FakeClient(), store=store, runner=_NoopRunner(), card_store=card_store)
    bot_client = _FakeBotClient()

    unauth_q = SimpleNamespace(id="iq-1", from_user=SimpleNamespace(id=999999), query=f"__cc:{token}")
    await daemon.handle_inline_query(bot_client, unauth_q)
    assert bot_client.answers[-1][1] == []

    auth_q = SimpleNamespace(id="iq-2", from_user=SimpleNamespace(id=config.self_user_id), query=f"__cc:{token}")
    await daemon.handle_inline_query(bot_client, auth_q)
    results = bot_client.answers[-1][1]
    assert len(results) == 1
    assert isinstance(results[0], InlineQueryResultArticle)
    assert isinstance(results[0].reply_markup, InlineKeyboardMarkup)


async def test_callback_query_handler_enforces_allowed_user_and_routes_turn(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)

    class _CaptureRunner:
        def __init__(self):
            self.calls = []

        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            self.calls.append({"prompt": prompt, "conversation_id": conversation_id})
            return AgyResult(conversation_id="conv-cb", text="handled", status="SUCCESS")

    class _FakeBotClient:
        def __init__(self):
            self.answers = []

        async def answer_callback_query(self, callback_query_id, text="", show_alert=False):
            self.answers.append((callback_query_id, text, show_alert))

    runner = _CaptureRunner()
    daemon = CyclecallDaemon(config=config, client=_FakeClient(), store=store, runner=runner)
    bot_client = _FakeBotClient()

    unauth_cb = SimpleNamespace(
        id="cb-1",
        from_user=SimpleNamespace(id=999999),
        data="act:go",
        inline_message_id="im-1",
        message=None,
    )
    await daemon.handle_callback_query(bot_client, unauth_cb)
    assert bot_client.answers[-1] == ("cb-1", "Not allowed", True)
    assert runner.calls == []

    auth_cb = SimpleNamespace(
        id="cb-2",
        from_user=SimpleNamespace(id=config.allowed_user_id),
        data="act:go",
        inline_message_id="im-1",
        message=None,
    )
    await daemon.handle_callback_query(bot_client, auth_cb)
    assert bot_client.answers[-1] == ("cb-2", "", False)
    assert len(runner.calls) == 1
    assert "act:go" in runner.calls[0]["prompt"]
    assert "im-1" in runner.calls[0]["prompt"]


async def test_daemon_routes_dot_commands_and_module_callbacks_before_runner(tmp_path: Path):
    from cyclecall_agent.module_manager import ModuleManager

    config = _make_config(tmp_path)
    config.modules_dir.mkdir(parents=True, exist_ok=True)
    (config.modules_dir / "echo.py").write_text(
        "def setup(ctx):\n"
        "    @ctx.command('echo')\n"
        "    async def _echo(client, message, args):\n"
        "        await client.send_message(message.chat.id, f'echo:{args}')\n"
        "    @ctx.on_callback(prefix='ec:')\n"
        "    async def _cb(bot_client, cb):\n"
        "        await bot_client.answer_callback_query(cb.id, text='mod-cb')\n",
        encoding="utf-8",
    )
    store = ConversationStore(config.db_path)
    client = _FakeClient()

    class _FailIfCalledRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            raise AssertionError("runner should not be called for module command/callback")

    class _FakeBot:
        def __init__(self):
            self.answers = []

        async def answer_callback_query(self, qid, text="", show_alert=False):
            self.answers.append((qid, text, show_alert))

    mgr = ModuleManager(config=config, client=client, store=store)
    await mgr.load_all()
    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_FailIfCalledRunner(), module_manager=mgr)

    await daemon.handle_message(client, _make_message(message_id=90, chat_id=1001, text=".echo hello"))
    assert client.sent[-1]["text"] == "echo:hello"

    bot = _FakeBot()
    cb = SimpleNamespace(id="cb-90", from_user=SimpleNamespace(id=config.allowed_user_id), data="ec:1")
    await daemon.handle_callback_query(bot, cb)
    assert bot.answers == [("cb-90", "mod-cb", False)]


async def test_daemon_allows_allow_others_module_callback(tmp_path: Path):
    from cyclecall_agent.module_manager import ModuleManager

    config = _make_config(tmp_path)
    config.modules_dir.mkdir(parents=True, exist_ok=True)
    (config.modules_dir / "pubcb.py").write_text(
        "def setup(ctx):\n"
        "    @ctx.on_callback(prefix='pub:', allow_others=True)\n"
        "    async def _cb(bot_client, cb):\n"
        "        await bot_client.answer_callback_query(cb.id, text='public-ok')\n",
        encoding="utf-8",
    )
    store = ConversationStore(config.db_path)
    client = _FakeClient()

    class _NoopRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            raise AssertionError("runner should not run")

    class _FakeBot:
        def __init__(self):
            self.answers = []

        async def answer_callback_query(self, qid, text="", show_alert=False):
            self.answers.append((qid, text, show_alert))

    mgr = ModuleManager(config=config, client=client, store=store)
    await mgr.load_all()
    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_NoopRunner(), module_manager=mgr)

    bot = _FakeBot()
    cb = SimpleNamespace(id="cb-pub", from_user=SimpleNamespace(id=999999), data="pub:1")
    await daemon.handle_callback_query(bot, cb)
    assert bot.answers == [("cb-pub", "public-ok", False)]


async def test_over_entity_or_char_limit_sends_markdown_document(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)

    class _DocClient(_FakeClient):
        def __init__(self):
            super().__init__()
            self.docs = []

        async def send_document(self, chat_id, document, **kwargs):
            self.docs.append({"chat_id": chat_id, "document": document, "kwargs": kwargs})
            return SimpleNamespace(id=999)

    many_entities_text = "\n".join(f"- **item {i}:** `val{i}`" for i in range(60))

    class _Runner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            return AgyResult(conversation_id="conv-md", text=many_entities_text, status="SUCCESS")

    client = _DocClient()
    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_Runner())
    await daemon.handle_message(client, _make_message(message_id=101, chat_id=1001, text="раб dump"))

    assert len(client.docs) == 1
    assert client.sent == []
    assert Path(client.docs[0]["document"]).read_text(encoding="utf-8") == many_entities_text
