from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import math
from pathlib import Path
import statistics
import time
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence

from audience_intelligence.output import write_json


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class ArmTimingRecorder:
    """Passive, arm-local monotonic timing and progress telemetry."""

    def __init__(
        self,
        output_dir: Path,
        depth: int,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.output_dir = output_dir
        self.depth = depth
        self.clock = clock
        self.started_monotonic = clock()
        self.started_at = utc_now()
        self.events: List[Dict[str, Any]] = []
        self.milestones: Dict[str, Dict[str, Any]] = {}
        self.heartbeat("ARM_STARTED")

    @contextmanager
    def measure(self, name: str, kind: str = "stage") -> Iterator[None]:
        started = self.clock()
        try:
            yield
        finally:
            self.record_duration(name, self.clock() - started, kind=kind)

    def record_duration(self, name: str, seconds: float, *, kind: str = "stage") -> None:
        self.events.append({
            "kind": kind,
            "name": name,
            "duration_seconds": round(max(0.0, float(seconds)), 9),
            "recorded_at": utc_now(),
        })
        write_json(self.output_dir / "benchmark_timing_events.json", {"events": self.events})
        self.heartbeat(f"{kind.upper()}:{name}")

    def progress(self, substantive_count: int) -> None:
        for threshold in (100, 500, self.depth):
            if substantive_count >= threshold:
                key = "requested_depth" if threshold == self.depth else str(threshold)
                if key not in self.milestones:
                    self.milestones[key] = {
                        "substantive_comments": substantive_count,
                        "elapsed_seconds": round(self.clock() - self.started_monotonic, 9),
                        "reached_at": utc_now(),
                    }
        self.heartbeat(f"PROGRESS:{substantive_count}")

    def heartbeat(self, activity: str) -> None:
        write_json(self.output_dir / "benchmark_heartbeat.json", {
            "activity": activity,
            "updated_at": utc_now(),
            "elapsed_seconds": round(self.clock() - self.started_monotonic, 9),
            "event_count": len(self.events),
            "milestones": self.milestones,
        })

    def summary(self) -> Dict[str, Any]:
        stage: Dict[str, float] = {}
        model_stage: Dict[str, float] = {}
        youtube_stage: Dict[str, float] = {}
        for event in self.events:
            if event["kind"] == "stage":
                stage[event["name"]] = stage.get(event["name"], 0.0) + float(
                    event["duration_seconds"]
                )
            elif event["kind"] == "model":
                model_stage[event["name"]] = model_stage.get(event["name"], 0.0) + float(event["duration_seconds"])
            elif event["kind"] == "youtube":
                youtube_stage[event["name"]] = youtube_stage.get(event["name"], 0.0) + float(event["duration_seconds"])
        model_latencies = [
            float(event["duration_seconds"])
            for event in self.events if event["kind"] == "model"
        ]
        youtube_latencies = [
            float(event["duration_seconds"])
            for event in self.events if event["kind"] == "youtube"
        ]
        return {
            "started_at": self.started_at,
            "elapsed_seconds": round(self.clock() - self.started_monotonic, 9),
            "stage_wall_clock_seconds": {key: round(value, 9) for key, value in stage.items()},
            "model_stage_wait_seconds": {key: round(value, 9) for key, value in model_stage.items()},
            "youtube_stage_wait_seconds": {key: round(value, 9) for key, value in youtube_stage.items()},
            "model_wait": latency_summary(model_latencies),
            "youtube_wait": latency_summary(youtube_latencies),
            "milestones": self.milestones,
            "events": self.events,
        }


def latency_summary(values: Sequence[float]) -> Dict[str, Any]:
    rows = [float(value) for value in values]
    if not rows:
        return {
            "logical_call_count": 0, "total_seconds": 0.0, "average_seconds": None,
            "p50_seconds": None, "p95_seconds": None, "max_seconds": None,
        }
    ordered = sorted(rows)
    return {
        "logical_call_count": len(rows),
        "total_seconds": round(sum(rows), 9),
        "average_seconds": round(statistics.fmean(rows), 9),
        "p50_seconds": round(statistics.median(rows), 9),
        "p95_seconds": round(_nearest_rank(ordered, 0.95), 9) if len(rows) >= 20 else None,
        "max_seconds": round(max(rows), 9),
    }


def _nearest_rank(ordered: Sequence[float], quantile: float) -> float:
    index = max(0, min(len(ordered) - 1, math.ceil(quantile * len(ordered)) - 1))
    return float(ordered[index])


class TimedSemanticProvider:
    def __init__(self, provider: Any, timing: ArmTimingRecorder) -> None:
        self._provider = provider
        self._timing = timing
        self.provider_name = provider.provider_name
        self.model_name = provider.model_name

    def configure_spend_limit(self, *args: Any, **kwargs: Any) -> Any:
        return self._provider.configure_spend_limit(*args, **kwargs)

    def estimated_spend_usd(self) -> float:
        return float(self._provider.estimated_spend_usd())

    def telemetry(self) -> List[Dict[str, Any]]:
        return list(self._provider.telemetry())

    def interpret_topic(self, *args: Any, **kwargs: Any) -> Any:
        return self._model_call("ambiguity_semantic_interpretation", self._provider.interpret_topic, *args, **kwargs)

    def plan_searches(self, *args: Any, **kwargs: Any) -> Any:
        return self._model_call("semantic_search_planning", self._provider.plan_searches, *args, **kwargs)

    def assess_sources(self, *args: Any, **kwargs: Any) -> Any:
        return self._model_call("source_relevance_classification", self._provider.assess_sources, *args, **kwargs)

    def analyze_comments(self, *args: Any, **kwargs: Any) -> Any:
        return self._model_call("comment_analysis", self._provider.analyze_comments, *args, **kwargs)

    def _model_call(self, stage: str, method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        with self._timing.measure(stage, kind="model"):
            return method(*args, **kwargs)


class TimedConversationGateway:
    def __init__(self, gateway: Any, timing: ArmTimingRecorder) -> None:
        self._gateway = gateway
        self._timing = timing
        self.platform_name = gateway.platform_name

    def discover_videos(self, *args: Any, **kwargs: Any) -> Any:
        return self._timed_gateway_call(
            "youtube_discovery_and_metadata", self._gateway.discover_videos, *args, **kwargs
        )

    def fetch_comment_page(self, *args: Any, **kwargs: Any) -> Any:
        return self._timed_gateway_call(
            "youtube_comment_page", self._gateway.fetch_comment_page, *args, **kwargs
        )

    def _timed_gateway_call(
        self, fallback_stage: str, method: Callable[..., Any], *args: Any, **kwargs: Any
    ) -> Any:
        before = len(self._gateway.telemetry())
        started = self._timing.clock()
        try:
            return method(*args, **kwargs)
        finally:
            elapsed = self._timing.clock() - started
            new_rows = self._gateway.telemetry()[before:]
            timed_rows = [row for row in new_rows if row.get("wall_clock_seconds") is not None]
            if timed_rows:
                for row in timed_rows:
                    self._timing.record_duration(
                        str(row.get("stage", fallback_stage)),
                        float(row["wall_clock_seconds"]),
                        kind="youtube",
                    )
            else:
                self._timing.record_duration(fallback_stage, elapsed, kind="youtube")

    def telemetry(self) -> List[Dict[str, Any]]:
        return list(self._gateway.telemetry())

    @property
    def retry_count(self) -> int:
        return int(getattr(self._gateway, "retry_count", 0) or 0)

    @property
    def failures(self) -> List[Dict[str, Any]]:
        return list(getattr(self._gateway, "failures", []))
