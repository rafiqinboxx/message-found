from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping

from .errors import ConfigError


REQUIRED_BRIEF_FIELDS = (
    "brand",
    "topic",
    "objective",
    "geography",
    "language",
    "source",
)
SECRET_FIELD_MARKERS = ("api_key", "apikey", "secret", "password", "token")


@dataclass(frozen=True)
class ResearchBrief:
    brand: str
    topic: str
    objective: str
    geography: str
    language: str
    source: str

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ResearchBrief":
        missing = [field for field in REQUIRED_BRIEF_FIELDS if not value.get(field)]
        if missing:
            raise ConfigError(f"brief is missing required fields: {', '.join(missing)}")
        return cls(**{field: str(value[field]).strip() for field in REQUIRED_BRIEF_FIELDS})

    def as_dict(self) -> Dict[str, str]:
        return {field: getattr(self, field) for field in REQUIRED_BRIEF_FIELDS}


@dataclass(frozen=True)
class ExperimentConfig:
    experiment_id: str
    brief: ResearchBrief
    planning: Dict[str, Any]
    youtube: Dict[str, Any]
    review: Dict[str, Any]
    config_dir: Path = Path(".")

    @property
    def search_angles_path(self) -> Path:
        configured = Path(str(self.planning["search_angles_file"]))
        if configured.is_absolute():
            return configured
        return self.config_dir / configured

    def as_dict(self) -> Dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "brief": self.brief.as_dict(),
            "planning": dict(self.planning),
            "youtube": dict(self.youtube),
            "review": dict(self.review),
        }


def _reject_secrets(value: Any, path: str = "config") -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            normalized = str(key).lower().replace("-", "_")
            if any(marker in normalized for marker in SECRET_FIELD_MARKERS):
                raise ConfigError(
                    f"secret-like field {path}.{key} is not allowed; use environment variables"
                )
            _reject_secrets(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_secrets(child, f"{path}[{index}]")


def load_config(path: Path) -> ExperimentConfig:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError("experiment config must be a JSON object")
    _reject_secrets(raw)

    experiment_id = str(raw.get("experiment_id", "")).strip()
    if not experiment_id:
        raise ConfigError("experiment_id is required")
    brief = ResearchBrief.from_mapping(raw.get("brief", {}))

    planning = dict(raw.get("planning", {}))
    youtube = dict(raw.get("youtube", {}))
    review = dict(raw.get("review", {}))
    planning.setdefault("type", "static_file")
    planning.setdefault("search_angles_file", "search_angles_weight_loss.json")
    planning.setdefault("target_search_families", 18)
    youtube.setdefault("region_code", "IN")
    youtube.setdefault("relevance_language", "en")
    youtube.setdefault("order", "relevance")
    youtube.setdefault("max_results_per_query", 50)
    youtube.setdefault("max_retries", 3)
    review.setdefault("sample_size", 60)
    review.setdefault("random_seed", 0)

    target = planning["target_search_families"]
    if not isinstance(target, int) or not 1 <= target <= 30:
        raise ConfigError("planning.target_search_families must be an integer from 1 to 30")
    if str(planning["type"]).casefold() != "static_file":
        raise ConfigError("Handoff 01 supports planning.type=static_file only")
    if not str(planning["search_angles_file"]).strip():
        raise ConfigError("planning.search_angles_file is required")
    max_results = youtube["max_results_per_query"]
    if not isinstance(max_results, int) or not 1 <= max_results <= 50:
        raise ConfigError("youtube.max_results_per_query must be an integer from 1 to 50")
    sample_size = review["sample_size"]
    if not isinstance(sample_size, int) or sample_size < 1:
        raise ConfigError("review.sample_size must be a positive integer")
    if str(brief.source).lower() != "youtube":
        raise ConfigError("Handoff 01 supports source=YouTube only")

    return ExperimentConfig(
        experiment_id,
        brief,
        planning,
        youtube,
        review,
        config_dir=path.resolve().parent,
    )
