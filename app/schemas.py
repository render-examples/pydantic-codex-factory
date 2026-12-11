"""Job models, plus the strict JSON Schema passed to Codex `--output-schema`."""

from __future__ import annotations

from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

JobStatus = Literal["ok", "timeout", "budget", "invalid_output", "cancelled", "failed"]


class JobInput(BaseModel):
    """One Codex run. `env` is non-secret config applied to the sandbox at create time."""

    model_config = ConfigDict(extra="forbid")

    repo: str
    ref: str = "main"
    prompt: str
    verify_commands: list[str] = []
    max_usd: float = Field(gt=0)
    # Sandbox lifetime and workflow task bound. Sandboxes reject 1..59; tasks cap at 24h.
    timeout_seconds: int = Field(ge=60, le=86_400)
    model: str
    plan: str
    env: dict[str, str] | None = None


class VerifyResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: str
    exit_code: int
    output: str


class UsageSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0


class JobResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: JobStatus
    summary: str = ""
    diff: str = ""
    verify_results: list[VerifyResult] = []
    usage: UsageSummary = Field(default_factory=UsageSummary)
    estimated_model_usd: float = 0.0
    estimated_sandbox_usd: float = 0.0
    estimated_total_usd: float = 0.0
    sandbox_seconds: float = 0.0
    sandbox_id: str | None = None
    error_type: str | None = None
    error_message: str | None = None


class CodexAnswer(BaseModel):
    """What Codex must emit. Cost, diff, and verify output are measured outside the model."""

    model_config = ConfigDict(extra="forbid")

    summary: str


def codex_output_schema() -> dict[str, Any]:
    """Strict JSON Schema for `codex exec --output-schema`."""
    schema = CodexAnswer.model_json_schema()
    strict_object_schema(schema)
    return schema


def strict_object_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Set `additionalProperties: false` and require every property on each object.

    OpenAI strict structured outputs reject schemas that omit either constraint.
    """
    _strict(schema)
    return schema


def json_dict(value: object) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return cast(dict[str, Any], value)
    return None


def _strict(node: object) -> None:
    current = json_dict(node)
    if current is None:
        return
    properties = json_dict(current.get("properties")) or {}
    if current.get("type") == "object" or "properties" in current:
        current["additionalProperties"] = False
        current["required"] = list(properties)
        for child in properties.values():
            _strict(child)
    for key in ("$defs", "definitions"):
        defs = json_dict(current.get(key))
        if defs is not None:
            for child in defs.values():
                _strict(child)
    _strict(current.get("items"))
    for key in ("anyOf", "oneOf", "allOf"):
        options = current.get(key)
        if isinstance(options, list):
            for child in cast(list[Any], options):
                _strict(child)
