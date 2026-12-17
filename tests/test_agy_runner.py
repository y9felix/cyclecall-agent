import asyncio
import json
from pathlib import Path

from cyclecall_agent.agy_runner import AgyResult, AgyRunner


class _FakeStream:
    def __init__(self, lines: list[bytes], delay: float = 0.0) -> None:
        self._lines = list(lines)
        self._delay = delay

    async def readline(self) -> bytes:
        if self._delay:
            await asyncio.sleep(self._delay)
        if not self._lines:
            return b""
        return self._lines.pop(0)

    async def read(self) -> bytes:
        return b"".join(self._lines)


class _FakeProcess:
    def __init__(
        self,
        stdout_lines: list[bytes],
        stderr_data: bytes = b"",
        returncode: int = 0,
        line_delay: float = 0.0,
    ) -> None:
        self.stdout = _FakeStream(stdout_lines, delay=line_delay)
        self.stderr = _FakeStream([stderr_data] if stderr_data else [])
        self.returncode: int | None = None
        self._final_returncode = returncode

    async def wait(self) -> int:
        self.returncode = self._final_returncode
        return self._final_returncode

    def kill(self) -> None:
        self.returncode = -9


def _ndjson(events: list[dict]) -> list[bytes]:
    return [(json.dumps(event) + "\n").encode("utf-8") for event in events]


