from types import SimpleNamespace

from cyclecall_agent.triggers import ReplyContext, TriggeredMessage, parse_trigger


def _msg(
    *,
    message_id: int = 10,
    chat_id: int = -100123,
    from_user=None,
    text: str | None = None,
    caption: str | None = None,
    message_thread_id: int | None = None,
    reply_to_message=None,
    reply_to_message_id: int | None = None,
    outgoing: bool = False,
):
    return SimpleNamespace(
        id=message_id,
        chat=SimpleNamespace(id=chat_id),
        from_user=from_user,
        text=text,
        caption=caption,
        message_thread_id=message_thread_id,
        reply_to_message=reply_to_message,
        reply_to_message_id=reply_to_message_id,
        outgoing=outgoing,
    )


def test_ignores_anonymous_and_other_users():
    self_reply = SimpleNamespace(
        id=5,
        chat=SimpleNamespace(id=-100123),
        from_user=SimpleNamespace(id=67840493, username="cyclecall"),
        text="previous answer",
        caption=None,
        media=None,
    )

    anon_prefix = _msg(from_user=None, text="раб привет")
    anon_reply = _msg(from_user=None, text="продолжай", reply_to_message=self_reply, reply_to_message_id=5)
    other_prefix = _msg(from_user=SimpleNamespace(id=999, username="stranger"), text="slave, hi")
    other_reply = _msg(
        from_user=SimpleNamespace(id=999, username="stranger"),
        text="continue",
        reply_to_message=self_reply,
        reply_to_message_id=5,
    )
    allowed_no_trigger = _msg(
        from_user=SimpleNamespace(id=6323172, username="felix"),
        text="just chatting",
    )

    assert parse_trigger(anon_prefix) is None
    assert parse_trigger(anon_reply) is None
    assert parse_trigger(other_prefix) is None
    assert parse_trigger(other_reply) is None
    assert parse_trigger(allowed_no_trigger) is None


def test_matches_russian_and_english_prefixes():
    allowed = SimpleNamespace(id=6323172, username="felix")

    ru = parse_trigger(_msg(message_id=1, from_user=allowed, text="раб привет"))
    en = parse_trigger(_msg(message_id=2, from_user=allowed, text="Slave, hi"))
    topic = parse_trigger(
        _msg(
            message_id=3,
            from_user=allowed,
            text="plugins slave, analyze",
            message_thread_id=77,
        )
    )
    multiline_caption = parse_trigger(
        _msg(
            message_id=4,
            from_user=allowed,
            caption="РАБ: line1\nline2",
        )
    )

    assert ru == TriggeredMessage(
        chat_id=-100123,
        message_id=1,
        thread_id=None,
        prompt="привет",
        is_reply_to_self=False,
        reply_to_message_id=None,
        reply_context=None,
    )
    assert en == TriggeredMessage(
        chat_id=-100123,
        message_id=2,
        thread_id=None,
        prompt="hi",
        is_reply_to_self=False,
        reply_to_message_id=None,
        reply_context=None,
    )
    assert topic == TriggeredMessage(
        chat_id=-100123,
        message_id=3,
        thread_id=77,
        prompt="Use skill/topic 'plugins': analyze",
        is_reply_to_self=False,
        reply_to_message_id=None,
        reply_context=None,
    )
    assert multiline_caption == TriggeredMessage(
        chat_id=-100123,
        message_id=4,
        thread_id=None,
        prompt="line1\nline2",
        is_reply_to_self=False,
        reply_to_message_id=None,
        reply_context=None,
    )


