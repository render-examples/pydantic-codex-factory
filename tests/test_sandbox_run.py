import asyncio
import json

import pytest
from render.client.errors import ServerError
from render.client.errors import TimeoutError as RenderTimeoutError
from render.sandbox.errors import SandboxCreateWaitError

from app import sandbox_run
from app.budget import BudgetTracker
from app.sandbox_run import (
    BROKERED_KEY,
    DEFAULT_CODEX_VERSION,
    EGRESS_HOSTS,
    _interpret,
    git_env,
    run_codex,
)
from app.schemas import JobInput
from tests.fakes import FakeSandboxes, codex_stdout, job

Clones = list[tuple[str, str, str | None]]


@pytest.fixture(autouse=True)
def clones(monkeypatch: pytest.MonkeyPatch) -> Clones:
    """Stub the caller-side `git clone` so tests never reach GitHub."""
    seen: Clones = []

    async def fake_clone(incoming: JobInput, dest: str, token: str | None) -> tuple[int, str]:
        seen.append((incoming.ref, dest, token))
        return 0, ""

    monkeypatch.setattr(sandbox_run, "_clone", fake_clone)
    return seen


async def test_success_cleans_up_and_keeps_secrets_out(
    monkeypatch: pytest.MonkeyPatch, clones: Clones
) -> None:
    monkeypatch.setenv("RENDER_API_KEY", "rnd_secret")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    fake = FakeSandboxes()
    result = await run_codex(
        job(env={"LOG_LEVEL": "debug"}),
        sandboxes=fake,
        sandbox_group_id="sbg-test",
        github_token="ghp_secret",
    )
    assert result.status == "ok"
    assert result.summary == "fixed the tests"
    assert result.diff.startswith("diff --git")
    assert result.verify_results[0].exit_code == 0
    assert result.sandbox_id == "sbx-test"
    assert fake.terminated == ["sbx-test"]
    created = fake.created[0]
    env = created["env"]
    assert isinstance(env, dict)
    assert env["OPENAI_API_KEY"] == env["CODEX_API_KEY"] == BROKERED_KEY
    assert env["LOG_LEVEL"] == "debug"
    assert "RENDER_API_KEY" not in env
    assert "GITHUB_TOKEN" not in env
    assert not any(s in json.dumps(env) for s in ("sk-secret", "rnd_secret", "ghp_secret"))
    assert created["sandbox_group_id"] == "sbg-test"
    policy = created["network_policy"]
    assert policy.type == "allow-list"
    assert [rule.domain for rule in policy.rules] == list(EGRESS_HOSTS)
    assert "github.com" not in EGRESS_HOSTS
    assert created["timeout_seconds"] == 120
    ref, checkout, token = clones[0]
    assert (ref, token) == ("main", "ghp_secret")
    assert fake.uploads == [(checkout, "/root/repo")]
    assert not any("git clone" in command for command in fake.commands)
    assert any(command.startswith("chown -R") for command in fake.commands)
    assert any(f"@openai/codex@{DEFAULT_CODEX_VERSION}" in command for command in fake.commands)
    assert any('"additionalProperties": false' in command for command in fake.commands)
    codex = next(command for command in fake.commands if "codex exec" in command)
    assert "--approve-for-me" in codex
    assert "--output-schema" in codex
    assert "--sandbox" not in codex
    assert codex.rstrip().endswith("< /dev/null")
    assert not any(command.startswith("pkill") for command in fake.commands)


async def test_budget_kills_codex_and_still_terminates() -> None:
    fake = FakeSandboxes(
        codex_stdout=codex_stdout(
            '{"summary": "too expensive"}',
            {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 1_000_000},
        )
    )
    result = await run_codex(
        job(max_usd=0.01, verify_commands=[]), sandboxes=fake, sandbox_group_id="sbg-test"
    )
    assert result.status == "budget"
    assert result.estimated_model_usd > 0.01
    assert any(command.startswith("pkill") for command in fake.commands)
    assert fake.terminated == ["sbx-test"]


@pytest.mark.parametrize("text", ["not-json", '{"summary": 1}', '{"summary": "x", "extra": true}'])
async def test_invalid_codex_output(text: str) -> None:
    fake = FakeSandboxes(codex_stdout=codex_stdout(text))
    result = await run_codex(job(verify_commands=[]), sandboxes=fake, sandbox_group_id="sbg-test")
    assert result.status == "invalid_output"
    assert fake.terminated == ["sbx-test"]


async def test_timeout_status() -> None:
    fake = FakeSandboxes(codex_exit=124, codex_stdout="")
    result = await run_codex(job(verify_commands=[]), sandboxes=fake, sandbox_group_id="sbg-test")
    assert result.status == "timeout"
    assert fake.terminated == ["sbx-test"]


async def test_exec_error_still_terminates() -> None:
    fake = FakeSandboxes(fail_exec=RuntimeError("stream dropped"))
    with pytest.raises(RuntimeError, match="stream dropped"):
        await run_codex(job(), sandboxes=fake, sandbox_group_id="sbg-test")
    assert fake.terminated == ["sbx-test"]


