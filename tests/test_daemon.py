import asyncio
from pathlib import Path
from types import SimpleNamespace

from pyrogram import raw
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
        self.messages_by_key: dict[tuple[int, int], SimpleNamespace] = {}
        self.reaction_list_responses: list[Any] = []
        self._next_id = 500
        self._send_side_effects = list(send_side_effects or [])

    async def resolve_peer(self, peer_id: int) -> raw.types.InputPeerEmpty:
        return raw.types.InputPeerEmpty()

    async def invoke(self, query: Any) -> Any:
        if self.reaction_list_responses:
            return self.reaction_list_responses.pop(0)
        return SimpleNamespace(reactions=[])

    async def get_messages(self, chat_id: int, message_ids: int) -> SimpleNamespace | None:
        return self.messages_by_key.get((chat_id, message_ids))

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


async def test_zap_reaction_from_allowed_user_triggers_reply_and_deduplicates(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    client.messages_by_key[(-1001, 88)] = _make_message(
        message_id=88,
        chat_id=-1001,
        user_id=99999,
        username="someone",
        text="what is 2+2?",
        thread_id=7,
    )
    runner_calls: list[tuple[str, str | None]] = []

    class _FakeRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            runner_calls.append((prompt, conversation_id))
            return AgyResult(conversation_id="conv-zap", text="4", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_FakeRunner())

    zap_update = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=88,
        reactions=raw.types.MessageReactions(
            results=[raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="⚡"), count=1)],
            recent_reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=DEFAULT_ALLOWED_USER_ID),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                )
            ],
        ),
    )
    await daemon.handle_raw_update(client, zap_update, {}, {})

    assert len(runner_calls) == 1
    assert "what is 2+2?" in runner_calls[0][0]
    assert client.reactions == [{"chat_id": -1001, "message_id": 88, "emoji": "🐳"}]
    assert client.sent[-1]["text"] == "4"
    assert client.sent[-1]["reply_to_message_id"] == 88
    assert client.sent[-1]["message_thread_id"] == 7
    assert store.get_chat_conversation_id(-1001) == "conv-zap"

    another_reaction_update = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=88,
        reactions=raw.types.MessageReactions(
            results=[
                raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="⚡"), count=1),
                raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="👍"), count=1),
            ],
            recent_reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=DEFAULT_ALLOWED_USER_ID),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                ),
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=99999),
                    date=2,
                    reaction=raw.types.ReactionEmoji(emoticon="👍"),
                ),
            ],
        ),
    )
    await daemon.handle_raw_update(client, another_reaction_update, {}, {})
    assert len(runner_calls) == 1

    removed_update = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=88,
        reactions=raw.types.MessageReactions(results=[], recent_reactions=[]),
    )
    await daemon.handle_raw_update(client, removed_update, {}, {})
    await daemon.handle_raw_update(client, zap_update, {}, {})
    assert len(runner_calls) == 2
    assert runner_calls[1][1] == "conv-zap"


async def test_zap_reaction_from_other_user_or_other_emoji_is_ignored(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    client.messages_by_key[(-1001, 89)] = _make_message(message_id=89, chat_id=-1001, text="hello")

    class _NoopRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            raise AssertionError("run_turn must not be called")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_NoopRunner())

    other_user_zap = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=89,
        reactions=raw.types.MessageReactions(
            results=[raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="⚡"), count=1)],
            recent_reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=99999),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                )
            ],
        ),
    )
    allowed_thumbs_up = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=89,
        reactions=raw.types.MessageReactions(
            results=[raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="👍"), count=1)],
            recent_reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=DEFAULT_ALLOWED_USER_ID),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="👍"),
                )
            ],
        ),
    )

    await daemon.handle_raw_update(client, other_user_zap, {}, {})
    await daemon.handle_raw_update(client, allowed_thumbs_up, {}, {})
    assert client.sent == []


async def test_zap_reaction_queries_reactions_list_when_recent_reactions_missing(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    client.messages_by_key[(-1000000001001, 90)] = _make_message(
        message_id=90,
        chat_id=-1000000001001,
        user_id=99999,
        username="someone",
        text="group question",
    )
    client.reaction_list_responses.append(
        SimpleNamespace(
            reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=DEFAULT_ALLOWED_USER_ID),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                )
            ]
        )
    )
    runner_calls: list[str] = []

    class _FakeRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            runner_calls.append(prompt)
            return AgyResult(conversation_id="conv-grp", text="group answer", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_FakeRunner())
    update = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChannel(channel_id=1001),
        msg_id=90,
        reactions=raw.types.MessageReactions(
            results=[raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="⚡"), count=1)],
            can_see_list=True,
            recent_reactions=None,
        ),
    )

    await daemon.handle_raw_update(client, update, {}, {})

    assert len(runner_calls) == 1
    assert "group question" in runner_calls[0]
    assert client.sent[-1]["text"] == "group answer"
    assert client.sent[-1]["reply_to_message_id"] == 90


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


