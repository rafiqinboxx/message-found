from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence


@dataclass(frozen=True)
class DemoOutputWrite:
    output_type: str
    ordinal: int
    content: Mapping[str, Any]
    finding_ids: Sequence[str]
    evidence_ids: Sequence[str]


class DemoOutputProvider(Protocol):
    provider_name: str
    model_name: str
    fixture_version: str

    def generate(
        self, *, project: Mapping[str, Any], findings: Sequence[Mapping[str, Any]],
    ) -> Sequence[DemoOutputWrite]:
        ...


class DeterministicDemoOutputProvider:
    """Saved-data product-demo outputs; never invokes a model or network."""

    provider_name = "fixture"
    model_name = "deterministic-demo-output"

    def __init__(self, fixture_path: Path) -> None:
        self.fixture_path = fixture_path
        self.fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        self.fixture_version = str(self.fixture["fixture_version"])

    def generate(
        self, *, project: Mapping[str, Any], findings: Sequence[Mapping[str, Any]],
    ) -> Sequence[DemoOutputWrite]:
        by_ordinal = {int(item["ordinal"]): item for item in findings}
        output: list[DemoOutputWrite] = []
        sections = (
            ("LANGUAGE_GAP", "language_gap"),
            ("HOOK", "hooks"),
            ("MARKETING_BRIEF", "marketing_brief"),
        )
        for output_type, fixture_key in sections:
            for ordinal, spec in enumerate(self.fixture.get(fixture_key, []), 1):
                linked = [
                    by_ordinal[value] for value in spec.get("finding_ordinals", [])
                    if value in by_ordinal
                ]
                if not linked and findings:
                    linked = [findings[0]]
                evidence_ids: list[str] = []
                for finding in linked:
                    for evidence in finding.get("evidence", [])[:2]:
                        evidence_id = str(evidence["evidence_id"])
                        if evidence_id not in evidence_ids:
                            evidence_ids.append(evidence_id)
                content = dict(spec["content"])
                content["research_context"] = {
                    "company": str(project["company_name"]),
                    "topic": str(project["topic"]),
                    "region": str(project["target_market"]),
                }
                output.append(DemoOutputWrite(
                    output_type=output_type,
                    ordinal=ordinal,
                    content=content,
                    finding_ids=[str(item["id"]) for item in linked],
                    evidence_ids=evidence_ids,
                ))
        return output
