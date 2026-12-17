import asyncio
from pathlib import Path
from types import SimpleNamespace

from pyrogram.enums import MessageEntityType, ParseMode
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
    def __init__(self, edit_side_effects: list[Exception | None] | None = None) -> None:
        self.sent: list[dict] = []
        self.edited: list[dict] = []
        self.downloads: list[dict] = []
        self._next_id = 500
        self._edit_side_effects = list(edit_side_effects or [])

    async def send_message(self, chat_id: int, text: str, **kwargs) -> SimpleNamespace:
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


async def test_handles_floodwait_during_streaming_edit(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient(edit_side_effects=[FloodWait(value=0.01), None])

    class _StreamingRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            if on_text is not None:
                await on_text("partial-1")
                await asyncio.sleep(0.02)
                await on_text("partial-2")
            return AgyResult(conversation_id="conv-flood", text="final answer", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_StreamingRunner())
    daemon._edit_interval = 0.0
    msg = _make_message(message_id=10, text="раб stream this")

    await daemon.handle_message(client, msg)

    assert client.sent[0]["text"] == "..."
    assert client.edited[-1]["text"] == "final answer"
    assert store.get_conversation_id(1001, client.sent[0]["message_id"]) == "conv-flood"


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
    assert store.get_conversation_id(1001, sent_id) == "conv-123"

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
    assert client.edited[-1]["text"] == "ok"


async def test_ignores_message_not_modified_on_final_edit(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient(edit_side_effects=[MessageNotModified()])

    class _Runner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            return AgyResult(conversation_id="conv-nm", text="final", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_Runner())
    msg = _make_message(message_id=92, text="раб test")

    await daemon.handle_message(client, msg)

    assert store.get_conversation_id(1001, client.sent[0]["message_id"]) == "conv-nm"


async def test_updates_placeholder_when_run_turn_raises(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()

    class _FailingRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            raise RuntimeError("subprocess crashed")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_FailingRunner())
    msg = _make_message(message_id=93, text="раб fail")

    await daemon.handle_message(client, msg)

    assert client.sent[0]["text"] == "..."
    assert client.edited[-1]["text"] == "Error: subprocess crashed"
    assert store.get_conversation_id(1001, client.sent[0]["message_id"]) is None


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