async def test_zap_reaction_from_allowed_user_triggers_reply_and_deduplicates(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    client.messages_by_key[(-1001, 88)] = _make_message(
        message_id=88,
        chat_id=-1001,
        user_id=99999,
        username="someone",
        text="what is 2+2?",
        thread_id=7,
    )
    runner_calls: list[tuple[str, str | None]] = []

    class _FakeRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            runner_calls.append((prompt, conversation_id))
            return AgyResult(conversation_id="conv-zap", text="4", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_FakeRunner())

    zap_update = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=88,
        reactions=raw.types.MessageReactions(
            results=[raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="⚡"), count=1)],
            recent_reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=DEFAULT_ALLOWED_USER_ID),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                )
            ],
        ),
    )
    await daemon.handle_raw_update(client, zap_update, {}, {})

    assert len(runner_calls) == 1
    assert "what is 2+2?" in runner_calls[0][0]
    assert client.reactions == [{"chat_id": -1001, "message_id": 88, "emoji": "🐳"}]
    assert client.sent[-1]["text"] == "4"
    assert client.sent[-1]["reply_to_message_id"] == 88
    assert client.sent[-1]["message_thread_id"] == 7
    assert store.get_chat_conversation_id(-1001) == "conv-zap"

    another_reaction_update = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=88,
        reactions=raw.types.MessageReactions(
            results=[
                raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="⚡"), count=1),
                raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="👍"), count=1),
            ],
            recent_reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=DEFAULT_ALLOWED_USER_ID),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                ),
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=99999),
                    date=2,
                    reaction=raw.types.ReactionEmoji(emoticon="👍"),
                ),
            ],
        ),
    )
    await daemon.handle_raw_update(client, another_reaction_update, {}, {})
    assert len(runner_calls) == 1

    removed_update = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=88,
        reactions=raw.types.MessageReactions(results=[], recent_reactions=[]),
    )
    await daemon.handle_raw_update(client, removed_update, {}, {})
    await daemon.handle_raw_update(client, zap_update, {}, {})
    assert len(runner_calls) == 2
    assert runner_calls[1][1] == "conv-zap"


async def test_zap_reaction_from_other_user_or_other_emoji_is_ignored(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    client.messages_by_key[(-1001, 89)] = _make_message(message_id=89, chat_id=-1001, text="hello")

    class _NoopRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            raise AssertionError("run_turn must not be called")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_NoopRunner())

    other_user_zap = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=89,
        reactions=raw.types.MessageReactions(
            results=[raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="⚡"), count=1)],
            recent_reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=99999),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                )
            ],
        ),
    )
    allowed_thumbs_up = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=89,
        reactions=raw.types.MessageReactions(
            results=[raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="👍"), count=1)],
            recent_reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=DEFAULT_ALLOWED_USER_ID),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="👍"),
                )
            ],
        ),
    )

    await daemon.handle_raw_update(client, other_user_zap, {}, {})
    await daemon.handle_raw_update(client, allowed_thumbs_up, {}, {})
    assert client.sent == []


async def test_zap_reaction_queries_reactions_list_when_recent_reactions_missing(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    client.messages_by_key[(-1000000001001, 90)] = _make_message(
        message_id=90,
        chat_id=-1000000001001,
        user_id=99999,
        username="someone",
        text="group question",
    )
    client.reaction_list_responses.append(
        SimpleNamespace(
            reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=DEFAULT_ALLOWED_USER_ID),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                )
            ]
        )
    )
    runner_calls: list[str] = []

    class _FakeRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            runner_calls.append(prompt)
            return AgyResult(conversation_id="conv-grp", text="group answer", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_FakeRunner())
    update = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChannel(channel_id=1001),
        msg_id=90,
        reactions=raw.types.MessageReactions(
            results=[raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="⚡"), count=1)],
            can_see_list=True,
            recent_reactions=None,
        ),
    )

    await daemon.handle_raw_update(client, update, {}, {})

    assert len(runner_calls) == 1
    assert "group question" in runner_calls[0]
    assert client.sent[-1]["text"] == "group answer"
    assert client.sent[-1]["reply_to_message_id"] == 90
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


