"""Render Workflows entrypoint. One task, no chained pipeline.

Render Workflows is GA. This file registers a task, not a flow: a task does not
save step results or resume after interruption. Retries are off so a failed
attempt does not start a second billed sandbox. The idempotency key on
`start_task` dedupes root-run creation for 24 hours; it does not cover retries.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, ClassVar

from pydantic import ValidationError
from render import Retry, TaskContext, Workflows

from app.sandbox_run import run_codex
from app.schemas import JobInput, JobResult, JobStatus

app = Workflows(
    default_retry=Retry(max_retries=0, wait_duration_ms=1000),
    default_timeout=86_400,
)

Runner = Callable[[JobInput], Awaitable[JobResult]]


class JobStatusError(Exception):
    status: ClassVar[JobStatus]

    def __init__(self, result: JobResult) -> None:
        self.result = result
        super().__init__(result.model_dump_json())


class TimeoutJobError(JobStatusError):
    status = "timeout"


class BudgetJobError(JobStatusError):
    status = "budget"


class InvalidOutputError(JobStatusError):
    status = "invalid_output"


class CancelledJobError(JobStatusError):
    status = "cancelled"


class FailedJobError(JobStatusError):
    status = "failed"


_ERRORS: dict[str, type[JobStatusError]] = {
    "timeout": TimeoutJobError,
    "budget": BudgetJobError,
    "invalid_output": InvalidOutputError,
    "cancelled": CancelledJobError,
    "failed": FailedJobError,
}


def raise_for_result(result: JobResult) -> dict[str, Any]:
    """Re-validate the assembled result, then raise a typed error when it is not ok."""
    try:
        checked = JobResult.model_validate(result.model_dump())
    except ValidationError as exc:
        failed = JobResult(
            status="invalid_output",
            error_type="ValidationError",
            error_message=str(exc),
            sandbox_id=result.sandbox_id,
        )
        raise InvalidOutputError(failed) from exc
    if checked.status == "ok":
        return checked.model_dump()
    raise _ERRORS[checked.status](checked)


async def execute(
    _ctx: TaskContext, payload: dict[str, Any], runner: Runner = run_codex
) -> dict[str, Any]:
    job = JobInput.model_validate(payload)
    try:
        result = await runner(job)
    except asyncio.CancelledError as exc:
        cancelled = JobResult(
            status="cancelled", error_type="CancelledError", error_message="cancelled"
        )
        raise CancelledJobError(cancelled) from exc
    return raise_for_result(result)


@app.task(name="run_codex")
async def run_codex_task(_ctx: TaskContext, job: dict[str, Any]) -> dict[str, Any]:
    return await execute(_ctx, job)


if __name__ == "__main__":
    app.start()
