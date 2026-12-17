import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any


_STDOUT_LIMIT = 4 * 1024 * 1024

_NON_SYSADMIN_GUARDRAIL = (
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


def _extract_conversation_id(payload: dict[str, Any], current: str | None) -> str | None:
    cid = payload.get("conversation_id")
    if isinstance(cid, str) and cid:
        return cid
    return current


class AgyRunner:
    def __init__(self, workspace_dir: Path, agy_bin: str = "agy") -> None:
        self.workspace_dir = workspace_dir
        self.agy_bin = agy_bin
        self._locks: dict[str, asyncio.Lock] = {}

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

    def _build_command(self, prompt: str, conversation_id: str | None) -> list[str]:
        cmd = [
            self.agy_bin,
            "-p",
            _build_full_prompt(prompt),
            "--output-format",
            "stream-json",
            "--mode",
            "auto",
        ]
        if conversation_id is not None:
            cmd.extend(["--conversation", conversation_id])
        return cmd

    async def _execute_turn(
        self,
        prompt: str,
        conversation_id: str | None,
        on_text: Callable[[str], Awaitable[None]] | None,
    ) -> AgyResult:
        cmd = self._build_command(prompt, conversation_id)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.workspace_dir,
            limit=_STDOUT_LIMIT,
        )

        stderr_task = asyncio.create_task(proc.stderr.read()) if proc.stderr is not None else None
        resolved_conversation_id = conversation_id
        text_parts: list[str] = []
        accumulated_text = ""
        result_status: str | None = None
        result_response: str | None = None
        result_error: str | None = None

        try:
            if proc.stdout is not None:
                while True:
                    raw_line = await proc.stdout.readline()
                    if not raw_line:
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(payload, dict):
                        continue

                    event_type = payload.get("event")
                    if event_type == "init":
                        resolved_conversation_id = _extract_conversation_id(
                            payload,
                            resolved_conversation_id,
                        )
                    elif event_type == "step_update":
                        step = payload.get("step_update")
                        if not isinstance(step, dict):
                            continue
                        resolved_conversation_id = _extract_conversation_id(
                            step,
                            resolved_conversation_id,
                        )
                        if step.get("step_type") == "agent_response":
                            delta = step.get("text_delta")
                            if isinstance(delta, str) and delta:
                                text_parts.append(delta)
                                accumulated_text = "".join(text_parts)
                                if on_text is not None:
                                    await on_text(accumulated_text)
                    elif event_type == "result":
                        result_obj = payload.get("result")
                        if not isinstance(result_obj, dict):
                            continue
                        resolved_conversation_id = _extract_conversation_id(
                            result_obj,
                            resolved_conversation_id,
                        )
                        status_val = result_obj.get("status")
                        if isinstance(status_val, str) and status_val:
                            result_status = status_val
                        response_val = result_obj.get("response")
                        if isinstance(response_val, str):
                            result_response = response_val
                        error_val = result_obj.get("error")
                        if isinstance(error_val, str) and error_val:
                            result_error = error_val

            returncode = await proc.wait()
            stderr_bytes = await stderr_task if stderr_task is not None else b""
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            if stderr_task is not None and not stderr_task.done():
                stderr_task.cancel()
                try:
                    await stderr_task
                except asyncio.CancelledError:
                    pass

        stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
        final_status = result_status or ("SUCCESS" if returncode == 0 else "ERROR")

        if final_status == "SUCCESS":
            final_text = result_response if result_response else accumulated_text
            final_error = None
        else:
            final_text = accumulated_text or (result_response or "")
            final_error = (
                result_error
                or stderr_text
                or (f"agy exited with code {returncode}" if returncode else "agy reported ERROR")
            )

        return AgyResult(
            conversation_id=resolved_conversation_id,
            text=final_text,
            status=final_status,
            error=final_error,
        )
