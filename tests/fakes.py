from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from render.sandbox import SandboxExecEvent, SandboxExecExit, SandboxExecOutput

from app.schemas import JobInput


def job(**overrides: object) -> JobInput:
    data: dict[str, object] = {
        "repo": "https://github.com/render-examples/pydantic-codex-factory",
        "prompt": "fix the tests",
        "verify_commands": ["pytest -q"],
        "max_usd": 1,
        "timeout_seconds": 120,
        "model": "gpt-4.1-mini",
        "plan": "1c-2g",
    }
    data.update(overrides)
    return JobInput.model_validate(data)


def codex_stdout(summary: str, usage: dict[str, int] | None = None) -> str:
    lines = [
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": summary}})
    ]
    if usage is not None:
        lines.append(json.dumps({"type": "turn.completed", "usage": usage}))
    return "\n".join(lines) + "\n"


@dataclass
class FakeSandboxes:
    fail_create: BaseException | None = None
    fail_wait: BaseException | None = None
    fail_exec: BaseException | None = None
    fail_terminate: BaseException | None = None
    hang_codex: bool = False
    codex_stdout: str = field(
        default_factory=lambda: codex_stdout('{"summary": "fixed the tests"}')
    )
    codex_exit: int = 0
    diff: str = "diff --git a/a b/a\n"
    commands: list[str] = field(default_factory=list)
    created: list[dict[str, object]] = field(default_factory=list)
    uploads: list[tuple[str, str]] = field(default_factory=list)
    terminated: list[str] = field(default_factory=list)

    async def create(self, **kwargs: object) -> object:
        if self.fail_create is not None:
            raise self.fail_create
        self.created.append(kwargs)
        return type("Sandbox", (), {"id": "sbx-test"})()

    async def wait_until_running(self, sandbox_id: str, **kwargs: object) -> object:
        if self.fail_wait is not None:
            raise self.fail_wait
        return type("Sandbox", (), {"id": sandbox_id, "status": "running"})()

    async def copy_to(
        self, sandbox_id: str, local_path: str, remote_path: str, **kwargs: object
    ) -> None:
        self.uploads.append((local_path, remote_path))

    def exec(
        self, sandbox_id: str, command: str, **kwargs: object
    ) -> AsyncIterator[SandboxExecEvent]:
        self.commands.append(command)
        if self.fail_exec is not None:
            raise self.fail_exec
        if "codex exec" in command and self.hang_codex:
            return self._hang()
        return self._events(command)

    async def terminate(self, sandbox_id: str, **kwargs: object) -> None:
        self.terminated.append(sandbox_id)
        if self.fail_terminate is not None:
            raise self.fail_terminate

    async def _hang(self) -> AsyncIterator[SandboxExecEvent]:
        yield SandboxExecOutput(stream="stdout", data="")
        await asyncio.Event().wait()

    async def _events(self, command: str) -> AsyncIterator[SandboxExecEvent]:
        if "codex exec" in command:
            yield SandboxExecOutput(stream="stdout", data=self.codex_stdout)
            yield SandboxExecExit(exit_code=self.codex_exit)
            return
        if command.startswith("pkill"):
            yield SandboxExecExit(exit_code=0)
            return
        if "git -C /root/repo diff" in command:
            yield SandboxExecOutput(stream="stdout", data=self.diff)
            yield SandboxExecExit(exit_code=0)
            return
        if "timeout -k 5" in command:
            yield SandboxExecOutput(stream="stdout", data="ok\n")
            yield SandboxExecExit(exit_code=0)
            return
        yield SandboxExecExit(exit_code=0)
