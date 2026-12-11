# Agents

This is a small example, not a platform. Keep the six core modules under `app/`
(`schemas.py`, `budget.py`, `sandbox_run.py`, `tasks.py`, `dispatch.py`,
`set_env.py`) lean: one job each.

Render Workflows is GA. Render Sandboxes is public beta. Do not describe
Workflow tasks as durable. Only flows save step results and resume.

Never put `RENDER_API_KEY` or `GITHUB_TOKEN` in sandbox env. Pass
`OPENAI_API_KEY` only, plus non-secret `JobInput.env`. Clone on the caller's
side and upload with `copy_to`; the sandbox does not reach GitHub.

```bash
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```

Inspect the installed `render` package before changing sandbox or workflow
calls. Method names in this repo were checked against `render` 1.14.0.
