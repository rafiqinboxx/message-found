from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Mapping


@dataclass(frozen=True)
class ProductionConfig:
    search_family_count: int = 12
    search_results_per_family: int = 50
    metadata_candidate_ceiling: int = 300
    breadth_source_target: int = 40
    breadth_comments_per_source: int = 15
    adaptive_round_substantive_target: int = 200
    adaptive_source_chunk_size: int = 20
    comment_page_size: int = 50
    primary_yield_threshold: float = 0.08
    yield_observation_minimum: int = 20
    soft_single_video_concentration: float = 0.25
    comment_order: str = "relevance"
    source_relevance_batch_size: int = 25
    comment_analysis_batch_size: int = 25
    provider: str = "openai"
    model: str = "gpt-5.6-terra"
    maximum_retries: int = 2
    request_timeout_seconds: int = 90
    max_model_spend_usd: float = 5.0
    #: New owner runs (2026-09-16): when the screened allocation is not reached, keep assessing discovered candidates in
    #: request-sized steps and follow YouTube search next-page tokens. `metadata_candidate_ceiling` is then the size of
    #: the initial assessment step, not a total cutoff. Off (the historical behaviour) unless a run's config enables it.
    incremental_discovery: bool = False

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ProductionConfig":
        known = {field for field in cls.__dataclass_fields__}
        unknown = sorted(set(value) - known)
        if unknown:
            raise ValueError(f"unknown production config fields: {', '.join(unknown)}")
        config = cls(**dict(value))
        config.validate()
        return config

    @classmethod
    def from_json(cls, path: Path) -> "ProductionConfig":
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("production config must be a JSON object")
        return cls.from_mapping(payload)

    def validate(self) -> None:
        positive = {
            "search_family_count": self.search_family_count,
            "search_results_per_family": self.search_results_per_family,
            "metadata_candidate_ceiling": self.metadata_candidate_ceiling,
            "breadth_source_target": self.breadth_source_target,
            "breadth_comments_per_source": self.breadth_comments_per_source,
            "adaptive_round_substantive_target": self.adaptive_round_substantive_target,
            "adaptive_source_chunk_size": self.adaptive_source_chunk_size,
            "comment_page_size": self.comment_page_size,
            "yield_observation_minimum": self.yield_observation_minimum,
            "source_relevance_batch_size": self.source_relevance_batch_size,
            "comment_analysis_batch_size": self.comment_analysis_batch_size,
        }
        invalid = [name for name, value in positive.items() if int(value) <= 0]
        if invalid:
            raise ValueError(f"production config values must be positive: {', '.join(invalid)}")
        if not 0 <= self.primary_yield_threshold <= 1:
            raise ValueError("primary_yield_threshold must be between 0 and 1")
        if not 0 < self.soft_single_video_concentration <= 1:
            raise ValueError("soft_single_video_concentration must be in (0, 1]")
        if self.comment_order not in {"relevance", "time"}:
            raise ValueError("comment_order must be relevance or time")
        if self.max_model_spend_usd <= 0:
            raise ValueError("max_model_spend_usd must be positive")
        if type(self.incremental_discovery) is not bool:
            raise ValueError("incremental_discovery must be true or false")

    def as_dict(self) -> Dict[str, Any]:
        # Historical checkpoints compare this dict exactly on resume; the flag appears only when a run enables it.
        payload = asdict(self)
        if not payload["incremental_discovery"]:
            payload.pop("incremental_discovery")
        return payload
