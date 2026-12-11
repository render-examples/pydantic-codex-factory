"""Token and sandbox cost estimates, and a soft per-run cap.

The cap is soft by about one Codex turn: usage arrives on `turn.completed`,
after that turn is billed. Pair it with an OpenAI spend cap and a sandbox-group
concurrency cap. Sandbox USD is wall-clock seconds times $0.12/CPU-hour and
$0.019/GB-hour (https://render.com/docs/sandboxes-limits). There is no
per-sandbox usage API. CPU is billed on active CPU, so full-plan CPU for the
whole interval is an upper estimate. Memory is provisioned GB.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, cast

from app.schemas import UsageSummary, json_dict

# $0.12/CPU-hour, $0.019/GB-hour. Plans are `{cpu}c-{gb}g` (or `mb`).
CPU_USD_PER_HOUR = 0.12
GB_USD_PER_HOUR = 0.019
# List price USD per 1M tokens: (input, cached input, output). Cached tokens are
# not also billed as input. Unknown models use gpt-4.1. Override via rates= or MODEL_RATES_JSON.
DEFAULT_RATES: dict[str, tuple[float, float, float]] = {
    "gpt-4.1": (2.0, 0.50, 8.0),
    "gpt-4.1-mini": (0.40, 0.10, 1.60),
    "gpt-4.1-nano": (0.10, 0.025, 0.40),
    "gpt-4o": (2.50, 1.25, 10.0),
    "gpt-4o-mini": (0.15, 0.075, 0.60),
    "o4-mini": (1.10, 0.275, 4.40),
}
_FALLBACK_RATE = DEFAULT_RATES["gpt-4.1"]
_PLAN_RE = re.compile(r"^(?P<cpu>\d+(?:\.\d+)?)c-(?P<mem>\d+(?:\.\d+)?)(?P<unit>g|mb)$")


def load_rates(
    override: dict[str, tuple[float, float, float]] | None = None,
) -> dict[str, tuple[float, float, float]]:
    rates = dict(DEFAULT_RATES)
    raw = os.environ.get("MODEL_RATES_JSON")
    if raw:
        parsed = json_dict(json.loads(raw))
        if parsed is not None:
            for model, triple in parsed.items():
                values = cast(list[Any], triple) if isinstance(triple, list) else []
                if len(values) == 3:
                    rates[str(model)] = (float(values[0]), float(values[1]), float(values[2]))
    if override:
        rates.update(override)
    return rates


def plan_resources(plan: str) -> tuple[float, float]:
    match = _PLAN_RE.fullmatch(plan)
    if match is None:
        raise ValueError(f"unknown sandbox plan {plan!r}")
    memory = float(match.group("mem"))
    if match.group("unit") == "mb":
        memory /= 1024.0
    return float(match.group("cpu")), memory


def sandbox_usd(plan: str, seconds: float) -> float:
    cpu, memory_gb = plan_resources(plan)
    hours = max(seconds, 0.0) / 3600.0
    return round((cpu * hours * CPU_USD_PER_HOUR) + (memory_gb * hours * GB_USD_PER_HOUR), 6)


class BudgetTracker:
    """Accumulates `turn.completed` usage and flags when the soft cap is crossed."""

    def __init__(
        self,
        max_usd: float,
        plan: str,
        *,
        model: str,
        rates: dict[str, tuple[float, float, float]] | None = None,
    ) -> None:
        self.max_usd = max_usd
        self.plan = plan
        self.model = model
        self.usage = UsageSummary()
        self.exceeded = False
        self._rates = rates if rates is not None else load_rates()
        self._buffer = ""
        self._started = time.monotonic()

    def elapsed(self) -> float:
        return time.monotonic() - self._started

    def feed(self, chunk: str) -> None:
        self._buffer += chunk
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self.observe_line(line)
        self._refresh()

    def flush(self) -> None:
        if self._buffer.strip():
            self.observe_line(self._buffer)
        self._buffer = ""

    def observe_line(self, line: str) -> None:
        try:
            event = json_dict(json.loads(line))
        except json.JSONDecodeError:
            return
        if event is None or event.get("type") != "turn.completed":
            return
        usage = json_dict(event.get("usage"))
        if usage is not None:
            self._add_usage(usage)
        self._refresh()

    def model_usd(self) -> float:
        rate = self._rates.get(self.model, _FALLBACK_RATE)
        fresh = max(self.usage.input_tokens - self.usage.cached_input_tokens, 0)
        cost = fresh * rate[0]
        cost += self.usage.cached_input_tokens * rate[1]
        cost += self.usage.output_tokens * rate[2]
        return round(cost / 1_000_000, 6)

    def total_usd(self, seconds: float) -> float:
        return round(self.model_usd() + sandbox_usd(self.plan, seconds), 6)

    def _add_usage(self, usage: dict[str, Any]) -> None:
        self.usage.input_tokens += _tokens(usage, "input_tokens")
        self.usage.cached_input_tokens += _tokens(usage, "cached_input_tokens")
        # reasoning_output_tokens is billed like output and is folded in so the
        # summary still prices the turn.
        self.usage.output_tokens += _tokens(usage, "output_tokens") + _tokens(
            usage, "reasoning_output_tokens"
        )

    def _refresh(self) -> None:
        # Model usage lands at turn completion, so the crossing turn is already
        # paid for. Sandbox time is included on every check.
        if self.total_usd(self.elapsed()) >= self.max_usd:
            self.exceeded = True


def _tokens(usage: dict[str, Any], name: str) -> int:
    value = usage.get(name, 0)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return int(value)
