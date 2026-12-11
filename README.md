# pydantic-codex-factory

Run [OpenAI Codex](https://github.com/openai/codex) against a Git repo inside a [Render Sandbox](https://render.com/docs/sandboxes), and get back a Pydantic-validated result: a summary, the diff, verify-command output, and an estimated cost. Run it from your machine, or deploy it as one [Render Workflow](https://render.com/docs/workflows) task.

It covers the parts that are easy to get wrong: strict structured output, timeouts, a per-run spending cap, cancellation, always terminating the sandbox, and keeping credentials out of it.

Related examples:

- [OpenAI Agents API with Render Sandboxes](https://render.com/docs/sandboxes-openai-agents-api): OpenAI runs the agent loop, and the sandbox only executes commands.
- [pydantic-software-factory](https://github.com/render-examples/pydantic-software-factory): a multi-stage factory.

## How a run works

1. Clone the repo where `run_codex` runs: your machine with `--direct`, or the workflow task. The sandbox never talks to GitHub.
2. Create a sandbox in a dedicated sandbox group with an egress allow-list and no secrets in its env, then upload the checkout. The group's credential adds the OpenAI key to Codex's requests on the way out.
3. Install a pinned Codex CLI and run `codex exec --json --output-schema` with a timeout.
4. Track token usage from the event stream and stop Codex if the spending cap is crossed.
5. Validate Codex's final answer against a strict JSON Schema, then again with Pydantic.
6. Collect the diff, run your `--verify` commands, and terminate the sandbox, including after failures and cancellation.

A successful run prints a `JobResult`:

```json
{
  "status": "ok",
  "summary": "One-line README note added to README.md.",
  "diff": "diff --git a/README.md b/README.md\n...",
  "verify_results": [{ "command": "python -c 'print(1)'", "exit_code": 0, "output": "1\n" }],
  "usage": { "input_tokens": 16389, "cached_input_tokens": 8064, "output_tokens": 97 },
  "estimated_model_usd": 0.004292,
  "estimated_sandbox_usd": 0.000981,
  "estimated_total_usd": 0.005273,
  "sandbox_seconds": 22.354,
  "sandbox_id": "sbx-...",
  "error_type": null,
  "error_message": null
}
```

The result never pushes anything. Review the diff, then apply it or open a PR yourself.

| `status` | Meaning |
| --- | --- |
| `ok` | Codex answered, the answer validated, and every verify command exited 0. |
| `timeout` | Codex ran past `--timeout-seconds`. |
| `budget` | The spending cap was crossed, and Codex was stopped. |
| `invalid_output` | Codex's final answer did not match the schema. |
| `cancelled` | The run was canceled. |
| `failed` | Clone, setup, Codex, or a verify command failed. `error_type` says which. |

## Run it locally

You need Python 3.12, [uv](https://docs.astral.sh/uv/), `git`, a Render API key, your Render workspace ID (it starts with `tea-`), and an OpenAI API key.

```bash
uv sync --frozen
cp .env.example .env   # fill RENDER_API_KEY, RENDER_WORKSPACE_ID, OPENAI_API_KEY
set -a && source .env && set +a

# One time: create the sandbox group that holds the OpenAI key. Add the printed
# SANDBOX_GROUP_ID to .env. Needs a workspace admin.
uv run python -m app.setup_group --concurrency-limit 2

uv run python -m app.dispatch --direct \
  --repo https://github.com/render-examples/pydantic-codex-factory \
  --prompt "Add a one-line README note and stop" \
  --verify "python -c 'print(1)'" \
  --max-usd 1 \
  --timeout-seconds 600 \
  --model gpt-4.1-mini \
  --plan 1c-2g
```

`--direct` runs everything from your machine. It deploys nothing, but it does create a real, billed sandbox in your workspace.

Other flags: `--ref` picks a branch or tag (default `main`), `--verify` and `--env KEY=VALUE` can be repeated, and `--env` is for non-secret config that is set in the sandbox.

## Deploy as a workflow

Create the workflow from `render.yaml` (Dashboard: **New > Blueprint**), or with the CLI:

```bash
render workflows create --confirm \
  --name pydantic-codex-factory \
  --repo https://github.com/<you>/pydantic-codex-factory \
  --branch main --region oregon --runtime python \
  --build-command "uv sync --frozen" \
  --run-command "uv run python -m app.tasks" \
  --env-file .env
```

The workflow needs `RENDER_API_KEY`, `RENDER_WORKSPACE_ID`, and `SANDBOX_GROUP_ID`, plus `GITHUB_TOKEN` for private repos. It does not need `OPENAI_API_KEY`, which is stored only as the sandbox group's credential. Then start a run from your machine and wait for the result:

```bash
uv run python -m app.dispatch \
  --repo https://github.com/render-examples/pydantic-codex-factory \
  --prompt "Add a one-line README note and stop" \
  --max-usd 1 \
  --nonce "$(date -u +%Y%m%dT%H%M%S)"
```

- **Idempotency.** Each run is started with an idempotency key built from the repo, ref, prompt, and `--nonce`. Render returns the original run for the same key for 24 hours, so a retried dispatch does not start a second billed sandbox. Change `--nonce` to start a new run.
- **Cancel** with `uv run python -m app.dispatch --cancel trn-...`. The sandbox is still terminated.
- **Task slug.** The default is `pydantic-codex-factory/run_codex`. Override it with `--task-slug` or `TASK_SLUG`.
- **Not a flow.** `run_codex` is a single task with retries off. It does not save step results or resume after an interruption, and a retry would open and pay for another sandbox.

To change workflow env vars without triggering a deploy:

```bash
uv run python -m app.set_env wfl-... LOG_LEVEL=debug
```

It works with a workflow ID or a service ID (`srv-...`). It reads the current list, merges your keys, and writes the full list back, so existing keys are kept. For per-run settings, use `--env` instead.

## Brokered OpenAI key

The sandbox never holds the OpenAI key. `app/setup_group.py` creates a sandbox group with a [credential](https://render.com/docs/sandboxes) for `api.openai.com` (`/v1/**`). When a sandbox in that group calls OpenAI, Render sets `Authorization: Bearer <key>` on the request. Codex refuses to start without a key, so its env has the placeholder `brokered-by-render`, which Render overwrites.

So a prompt-injected or misbehaving Codex has no key to copy out. Re-run `setup_group` to rotate the key. Use a group of its own: every sandbox in it that calls OpenAI is billed to this key, and the group's `--concurrency-limit` caps how many sandboxes run at once.

## Private repos

Set `GITHUB_TOKEN` (in `.env`, or on the workflow) to a fine-grained token with read-only **Contents** access to the repo. It is used only for the clone and is sent as an HTTP header through `GIT_CONFIG_*` env vars. It never appears in the clone URL, the process arguments, the uploaded `.git/config`, or the sandbox.

Do not put a token in `--repo`. Git saves URL credentials in `.git/config`, and that file is uploaded.

## Cost and spending limits

Every result reports `estimated_model_usd`, `estimated_sandbox_usd`, and `estimated_total_usd`.

- **Model cost** uses list prices in `app/budget.py` (USD per 1M tokens). Override them with `MODEL_RATES_JSON`. Unknown models are priced as `gpt-4.1`.
- **Sandbox cost** is wall-clock time multiplied by [$0.12 per CPU-hour and $0.019 per GB-hour](https://render.com/docs/sandboxes-limits). There is no per-sandbox usage API yet, and this assumes the full CPU was busy, so treat it as an upper estimate.
- **`--max-usd` is a soft cap.** Codex reports usage at the end of each turn, after that turn is billed, so a run can go over by about one turn. For a hard limit, also set an OpenAI project spend cap, and cap concurrent sandboxes with `setup_group --concurrency-limit`.

`--timeout-seconds` sets both the sandbox lifetime and the Codex timeout (60 seconds to 24 hours).

## Sandbox security

- **Secrets.** The sandbox gets only your `--env` values and a placeholder OpenAI key. `RENDER_API_KEY`, `GITHUB_TOKEN`, and `OPENAI_API_KEY` stay outside, and a job that tries to pass any of them is refused.
- **Egress.** Only `api.openai.com`, `registry.npmjs.org`, `pypi.org`, and `files.pythonhosted.org` are allowed. `chatgpt.com` is left out on purpose, so Codex logs a harmless warning about refreshing its model catalog.
- **Image.** The default image must provide `git`, `node`, and `npm`. There is no egress to Debian mirrors, so `apt-get` will not work. Import a custom image if you need more tools.
- **Codex.** `@openai/codex@0.177.1` is installed unless `CODEX_CLI_VERSION` is set. It runs with `--approve-for-me`, which selects the `workspace-write` sandbox. Don't also pass `--sandbox`, because 0.177.1 rejects the combination.

## Troubleshooting

- **A sandbox may be left behind.** If `create` times out or hits a server error, the sandbox may still exist. The run prints how to check: `render sandboxes list`, then `render sandboxes stop <id> --confirm`.
- **`failed` with `error_type: clone`.** The repo or ref doesn't exist, or a private repo needs `GITHUB_TOKEN`. No sandbox is created in this case.
- **Quota or billing errors** from OpenAI come back as `failed` with `error_type: codex` and OpenAI's message.
- **`401` from OpenAI.** The sandbox isn't in the brokered group, or the credential holds an old key. Check `SANDBOX_GROUP_ID` and re-run `setup_group`.

## Project layout

| File | Job |
| --- | --- |
| `app/schemas.py` | `JobInput`, `JobResult`, and the strict JSON Schema for Codex's answer |
| `app/budget.py` | Token and sandbox cost estimates, and the soft cap |
| `app/sandbox_run.py` | Clone, sandbox lifecycle, Codex run, and cleanup |
| `app/tasks.py` | The `run_codex` Workflow task |
| `app/dispatch.py` | CLI to start, wait for, cancel, or `--direct` run a job |
| `app/set_env.py` | Save service env vars without a deploy |
| `app/setup_group.py` | One-time sandbox group with the brokered OpenAI key |

Tests use a fake sandbox client and never create real sandboxes:

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```
