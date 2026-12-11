import json
import time

import pytest

from app.budget import BudgetTracker, plan_resources, sandbox_usd


def _line(**usage: int) -> str:
    return json.dumps({"type": "turn.completed", "usage": usage})


def test_sandbox_rates_match_documented_plans() -> None:
    # 1 CPU-hour * $0.12 + 2 GB-hour * $0.019.
    assert sandbox_usd("1c-2g", 3600) == 0.158
    assert sandbox_usd("2c-4g", 3600) == 0.316
    assert sandbox_usd("8c-16g", 1800) == 0.632
    assert plan_resources("16c-32g") == (16.0, 32.0)
    assert plan_resources("1c-512mb") == (1.0, 0.5)
    with pytest.raises(ValueError):
        plan_resources("starter")


def test_jsonl_usage_does_not_double_count_cache_and_folds_reasoning() -> None:
    tracker = BudgetTracker(10, "1c-2g", model="gpt-4.1")
    tracker.observe_line("not json")
    tracker.observe_line(json.dumps({"type": "item.completed", "usage": {"input_tokens": 9}}))
    tracker.observe_line(
        _line(
            input_tokens=1_000, cached_input_tokens=800, output_tokens=10, reasoning_output_tokens=5
        )
    )
    payload = _line(input_tokens=100, cached_input_tokens=0, output_tokens=0) + "\n"
    tracker.feed(payload[:8])
    tracker.feed(payload[8:])
    assert tracker.usage.input_tokens == 1_100
    assert tracker.usage.cached_input_tokens == 800
    assert tracker.usage.output_tokens == 15
    # fresh 200 * $2 + cached 800 * $0.50 + output 15 * $8, plus fresh 100 * $2, per 1M.
    assert tracker.model_usd() == pytest.approx(0.00112)


def test_soft_cap_flags_on_the_turn_that_crosses_it() -> None:
    tracker = BudgetTracker(0.001, "1c-2g", model="gpt-4.1-mini")
    tracker.observe_line(_line(input_tokens=10, cached_input_tokens=0, output_tokens=10))
    assert tracker.exceeded is False
    tracker.observe_line(_line(input_tokens=0, cached_input_tokens=0, output_tokens=1_000))
    assert tracker.exceeded is True
    assert tracker.usage.output_tokens == 1_010


def test_sandbox_time_alone_can_cross_the_cap() -> None:
    tracker = BudgetTracker(0.01, "1c-2g", model="gpt-4.1")
    tracker._started = time.monotonic() - 3600
    tracker.feed("")
    assert tracker.exceeded is True
    assert tracker.total_usd(3600) == pytest.approx(0.158)


def test_rate_override() -> None:
    tracker = BudgetTracker(
        1,
        "1c-2g",
        model="custom",
        rates={"custom": (1.0, 0.0, 0.0)},
    )
    tracker.observe_line(_line(input_tokens=2_000_000, cached_input_tokens=0, output_tokens=0))
    assert tracker.model_usd() == 2.0
