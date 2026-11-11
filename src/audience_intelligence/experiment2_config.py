from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

from .errors import ConfigError
from .models import SearchFamily, validate_search_families


@dataclass(frozen=True)
class Experiment2Config:
    experiment_id: str
    brief: Dict[str, Any]
    core_search_angles_file: str
    search: Dict[str, Any]
    eligibility: Dict[str, Any]
    ranking: Dict[str, Any]
    review: Dict[str, Any]
    config_dir: Path

    @property
    def core_angles_path(self) -> Path:
        configured = Path(self.core_search_angles_file)
        return configured if configured.is_absolute() else self.config_dir / configured

    def as_dict(self) -> Dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "brief": self.brief,
            "core_search_angles_file": self.core_search_angles_file,
            "search": self.search,
            "eligibility": self.eligibility,
            "ranking": self.ranking,
            "review": self.review,
        }


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ConfigError(f"config must be a JSON object: {path}")
    return payload


def load_experiment2_config(path: Path) -> Experiment2Config:
    raw = _read_json(path)
    required = (
        "experiment_id",
        "brief",
        "core_search_angles_file",
        "search",
        "eligibility",
        "ranking",
        "review",
    )
    missing = [key for key in required if key not in raw]
    if missing:
        raise ConfigError(f"Experiment 2 config is missing: {', '.join(missing)}")

    search = dict(raw["search"])
    windows = ("primary_window", "backfill_window")
    for window_name in windows:
        window = search.get(window_name, {})
        if not all(window.get(key) for key in ("label", "published_after", "published_before")):
            raise ConfigError(f"search.{window_name} must define label and date boundaries")
    duration_filters = search.get("core_duration_filters", [])
    if duration_filters != ["medium", "long"]:
        raise ConfigError("Experiment 2 core_duration_filters must be ['medium', 'long']")
    supplementary = search.get("supplementary_searches", [])
    if not isinstance(supplementary, list) or not supplementary:
        raise ConfigError("search.supplementary_searches must be a non-empty array")
    for item in supplementary:
        if not all(str(item.get(key, "")).strip() for key in ("query_id", "name", "query")):
            raise ConfigError("each supplementary search requires query_id, name, and query")
    if len({item["query_id"] for item in supplementary}) != len(supplementary):
        raise ConfigError("supplementary query IDs must be unique")
    maximum = raw["ranking"].get("component_maximums", {})
    if sum(int(value) for value in maximum.values()) != int(raw["ranking"]["score_maximum"]):
        raise ConfigError("ranking component maximums must sum to score_maximum")

    return Experiment2Config(
        experiment_id=str(raw["experiment_id"]),
        brief=dict(raw["brief"]),
        core_search_angles_file=str(raw["core_search_angles_file"]),
        search=search,
        eligibility=dict(raw["eligibility"]),
        ranking=dict(raw["ranking"]),
        review=dict(raw["review"]),
        config_dir=path.resolve().parent,
    )


def load_core_angles(
    config: Experiment2Config,
) -> Tuple[List[SearchFamily], Dict[str, Any], str]:
    path = config.core_angles_path
    try:
        raw_bytes = path.read_bytes()
    except FileNotFoundError as exc:
        raise ConfigError(f"core search-angle file not found: {path}") from exc
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"invalid core search-angle JSON: {exc}") from exc
    raw_families = payload.get("search_families") if isinstance(payload, dict) else None
    if not isinstance(raw_families, list):
        raise ConfigError("core search-angle file must contain search_families")
    families = validate_search_families(raw_families, 18)
    return families, payload, hashlib.sha256(raw_bytes).hexdigest()
