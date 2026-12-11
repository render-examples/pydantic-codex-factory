import asyncio
import json

import pytest

from app.schemas import JobInput, JobResult
from app.tasks import (
    BudgetJobError,
    CancelledJobError,
    InvalidOutputError,
    TimeoutJobError,
    execute,
    raise_for_result,
)
from tests.test_sandbox_run import job


async def _ok(incoming: JobInput) -> JobResult:
    return JobResult(status="ok", summary="done", sandbox_id="sbx-1")


async def test_revalidates_ok_result() -> None:
    payload = await execute(None, job().model_dump(), _ok)  # type: ignore[arg-type]
    checked = JobResult.model_validate(payload)
    assert checked.status == "ok"
    assert checked.summary == "done"


@pytest.mark.parametrize(
    ("status", "exc_type"),
    [
        ("timeout", TimeoutJobError),
        ("budget", BudgetJobError),
        ("invalid_output", InvalidOutputError),
    ],
)
async def test_typed_error_mapping(status: str, exc_type: type[Exception]) -> None:
    async def runner(incoming: JobInput) -> JobResult:
        return JobResult(status=status, error_type=status, error_message=status, sandbox_id="sbx-1")  # type: ignore[arg-type]

    with pytest.raises(exc_type) as caught:
        await execute(None, job().model_dump(), runner)  # type: ignore[arg-type]
    parsed = JobResult.model_validate(json.loads(str(caught.value)))
    assert parsed.status == status
    assert parsed.sandbox_id == "sbx-1"


async def test_cancellation_maps_to_cancelled_job_error() -> None:
    async def runner(incoming: JobInput) -> JobResult:
        raise asyncio.CancelledError()

    with pytest.raises(CancelledJobError) as caught:
        await execute(None, job().model_dump(), runner)  # type: ignore[arg-type]
    assert caught.value.result.status == "cancelled"


def test_raise_for_result_round_trip() -> None:
    with pytest.raises(BudgetJobError):
        raise_for_result(JobResult(status="budget", error_message="cap"))
