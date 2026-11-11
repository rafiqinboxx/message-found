from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Sequence

from .errors import PlannerError


@dataclass(frozen=True)
class SearchFamily:
    family_id: str
    name: str
    category: str
    angle: str
    rationale: str
    query: str

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "SearchFamily":
        fields = ("family_id", "name", "category", "angle", "rationale", "query")
        missing = [field for field in fields if not str(value.get(field, "")).strip()]
        if missing:
            raise PlannerError(f"search family is missing fields: {', '.join(missing)}")
        return cls(**{field: str(value[field]).strip() for field in fields})

    def as_dict(self) -> Dict[str, str]:
        return {
            "family_id": self.family_id,
            "name": self.name,
            "category": self.category,
            "angle": self.angle,
            "rationale": self.rationale,
            "query": self.query,
        }


def validate_search_families(
    raw_families: Sequence[Mapping[str, Any]], target_count: int
) -> List[SearchFamily]:
    families = [SearchFamily.from_mapping(item) for item in raw_families]
    if len(families) != target_count:
        raise PlannerError(f"planner returned {len(families)} families; expected {target_count}")
    ids = [family.family_id.casefold() for family in families]
    queries = [" ".join(family.query.casefold().split()) for family in families]
    if len(set(ids)) != len(ids):
        raise PlannerError("planner returned duplicate family IDs")
    if len(set(queries)) != len(queries):
        raise PlannerError("planner returned duplicate query strings")
    return families
