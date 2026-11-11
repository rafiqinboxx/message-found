from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
import multiprocessing
import os
from pathlib import Path
import time
from typing import Any, Dict, Mapping, Optional

from audience_intelligence.output import write_csv, write_json

from .blind import create_blind_packages
from .config import ArmConfig, BenchmarkConfig
from .fingerprint import production_fingerprint
from .providers import provider_inventory, validate_live_integration
from .reporting import arm_comparison, read_json, timing_from_events
from .status import (
    DNF_SYSTEM_FAILURE, DNF_TIMEOUT_OR_STALL, FINAL_STATUSES, STOPPED_BY_OPERATOR,
)
from .worker import run_arm_worker


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


COMPARISON_COLUMNS = [
    "arm_id", "provider", "model", "operating_profile_id", "status", "dnf_reason",
    "substantive_comments", "primary_count", "primary_yield_percent",
    "high_richness_primary_count", "sources_with_analyzed_comments",
    "largest_analyzed_video_concentration_percent", "total_wall_clock_seconds",
    "model_wait_seconds", "youtube_wait_seconds", "retry_backoff_seconds",
    "actual_api_calls_including_retries", "retries", "total_model_spend_usd",
    "comments_per_minute", "primary_per_minute",
]


class BenchmarkOrchestrator:
    def __init__(
        self,
        config: BenchmarkConfig,
        repository_root: Path,
        *,
        mode: str = "fixture",
        live_confirmed: bool = False,
        production_fixture_path: str = "tests/fixtures/production_funnel.json",
        benchmark_fixture_path: str = "tests/fixtures/four_provider_benchmark.json",
        process_start_method: Optional[str] = None,
    ) -> None:
        if mode == "live" and not live_confirmed:
            raise ValueError("live benchmark requires explicit benchmark confirmation")
        config.validate(mode=mode)
        if mode == "live":
            for arm in config.enabled_arms():
                validate_live_integration(arm)
        self.config = config
        self.root = repository_root.resolve()
        self.mode = mode
        self.production_fixture_path = production_fixture_path
        self.benchmark_fixture_path = benchmark_fixture_path
        self.process_start_method = process_start_method or (
            "spawn" if "spawn" in multiprocessing.get_all_start_methods()
            else multiprocessing.get_all_start_methods()[0]
        )

    def run(self) -> Dict[str, Any]:
        benchmark_started = time.monotonic()
        benchmark_started_at = utc_now()
        output_dir = (self.root / self.config.benchmark_output_dir).resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        production_package = self.root / "src" / "audience_intelligence" / "production"
        fingerprint = production_fingerprint(
            production_package, self.root / self.config.production_config_path
        )
        write_json(output_dir / "benchmark_manifest.json", {
            "benchmark_id": self.config.benchmark_id,
            "started_at": benchmark_started_at,
            "mode": self.mode,
            "config": self.config.as_dict(),
            "production_fingerprint": fingerprint,
            "provider_inventory": provider_inventory(),
            "multiprocessing_start_method": self.process_start_method,
            "winner_declared": False,
            "operating_profiles": {
                arm.arm_id: arm.operating_profile for arm in self.config.enabled_arms()
            },
            "cross_provider_fallback": False,
        })

        context = multiprocessing.get_context(self.process_start_method)
        workers: Dict[str, Dict[str, Any]] = {}
        for arm in self.config.enabled_arms():
            arm_dir = output_dir / f"arm_{arm.arm_id}"
            launch_offset = time.monotonic() - benchmark_started
            payload = {
                "repository_root": str(self.root),
                "benchmark_config": self.config.as_dict(),
                "arm_config": arm.__dict__,
                "arm_output_dir": str(arm_dir),
                "mode": self.mode,
                "production_fixture_path": self.production_fixture_path,
                "benchmark_fixture_path": self.benchmark_fixture_path,
                "production_fingerprint": fingerprint,
                "launch_offset_seconds": round(launch_offset, 9),
                "launch_timestamp": utc_now(),
            }
            process = context.Process(
                target=run_arm_worker,
                args=(payload,),
                name=f"benchmark-{arm.arm_id}",
            )
            process.start()
            workers[arm.arm_id] = {
                "arm": arm,
                "process": process,
                "arm_dir": arm_dir,
                "launched_monotonic": time.monotonic(),
                "launch_offset_seconds": round(launch_offset, 9),
                "last_progress_monotonic": time.monotonic(),
                "latest_mtime": 0.0,
            }

        try:
            while any(row["process"].is_alive() for row in workers.values()):
                now = time.monotonic()
                for row in workers.values():
                    process = row["process"]
                    if not process.is_alive():
                        continue
                    latest = _latest_mtime(row["arm_dir"])
                    if latest > row["latest_mtime"]:
                        row["latest_mtime"] = latest
                        row["last_progress_monotonic"] = now
                    stall = row["arm"].stall_timeout_seconds
                    if stall is not None and now - row["last_progress_monotonic"] > stall:
                        process.terminate()
                        process.join(timeout=1.0)
                        self._mark_terminated(
                            row, fingerprint, DNF_TIMEOUT_OR_STALL,
                            f"no filesystem progress for configured {stall}s watchdog",
                        )
                time.sleep(self.config.poll_interval_seconds)
        except KeyboardInterrupt:
            for row in workers.values():
                if row["process"].is_alive():
                    row["process"].terminate()
                    row["process"].join(timeout=1.0)
                    self._mark_terminated(
                        row, fingerprint, STOPPED_BY_OPERATOR,
                        "benchmark interrupted by operator",
                    )

        for row in workers.values():
            row["process"].join(timeout=1.0)
            status_path = row["arm_dir"] / "benchmark_arm_status.json"
            status = read_json(status_path, {})
            if status.get("status") not in FINAL_STATUSES:
                write_json(status_path, {
                    "arm_id": row["arm"].arm_id,
                    "assigned_provider": row["arm"].provider_id,
                    "assigned_model": row["arm"].model_id,
                    "status": DNF_SYSTEM_FAILURE,
                    "reason": f"worker exited without final status; exitcode={row['process'].exitcode}",
                    "elapsed_seconds": time.monotonic() - row["launched_monotonic"],
                    "production_fingerprint": fingerprint["fingerprint"],
                })

        arms = [
            arm_comparison(row["arm_dir"], self.config.depth)
            for row in workers.values()
        ]
        fingerprint_values = {arm["production_fingerprint"] for arm in arms}
        if fingerprint_values != {fingerprint["fingerprint"]}:
            raise RuntimeError("benchmark arms did not retain one production fingerprint")
        total_spend = sum(float(arm["cost"]["cumulative_model_spend_usd"]) for arm in arms)
        elapsed = time.monotonic() - benchmark_started
        comparison = {
            "benchmark_id": self.config.benchmark_id,
            "status": "BENCHMARK_SESSION_FINISHED",
            "started_at": benchmark_started_at,
            "finished_at": utc_now(),
            "benchmark_session_elapsed_seconds": round(elapsed, 9),
            "production_fingerprint": fingerprint["fingerprint"],
            "all_arms_same_frozen_funnel": True,
            "arms": arms,
            "overall_benchmark_model_spend_usd": round(total_spend, 8),
            "operating_profiles": {
                arm["arm_id"]: arm["operating_profile"] for arm in arms
            },
            "winner_declared": False,
        }
        write_json(output_dir / "benchmark_comparison.json", comparison)
        write_csv(
            output_dir / "benchmark_comparison.csv",
            [_comparison_row(arm) for arm in arms],
            COMPARISON_COLUMNS,
        )
        (output_dir / "benchmark_comparison.md").write_text(
            _comparison_markdown(comparison), encoding="utf-8"
        )
        blind_records = [{
            "arm_id": arm["arm_id"], "provider": arm["provider"], "model": arm["model"],
            "status": arm["status"],
            "arm_output_path": str(workers[arm["arm_id"]]["arm_dir"]),
            "arm_output_dir": f"arm_{arm['arm_id']}",
        } for arm in arms]
        create_blind_packages(output_dir, blind_records, self.config.blind_seed)
        return comparison

    def _mark_terminated(
        self,
        row: Mapping[str, Any],
        fingerprint: Mapping[str, Any],
        status: str,
        reason: str,
    ) -> None:
        arm = row["arm"]
        arm_dir = row["arm_dir"]
        events = read_json(arm_dir / "benchmark_timing_events.json", {}).get("events", [])
        elapsed = time.monotonic() - row["launched_monotonic"]
        write_json(arm_dir / "benchmark_timing.json", timing_from_events(events, elapsed))
        partial = _partial_counts(arm_dir)
        write_json(arm_dir / "benchmark_arm_status.json", {
            "arm_id": arm.arm_id,
            "assigned_provider": arm.provider_id,
            "assigned_model": arm.model_id,
            "operating_profile": arm.operating_profile,
            "status": status,
            "reason": reason,
            "elapsed_seconds": round(elapsed, 9),
            "finished_at": utc_now(),
            "production_fingerprint": fingerprint["fingerprint"],
            "launch_offset_seconds": row["launch_offset_seconds"],
            **partial,
        })


