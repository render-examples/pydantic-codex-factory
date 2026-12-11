import json

import pytest
from pydantic import ValidationError

from app.schemas import CodexAnswer, JobInput, JobResult, codex_output_schema, strict_object_schema


def _walk(node: object) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    if not isinstance(node, dict):
        return found
    if node.get("type") == "object" or "properties" in node:
        found.append(node)
        properties = node.get("properties")
        if isinstance(properties, dict):
            for child in properties.values():
                found.extend(_walk(child))
    for key in ("$defs", "definitions", "items", "anyOf", "oneOf", "allOf"):
        child = node.get(key)
        if isinstance(child, dict):
            found.extend(_walk(child))
        elif isinstance(child, list):
            for item in child:
                found.extend(_walk(item))
    return found


def test_codex_schema_is_strict_and_round_trips() -> None:
    schema = codex_output_schema()
    objects = _walk(schema)
    assert objects
    for node in objects:
        assert node["additionalProperties"] is False
        properties = node.get("properties")
        assert isinstance(properties, dict)
        assert node["required"] == list(properties)
    answer = CodexAnswer.model_validate_json(json.dumps({"summary": "done"}))
    assert answer.summary == "done"


def test_strict_helper_covers_nested_objects() -> None:
    schema = strict_object_schema(
        {
            "type": "object",
            "properties": {
                "child": {"type": "object", "properties": {"n": {"type": "integer"}}},
            },
        }
    )
    child = schema["properties"]["child"]
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["child"]
    assert child["additionalProperties"] is False
    assert child["required"] == ["n"]


def test_job_input_defaults_and_bounds() -> None:
    job = JobInput(
        repo="https://example.com/repo.git",
        prompt="fix tests",
        max_usd=1,
        timeout_seconds=60,
        model="gpt-4.1-mini",
        plan="1c-2g",
    )
    assert job.ref == "main"
    assert job.verify_commands == []
    assert job.env is None
    with pytest.raises(ValidationError):
        JobInput(repo="r", prompt="p", max_usd=0, timeout_seconds=60, model="m", plan="1c-2g")
    with pytest.raises(ValidationError):
        JobInput(repo="r", prompt="p", max_usd=1, timeout_seconds=59, model="m", plan="1c-2g")


def test_job_result_rejects_unknown_status() -> None:
    with pytest.raises(ValidationError):
        JobResult.model_validate({"status": "durable"})
