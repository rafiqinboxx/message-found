from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, Sequence


#: The user-visible stages. Five, all of which occur on every run and complete in
#: order. Adaptive top-up ("going deeper where it's working") is deliberately absent:
#: it is a background optimisation that does not run on every run, so showing it made
#: the sequence look broken whenever it was legitimately skipped. It still executes,
#: still logs LIVE_ADAPTIVE_TOPUP_STARTED, and still counts toward depth.
STAGES = {
    1: "UNDERSTANDING YOUR TOPIC",
    2: "FINDING RELEVANT CONVERSATIONS",
    3: "READING AUDIENCE CONVERSATIONS",
    4: "SPOTTING REAL EXPERIENCES",
    5: "FINDING WHAT REPEATS",
}
#: The last user-visible stage, so callers never hard-code the count.
LAST_STAGE = max(STAGES)

#: The approved deterministic demonstration replays its own six-stage schedule with
#: its own approved timings, persisted in `current_stage`. That schedule is NOT the
#: user-visible list: `workspace_views._LEGACY_STAGE_TO_DISPLAY` collapses its two
#: trailing stages onto the five shown. Kept separate so removing a stage from the
#: display never silently invalidates the demonstration.
DEMO_SCHEDULE_STAGES = frozenset(range(1, 7))
TERMINAL_SOURCE_STATES = {
    "COMPLETED", "EXHAUSTED_PARTIAL", "RESUMABLE", "FAILED", "CANCELLED"
}


@dataclass(frozen=True)
class SourceAllocation:
    platform: str
    assigned_depth: int
    eligible: bool = True
    active: bool = True
    reason: str = "Fixture source enabled for Stage 1"
    maximum_topup: int = 0
    config_snapshot: Mapping[str, Any] = field(default_factory=dict)
    model_snapshot: Mapping[str, Any] = field(default_factory=dict)
    spend_snapshot: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EvidenceWrite:
    evidence_id: str
    platform: str
    verbatim_text: str
    source_url: str
    classification: str
    evidence_basis: str
    richness: str
    language: str
    origin_unit_id: str
    source_title: str = ""
    channel_id: str = ""
    channel_name: str = ""
    contributor_id: str = ""
    query_provenance: Sequence[str] = field(default_factory=tuple)
    incident_group: str = ""
    market_eligibility: str = "ELIGIBLE"
    market_reason: str = ""
    source_timestamp: str = ""
    config_version: str = "stage1-fixture-v1"
    model_version: str = "fixture"
    source_metadata: Mapping[str, Any] = field(default_factory=dict)
    contexts: Sequence[Mapping[str, Any]] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SourceRunResult:
    status: str
    actual_depth: int
    primary_count: int
    exhausted: bool = False
    exhaustion_reason: str = ""
    retryable: bool = False
    error: str = ""


@dataclass(frozen=True)
class ProposedFinding:
    title: str
    summary: str
    tension: str
    evidence_ids: Sequence[str]
