from __future__ import annotations

import csv
from dataclasses import dataclass
import html
import json
from pathlib import Path
import time
from typing import Any, Callable, Mapping, Protocol, Sequence

from audience_intelligence.x_diagnostic.cleaning import clean_posts, select_balanced
from audience_intelligence.x_diagnostic.incidents import incident_fingerprint
from audience_intelligence.x_diagnostic.market import assess_india_market
from audience_intelligence.x_diagnostic.models import Reference, XPost, stable_evidence_id

from .domain import EvidenceWrite, SourceRunResult
from .repository import Repository


ProgressCallback = Callable[[int, Mapping[str, Any], float], None]


class SourceAdapter(Protocol):
    platform: str

    def run(
        self, *, project_id: str, job_id: str, assigned_depth: int,
        repository: Repository, progress: ProgressCallback,
    ) -> SourceRunResult:
        ...


@dataclass(frozen=True)
class FrozenYouTubeConfig:
    comments_path: Path
    source_metadata_path: Path
    phase_a_cap: int = 600
    batch_size: int = 25
    simulated_batch_seconds: float = 0.0
    fail_after_committed: int | None = None


class FrozenYouTubeV3Adapter:
    """Replays retained V3 rows through the product persistence boundary.

    It preserves the V3 order, IDs, classifications and source provenance. The
    live adapter can invoke ProductionRunner behind this same boundary later;
    Stage 1 deliberately uses only its frozen, zero-network replay mode.
    """

    platform = "YOUTUBE"

    def __init__(self, config: FrozenYouTubeConfig) -> None:
        self.config = config
        self._rows = _read_csv(config.comments_path)
        self._sources = {
            row["video_id"]: row for row in _read_csv(config.source_metadata_path)
        }

    @property
    def capacity(self) -> int:
        return len(self._rows)

    def run(
        self, *, project_id: str, job_id: str, assigned_depth: int,
        repository: Repository, progress: ProgressCallback,
    ) -> SourceRunResult:
        started = time.monotonic()
        existing_ids = {row["evidence_id"] for row in repository.all_evidence(project_id) if row["source_job_id"] == job_id}
        target = min(assigned_depth, self.capacity)
        phase_a_target = min(target, self.config.phase_a_cap)
        candidates = self._rows[:target]
        pending = [row for row in candidates if row["evidence_id"] not in existing_ids]
        for offset in range(0, len(pending), self.config.batch_size):
            if repository.is_cancel_requested(project_id):
                return SourceRunResult("CANCELLED", len(existing_ids), 0, error="cancel requested")
            batch_rows = pending[offset: offset + self.config.batch_size]
            writes = [self._normalize(row) for row in batch_rows]
            repository.append_evidence_batch(project_id, job_id, writes)
            existing_ids.update(item.evidence_id for item in writes)
            committed = min(target, len(existing_ids))
            stage = 3 if committed < phase_a_target else (4 if committed == phase_a_target else 5)
            progress(stage, {
                "cursor": committed,
                "capacity": self.capacity,
                "phase": "BREADTH" if committed <= phase_a_target else "ADAPTIVE_TOP_UP",
                "phase_a_target": phase_a_target,
            }, time.monotonic() - started)
            if self.config.fail_after_committed and committed >= self.config.fail_after_committed:
                raise RetryableSourceError("fixture YouTube interruption after durable batch")
            if self.config.simulated_batch_seconds:
                time.sleep(self.config.simulated_batch_seconds)
        actual_rows = [row for row in repository.all_evidence(project_id) if row["source_job_id"] == job_id]
        primary = sum(row["classification"] == "PRIMARY" for row in actual_rows)
        if target < assigned_depth:
            return SourceRunResult(
                "EXHAUSTED_PARTIAL", len(actual_rows), primary, exhausted=True,
                exhaustion_reason=f"frozen YouTube corpus capacity is {self.capacity}",
            )
        return SourceRunResult("COMPLETED", len(actual_rows), primary)

    def _normalize(self, row: Mapping[str, str]) -> EvidenceWrite:
        source = self._sources.get(row["video_id"], {})
        provenance = tuple(
            part.strip() for part in str(source.get("search_family_ids", "")).split("|") if part.strip()
        )
        return EvidenceWrite(
            evidence_id=row["evidence_id"], platform=self.platform,
            verbatim_text=row["comment_text"], source_url=row["source_url"],
            classification=row["relevance"], evidence_basis=row["evidence_basis"],
            richness=row["richness"], language=row.get("language", ""),
            origin_unit_id=row["video_id"], source_title=row["video_title"],
            channel_id=row.get("channel_id", ""), channel_name=row.get("channel_name", ""),
            contributor_id="", query_provenance=provenance,
            incident_group=f"yt_{row['evidence_id']}", market_eligibility="ELIGIBLE",
            market_reason="FROZEN_YOUTUBE_TARGET_MARKET",
            source_timestamp=row.get("published_at", ""), config_version="youtube-v3-frozen",
            model_version="gpt-5.6-sol-frozen", source_metadata={
                "view_count": source.get("view_count", ""),
                "comment_count": source.get("comment_count", ""),
                "duration_seconds": source.get("duration_seconds", ""),
                "source_relevance": source.get("source_relevance", ""),
            },
        )


@dataclass(frozen=True)
class FrozenXConfig:
    raw_posts_path: Path
    classified_path: Path
    max_per_conversation: int = 3
    batch_size: int = 25
    simulated_batch_seconds: float = 0.0
    fail_after_committed: int | None = None


