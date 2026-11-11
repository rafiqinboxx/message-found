from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import traceback
from typing import Any, Dict, Mapping, Optional

from audience_intelligence.output import write_json
from audience_intelligence.production.config import ProductionConfig
from audience_intelligence.production.models import ResearchRequest
from audience_intelligence.production.provider_common import ProviderBoundaryError
from audience_intelligence.production.provider_contract import StructuredOutputError
from audience_intelligence.production.runner import ProductionRunner

from .config import ArmConfig, BenchmarkConfig
from .fixtures import FixtureProviderFailure, build_fixture_arm
from .providers import ProviderIntegrationError, build_live_arm
from .status import (
    COMPLETED,
    DNF_COST_LIMIT,
    DNF_PROVIDER_FAILURE,
    DNF_SYSTEM_FAILURE,
)
from .timing import ArmTimingRecorder, TimedConversationGateway, TimedSemanticProvider


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def run_arm_worker(payload: Mapping[str, Any]) -> None:
    root = Path(str(payload["repository_root"]))
    benchmark = BenchmarkConfig.from_mapping(payload["benchmark_config"])
    arm = ArmConfig.from_mapping(payload["arm_config"])
    output_dir = Path(str(payload["arm_output_dir"]))
    output_dir.mkdir(parents=True, exist_ok=True)
    timing = ArmTimingRecorder(output_dir, benchmark.depth)
    fingerprint = dict(payload["production_fingerprint"])
    manifest = {
        "benchmark_id": benchmark.benchmark_id,
        "arm_id": arm.arm_id,
        "assigned_provider": arm.provider_id,
        "assigned_model": arm.model_id,
        "cost_purpose": benchmark.cost_purpose,
        "max_model_spend_usd": arm.max_model_spend_usd,
        "operating_profile": arm.operating_profile,
        "pricing_basis": arm.pricing_basis,
        "launch_offset_seconds": payload["launch_offset_seconds"],
        "orchestrator_launch_timestamp": payload["launch_timestamp"],
        "worker_started_at": timing.started_at,
        "production_fingerprint": fingerprint["fingerprint"],
        "production_fingerprint_manifest": fingerprint["files"],
        "output_dir": str(output_dir),
        "cross_provider_fallback": False,
    }
    write_json(output_dir / "benchmark_arm_manifest.json", manifest)
    write_json(output_dir / "benchmark_arm_status.json", {
        **manifest, "status": "RUNNING", "updated_at": utc_now(),
    })
    provider: Any = None
    gateway: Any = None
    checkpoint_dir = output_dir / "checkpoints"
    prior_rounds = len(list(checkpoint_dir.glob("round_*.json")))
    had_checkpoint = checkpoint_dir.exists() and any(checkpoint_dir.iterdir())
    try:
        production_config = ProductionConfig.from_json(root / benchmark.production_config_path)
        if str(payload["mode"]) == "fixture":
            provider, gateway = build_fixture_arm(
                root / str(payload["production_fixture_path"]),
                root / str(payload["benchmark_fixture_path"]),
                arm,
                output_dir,
            )
        else:
            credentials = {
                name: os.environ.get(name, "")
                for name in (
                    "OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY",
                    "XAI_API_KEY", "YOUTUBE_API_KEY",
                )
            }
            provider, gateway = build_live_arm(arm, production_config, credentials)
        if provider.provider_name != arm.provider_id or provider.model_name != arm.model_id:
            raise ProviderIntegrationError(
                "provider identity mismatch: assigned "
                f"{arm.provider_id}/{arm.model_id}, constructed "
                f"{provider.provider_name}/{provider.model_name}"
            )
        timed_provider = TimedSemanticProvider(provider, timing)
        timed_gateway = TimedConversationGateway(gateway, timing)
        runner = ProductionRunner(
            production_config,
            timed_provider,
            timed_gateway,
            output_dir,
            instrumentation=timing,
            test_spend_ceiling_override_usd=arm.max_model_spend_usd,
        )
        result = runner.run(ResearchRequest(
            benchmark.topic, benchmark.market, benchmark.depth, benchmark.cost_purpose
        ))
        status = COMPLETED
        reason = ""
        write_json(output_dir / "benchmark_worker_result.json", result)
    except (
        FixtureProviderFailure, ProviderIntegrationError,
        ProviderBoundaryError, StructuredOutputError,
    ) as exc:
        status = DNF_PROVIDER_FAILURE
        reason = _safe_error(exc)
    except Exception as exc:
        text = str(exc).casefold()
        status = DNF_COST_LIMIT if "spend ceiling" in text or "cost limit" in text else DNF_SYSTEM_FAILURE
        reason = _safe_error(exc)
        write_json(output_dir / "benchmark_worker_error.json", {
            "error_type": type(exc).__name__,
            "error": reason,
            "traceback_tail": traceback.format_exc().splitlines()[-8:],
            "failed_at": utc_now(),
        })
    finally:
        if provider is not None:
            write_json(output_dir / "benchmark_provider_telemetry.json", {
                "calls": provider.telemetry(),
                "estimated_spend_usd": float(provider.estimated_spend_usd()),
            })
        if gateway is not None:
            write_json(output_dir / "benchmark_youtube_telemetry.json", {
                "calls": gateway.telemetry(),
                "retry_count": int(getattr(gateway, "retry_count", 0) or 0),
                "failures": list(getattr(gateway, "failures", [])),
            })
        timing_summary = timing.summary()
        write_json(output_dir / "benchmark_timing.json", timing_summary)
        final_rounds = len(list((output_dir / "checkpoints").glob("round_*.json")))
        partial = _partial_counts(output_dir)
        write_json(output_dir / "benchmark_arm_status.json", {
            **manifest,
            "status": status,
            "reason": reason,
            "finished_at": utc_now(),
            "elapsed_seconds": timing_summary["elapsed_seconds"],
            "checkpoint_resume_count": int(had_checkpoint),
            "round_checkpoints_created": max(0, final_rounds - prior_rounds),
            **partial,
        })


def _partial_counts(output_dir: Path) -> Dict[str, Any]:
    metrics_path = output_dir / "corpus_metrics.json"
    if metrics_path.is_file():
        metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
        return {
            "completed_substantive_depth": int(metrics.get("actual_substantive_analyzed", 0)),
            "primary_count": int(metrics.get("primary_count", 0)),
        }
    rounds = sorted((output_dir / "checkpoints").glob("round_*.json"))
    if not rounds:
        return {"completed_substantive_depth": 0, "primary_count": 0}
    latest = json.loads(rounds[-1].read_text(encoding="utf-8"))
    rows = list(latest.get("analyzed_rows", []))
    return {
        "completed_substantive_depth": len(rows),
        "primary_count": sum(row.get("relevance") == "PRIMARY" for row in rows),
    }


def _safe_error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {str(exc)}"[:800]