def _latest_mtime(path: Path) -> float:
    if not path.exists():
        return 0.0
    latest = 0.0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                latest = max(latest, item.stat().st_mtime)
        except FileNotFoundError:
            # Atomic writers briefly expose a .tmp path that may be renamed
            # between directory enumeration and stat. That rename is progress,
            # not a watchdog failure.
            continue
    return latest


def _partial_counts(arm_dir: Path) -> Dict[str, int]:
    rounds = sorted((arm_dir / "checkpoints").glob("round_*.json"))
    if not rounds:
        return {"completed_substantive_depth": 0, "primary_count": 0}
    payload = read_json(rounds[-1], {})
    rows = list(payload.get("analyzed_rows", []))
    return {
        "completed_substantive_depth": len(rows),
        "primary_count": sum(row.get("relevance") == "PRIMARY" for row in rows),
    }


def _comparison_row(arm: Mapping[str, Any]) -> Dict[str, Any]:
    quality = arm["quality_corpus"]
    speed = arm["speed"]
    reliability = arm["reliability"]
    cost = arm["cost"]
    return {
        "arm_id": arm["arm_id"], "provider": arm["provider"], "model": arm["model"],
        "operating_profile_id": str((arm.get("operating_profile") or {}).get("profile_id", "")),
        "status": arm["status"], "dnf_reason": arm["dnf_reason"],
        "substantive_comments": quality.get("actual_substantive_analyzed", 0),
        "primary_count": quality.get("primary_count", 0),
        "primary_yield_percent": quality.get("primary_yield_percent", 0),
        "high_richness_primary_count": quality.get("high_richness_primary_count", 0),
        "sources_with_analyzed_comments": quality.get("sources_with_analyzed_comments", 0),
        "largest_analyzed_video_concentration_percent": quality.get("largest_analyzed_video_concentration_percent", 0),
        "total_wall_clock_seconds": speed["total_wall_clock_seconds"],
        "model_wait_seconds": speed["model_wait"]["total_seconds"],
        "youtube_wait_seconds": speed["youtube_wait"]["total_seconds"],
        "retry_backoff_seconds": speed["retry_backoff_seconds"],
        "actual_api_calls_including_retries": reliability["actual_api_calls_including_retries"],
        "retries": reliability["retries"],
        "total_model_spend_usd": cost["cumulative_model_spend_usd"],
        "comments_per_minute": speed["substantive_comments_per_minute"],
        "primary_per_minute": speed["primary_per_minute"],
    }


