from __future__ import annotations

from collections import Counter
import csv
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping

from audience_intelligence.production.telemetry import summarize_model_telemetry

from .timing import latency_summary


def read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def arm_comparison(arm_dir: Path, requested_depth: int) -> Dict[str, Any]:
    status = read_json(arm_dir / "benchmark_arm_status.json", {})
    manifest = read_json(arm_dir / "benchmark_arm_manifest.json", {})
    metrics = read_json(arm_dir / "corpus_metrics.json", {})
    provider_payload = read_json(arm_dir / "benchmark_provider_telemetry.json", {})
    provider_calls = list(provider_payload.get("calls", []))
    youtube_payload = read_json(arm_dir / "benchmark_youtube_telemetry.json", {})
    timing = read_json(arm_dir / "benchmark_timing.json", {})
    if not timing:
        events = read_json(arm_dir / "benchmark_timing_events.json", {}).get("events", [])
        timing = timing_from_events(events, float(status.get("elapsed_seconds", 0.0) or 0.0))
    analyzed = int(metrics.get("actual_substantive_analyzed", status.get("completed_substantive_depth", 0)) or 0)
    primary = int(metrics.get("primary_count", status.get("primary_count", 0)) or 0)
    high_primary = int(metrics.get("high_richness_primary_count", 0) or 0)
    model_summary = summarize_model_telemetry(provider_calls, analyzed, primary, high_primary)
    spend = float(
        provider_payload.get(
            "estimated_spend_usd",
            read_json(arm_dir / "checkpoints" / "model_spend.json", {}).get("model_spend_usd", 0.0),
        ) or 0.0
    )
    elapsed = float(status.get("elapsed_seconds", timing.get("elapsed_seconds", 0.0)) or 0.0)
    minutes = elapsed / 60 if elapsed > 0 else 0.0
    reliability = {
        "successful_model_operations": sum(not row.get("failed", False) for row in provider_calls),
        "actual_api_calls_including_retries": model_summary["api_call_count"],
        "logical_model_operations": model_summary["logical_operation_count"],
        "retries": sum(int(row.get("retries", 0) or 0) for row in provider_calls),
        "retry_backoff_seconds": round(sum(float(row.get("retry_backoff_seconds", 0.0) or 0.0) for row in provider_calls), 9),
        "timeouts": sum(int(row.get("timeouts", 0) or 0) for row in provider_calls),
        "malformed_responses": sum(int(row.get("malformed_responses", 0) or 0) for row in provider_calls),
        "rate_limits": sum(int(row.get("rate_limits", 0) or 0) for row in provider_calls),
        "provider_errors": sum(int(row.get("provider_errors", 0) or 0) for row in provider_calls),
        "youtube_retries": int(youtube_payload.get("retry_count", 0) or 0),
        "youtube_errors": len(youtube_payload.get("failures", [])),
        "youtube_api_calls_including_retries": sum(
            int(row.get("api_call_count", 1) or 0)
            for row in youtube_payload.get("calls", [])
            if row.get("stage") not in {"discovery_summary"}
        ),
        "youtube_retry_backoff_seconds": round(sum(
            float(row.get("retry_backoff_seconds", 0.0) or 0.0)
            for row in youtube_payload.get("calls", [])
        ), 9),
        "checkpoint_resume_count": int(status.get("checkpoint_resume_count", 0) or 0),
    }
    corpus_extra = _corpus_extra(arm_dir)
    return {
        "arm_id": status.get("arm_id", arm_dir.name),
        "provider": status.get("assigned_provider", ""),
        "model": status.get("assigned_model", ""),
        "operating_profile": status.get("operating_profile", manifest.get("operating_profile")),
        "status": status.get("status", "DNF_SYSTEM_FAILURE"),
        "dnf_reason": status.get("reason", ""),
        "launch_offset_seconds": status.get("launch_offset_seconds"),
        "production_fingerprint": status.get("production_fingerprint", ""),
        "quality_corpus": {
            **metrics,
            **corpus_extra,
            "actual_substantive_analyzed": analyzed,
            "primary_count": primary,
            "high_richness_primary_count": high_primary,
            "completion_percent": round(analyzed / requested_depth * 100, 4) if requested_depth else 0.0,
        },
        "speed": {
            "started_at": timing.get("started_at", status.get("worker_started_at", manifest.get("worker_started_at"))),
            "finished_at": status.get("finished_at"),
            "total_wall_clock_seconds": round(elapsed, 9),
            "model_wait": timing.get("model_wait", latency_summary([])),
            "youtube_wait": timing.get("youtube_wait", latency_summary([])),
            "stage_wall_clock_seconds": timing.get("stage_wall_clock_seconds", {}),
            "model_stage_wait_seconds": timing.get("model_stage_wait_seconds", {}),
            "youtube_stage_wait_seconds": timing.get("youtube_stage_wait_seconds", {}),
            "retry_backoff_seconds": reliability["retry_backoff_seconds"],
            "youtube_retry_backoff_seconds": reliability["youtube_retry_backoff_seconds"],
            "substantive_comments_per_minute": round(analyzed / minutes, 6) if minutes else None,
            "primary_per_minute": round(primary / minutes, 6) if minutes else None,
            "high_richness_primary_per_minute": round(high_primary / minutes, 6) if minutes else None,
            "milestones": timing.get("milestones", {}),
        },
        "reliability": reliability,
        "cost": {
            **model_summary,
            "cumulative_model_spend_usd": round(spend, 8),
            "cost_per_substantive_comment": _ratio(spend, analyzed),
            "cost_per_primary": _ratio(spend, primary),
            "cost_per_high_richness_primary": _ratio(spend, high_primary),
        },
    }


