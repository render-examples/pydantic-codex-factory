# pydantic-codex-factory

A lean example of running [OpenAI Codex](https://github.com/openai/codex) inside a [Render Sandbox](https://render.com/docs/sandboxes) from a Pydantic model and one Render Workflow task.

Render Workflows is **GA**. Render Sandboxes is **public beta**. This repo registers a **task**. Tasks do not save step results or resume; only flows do that.

The hosted-loop alternative, where OpenAI runs the agent and the sandbox only executes commands, is [OpenAI Agents API with Render Sandboxes](https://render.com/docs/sandboxes-openai-agents-api). For a multi-stage factory, see [pydantic-software-factory](https://github.com/render-examples/pydantic-software-factory).

## What it does

1. `dispatch.py` starts the `run_codex` task with an idempotency key, or `--direct` runs the sandbox in this process.
2. `sandbox_run.py` creates a sandbox, installs a pinned Codex CLI, clones your repo, and runs `codex exec --json --output-schema`.
3. Codex's final message is checked against a strict JSON Schema and re-validated with Pydantic.
4. The run records token usage, an estimated model cost, and an estimated sandbox cost, and kills Codex when the soft cap is crossed.
5. The sandbox is terminated on success, failure, and cancellation.

## Quickstart

You need Python 3.12, [uv](https://docs.astral.sh/uv/), a Render API key, the workspace id (it starts with `tea-`), and an OpenAI API key.

```bash
uv sync --frozen
cp .env.example .env
# fill RENDER_API_KEY, RENDER_WORKSPACE_ID, and OPENAI_API_KEY
set -a && source .env && set +a

uv run python dispatch.py --direct \
  --repo https://github.com/render-examples/pydantic-codex-factory \
  --prompt "Add a one-line README note and stop" \
  --verify "python -c 'print(1)'" \
  --max-usd 1 \
  --timeout-seconds 600 \
  --model gpt-4.1-mini \
  --plan 1c-2g
```

`--direct` does not deploy anything. It creates a real sandbox in your workspace.

To run it as a workflow, point a Blueprint at this repo (`render.yaml` is included) and dispatch:

```bash
uv run python dispatch.py \
  --repo https://github.com/render-examples/pydantic-codex-factory \
  --prompt "Add a one-line README note and stop" \
  --max-usd 1 \
  --nonce "$(date -u +%Y%m%dT%H%M%S)"
```

The task input is a one-element list: the `job` argument. An empty `--nonce` reuses the same idempotency key for the same repo, ref, and prompt. Render returns the original run for 24 hours (`start_task(..., idempotency_key=)`, SDK 1.2.0+). A new nonce starts a new run.

Cancel a run with `uv run python dispatch.py --cancel trn-...`.

`uv run python set_env.py srv-... LOG_LEVEL=debug` reads `GET /v1/services/{id}/env-vars`, merges keys, and `PUT`s the full list. That save does not deploy. Per-run config should be `JobInput.env` (sandbox env at create time), not a service env change.

## Cost and limits

Model prices in `budget.py` are list-price estimates (USD per 1,000,000 tokens). Override them with `MODEL_RATES_JSON` or the tracker's `rates` argument. Unknown models use the gpt-4.1 row.

Sandbox cost is **estimated** from elapsed wall-clock time times the documented rates: **$0.12 per CPU-hour** and **$0.019 per GB-hour**. There is no per-sandbox usage API yet. CPU is billed on active CPU, so this estimate assumes the plan's full CPU was busy the whole time. Memory is billed on provisioned GB. See [Limits and Pricing for Render Sandboxes](https://render.com/docs/sandboxes-limits).

The per-run cap is **soft by about one turn**. `codex exec --json` reports usage on `turn.completed`, after that turn is already billed. Pair it with an OpenAI project or organization spend cap and a Render sandbox-group concurrency cap.

Task retries are disabled. A retry would open another sandbox and spend again. The idempotency key only dedupes creation of the root run.

`timeout_seconds` is both the sandbox lifetime and bounded by the workflow task limit (60 seconds through 24 hours).

## Sandbox egress and image

The sandbox allow-list is `api.openai.com`, `github.com`, `registry.npmjs.org`, `pypi.org`, and `files.pythonhosted.org`. `chatgpt.com` is left out on purpose. Codex then logs a non-fatal warning when it cannot refresh its model catalog. API-key runs still call `api.openai.com`. `RENDER_API_KEY` is never passed in. `OPENAI_API_KEY` and `CODEX_API_KEY` (the same value) are.

`codex exec` is started with `--approve-for-me`, which already selects the `workspace-write` sandbox. Codex 0.177.1 rejects that mode when `--sandbox workspace-write` is also passed. Stdin is `/dev/null` so Codex does not wait on "Reading additional input from stdin...".

The default image must already provide `git`, `node`, and `npm`. Codex is installed as `@openai/codex@0.177.1` unless `CODEX_CLI_VERSION` is set. The allow-list does not include Debian package mirrors, so `apt-get` inside the sandbox will not work. Import an image that already has those tools if the default image does not.

If `create` fails ambiguously, the process prints:

```text
render sandboxes list
render sandboxes stop <id> --confirm
```

`stop --confirm` is the CLI command that terminates a sandbox. The SDK method is `terminate`.

## Checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```
