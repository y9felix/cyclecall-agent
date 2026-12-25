import asyncio
import json
from pathlib import Path
from typing import Any

from cyclecall_agent.agy_runner import AgyRunner


class _FakeStdin:
    def __init__(self, on_line: Any) -> None:
        self._on_line = on_line
        self._buf = b""

    def write(self, data: bytes) -> None:
        self._buf += data
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            self._on_line(json.loads(line.decode("utf-8")))

    async def drain(self) -> None:
        await asyncio.sleep(0)


class _FakeStdout:
    def __init__(self) -> None:
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()

    def push_json(self, obj: dict[str, Any]) -> None:
        self._queue.put_nowait((json.dumps(obj) + "\n").encode("utf-8"))

    def push_eof(self) -> None:
        self._queue.put_nowait(b"")

    async def readline(self) -> bytes:
        return await self._queue.get()


class _FakeStderr:
    async def read(self) -> bytes:
        await asyncio.sleep(0.01)
        return b""


class _FakeAcpProc:
    def __init__(
        self,
        prompt_delay: float = 0.0,
        error_on_prompt: bool = False,
        emit_tools: bool = False,
    ) -> None:
        self.returncode: int | None = None
        self.stdout = _FakeStdout()
        self.stderr = _FakeStderr()
        self.stdin = _FakeStdin(self._handle_rpc)
        self.requests: list[dict[str, Any]] = []
        self.prompt_delay = prompt_delay
        self.error_on_prompt = error_on_prompt
        self.emit_tools = emit_tools
        self._session_counter = 0

    def _handle_rpc(self, msg: dict[str, Any]) -> None:
        self.requests.append(msg)
        req_id = msg["id"]
        method = msg["method"]
        params = msg.get("params", {})

        if method == "initialize":
            self.stdout.push_json({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}})
        elif method == "session/new":
            self._session_counter += 1
            sid = f"sess-{self._session_counter}"
            self.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "sessionId": sid,
                        "models": {"currentModelId": "gemini-4-hydrogen-medium"},
                    },
                }
            )
        elif method == "session/load":
            self.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"models": {"currentModelId": "gemini-4-hydrogen-medium"}},
                }
            )
        elif method in {"session/set_mode", "session/set_model"}:
            self.stdout.push_json({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "session/prompt":
            asyncio.create_task(self._finish_prompt(req_id, params["sessionId"]))

    async def _finish_prompt(self, req_id: int, sid: str) -> None:
        if self.prompt_delay > 0:
            await asyncio.sleep(self.prompt_delay)
        if self.error_on_prompt:
            self.stdout.push_json(
                {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "boom"}}
            )
            return
        if self.emit_tools:
            self.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "agent_thought_chunk",
                            "content": {"type": "text", "text": "hmm"},
                        },
                    },
                }
            )
            self.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "tool_call",
                            "toolCallId": "c1",
                            "name": "run_command",
                            "title": "echo hello",
                            "status": "in_progress",
                        },
                    },
                }
            )
            self.stdout.push_json(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "update": {
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": "c1",
                            "name": "run_command",
                            "title": "echo hello",
                            "status": "completed",
                        },
                    },
                }
            )
        self.stdout.push_json(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "Hello "},
                    },
                },
            }
        )
        self.stdout.push_json(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": "world!"},
                    },
                },
            }
        )
        self.stdout.push_json({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})

    def terminate(self) -> None:
        self.returncode = 0
        self.stdout.push_eof()

    def kill(self) -> None:
        self.returncode = -9
        self.stdout.push_eof()

    async def wait(self) -> int:
        return self.returncode or 0


async def test_reuses_persistent_acp_process_and_streams_chunks(monkeypatch, tmp_path: Path):
    spawn_calls: list[tuple[Any, ...]] = []
    proc = _FakeAcpProc()

    async def fake_exec(*args, **kwargs):
        spawn_calls.append(args)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    runner = AgyRunner(workspace_dir=tmp_path)

    res1 = await runner.run_turn("hi")
    res2 = await runner.run_turn("follow up", conversation_id=res1.conversation_id)
    await runner.stop()

    assert len(spawn_calls) == 1
    assert spawn_calls[0][:6] == (
        "agy",
        "acp",
        "--stdio",
        "--dangerously-skip-permissions",
        "--app-data-dir",
        "cyclecall-cli",
    )
    assert res1.status == "SUCCESS"
    assert res1.conversation_id == "sess-1"
    assert res1.text == "Hello world!"
    assert res2.conversation_id == "sess-1"
    methods = [r["method"] for r in proc.requests]
    assert methods.count("initialize") == 1
    assert 1 <= methods.count("session/new") <= 3
    assert methods.count("session/load") == 0
    assert methods.count("session/prompt") == 2