def test_matches_reply_to_self():
    allowed = SimpleNamespace(id=6323172, username="felix")
    self_msg = SimpleNamespace(
        id=42,
        chat=SimpleNamespace(id=-100123),
        from_user=SimpleNamespace(id=67840493, username="cyclecall"),
        text="Done.",
        caption=None,
        media=None,
    )

    result = parse_trigger(
        _msg(
            message_id=43,
            from_user=allowed,
            text="now check logs",
            reply_to_message=self_msg,
            reply_to_message_id=42,
        )
    )

    assert result == TriggeredMessage(
        chat_id=-100123,
        message_id=43,
        thread_id=None,
        prompt="now check logs",
        is_reply_to_self=True,
        reply_to_message_id=42,
        reply_context=ReplyContext(
            chat_id=-100123,
            message_id=42,
            sender_id=67840493,
            sender_username="cyclecall",
            text="Done.",
            has_media=False,
            file_name=None,
        ),
    )

    prefixed_self_reply = parse_trigger(
        _msg(
            message_id=44,
            from_user=allowed,
            text="slave, retry",
            reply_to_message=self_msg,
        )
    )
    assert prefixed_self_reply is not None
    assert prefixed_self_reply.is_reply_to_self is True
    assert prefixed_self_reply.prompt == "retry"
    assert prefixed_self_reply.reply_to_message_id == 42


def test_extracts_replied_to_other_user_and_media():
    allowed = SimpleNamespace(id=6323172, username="felix")
    other_msg = SimpleNamespace(
        id=88,
        chat=SimpleNamespace(id=-100123),
        from_user=SimpleNamespace(id=55555, username="alice"),
        text=None,
        caption="see attached report",
        media="document",
        document=SimpleNamespace(file_name="report.pdf"),
    )

    result = parse_trigger(
        _msg(
            message_id=89,
            from_user=allowed,
            text="slave, check",
            reply_to_message=other_msg,
            reply_to_message_id=88,
        )
    )

    assert result == TriggeredMessage(
        chat_id=-100123,
        message_id=89,
        thread_id=None,
        prompt="check",
        is_reply_to_self=False,
        reply_to_message_id=88,
        reply_context=ReplyContext(
            chat_id=-100123,
            message_id=88,
            sender_id=55555,
            sender_username="alice",
            text="see attached report",
            has_media=True,
            file_name="report.pdf",
        ),
    )


def test_ignores_forum_topic_service_reply_to_self():
    allowed = SimpleNamespace(id=6323172, username="felix")
    topic_created = SimpleNamespace(
        id=100,
        chat=SimpleNamespace(id=-100123),
        from_user=SimpleNamespace(id=67840493, username="cyclecall"),
        service=True,
        text=None,
        caption=None,
        media=None,
    )

    msg_without_prefix = SimpleNamespace(
        id=101,
        chat=SimpleNamespace(id=-100123),
        from_user=allowed,
        text="just talking in topic",
        caption=None,
        topic_message=True,
        message_thread_id=100,
        reply_to_message=topic_created,
        reply_to_message_id=100,
    )
    assert parse_trigger(msg_without_prefix) is None

    msg_with_prefix = SimpleNamespace(
        id=102,
        chat=SimpleNamespace(id=-100123),
        from_user=allowed,
        text="раб hello",
        caption=None,
        topic_message=True,
        message_thread_id=100,
        reply_to_message=topic_created,
        reply_to_message_id=100,
    )
    triggered = parse_trigger(msg_with_prefix)
    assert triggered is not None
    assert triggered.is_reply_to_self is False
    assert triggered.reply_context is None
    assert triggered.reply_to_message_id is None


def test_ignores_outgoing_message_and_matches_outgoing_reply_target():
    allowed = SimpleNamespace(id=6323172, username="felix")

    outgoing_msg = SimpleNamespace(
        id=200,
        chat=SimpleNamespace(id=-100123),
        from_user=allowed,
        outgoing=True,
        text="раб self-echo",
        caption=None,
        message_thread_id=None,
        reply_to_message=None,
        reply_to_message_id=None,
    )
    assert parse_trigger(outgoing_msg) is None

    dm_self_reply = SimpleNamespace(
        id=201,
        chat=SimpleNamespace(id=6323172),
        from_user=None,
        outgoing=True,
        text="previous dm answer",
        caption=None,
        media=None,
    )
    reply_msg = _msg(
        message_id=202,
        chat_id=6323172,
        from_user=allowed,
        text="follow up in dm",
        reply_to_message=dm_self_reply,
        reply_to_message_id=201,
    )
    triggered = parse_trigger(reply_msg)
    assert triggered is not None
    assert triggered.is_reply_to_self is True
    assert triggered.reply_to_message_id == 201


