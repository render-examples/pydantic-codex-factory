from types import SimpleNamespace

import pytest

from app.dispatch import build_parser, cancel_job, idempotency_key, start_job, wait_for_result
from app.schemas import JobResult
from tests.fakes import job


def test_idempotency_key_is_stable_and_nonce_changes_it() -> None:
    sample = job()
    first = idempotency_key(sample.repo, sample.ref, sample.prompt, "")
    assert first == idempotency_key(sample.repo, sample.ref, sample.prompt, "")
    assert first != idempotency_key(sample.repo, sample.ref, sample.prompt, "again")
    assert len(first) == 64


class FakeWorkflows:
    def __init__(self, details: list[SimpleNamespace]) -> None:
        self.details = details
        self.started: list[tuple[str, object, str | None]] = []
        self.cancelled: list[str] = []
        self.reads = 0

    def start_task(
        self, task_slug: str, input_data: object, *, idempotency_key: str | None = None
    ) -> SimpleNamespace:
        self.started.append((task_slug, input_data, idempotency_key))
        return SimpleNamespace(id="trn-1")

    def get_task_run(self, task_run_id: str) -> SimpleNamespace:
        self.reads += 1
        index = min(self.reads, len(self.details)) - 1
        return self.details[index]

    def cancel_task_run(self, task_run_id: str) -> None:
        self.cancelled.append(task_run_id)


def test_start_task_sends_positional_input_and_idempotency_key() -> None:
    workflows = FakeWorkflows([])
    sample = job()
    started = start_job(workflows, sample, "n1", "pydantic-codex-factory/run_codex")
    assert started.id == "trn-1"
    slug, payload, key = workflows.started[0]
    assert slug == "pydantic-codex-factory/run_codex"
    assert payload == [sample.model_dump()]
    assert key == idempotency_key(sample.repo, sample.ref, sample.prompt, "n1")


def test_wait_polls_until_succeeded_and_parses_result() -> None:
    body = JobResult(status="ok", summary="done", estimated_total_usd=0.2).model_dump()
    workflows = FakeWorkflows(
        [
            SimpleNamespace(status="running", results=None, error=""),
            SimpleNamespace(status=SimpleNamespace(value="succeeded"), results=[body], error=""),
        ]
    )
    slept: list[float] = []
    result = wait_for_result(workflows, "trn-1", sleep=slept.append, interval=0.5, max_wait=10)
    assert result.summary == "done"
    assert slept == [0.5]


def test_wait_parses_failed_job_result_and_cancel() -> None:
    failed = JobResult(status="budget", error_message="cap").model_dump_json()
    workflows = FakeWorkflows([SimpleNamespace(status="failed", results=None, error=failed)])
    assert wait_for_result(workflows, "trn-1", sleep=lambda _seconds: None).status == "budget"
    canceled = FakeWorkflows([SimpleNamespace(status="canceled", results=None, error="")])
    assert wait_for_result(canceled, "trn-9", sleep=lambda _seconds: None).status == "cancelled"
    cancel_job(canceled, "trn-9")
    assert canceled.cancelled == ["trn-9"]


def test_env_flag_parses_pairs_and_rejects_missing_equals() -> None:
    args = build_parser().parse_args(["--env", "LOG_LEVEL=debug", "--env", "EMPTY="])
    assert dict(args.env) == {"LOG_LEVEL": "debug", "EMPTY": ""}
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--env", "NOEQUALS"])


def test_wait_gives_up() -> None:
    workflows = FakeWorkflows([SimpleNamespace(status="running", results=None, error="")])
    with pytest.raises(TimeoutError):
        wait_for_result(workflows, "trn-1", sleep=lambda _seconds: None, interval=1, max_wait=0)
