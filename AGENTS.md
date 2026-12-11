# Agents

This is a small example, not a platform. Keep the seven core modules under
`app/` (`schemas.py`, `budget.py`, `sandbox_run.py`, `tasks.py`, `dispatch.py`,
`set_env.py`, `setup_group.py`) lean: one job each.

Render Workflows is GA. Render Sandboxes is public beta. Do not describe
Workflow tasks as durable. Only flows save step results and resume.

No secret goes in sandbox env: not `RENDER_API_KEY`, `GITHUB_TOKEN`, or
`OPENAI_API_KEY`. The OpenAI key is a sandbox group credential that Render
injects on egress; the sandbox gets a placeholder plus non-secret
`JobInput.env`. Clone on the caller's side and upload with `copy_to`; the
sandbox does not reach GitHub.

```bash
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run pyright
uv run pytest
```

Inspect the installed `render` package before changing sandbox or workflow
calls. Method names in this repo were checked against `render` 1.14.0.