def timing_from_events(events: Iterable[Mapping[str, Any]], elapsed: float) -> Dict[str, Any]:
    rows = list(events)
    stage: Dict[str, float] = {}
    for row in rows:
        if row.get("kind") == "stage":
            name = str(row.get("name", ""))
            stage[name] = stage.get(name, 0.0) + float(row.get("duration_seconds", 0.0) or 0.0)
    return {
        "elapsed_seconds": elapsed,
        "stage_wall_clock_seconds": stage,
        "model_stage_wait_seconds": {},
        "youtube_stage_wait_seconds": {},
        "model_wait": latency_summary([float(row.get("duration_seconds", 0.0)) for row in rows if row.get("kind") == "model"]),
        "youtube_wait": latency_summary([float(row.get("duration_seconds", 0.0)) for row in rows if row.get("kind") == "youtube"]),
        "milestones": {},
    }


def _corpus_extra(arm_dir: Path) -> Dict[str, Any]:
    rounds = sorted((arm_dir / "checkpoints").glob("round_*.json"))
    latest = read_json(rounds[-1], {}) if rounds else {}
    retained = list(latest.get("rounds", []))
    breadth = sum(int(row.get("substantive_comments_retained", 0) or 0) for row in retained if row.get("phase") == "BREADTH")
    adaptive = sum(int(row.get("substantive_comments_retained", 0) or 0) for row in retained if row.get("phase") == "ADAPTIVE_TOP_UP")
    basis: Counter[str] = Counter()
    if (arm_dir / "comments_analyzed.csv").is_file():
        with (arm_dir / "comments_analyzed.csv").open(encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                basis[str(row.get("evidence_basis", ""))] += 1
    return {
        "breadth_substantive_comments": breadth,
        "adaptive_substantive_comments": adaptive,
        "adaptive_rounds": sum(row.get("phase") == "ADAPTIVE_TOP_UP" for row in retained),
        "evidence_basis_distribution": dict(basis),
    }


def _ratio(value: float, count: int) -> float | None:
    return round(value / count, 8) if count else None