async def test_wait_error_still_terminates() -> None:
    fake = FakeSandboxes(fail_wait=RuntimeError("not running"))
    with pytest.raises(RuntimeError, match="not running"):
        await run_codex(job(), sandboxes=fake, sandbox_group_id="sbg-test")
    assert fake.terminated == ["sbx-test"]


async def test_cancel_still_terminates() -> None:
    fake = FakeSandboxes(hang_codex=True)
    task = asyncio.create_task(run_codex(job(), sandboxes=fake, sandbox_group_id="sbg-test"))
    for _ in range(50):
        if any("codex exec" in command for command in fake.commands):
            break
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.terminated == ["sbx-test"]


@pytest.mark.parametrize(
    "exc", [RenderTimeoutError("timed out"), ServerError("upstream"), TimeoutError("slow")]
)
async def test_ambiguous_create_prints_reconcile(
    exc: BaseException, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeSandboxes(fail_create=exc)
    with pytest.raises(type(exc)):
        await run_codex(job(), sandboxes=fake, sandbox_group_id="sbg-test")
    err = capsys.readouterr().err
    assert "render sandboxes list" in err
    assert "render sandboxes stop <id> --confirm" in err
    assert fake.terminated == []
    assert fake.created == []


async def test_cleanup_failure_is_reported_and_result_kept(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeSandboxes(fail_terminate=RuntimeError("terminate timed out"))
    result = await run_codex(job(verify_commands=[]), sandboxes=fake, sandbox_group_id="sbg-test")
    assert result.status == "ok"
    err = capsys.readouterr().err
    assert "render sandboxes stop sbx-test --confirm" in err


async def test_create_wait_error_uses_returned_id() -> None:
    cause = RuntimeError("wait failed")
    fake = FakeSandboxes(
        fail_create=SandboxCreateWaitError(
            "created but not running", sandbox_id="sbx-orphan", cause=cause
        )
    )
    with pytest.raises(SandboxCreateWaitError):
        await run_codex(job(), sandboxes=fake, sandbox_group_id="sbg-test")
    assert fake.terminated == ["sbx-orphan"]


def test_nonzero_exit_prefers_turn_failed_over_stderr_noise() -> None:
    stdout = "\n".join(
        [
            json.dumps({"type": "error", "message": "earlier stream error"}),
            json.dumps(
                {"type": "turn.failed", "error": {"message": "schema rejected by the model"}}
            ),
        ]
    )
    stderr = (
        "warning: failed to refresh model catalog from chatgpt.com\navailable models: gpt-4.1\n"
    )
    tracker = BudgetTracker(10, "1c-2g", model="gpt-4.1-mini")
    status, summary, error_type, error_message = _interpret(1, stdout, stderr, tracker)
    assert status == "failed"
    assert summary == ""
    assert error_type == "codex"
    assert error_message == "schema rejected by the model"
    fallback_status, _, _, fallback = _interpret(1, "not-json\n", stderr, tracker)
    assert fallback_status == "failed"
    assert fallback == stderr


async def test_requires_a_sandbox_group(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SANDBOX_GROUP_ID", raising=False)
    with pytest.raises(RuntimeError, match="SANDBOX_GROUP_ID"):
        await run_codex(job(), sandboxes=FakeSandboxes())


@pytest.mark.parametrize("name", ["RENDER_API_KEY", "GITHUB_TOKEN", "OPENAI_API_KEY"])
async def test_refuses_host_secrets_in_job_env(name: str) -> None:
    fake = FakeSandboxes()
    with pytest.raises(ValueError, match=name):
        await run_codex(job(env={name: "secret"}), sandboxes=fake, sandbox_group_id="sbg-test")
    assert fake.created == []
    assert fake.terminated == []


async def test_clone_failure_skips_the_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    async def failing_clone(incoming: JobInput, dest: str, token: str | None) -> tuple[int, str]:
        return 128, "fatal: Remote branch nope not found"

    monkeypatch.setattr(sandbox_run, "_clone", failing_clone)
    fake = FakeSandboxes()
    result = await run_codex(job(ref="nope"), sandboxes=fake, sandbox_group_id="sbg-test")
    assert (result.status, result.error_type) == ("failed", "clone")
    assert "nope" in (result.error_message or "")
    assert fake.created == []


def test_git_env_sends_token_as_header_only(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0"):
        monkeypatch.delenv(name, raising=False)
    assert "GIT_CONFIG_COUNT" not in git_env(None)
    env = git_env("ghp_secret")
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraheader"
    assert env["GIT_CONFIG_VALUE_0"].startswith("AUTHORIZATION: basic ")
    assert "ghp_secret" not in env["GIT_CONFIG_VALUE_0"]


def test_git_env_keeps_existing_host_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "http.sslCAInfo")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "/etc/ca.pem")
    env = git_env("ghp_secret")
    assert env["GIT_CONFIG_COUNT"] == "2"
    assert env["GIT_CONFIG_VALUE_0"] == "/etc/ca.pem"
    assert env["GIT_CONFIG_KEY_1"] == "http.https://github.com/.extraheader"
