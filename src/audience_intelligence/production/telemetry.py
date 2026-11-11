from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, Iterable, List, Mapping


def summarize_model_telemetry(
    calls: Iterable[Mapping[str, Any]], comments_processed: int, primary_count: int,
    high_richness_primary_count: int,
) -> Dict[str, Any]:
    rows = list(calls)
    totals: Dict[str, Any] = defaultdict(float)
    for row in rows:
        for field in (
            "input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens",
            "provider_reported_cost_usd", "estimated_cost_usd", "wall_clock_seconds",
        ):
            value = row.get(field)
            if value not in (None, ""):
                totals[field] += float(value)
        # A telemetry row represents one logical operation, but that operation
        # may contain multiple provider attempts. Preserve the actual count when
        # exposed instead of treating every row as exactly one API call.
        totals["api_call_count"] += int(row.get("api_call_count", 1) or 0)
    cost = totals["provider_reported_cost_usd"] or totals["estimated_cost_usd"]
    return {
        "logical_operation_count": len(rows),
        "api_call_count": int(totals["api_call_count"]),
        "input_tokens": int(totals["input_tokens"]),
        "cached_input_tokens": int(totals["cached_input_tokens"]),
        "output_tokens": int(totals["output_tokens"]),
        "reasoning_tokens": int(totals["reasoning_tokens"]),
        "provider_reported_cost_usd": round(totals["provider_reported_cost_usd"], 8),
        "estimated_cost_usd": round(totals["estimated_cost_usd"], 8),
        "wall_clock_seconds": round(totals["wall_clock_seconds"], 6),
        "comments_processed": comments_processed,
        "cost_per_substantive_comment": _ratio(cost, comments_processed),
        "cost_per_primary": _ratio(cost, primary_count),
        "cost_per_high_richness_primary": _ratio(cost, high_richness_primary_count),
    }


def _ratio(numerator: float, denominator: int) -> float | None:
    return round(numerator / denominator, 8) if denominator else None
