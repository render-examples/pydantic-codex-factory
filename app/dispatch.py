"""Dispatch a Codex job, or run the sandbox directly for a local test.

`workflows.start_task(..., idempotency_key=)` is the SDK 1.2.0+ parameter.
The same key returns the original run for 24 hours. Pass `--nonce` to start
another run of the same repo, ref, and prompt.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
from collections.abc import Callable
from typing import Any, Protocol, cast

from render import Render
from render.client import TaskRunStatus

from app.sandbox_run import run_codex
from app.schemas import JobInput, JobResult

# COMPLETED is the deprecated spelling of SUCCEEDED.
_TERMINAL_OK = {TaskRunStatus.SUCCEEDED.value, TaskRunStatus.COMPLETED.value}
_DEFAULT_SLUG = "pydantic-codex-factory/run_codex"


class WorkflowClient(Protocol):
    def start_task(
        self,
        task_slug: str,
        input_data: list[Any] | dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> Any: ...

    def get_task_run(self, task_run_id: str) -> Any: ...

    def cancel_task_run(self, task_run_id: str) -> None: ...


def idempotency_key(repo: str, ref: str, prompt: str, nonce: str) -> str:
    return hashlib.sha256("\n".join((repo, ref, prompt, nonce)).encode()).hexdigest()


def start_job(workflows: WorkflowClient, job: JobInput, nonce: str, task_slug: str) -> Any:
    # One positional argument: the task parameter is named `job`.
    return workflows.start_task(
        task_slug,
        [job.model_dump()],
        idempotency_key=idempotency_key(job.repo, job.ref, job.prompt, nonce),
    )


def cancel_job(workflows: WorkflowClient, run_id: str) -> None:
    workflows.cancel_task_run(run_id)


def wait_for_result(
    workflows: WorkflowClient,
    run_id: str,
    *,
    sleep: Callable[[float], None] = time.sleep,
    interval: float = 2.0,
    max_wait: float = 86_400,
) -> JobResult:
    elapsed = 0.0
    status = "pending"
    while elapsed <= max_wait:
        details = workflows.get_task_run(run_id)
        status = _status(details)
        if status in _TERMINAL_OK:
            raw: Any = getattr(details, "results", None)
            rows = cast(list[Any], raw) if isinstance(raw, list) else []
            if not rows:
                raise RuntimeError(f"{run_id} succeeded without a result")
            return JobResult.model_validate(rows[0])
        if status == TaskRunStatus.FAILED.value:
            return _from_failure(details)
        if status == TaskRunStatus.CANCELED.value:
            return JobResult(
                status="cancelled",
                error_type="canceled",
                error_message=_error_text(details) or "canceled",
            )
        sleep(interval)
        elapsed += interval
    raise TimeoutError(f"{run_id} still {status} after {max_wait}s")


def _from_failure(details: Any) -> JobResult:
    text = _error_text(details)
    if text:
        try:
            return JobResult.model_validate(json.loads(text))
        except (json.JSONDecodeError, ValueError):
            pass
    return JobResult(status="failed", error_type="task", error_message=text or "task failed")


def _status(details: Any) -> str:
    status = getattr(details, "status", "")
    value = getattr(status, "value", status)
    return str(value)


def _error_text(details: Any) -> str:
    error = getattr(details, "error", "")
    if error.__class__.__name__ == "Unset" or not isinstance(error, str):
        return ""
    return error


def _key_value(item: str) -> tuple[str, str]:
    key, sep, value = item.partition("=")
    if not key or not sep:
        raise argparse.ArgumentTypeError(f"expected KEY=VALUE, got {item!r}")
    return key, value


def _job_from_args(args: argparse.Namespace) -> JobInput:
    env = dict(args.env) if args.env else None
    return JobInput(
        repo=args.repo,
        ref=args.ref,
        prompt=args.prompt,
        verify_commands=args.verify or [],
        max_usd=args.max_usd,
        timeout_seconds=args.timeout_seconds,
        model=args.model,
        plan=args.plan,
        env=env,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Dispatch a Codex sandbox job")
    parser.add_argument("--repo")
    parser.add_argument("--ref", default="main")
    parser.add_argument("--prompt")
    parser.add_argument("--verify", action="append", default=None)
    parser.add_argument(
        "--env",
        action="append",
        type=_key_value,
        default=None,
        help="KEY=VALUE non-secret sandbox config",
    )
    parser.add_argument("--max-usd", type=float, default=1.0)
    parser.add_argument("--timeout-seconds", type=int, default=600)
    parser.add_argument("--model", default="gpt-4.1-mini")
    parser.add_argument("--plan", default="1c-2g")
    parser.add_argument(
        "--nonce", default="", help="Mixed into the idempotency key. Empty dedupes for 24h."
    )
    parser.add_argument("--task-slug", default=os.environ.get("TASK_SLUG", _DEFAULT_SLUG))
    parser.add_argument("--direct", action="store_true", help="Run the sandbox from this process")
    parser.add_argument("--cancel", metavar="RUN_ID")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cancel:
        cancel_job(Render().workflows, args.cancel)
        print(args.cancel)
        return 0
    if not args.repo or not args.prompt:
        parser.error("--repo and --prompt are required")
    job = _job_from_args(args)
    if args.direct:
        result = asyncio.run(run_codex(job))
        print(result.model_dump_json(indent=2))
        return 0 if result.status == "ok" else 1
    workflows = Render().workflows
    started = start_job(workflows, job, args.nonce, args.task_slug)
    print(started.id, file=sys.stderr)
    result = wait_for_result(workflows, started.id, max_wait=float(job.timeout_seconds) + 180)
    print(result.model_dump_json(indent=2))
    return 0 if result.status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