async def test_parses_stream_json_and_returns_conversation_id(monkeypatch, tmp_path: Path):
    calls: list[tuple[tuple[str, ...], dict]] = []

    async def fake_exec(*cmd, **kwargs):
        calls.append((cmd, kwargs))
        if "--conversation" in cmd:
            return _FakeProcess(
                _ndjson(
                    [
                        {"event": "init", "conversation_id": "conv-existing"},
                        {
                            "event": "step_update",
                            "step_update": {
                                "conversation_id": "conv-existing",
                                "step_type": "agent_response",
                                "text_delta": "Resumed",
                            },
                        },
                        {
                            "event": "result",
                            "result": {
                                "conversation_id": "conv-existing",
                                "status": "SUCCESS",
                                "response": "Resumed response",
                            },
                        },
                    ]
                )
            )
        return _FakeProcess(
            _ndjson(
                [
                    {"event": "init", "conversation_id": "conv-new-123"},
                    {
                        "event": "step_update",
                        "step_update": {
                            "conversation_id": "conv-new-123",
                            "step_type": "tool_call",
                            "text_delta": "ignored",
                        },
                    },
                    {
                        "event": "step_update",
                        "step_update": {
                            "conversation_id": "conv-new-123",
                            "step_type": "agent_response",
                            "text_delta": "Hello",
                        },
                    },
                    {
                        "event": "step_update",
                        "step_update": {
                            "conversation_id": "conv-new-123",
                            "step_type": "agent_response",
                            "text_delta": "",
                        },
                    },
                    {
                        "event": "step_update",
                        "step_update": {
                            "conversation_id": "conv-new-123",
                            "step_type": "agent_response",
                            "text_delta": " world",
                        },
                    },
                    {
                        "event": "result",
                        "result": {
                            "conversation_id": "conv-new-123",
                            "status": "SUCCESS",
                            "response": "Hello world!",
                        },
                    },
                ]
            )
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    runner = AgyRunner(workspace_dir=tmp_path)
    streamed: list[str] = []

    async def on_text(text: str) -> None:
        streamed.append(text)

    first = await runner.run_turn("say hello", on_text=on_text)

    assert first == AgyResult(
        conversation_id="conv-new-123",
        text="Hello world!",
        status="SUCCESS",
        error=None,
    )
    assert streamed == ["Hello", "Hello world"]

    cmd1, kwargs1 = calls[0]
    assert cmd1[0] == "agy"
    assert cmd1[1] == "-p"
    assert cmd1[2].startswith("say hello")
    assert cmd1[3:] == ("--output-format", "stream-json", "--mode", "auto")
    assert kwargs1["cwd"] == tmp_path
    assert kwargs1["limit"] >= 1024 * 1024

    second = await runner.run_turn("follow up", conversation_id="conv-existing")
    assert second == AgyResult(
        conversation_id="conv-existing",
        text="Resumed response",
        status="SUCCESS",
        error=None,
    )
    cmd2, _ = calls[1]
    assert cmd2[-2:] == ("--conversation", "conv-existing")


async def test_serializes_same_conversation_concurrent_turns(monkeypatch, tmp_path: Path):
    active_by_conv: dict[str, int] = {}
    max_active_by_conv: dict[str, int] = {}
    events: list[str] = []

    class _TrackedProcess(_FakeProcess):
        def __init__(self, conv_id: str, label: str) -> None:
            self._conv_id = conv_id
            self._label = label
            super().__init__(
                _ndjson(
                    [
                        {"event": "init", "conversation_id": conv_id},
                        {
                            "event": "result",
                            "result": {
                                "conversation_id": conv_id,
                                "status": "SUCCESS",
                                "response": label,
                            },
                        },
                    ]
                ),
                line_delay=0.02,
            )

        async def wait(self) -> int:
            active_by_conv[self._conv_id] -= 1
            events.append(f"end:{self._label}")
            return await super().wait()

    async def fake_exec(*cmd, **kwargs):
        conv_idx = cmd.index("--conversation") + 1
        conv_id = cmd[conv_idx]
        prompt = cmd[2]
        label = prompt.splitlines()[0]
        active_by_conv[conv_id] = active_by_conv.get(conv_id, 0) + 1
        max_active_by_conv[conv_id] = max(
            max_active_by_conv.get(conv_id, 0),
            active_by_conv[conv_id],
        )
        events.append(f"start:{label}")
        return _TrackedProcess(conv_id, label)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    runner = AgyRunner(workspace_dir=tmp_path)
    res1, res2 = await asyncio.gather(
        runner.run_turn("first", conversation_id="conv-1"),
        runner.run_turn("second", conversation_id="conv-1"),
    )

    assert max_active_by_conv["conv-1"] == 1
    assert events == ["start:first", "end:first", "start:second", "end:second"]
    assert res1.text == "first"
    assert res2.text == "second"


async def test_appends_non_sysadmin_guardrail(monkeypatch, tmp_path: Path):
    captured_prompts: list[str] = []

    async def fake_exec(*cmd, **kwargs):
        captured_prompts.append(cmd[2])
        return _FakeProcess(
            _ndjson(
                [
                    {
                        "event": "result",
                        "result": {
                            "conversation_id": "conv-guard",
                            "status": "SUCCESS",
                            "response": "ok",
                        },
                    }
                ]
            )
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    runner = AgyRunner(workspace_dir=tmp_path)
    await runner.run_turn("summarize readme")

    assert len(captured_prompts) == 1
    prompt_arg = captured_prompts[0]
    assert "summarize readme" in prompt_arg
    lowered = prompt_arg.lower()
    assert "sudo" in lowered
    assert "pacman" in lowered
    assert "systemctl" in lowered
    assert "/etc" in lowered


async def test_handles_error_result_event(monkeypatch, tmp_path: Path):
    async def fake_exec(*cmd, **kwargs):
        return _FakeProcess(
            _ndjson(
                [
                    {"event": "init", "conversation_id": "conv-err"},
                    {
                        "event": "step_update",
                        "step_update": {
                            "conversation_id": "conv-err",
                            "step_type": "agent_response",
                            "text_delta": "partial",
                        },
                    },
                    {
                        "event": "result",
                        "result": {
                            "conversation_id": "conv-err",
                            "status": "ERROR",
                            "response": "",
                            "error": "rate limit exceeded",
                        },
                    },
                ]
            ),
            returncode=1,
        )

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    runner = AgyRunner(workspace_dir=tmp_path)
    result = await runner.run_turn("do work", conversation_id="conv-err")

    assert result == AgyResult(
        conversation_id="conv-err",
        text="partial",
        status="ERROR",
        error="rate limit exceeded",
    )
