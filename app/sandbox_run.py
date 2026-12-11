"""Clone the repo, create a Render Sandbox, run Codex, and always terminate it.

SDK 1.14 `RenderAsync().sandboxes`: `create`, `wait_until_running`, `copy_to`,
`exec` (async iterator, do not await it), `terminate`. The repo is cloned on the
caller's side, with `GITHUB_TOKEN` for private repos, and uploaded with
`copy_to`, so no Git credential enters the sandbox. The OpenAI key is not passed
in either: the sandbox group's `api.openai.com` credential (see
`app/setup_group.py`) adds it to outbound requests, and the sandbox only holds a
placeholder. An ambiguous `create` (timeout or network 5xx) may leave a sandbox
behind; reconcile commands are printed to stderr.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import shlex
import sys
import tempfile

from pydantic import ValidationError
from render import RenderAsync
from render.client.errors import ServerError
from render.client.errors import TimeoutError as RenderTimeoutError
from render.sandbox import EgressRule, NetworkPolicy, SandboxExecExit, SandboxExecOutput
from render.sandbox.client import SandboxClient
from render.sandbox.errors import SandboxCreateWaitError

from app.budget import BudgetTracker, sandbox_usd
from app.schemas import (
    CodexAnswer,
    JobInput,
    JobResult,
    JobStatus,
    VerifyResult,
    codex_output_schema,
    json_dict,
)

# npm `latest` on 2026-12-11. Override with CODEX_CLI_VERSION.
DEFAULT_CODEX_VERSION = "0.177.1"
# The sandbox never talks to GitHub: the checkout is uploaded with `copy_to`.
EGRESS_HOSTS = (
    "api.openai.com",
    "registry.npmjs.org",
    "pypi.org",
    "files.pythonhosted.org",
)
# Secrets that must never reach sandbox env.
HOST_ONLY_SECRETS = ("RENDER_API_KEY", "GITHUB_TOKEN", "OPENAI_API_KEY")
# Codex will not start without a key. Render replaces this Authorization header
# with the real key on requests to api.openai.com.
BROKERED_KEY = "brokered-by-render"
_AMBIGUOUS = (RenderTimeoutError, TimeoutError, ConnectionError, ServerError)


async def run_codex(
    job: JobInput,
    *,
    sandboxes: SandboxClient | None = None,
    sandbox_group_id: str | None = None,
    github_token: str | None = None,
) -> JobResult:
    client = sandboxes if sandboxes is not None else RenderAsync().sandboxes
    group = sandbox_group_id or os.environ.get("SANDBOX_GROUP_ID", "")
    if not group:
        raise RuntimeError("SANDBOX_GROUP_ID is required; create it with app.setup_group")
    token = github_token if github_token is not None else os.environ.get("GITHUB_TOKEN")
    tracker = BudgetTracker(job.max_usd, job.plan, model=job.model)
    with tempfile.TemporaryDirectory() as tmp:
        checkout = os.path.join(tmp, "repo")
        # Clone before creating the sandbox so a bad repo or ref costs no sandbox time.
        code, output = await _clone(job, checkout, token)
        if code != 0:
            return JobResult(status="failed", error_type="clone", error_message=_clip(output))
        sandbox_id: str | None = None
        try:
            sandbox_id = await _create(client, job, group)
            await client.wait_until_running(sandbox_id, timeout_seconds=120)
            await client.copy_to(sandbox_id, checkout, "/root/repo")
            return await _workload(client, job, sandbox_id, tracker)
        except SandboxCreateWaitError as exc:
            sandbox_id = sandbox_id or exc.sandbox_id
            raise
        finally:
            await _cleanup(client, sandbox_id)  # runs for CancelledError too


async def _clone(job: JobInput, dest: str, token: str | None) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *("git", "clone", "--depth", "1", "--branch", job.ref, "--", job.repo, dest),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=git_env(token),
    )
    try:
        out, _ = await proc.communicate()
    except asyncio.CancelledError:
        proc.kill()
        raise
    return proc.returncode or 0, out.decode(errors="replace")


def git_env(token: str | None) -> dict[str, str]:
    """Process env for `git clone`, with the token as an HTTP header.

    The header lives only in this process's env: it is not in argv, the clone
    URL, or `.git/config`, so the uploaded checkout carries no credential.
    """
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        # Append after any GIT_CONFIG_* entries the host already sets.
        n = int(env.get("GIT_CONFIG_COUNT") or 0)
        env |= {
            "GIT_CONFIG_COUNT": str(n + 1),
            f"GIT_CONFIG_KEY_{n}": "http.https://github.com/.extraheader",
            f"GIT_CONFIG_VALUE_{n}": f"AUTHORIZATION: basic {basic}",
        }
    return env


async def _create(client: SandboxClient, job: JobInput, group: str) -> str:
    policy = NetworkPolicy(type="allow-list", rules=[EgressRule(domain=h) for h in EGRESS_HOSTS])
    env: dict[str, str] = dict(job.env or {})
    for name in HOST_ONLY_SECRETS:
        if name in env:
            raise ValueError(f"refusing to pass {name} into the sandbox")
    env["OPENAI_API_KEY"] = env["CODEX_API_KEY"] = BROKERED_KEY
    try:
        sandbox = await client.create(
            plan=job.plan,
            timeout_seconds=job.timeout_seconds,
            network_policy=policy,
            env=env,
            sandbox_group_id=group,
        )
    except SandboxCreateWaitError:
        raise
    except _AMBIGUOUS as exc:
        print(_reconcile(None, exc), file=sys.stderr)
        raise
    return sandbox.id


async def _workload(
    client: SandboxClient, job: JobInput, sandbox_id: str, tracker: BudgetTracker
) -> JobResult:
    version = shlex.quote(os.environ.get("CODEX_CLI_VERSION", DEFAULT_CODEX_VERSION))
    schema = json.dumps(codex_output_schema())
    prep = [
        (
            "setup",
            "command -v git >/dev/null && command -v npm >/dev/null || "
            "{ echo 'sandbox image needs git and npm' >&2; exit 127; }; "
            f"npm install -g @openai/codex@{version}",
        ),
        # `copy_to` keeps the caller's uid/gid; Codex's write sandbox needs files it owns.
        ("chown", 'chown -R "$(id -u):$(id -g)" /root/repo'),
        ("schema", f"cat > /root/codex-output.schema.json << 'EOF'\n{schema}\nEOF"),
    ]
    for kind, command in prep:
        failed = await _require(client, job, sandbox_id, tracker, kind, command)
        if failed is not None:
            return failed
    code, stdout, stderr = await _exec(
        client,
        sandbox_id,
        f"cd /root/repo && timeout -k 15 {job.timeout_seconds} codex exec --json --ephemeral "
        "--skip-git-repo-check --approve-for-me "
        "--output-schema /root/codex-output.schema.json -o /root/codex-last.txt "
        f"-m {shlex.quote(job.model)} {shlex.quote(job.prompt)} < /dev/null",
        tracker,
    )
    status, summary, error_type, error_message = _interpret(code, stdout, stderr, tracker)
    diff = ""
    verify: list[VerifyResult] = []
    if status == "ok":
        _, diff, _ = await _exec(
            client,
            sandbox_id,
            "git -C /root/repo add -N . >/dev/null 2>&1 || true; git -C /root/repo diff",
        )
        diff = _clip(diff)
        for command in job.verify_commands:
            if tracker.exceeded:
                status = "budget"
                break
            v_code, v_out, v_err = await _exec(
                client, sandbox_id, f"cd /root/repo && timeout -k 5 120 {command}", tracker
            )
            verify.append(
                VerifyResult(command=command, exit_code=v_code, output=_clip(v_out or v_err))
            )
            if tracker.exceeded:
                status = "budget"
            elif v_code != 0:
                status, error_type, error_message = (
                    "failed",
                    "verify",
                    f"verify failed ({v_code}): {command}",
                )
    return _finish(
        job,
        tracker,
        sandbox_id,
        status,
        summary=summary,
        diff=diff,
        verify=verify,
        error_type=error_type,
        error_message=error_message,
    )


async def _require(
    client: SandboxClient,
    job: JobInput,
    sandbox_id: str,
    tracker: BudgetTracker,
    kind: str,
    command: str,
) -> JobResult | None:
    code, stdout, stderr = await _exec(client, sandbox_id, command)
    if code == 0:
        return None
    return _finish(
        job, tracker, sandbox_id, "failed", error_type=kind, error_message=_clip(stderr or stdout)
    )


def _interpret(
    code: int, stdout: str, stderr: str, tracker: BudgetTracker
) -> tuple[JobStatus, str, str | None, str | None]:
    if tracker.exceeded:
        return "budget", "", "budget", "soft cap reached; the crossing turn is included"
    failure = _clip(_jsonl_error(stdout) or stderr or stdout)
    if code == 124:
        return "timeout", "", "timeout", failure or "codex exceeded timeout_seconds"
    text = _agent_text(stdout)
    if text is None:
        if code != 0:
            return "failed", "", "codex", failure or f"codex exit {code}"
        # A clean exit with no answer is invalid output; keep stderr ahead of the JSONL stream.
        detail = _clip(stderr or stdout) or "codex returned no structured answer"
        return "invalid_output", "", "invalid_output", detail
    try:
        summary = CodexAnswer.model_validate_json(text).summary
    except ValidationError as exc:
        return "invalid_output", "", "invalid_output", _clip(str(exc))
    if code != 0:
        return "failed", summary, "codex", failure or f"codex exit {code}"
    return "ok", summary, None, None


def _jsonl_error(stdout: str) -> str | None:
    """Last `turn.failed` error.message or top-level `error` message in a JSONL stream."""
    found: str | None = None
    for line in stdout.splitlines():
        try:
            event = json_dict(json.loads(line))
        except json.JSONDecodeError:
            continue
        if event is None:
            continue
        kind = event.get("type")
        if kind == "turn.failed":
            payload = json_dict(event.get("error"))
        elif kind == "error":
            payload = event
        else:
            payload = None
        message = payload.get("message") if payload is not None else None
        if isinstance(message, str) and message:
            found = message
    return found


def _agent_text(stdout: str) -> str | None:
    found: str | None = None
    for line in stdout.splitlines():
        try:
            event = json_dict(json.loads(line))
        except json.JSONDecodeError:
            continue
        item = (
            json_dict(event.get("item"))
            if event and event.get("type") == "item.completed"
            else None
        )
        text = item.get("text") if item is not None else None
        if item is not None and item.get("type") == "agent_message" and isinstance(text, str):
            found = text
    return found


async def _exec(
    client: SandboxClient, sandbox_id: str, command: str, tracker: BudgetTracker | None = None
) -> tuple[int, str, str]:
    stdout: list[str] = []
    stderr: list[str] = []
    exit_code: int | None = None
    kill: asyncio.Task[None] | None = None
    async for event in client.exec(sandbox_id, command):
        if isinstance(event, SandboxExecOutput):
            (stdout if event.stream == "stdout" else stderr).append(event.data)
            if tracker is not None and event.stream == "stdout":
                tracker.feed(event.data)
                if tracker.exceeded and kill is None:
                    kill = asyncio.create_task(_pkill(client, sandbox_id))
        else:
            exit_code = event.exit_code
    if tracker is not None:
        tracker.flush()
        if tracker.exceeded and kill is None:
            kill = asyncio.create_task(_pkill(client, sandbox_id))
    if kill is not None:
        with contextlib.suppress(Exception):
            await kill
    if exit_code is None:
        raise RuntimeError(f"exec ended without an exit event: {command}")
    return exit_code, "".join(stdout), "".join(stderr)


async def _pkill(client: SandboxClient, sandbox_id: str) -> None:
    async for event in client.exec(sandbox_id, "pkill -TERM -f 'codex exec' || true"):
        if isinstance(event, SandboxExecExit):
            return


def _finish(
    job: JobInput,
    tracker: BudgetTracker,
    sandbox_id: str,
    status: JobStatus,
    *,
    summary: str = "",
    diff: str = "",
    verify: list[VerifyResult] | None = None,
    error_type: str | None = None,
    error_message: str | None = None,
) -> JobResult:
    seconds = round(tracker.elapsed(), 3)
    model = tracker.model_usd()
    box = sandbox_usd(job.plan, seconds)
    return JobResult(
        status=status,
        summary=summary,
        diff=diff,
        verify_results=verify or [],
        usage=tracker.usage,
        estimated_model_usd=model,
        estimated_sandbox_usd=box,
        estimated_total_usd=round(model + box, 6),
        sandbox_seconds=seconds,
        sandbox_id=sandbox_id,
        error_type=error_type,
        error_message=error_message,
    )


async def _cleanup(client: SandboxClient, sandbox_id: str | None) -> None:
    if sandbox_id is None:
        return
    try:
        await asyncio.wait_for(client.terminate(sandbox_id), timeout=15)
    except Exception as exc:
        print(_reconcile(sandbox_id, exc), file=sys.stderr)


def _reconcile(sandbox_id: str | None, exc: BaseException) -> str:
    target = sandbox_id or "<id>"
    return (
        f"Sandbox cleanup needs a manual check ({type(exc).__name__}: {exc}). "
        "Audit with `render sandboxes list` and terminate any orphan with "
        f"`render sandboxes stop {target} --confirm`."
    )


def _clip(text: str) -> str:
    return text if len(text) <= 8000 else text[:8000] + "\n…[truncated]"