async def test_zap_reaction_from_allowed_user_triggers_reply_and_deduplicates(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    client.messages_by_key[(-1001, 88)] = _make_message(
        message_id=88,
        chat_id=-1001,
        user_id=99999,
        username="someone",
        text="what is 2+2?",
        thread_id=7,
    )
    runner_calls: list[tuple[str, str | None]] = []

    class _FakeRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            runner_calls.append((prompt, conversation_id))
            return AgyResult(conversation_id="conv-zap", text="4", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_FakeRunner())

    zap_update = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=88,
        reactions=raw.types.MessageReactions(
            results=[raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="⚡"), count=1)],
            recent_reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=DEFAULT_ALLOWED_USER_ID),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                )
            ],
        ),
    )
    await daemon.handle_raw_update(client, zap_update, {}, {})

    assert len(runner_calls) == 1
    assert "what is 2+2?" in runner_calls[0][0]
    assert client.reactions == [{"chat_id": -1001, "message_id": 88, "emoji": "🐳"}]
    assert client.sent[-1]["text"] == "4"
    assert client.sent[-1]["reply_to_message_id"] == 88
    assert client.sent[-1]["message_thread_id"] == 7
    assert store.get_chat_conversation_id(-1001) == "conv-zap"

    another_reaction_update = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=88,
        reactions=raw.types.MessageReactions(
            results=[
                raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="⚡"), count=1),
                raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="👍"), count=1),
            ],
            recent_reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=DEFAULT_ALLOWED_USER_ID),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                ),
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=99999),
                    date=2,
                    reaction=raw.types.ReactionEmoji(emoticon="👍"),
                ),
            ],
        ),
    )
    await daemon.handle_raw_update(client, another_reaction_update, {}, {})
    assert len(runner_calls) == 1

    removed_update = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=88,
        reactions=raw.types.MessageReactions(results=[], recent_reactions=[]),
    )
    await daemon.handle_raw_update(client, removed_update, {}, {})
    await daemon.handle_raw_update(client, zap_update, {}, {})
    assert len(runner_calls) == 2
    assert runner_calls[1][1] == "conv-zap"


async def test_zap_reaction_from_other_user_or_other_emoji_is_ignored(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    client.messages_by_key[(-1001, 89)] = _make_message(message_id=89, chat_id=-1001, text="hello")

    class _NoopRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            raise AssertionError("run_turn must not be called")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_NoopRunner())

    other_user_zap = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=89,
        reactions=raw.types.MessageReactions(
            results=[raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="⚡"), count=1)],
            recent_reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=99999),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                )
            ],
        ),
    )
    allowed_thumbs_up = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChat(chat_id=1001),
        msg_id=89,
        reactions=raw.types.MessageReactions(
            results=[raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="👍"), count=1)],
            recent_reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=DEFAULT_ALLOWED_USER_ID),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="👍"),
                )
            ],
        ),
    )

    await daemon.handle_raw_update(client, other_user_zap, {}, {})
    await daemon.handle_raw_update(client, allowed_thumbs_up, {}, {})
    assert client.sent == []


async def test_zap_reaction_queries_reactions_list_when_recent_reactions_missing(tmp_path: Path):
    config = _make_config(tmp_path)
    store = ConversationStore(config.db_path)
    client = _FakeClient()
    client.messages_by_key[(-1000000001001, 90)] = _make_message(
        message_id=90,
        chat_id=-1000000001001,
        user_id=99999,
        username="someone",
        text="group question",
    )
    client.reaction_list_responses.append(
        SimpleNamespace(
            reactions=[
                raw.types.MessagePeerReaction(
                    peer_id=raw.types.PeerUser(user_id=DEFAULT_ALLOWED_USER_ID),
                    date=1,
                    reaction=raw.types.ReactionEmoji(emoticon="⚡"),
                )
            ]
        )
    )
    runner_calls: list[str] = []

    class _FakeRunner:
        async def run_turn(self, prompt: str, conversation_id: str | None = None, on_text=None) -> AgyResult:
            runner_calls.append(prompt)
            return AgyResult(conversation_id="conv-grp", text="group answer", status="SUCCESS")

    daemon = CyclecallDaemon(config=config, client=client, store=store, runner=_FakeRunner())
    update = raw.types.UpdateMessageReactions(
        peer=raw.types.PeerChannel(channel_id=1001),
        msg_id=90,
        reactions=raw.types.MessageReactions(
            results=[raw.types.ReactionCount(reaction=raw.types.ReactionEmoji(emoticon="⚡"), count=1)],
            can_see_list=True,
            recent_reactions=None,
        ),
    )

    await daemon.handle_raw_update(client, update, {}, {})

    assert len(runner_calls) == 1
    assert "group question" in runner_calls[0]
    assert client.sent[-1]["text"] == "group answer"
    assert client.sent[-1]["reply_to_message_id"] == 90