class FrozenXAdapter:
    """Hardened frozen X selector + market gate + fixture qualification replay."""

    platform = "X"

    def __init__(self, config: FrozenXConfig) -> None:
        self.config = config
        self._raw_posts = [_raw_x_post(row) for row in _read_csv(config.raw_posts_path)]
        self._classified = {row["post_id"]: row for row in _read_csv(config.classified_path)}

    def run(
        self, *, project_id: str, job_id: str, assigned_depth: int,
        repository: Repository, progress: ProgressCallback,
    ) -> SourceRunResult:
        started = time.monotonic()
        existing_ids = {row["evidence_id"] for row in repository.all_evidence(project_id) if row["source_job_id"] == job_id}
        cleaned, _ = clean_posts(self._raw_posts)
        eligible: list[XPost] = []
        decisions: dict[str, tuple[str, Sequence[Mapping[str, Any]]]] = {}
        for post in cleaned:
            fixture = self._classified.get(post.post_id, {})
            contexts = _contexts(fixture.get("context_json", ""))
            decision = assess_india_market(
                post, [str(item.get("text", "")) for item in contexts if item.get("available", True)],
            )
            if decision.eligible:
                eligible.append(post)
                decisions[post.post_id] = (decision.reason, contexts)
        selected = select_balanced(
            eligible, target=assigned_depth, max_per_conversation=self.config.max_per_conversation,
        )
        pending = [post for post in selected if stable_evidence_id(post.post_id) not in existing_ids]
        for offset in range(0, len(pending), self.config.batch_size):
            if repository.is_cancel_requested(project_id):
                return SourceRunResult("CANCELLED", len(existing_ids), 0, error="cancel requested")
            posts = pending[offset: offset + self.config.batch_size]
            writes = [self._normalize(post, *decisions[post.post_id]) for post in posts]
            repository.append_evidence_batch(project_id, job_id, writes)
            existing_ids.update(item.evidence_id for item in writes)
            committed = len(existing_ids)
            stage = 3 if committed < min(assigned_depth, 60) else (4 if committed < min(assigned_depth, 120) else 5)
            progress(stage, {
                "cursor": committed,
                "eligible_capacity": len(eligible),
                "selector": "concept_surface_month_round_robin",
                "classification_provider": "fixture_with_sol_profile_snapshot",
            }, time.monotonic() - started)
            if self.config.fail_after_committed and committed >= self.config.fail_after_committed:
                raise RetryableSourceError("fixture X interruption after durable batch")
            if self.config.simulated_batch_seconds:
                time.sleep(self.config.simulated_batch_seconds)
        actual_rows = [row for row in repository.all_evidence(project_id) if row["source_job_id"] == job_id]
        primary = sum(row["classification"] == "PRIMARY" for row in actual_rows)
        if len(selected) < assigned_depth:
            return SourceRunResult(
                "EXHAUSTED_PARTIAL", len(actual_rows), primary, exhausted=True,
                exhaustion_reason=f"market-eligible frozen X capacity is {len(selected)}",
            )
        return SourceRunResult("COMPLETED", len(actual_rows), primary)

    def _normalize(
        self, post: XPost, market_reason: str, contexts: Sequence[Mapping[str, Any]],
    ) -> EvidenceWrite:
        fixture = self._classified.get(post.post_id)
        if fixture:
            classification = fixture["relevance"]
            basis = fixture["evidence_basis"]
            richness = fixture["richness"]
            language = fixture.get("language", post.language)
        else:
            # No semantic result is invented for a raw post outside the retained
            # diagnostic selection. It remains a valid analyzed LOW fixture row.
            classification, basis, richness, language = "LOW", "DIRECT", "LOW", post.language
        context_texts = [str(item.get("text", "")) for item in contexts if item.get("available", True)]
        incident_group = incident_fingerprint(post.text, context_texts)
        return EvidenceWrite(
            evidence_id=stable_evidence_id(post.post_id), platform=self.platform,
            verbatim_text=html.unescape(post.text), source_url=post.source_url,
            classification=classification, evidence_basis=basis, richness=richness,
            language=language, origin_unit_id=post.conversation_id,
            source_title="X conversation", contributor_id=post.contributor_id,
            query_provenance=tuple(post.query_ids), incident_group=incident_group,
            market_eligibility="ELIGIBLE", market_reason=market_reason,
            source_timestamp=post.created_at,
            config_version="x-stage1-hardened-v1", model_version="gpt-5.6-sol-profile-mock",
            source_metadata={"object_type": post.object_type, "concept_ids": list(post.concept_ids)},
            contexts=contexts,
        )


class RetryableSourceError(RuntimeError):
    pass


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _raw_x_post(row: Mapping[str, str]) -> XPost:
    references = json.loads(row.get("references_json", "[]") or "[]")
    return XPost(
        post_id=row["post_id"], text=html.unescape(row.get("text", "")),
        created_at=row.get("created_at", ""), conversation_id=row.get("conversation_id", row["post_id"]),
        contributor_id=row.get("contributor_id", row.get("author_id", "")),
        language=row.get("language", ""),
        references=tuple(Reference(str(item.get("reference_type", item.get("type", ""))), str(item.get("post_id", item.get("id", "")))) for item in references),
        public_metrics=json.loads(row.get("public_metrics_json", "{}") or "{}"),
        query_ids=tuple(part.strip() for part in row.get("query_ids", "").split("|") if part.strip()),
        concept_ids=tuple(part.strip() for part in row.get("concept_ids", "").split("|") if part.strip()),
    )


def _contexts(value: str) -> list[Mapping[str, Any]]:
    try:
        rows = json.loads(value or "[]")
        return [dict(row) for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    except json.JSONDecodeError:
        return []
