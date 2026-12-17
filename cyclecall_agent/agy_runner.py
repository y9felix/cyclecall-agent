import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import json
import logging
from pathlib import Path
from typing import Any


logger = logging.getLogger(__name__)


_STDOUT_LIMIT = 4 * 1024 * 1024
_PREFERRED_MODEL_ID = "gemini-4-hydrogen-low"
_DEFAULT_MODE_ID = "auto"

_NON_SYSADMIN_GUARDRAIL = (
    "Telegram contract: Reply ultra-terse in the prompt's language (no filler, no tone mirroring) "
    "unless detailed output is requested. Allowed markdown only: - bullets, **bold**, __italic__, `code` "
    "(no # headings, * bullets, or tables). Never call send_message for main replies; for >4096 chars or "
    "files/binaries use `/home/felix/.local/bin/cyclecall-tg call send_document '<json>'` and reply in 1 line. "
    "Chain multiple cyclecall-tg calls in one shell command. Refuse malicious/ToS-breaking requests with only No/Нет. "
    "System boundary: Do NOT perform sysadmin actions. "
    "Never use sudo, pacman, or systemctl, never edit /etc or system files, "
    "and never perform system-level package or service management."
)


@dataclass(frozen=True)
class AgyResult:
    conversation_id: str | None
    text: str
    status: str
    error: str | None = None


def _build_full_prompt(prompt: str) -> str:
    stripped = prompt.strip()
    if not stripped:
        return _NON_SYSADMIN_GUARDRAIL
    return f"{stripped}\n\n{_NON_SYSADMIN_GUARDRAIL}"