async def test_loads_unloaded_session_and_appends_guardrail(monkeypatch, tmp_path: Path):
    proc = _FakeAcpProc()

    async def fake_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    runner = AgyRunner(workspace_dir=tmp_path)
    res = await runner.run_turn("check files", conversation_id="existing-conv")
    await runner.stop()

    assert res.status == "SUCCESS"
    assert res.conversation_id == "existing-conv"
    methods = [r["method"] for r in proc.requests]
    assert "session/load" in methods
    prompt_req = next(r for r in proc.requests if r["method"] == "session/prompt")
    prompt_text = prompt_req["params"]["prompt"][0]["text"]
    assert "sudo" in prompt_text
    assert "pacman" in prompt_text
    assert "systemctl" in prompt_text


async def test_serializes_same_conversation_concurrent_turns(monkeypatch, tmp_path: Path):
    proc = _FakeAcpProc(prompt_delay=0.05)

    async def fake_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    runner = AgyRunner(workspace_dir=tmp_path)
    active = 0
    max_active = 0
    orig_exec_turn = runner._execute_turn

    async def tracked_exec(prompt, cid):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            return await orig_exec_turn(prompt, cid)
        finally:
            active -= 1

    monkeypatch.setattr(runner, "_execute_turn", tracked_exec)

    r1, r2 = await asyncio.gather(
        runner.run_turn("one", conversation_id="same-conv"),
        runner.run_turn("two", conversation_id="same-conv"),
    )
    await runner.stop()

    assert max_active == 1
    assert r1.status == "SUCCESS"
    assert r2.status == "SUCCESS"


async def test_handles_error_rpc_response(monkeypatch, tmp_path: Path):
    proc = _FakeAcpProc(error_on_prompt=True)

    async def fake_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    runner = AgyRunner(workspace_dir=tmp_path)
    res = await runner.run_turn("fail")
    await runner.stop()

    assert res.status == "ERROR"
    assert res.error == "boom"


async def test_prewarm_discards_session_if_set_model_fails_and_falls_back_when_models_none(monkeypatch, tmp_path: Path):
    proc = _FakeAcpProc()

    def custom_rpc(msg: dict[str, Any]) -> None:
        proc.requests.append(msg)
        req_id = msg["id"]
        method = msg["method"]
        params = msg.get("params", {})
        if method == "initialize":
            proc.stdout.push_json({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1}})
        elif method == "session/new":
            proc._session_counter += 1
            sid = f"sess-{proc._session_counter}"
            proc.stdout.push_json({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": sid, "models": None}})
        elif method == "session/set_mode":
            proc.stdout.push_json({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "session/set_model":
            if params.get("sessionId") == "sess-1":
                proc.stdout.push_json({"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": "models not ready"}})
            else:
                proc.stdout.push_json({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "session/prompt":
            asyncio.create_task(proc._finish_prompt(req_id, params["sessionId"]))

    proc.stdin = _FakeStdin(custom_rpc)

    async def fake_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    runner = AgyRunner(workspace_dir=tmp_path)
    await runner.start()
    await asyncio.sleep(0.05)
    assert runner._warm_session_id is None

    res = await runner.run_turn("hi")
    await runner.stop()

    assert res.status == "SUCCESS"
    assert res.conversation_id == "sess-2"
    set_model_calls = [r for r in proc.requests if r["method"] == "session/set_model"]
    assert any(r["params"] == {"sessionId": "sess-2", "modelId": "gemini-helium-medium"} for r in set_model_calls)


def test_guardrail_inlines_cyclecall_tg_cheatsheet_and_bots():
    from cyclecall_agent.agy_runner import _build_full_prompt

    prompt = _build_full_prompt("hi")
    assert "inline_send" in prompt
    assert "nowtrackbot" in prompt
    assert "falseetcbot" in prompt
    assert "NO_REPLY" in prompt
    assert "Never use sudo" in prompt


async def test_tool_call_clears_prior_message_chunks(tmp_path: Path, monkeypatch):
    proc = _FakeAcpProc()

    async def custom_finish(req_id: int, sid: str) -> None:
        proc.stdout.push_json(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "working..."}},
                },
            }
        )
        proc.stdout.push_json(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": sid, "update": {"sessionUpdate": "tool_call"}},
            }
        )
        proc.stdout.push_json(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {
                    "sessionId": sid,
                    "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": "NO_REPLY"}},
                },
            }
        )
        proc.stdout.push_json({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})

    proc._finish_prompt = custom_finish

    async def fake_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    runner = AgyRunner(workspace_dir=tmp_path)
    res = await runner.run_turn("send photo")
    await runner.stop()

    assert res.status == "SUCCESS"
    assert res.text == "NO_REPLY"
