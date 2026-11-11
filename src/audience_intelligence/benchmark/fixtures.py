from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any, Dict, Mapping

from audience_intelligence.output import write_json
from audience_intelligence.production.fixtures import FixtureConversationGateway, load_fixture
from audience_intelligence.production.provider_anthropic import AnthropicProductionProvider
from audience_intelligence.production.provider_common import StructuredRequest, StructuredResponse
from audience_intelligence.production.provider_gemini import GeminiProductionProvider
from audience_intelligence.production.provider_openai import OpenAIProductionProvider
from audience_intelligence.production.provider_xai import XAIProductionProvider

from .config import ArmConfig


class FixtureProviderFailure(RuntimeError):
    pass


def load_benchmark_fixture(path: Path) -> Dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("profiles"), dict):
        raise ValueError("benchmark fixture requires a profiles object")
    return payload


class FixtureStructuredTransport:
    """Deterministic local transport used by the real four provider adapters."""

    def __init__(
        self,
        payload: Mapping[str, Any],
        profile: Mapping[str, Any],
        output_dir: Path,
    ) -> None:
        self.payload = payload
        self.profile = dict(profile)
        self.output_dir = output_dir
        self.stage_counts: Dict[str, int] = {}
        self.requests: list[StructuredRequest] = []

    def request(self, request: StructuredRequest) -> StructuredResponse:
        self.requests.append(request)
        stage = request.stage
        self.stage_counts[stage] = self.stage_counts.get(stage, 0) + 1
        fail_stage = self.profile.get("fail_stage")
        fail_after = int(self.profile.get("fail_after_stage_calls", 0) or 0)
        if fail_stage == stage and self.stage_counts[stage] > fail_after:
            raise FixtureProviderFailure(f"fixture terminal provider failure at {stage}")
        if self.profile.get("stall_stage") == stage:
            write_json(self.output_dir / "fixture_stall_started.json", {
                "stage": stage, "partial_artifacts_preserved": True,
            })
            time.sleep(float(self.profile.get("stall_seconds", 5.0)))
        retries = int(self.profile.get("retries_by_stage", {}).get(stage, 0) or 0)
        backoff = float(
            self.profile.get("retry_backoff_seconds_by_stage", {}).get(stage, 0.0) or 0.0
        )
        time.sleep(float(self.profile.get("model_latency_seconds", 0.0)) + backoff)
        rows = self._rows(request)
        return StructuredResponse(
            rows=rows,
            returned_model=str(self.profile["model_id"]),
            api_call_count=retries + 1,
            input_tokens=len(request.items) * 10,
            cached_input_tokens=0,
            output_tokens=len(request.items) * 3,
            reasoning_tokens=int(self.profile.get("reasoning_tokens_per_call", 0) or 0),
            estimated_cost_usd=float(self.profile.get("cost_per_call_usd", 0.0)),
            pricing_basis="local fixture cost only",
            retries=retries,
            retry_backoff_seconds=backoff,
            timeouts=int(self.profile.get("timeouts_by_stage", {}).get(stage, 0) or 0),
            malformed_responses=int(self.profile.get("malformed_by_stage", {}).get(stage, 0) or 0),
            rate_limits=int(self.profile.get("rate_limits_by_stage", {}).get(stage, 0) or 0),
            provider_errors=retries,
            metadata={"network": False, "mock_transport": True},
        )

    def _rows(self, request: StructuredRequest) -> list[dict[str, Any]]:
        if request.stage == "topic_interpretation":
            return [{"item_id": "topic", **dict(self.payload["interpretation"])}]
        if request.stage == "semantic_search_planning":
            count = int(request.items[0]["family_count"])
            return [{
                "item_id": "plan",
                "families": [dict(row) for row in self.payload["search_families"][:count]],
            }]
        if request.stage == "source_relevance":
            configured = self.payload["source_assessments"]
            return [{"item_id": str(item["item_id"]), **dict(configured[str(item["item_id"])])}
                    for item in request.items]
        if request.stage == "comment_analysis":
            configured = self.payload["comment_analyses"]
            overrides = self.profile.get("analysis_overrides", {})
            return [{
                "item_id": str(item["item_id"]),
                **dict(overrides.get(str(item["item_id"]), configured[str(item["item_id"])])),
            } for item in request.items]
        raise ValueError(f"unsupported fixture stage: {request.stage}")


class BenchmarkFixtureGateway(FixtureConversationGateway):
    def __init__(self, payload: Mapping[str, Any], profile: Mapping[str, Any]) -> None:
        super().__init__(payload)
        self.profile = dict(profile)
        self.retry_count = int(profile.get("youtube_retries", 0) or 0)
        self.failures: list[dict[str, Any]] = []

    def discover_videos(self, *args: Any, **kwargs: Any):
        started = time.monotonic()
        time.sleep(float(self.profile.get("youtube_latency_seconds", 0.0)))
        rows = super().discover_videos(*args, **kwargs)
        self.calls[-1]["wall_clock_seconds"] = time.monotonic() - started
        return rows

    def fetch_comment_page(self, *args: Any, **kwargs: Any):
        started = time.monotonic()
        time.sleep(float(self.profile.get("youtube_latency_seconds", 0.0)))
        page = super().fetch_comment_page(*args, **kwargs)
        self.calls[-1]["wall_clock_seconds"] = time.monotonic() - started
        return page


def build_fixture_arm(
    production_fixture_path: Path,
    benchmark_fixture_path: Path,
    arm: ArmConfig,
    output_dir: Path,
) -> tuple[Any, BenchmarkFixtureGateway]:
    payload = load_fixture(production_fixture_path)
    benchmark_fixture = load_benchmark_fixture(benchmark_fixture_path)
    profile = benchmark_fixture["profiles"].get(arm.fixture_profile)
    if not isinstance(profile, dict):
        raise ValueError(f"unknown benchmark fixture profile: {arm.fixture_profile}")
    if profile.get("provider_id") != arm.provider_id or profile.get("model_id") != arm.model_id:
        raise ValueError("fixture provider/model assignment does not match the benchmark arm")
    transport = FixtureStructuredTransport(payload, profile, output_dir)
    provider_classes = {
        "openai": OpenAIProductionProvider,
        "google_gemini": GeminiProductionProvider,
        "anthropic": AnthropicProductionProvider,
        "xai": XAIProductionProvider,
    }
    provider = provider_classes[arm.provider_id](
        "fixture-secret-never-sent",
        arm.model_id,
        operating_profile=arm.operating_profile,
        maximum_retries=2,
        request_timeout_seconds=float(arm.request_timeout_seconds or 1.0),
        pricing_per_million_tokens_usd=arm.pricing_per_million_tokens_usd,
        pricing_basis=arm.pricing_basis,
        transport=transport,
    )
    if profile.get("reported_provider_id"):
        provider.provider_name = str(profile["reported_provider_id"])
    return provider, BenchmarkFixtureGateway(payload, profile)