class AgyRunner:
    def __init__(self, workspace_dir: Path, agy_bin: str = "agy") -> None:
        self.workspace_dir = workspace_dir
        self.agy_bin = agy_bin
        self._locks: dict[str, asyncio.Lock] = {}
        self._start_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[bytes] | None = None
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._session_queues: dict[str, asyncio.Queue[dict[str, Any]]] = {}
        self._loaded_sessions: set[str] = set()
        self._warm_session_id: str | None = None
        self._prewarm_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        async with self._start_lock:
            if self._proc is not None and self._proc.returncode is None:
                return
            await self._spawn_and_initialize()
            self._schedule_prewarm()

    def _schedule_prewarm(self) -> None:
        if self._warm_session_id is not None:
            return
        if self._prewarm_task is not None and not self._prewarm_task.done():
            return
        self._prewarm_task = asyncio.create_task(self._prewarm_one())

    async def _prewarm_one(self) -> None:
        try:
            sid = await self._create_new_session()
            self._warm_session_id = sid
        except Exception:
            pass

    async def stop(self) -> None:
        async with self._start_lock:
            await self._terminate_process()

    async def _spawn_and_initialize(self) -> None:
        await self._terminate_process()
        proc = await asyncio.create_subprocess_exec(
            self.agy_bin,
            "acp",
            "--stdio",
            "--dangerously-skip-permissions",
            "--app-data-dir",
            "cyclecall-cli",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.workspace_dir,
            limit=_STDOUT_LIMIT,
        )
        self._proc = proc
        self._loaded_sessions.clear()
        self._reader_task = asyncio.create_task(self._read_loop(proc))
        if proc.stderr is not None:
            self._stderr_task = asyncio.create_task(proc.stderr.read())
        await self._rpc(
            "initialize",
            {"protocolVersion": 1, "clientCapabilities": {}},
        )

    async def _terminate_process(self) -> None:
        proc = self._proc
        self._proc = None
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(RuntimeError("acp process stopped"))
        self._pending.clear()
        self._loaded_sessions.clear()

        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()

        for task in (self._prewarm_task, self._reader_task, self._stderr_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._prewarm_task = None
        self._warm_session_id = None
        self._reader_task = None
        self._stderr_task = None

    async def _read_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        while True:
            raw_line = await proc.stdout.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue

            req_id = msg.get("id")
            if isinstance(req_id, int) and req_id in self._pending:
                fut = self._pending.pop(req_id)
                if not fut.done():
                    fut.set_result(msg)
                continue

            if msg.get("method") == "session/update":
                params = msg.get("params")
                if isinstance(params, dict):
                    sid = params.get("sessionId")
                    update = params.get("update")
                    if isinstance(sid, str) and isinstance(update, dict):
                        queue = self._session_queues.get(sid)
                        if queue is not None:
                            await queue.put(update)

        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(RuntimeError("acp process exited unexpectedly"))
        self._pending.clear()

    async def _rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise RuntimeError("acp process is not running")

        req_id = self._next_id
        self._next_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = fut

        payload = json.dumps(
            {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        )
        async with self._write_lock:
            proc.stdin.write((payload + "\n").encode("utf-8"))
            await proc.stdin.drain()

        resp = await fut
        if "error" in resp and resp["error"] is not None:
            err = resp["error"]
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            raise RuntimeError(msg)
        result = resp.get("result")
        return result if isinstance(result, dict) else {}

    async def _create_new_session(self) -> str:
        new_res = await self._rpc(
            "session/new",
            {"cwd": str(self.workspace_dir), "mcpServers": []},
        )
        sid = str(new_res["sessionId"])
        await self._configure_session(sid, new_res.get("models"))
        return sid

    async def _configure_session(self, sid: str, models: Any) -> None:
        model_id: str | None = None
        if isinstance(models, dict):
            avail = models.get("availableModels")
            avail_ids = (
                [
                    item.get("modelId")
                    for item in avail
                    if isinstance(item, dict) and isinstance(item.get("modelId"), str)
                ]
                if isinstance(avail, list)
                else []
            )
            if _PREFERRED_MODEL_ID in avail_ids:
                model_id = _PREFERRED_MODEL_ID
            elif isinstance(models.get("currentModelId"), str) and models["currentModelId"]:
                model_id = models["currentModelId"]
            elif avail_ids:
                model_id = avail_ids[0]

        logger.info("session %s models=%s", sid, models)
        await self._rpc("session/set_mode", {"sessionId": sid, "modeId": _DEFAULT_MODE_ID})
        if model_id is not None:
            try:
                await self._rpc("session/set_model", {"sessionId": sid, "modelId": model_id})
            except RuntimeError as exc:
                logger.warning("session/set_model(%s) failed: %s", model_id, exc)
        self._loaded_sessions.add(sid)

    async def _ensure_session(self, conversation_id: str | None) -> str:
        await self.start()
        if conversation_id is not None and conversation_id in self._loaded_sessions:
            return conversation_id

        if conversation_id is not None:
            try:
                load_res = await self._rpc(
                    "session/load",
                    {
                        "sessionId": conversation_id,
                        "cwd": str(self.workspace_dir),
                        "mcpServers": [],
                    },
                )
                await self._configure_session(conversation_id, load_res.get("models"))
                return conversation_id
            except RuntimeError:
                pass

        if self._warm_session_id is not None:
            sid = self._warm_session_id
            self._warm_session_id = None
            self._schedule_prewarm()
            return sid

        sid = await self._create_new_session()
        self._schedule_prewarm()
        return sid

    async def run_turn(
        self,
        prompt: str,
        conversation_id: str | None = None,
        on_text: Callable[[str], Awaitable[None]] | None = None,
    ) -> AgyResult:
        if conversation_id is not None:
            lock = self._locks.setdefault(conversation_id, asyncio.Lock())
            async with lock:
                return await self._execute_turn(prompt, conversation_id, on_text)
        return await self._execute_turn(prompt, None, on_text)

    async def _execute_turn(
        self,
        prompt: str,
        conversation_id: str | None,
        on_text: Callable[[str], Awaitable[None]] | None,
    ) -> AgyResult:
        try:
            sid = await self._ensure_session(conversation_id)
        except Exception as exc:
            return AgyResult(
                conversation_id=conversation_id,
                text="",
                status="ERROR",
                error=str(exc),
            )

        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._session_queues[sid] = queue
        text_parts: list[str] = []
        accumulated_text = ""
        thinking = False
        tools: dict[str, tuple[str, str, str]] = {}
        last_preview = ""
        stop_consumer = asyncio.Event()

        def build_preview() -> str:
            lines: list[str] = []
            if thinking and not accumulated_text:
                lines.append("[thinking]")
            for name, title, status in list(tools.values())[-8:]:
                if title:
                    lines.append(f"[{name}] {title} ({status})")
                else:
                    lines.append(f"[{name}] ({status})")
            if lines and accumulated_text:
                return "\n".join(lines) + "\n\n" + accumulated_text
            if lines:
                return "\n".join(lines)
            return accumulated_text

        async def consume_updates() -> None:
            nonlocal accumulated_text, thinking, last_preview
            while not stop_consumer.is_set() or not queue.empty():
                try:
                    update = await asyncio.wait_for(queue.get(), timeout=0.05)
                except asyncio.TimeoutError:
                    continue
                kind = update.get("sessionUpdate")
                if kind == "agent_thought_chunk":
                    thinking = True
                elif kind in ("tool_call", "tool_call_update"):
                    call_id = str(update.get("toolCallId") or len(tools))
                    prev = tools.get(call_id, ("tool", "", "in_progress"))
                    name = str(update.get("name") or update.get("kind") or prev[0])
                    title = str(update.get("title") if update.get("title") is not None else prev[1])
                    status = str(update.get("status") or prev[2])
                    tools[call_id] = (name, title, status)
                elif kind == "agent_message_chunk":
                    content = update.get("content")
                    if isinstance(content, dict):
                        delta = content.get("text")
                        if isinstance(delta, str) and delta:
                            text_parts.append(delta)
                            accumulated_text = "".join(text_parts)
                else:
                    continue

                if on_text is not None:
                    preview = build_preview()
                    if preview and preview != last_preview:
                        last_preview = preview
                        await on_text(preview)

        consumer_task = asyncio.create_task(consume_updates())
        try:
            await self._rpc(
                "session/prompt",
                {
                    "sessionId": sid,
                    "prompt": [{"type": "text", "text": _build_full_prompt(prompt)}],
                },
            )
            stop_consumer.set()
            await consumer_task
            return AgyResult(
                conversation_id=sid,
                text=accumulated_text,
                status="SUCCESS",
            )
        except Exception as exc:
            stop_consumer.set()
            await consumer_task
            return AgyResult(
                conversation_id=sid,
                text=accumulated_text,
                status="ERROR",
                error=str(exc),
            )
        finally:
            self._session_queues.pop(sid, None)