def _comparison_markdown(comparison: Mapping[str, Any]) -> str:
    lines = [
        f"# Benchmark comparison — {comparison['benchmark_id']}",
        "",
        "No winner score or model winner is declared. Review quality, reliability, speed and cost separately.",
        "",
        "| Arm | Provider / model | Status | Comments | PRIMARY | Wall time (s) | Model wait (s) | YouTube wait (s) | Spend (USD) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for arm in comparison["arms"]:
        quality, speed, cost = arm["quality_corpus"], arm["speed"], arm["cost"]
        lines.append(
            f"| {arm['arm_id']} | {arm['provider']} / {arm['model']} | {arm['status']} | "
            f"{quality.get('actual_substantive_analyzed', 0)} | {quality.get('primary_count', 0)} | "
            f"{speed['total_wall_clock_seconds']:.4f} | {speed['model_wait']['total_seconds']:.4f} | "
            f"{speed['youtube_wait']['total_seconds']:.4f} | {cost['cumulative_model_spend_usd']:.6f} |"
        )
        if arm.get("dnf_reason"):
            lines.append(f"\n- `{arm['arm_id']}` DNF reason: {arm['dnf_reason']}")
    lines.extend([
        "",
        f"Overall benchmark model spend: ${comparison['overall_benchmark_model_spend_usd']:.8f}",
        "",
        "Blinded corpora and the administrator-only mapping are produced separately.",
        "",
    ])
    return "\n".join(lines)