def test_matches_russian_yo_in_topic_prefix():
    allowed = SimpleNamespace(id=6323172, username="felix")
    triggered = parse_trigger(_msg(message_id=300, from_user=allowed, text="ёж раб привет"))
    assert triggered is not None
    assert triggered.prompt == "Use skill/topic 'ёж': привет"


def test_parses_clear_command_from_allowed_user_only():
    allowed = SimpleNamespace(id=6323172, username="felix")
    other = SimpleNamespace(id=999999, username="stranger")

    clear_msg = _msg(message_id=310, chat_id=-100123, from_user=allowed, text="  /clear  ", message_thread_id=55)
    triggered = parse_trigger(clear_msg)
    assert triggered is not None
    assert triggered.is_clear is True
    assert triggered.chat_id == -100123
    assert triggered.message_id == 310
    assert triggered.thread_id == 55
    assert triggered.prompt == ""

    assert parse_trigger(_msg(message_id=311, from_user=other, text="/clear")) is None
    assert parse_trigger(_msg(message_id=312, from_user=allowed, text="/clear", outgoing=True)) is None

    prefixed = parse_trigger(_msg(message_id=313, from_user=allowed, text="раб /clear"))
    assert prefixed is not None
    assert prefixed.is_clear is False
    assert prefixed.prompt == "/clear"

    assert parse_trigger(_msg(message_id=314, from_user=allowed, text="/clear extra")) is None


def test_matches_any_allowed_message_in_private_chat_only():
    allowed = SimpleNamespace(id=6323172, username="felix")
    other = SimpleNamespace(id=999999, username="stranger")

    dm_enum = SimpleNamespace(
        id=400,
        chat=SimpleNamespace(id=6323172, type=SimpleNamespace(name="PRIVATE")),
        from_user=allowed,
        text="просто сообщение",
        caption=None,
        message_thread_id=None,
        reply_to_message=None,
        reply_to_message_id=None,
        outgoing=False,
    )
    dm_str = SimpleNamespace(
        id=401,
        chat=SimpleNamespace(id=6323172, type="private"),
        from_user=allowed,
        text="hello",
        caption=None,
        message_thread_id=None,
        reply_to_message=None,
        reply_to_message_id=None,
        outgoing=False,
    )
    dm_other = SimpleNamespace(
        id=402,
        chat=SimpleNamespace(id=6323172, type="private"),
        from_user=other,
        text="hi",
        caption=None,
        message_thread_id=None,
        reply_to_message=None,
        reply_to_message_id=None,
        outgoing=False,
    )
    dm_service = SimpleNamespace(
        id=403,
        chat=SimpleNamespace(id=6323172, type="private"),
        from_user=allowed,
        service=True,
        text=None,
        caption=None,
        message_thread_id=None,
        reply_to_message=None,
        reply_to_message_id=None,
        outgoing=False,
    )
    group_plain = SimpleNamespace(
        id=404,
        chat=SimpleNamespace(id=-100123, type=SimpleNamespace(name="SUPERGROUP")),
        from_user=allowed,
        text="just chatting",
        caption=None,
        message_thread_id=None,
        reply_to_message=None,
        reply_to_message_id=None,
        outgoing=False,
    )

    t1 = parse_trigger(dm_enum)
    t2 = parse_trigger(dm_str)
    assert t1 is not None and t1.prompt == "просто сообщение"
    assert t2 is not None and t2.prompt == "hello"
    assert parse_trigger(dm_other) is None
    assert parse_trigger(dm_service) is None
    assert parse_trigger(group_plain) is None
