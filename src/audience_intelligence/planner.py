from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Protocol

from .config import ResearchBrief
from .errors import PlannerError
from .models import SearchFamily, validate_search_families


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class PlannerResult:
    families: List[SearchFamily]
    planner_type: str
    source_identifier: str
    source_sha256: str
    source_metadata: Dict[str, Any]
    loaded_at: str


class SearchPlanner(Protocol):
    """Boundary implemented by static planning now and pluggable planners later."""

    def generate(self, brief: ResearchBrief, target_count: int) -> PlannerResult:
        ...


class StaticFilePlanner:
    """Load PM-supplied research families and queries without an external model call."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def generate(self, brief: ResearchBrief, target_count: int) -> PlannerResult:
        try:
            raw_bytes = self.path.read_bytes()
        except FileNotFoundError as exc:
            raise PlannerError(
                f"search-angle file not found: {self.path}. Add the PM-supplied JSON file there."
            ) from exc

        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PlannerError(f"invalid JSON in search-angle file {self.path}: {exc}") from exc
        if not isinstance(payload, dict):
            raise PlannerError("search-angle file must contain a JSON object")

        raw_families = payload.get("search_families")
        if not isinstance(raw_families, list):
            raise PlannerError("search-angle file must contain a search_families array")
        families = validate_search_families(raw_families, target_count)
        metadata = {
            key: value
            for key, value in payload.items()
            if key != "search_families"
        }
        return PlannerResult(
            families=families,
            planner_type="static_file",
            source_identifier=str(self.path),
            source_sha256=hashlib.sha256(raw_bytes).hexdigest(),
            source_metadata=metadata,
            loaded_at=utc_now(),
        )


def create_planner(planner_type: str, search_angles_path: Path) -> SearchPlanner:
    if planner_type.casefold() != "static_file":
        raise PlannerError(
            f"unsupported planner type: {planner_type}. Handoff 01 supports static_file."
        )
    return StaticFilePlanner(search_angles_path)
