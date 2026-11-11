from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence


RELEVANCE_VALUES = {"PRIMARY", "SECONDARY", "LOW"}
EVIDENCE_BASIS_VALUES = {"DIRECT", "CONTEXT_SUPPORTED"}
RICHNESS_VALUES = {"HIGH", "MEDIUM", "LOW"}
SOURCE_RELEVANCE_VALUES = {"RELEVANT", "ADJACENT", "IRRELEVANT"}


@dataclass(frozen=True)
class ResearchRequest:
    keyword: str
    target_market: str
    depth: int
    cost_purpose: str = "TEST"
    company_name: str = ""
    sector_context: str = ""

    def validate(self) -> None:
        if not self.keyword.strip():
            raise ValueError("keyword is required")
        if not self.target_market.strip():
            raise ValueError("target_market is required")
        if self.sector_context.strip() and not self.company_name.strip():
            raise ValueError("company_name is required when sector_context is supplied")
        if self.depth <= 0:
            raise ValueError("depth must be positive")
        # PHASE2C_LIVE marks the approved paid customer-path run. It is deliberately
        # distinct from TEST: a live run must not declare itself a test, and its
        # model-spend ceiling comes from the Phase 2C configuration rather than the
        # standalone runner's TEST constant. TEST itself is unchanged everywhere.
        if self.cost_purpose not in {"TEST", "DEMO", "COMMERCIAL", "PHASE2C_LIVE"}:
            raise ValueError("cost_purpose must be TEST, DEMO, COMMERCIAL, or PHASE2C_LIVE")


@dataclass(frozen=True)
class TopicInterpretation:
    status: str
    interpreted_topic: str
    ambiguity_reason: str = ""
    clarification_question: str = ""

    def validate(self) -> None:
        if self.status not in {"PROCEED", "CLARIFY"}:
            raise ValueError("topic status must be PROCEED or CLARIFY")
        if self.status == "PROCEED" and not self.interpreted_topic.strip():
            raise ValueError("interpreted_topic is required when proceeding")
        if self.status == "CLARIFY" and not self.clarification_question.strip():
            raise ValueError("clarification_question is required for ambiguous input")


@dataclass(frozen=True)
class SearchFamily:
    family_id: str
    concept: str
    query: str
    source_format_intent: str = ""


@dataclass(frozen=True)
class VideoMetadata:
    video_id: str
    channel_id: str
    title: str
    description: str
    channel_name: str
    view_count: Optional[int]
    comment_count: Optional[int]
    duration_seconds: Optional[int]
    publish_date: str
    source_url: str
    search_family_ids: List[str] = field(default_factory=list)

    @classmethod
    def from_mapping(cls, row: Mapping[str, Any]) -> "VideoMetadata":
        return cls(
            video_id=str(row["video_id"]),
            channel_id=str(row.get("channel_id", "")),
            title=str(row.get("title", "")),
            description=str(row.get("description", "")),
            channel_name=str(row.get("channel_name", row.get("channel_title", ""))),
            view_count=_optional_int(row.get("view_count")),
            comment_count=_optional_int(row.get("comment_count")),
            duration_seconds=_optional_int(row.get("duration_seconds")),
            publish_date=str(row.get("publish_date", row.get("published_at", ""))),
            source_url=str(row.get("source_url", f"https://www.youtube.com/watch?v={row['video_id']}")),
            search_family_ids=list(row.get("search_family_ids", [])),
        )


@dataclass(frozen=True)
class SourceAssessment:
    video_id: str
    relevance: str
    reason_short: str

    def validate(self) -> None:
        if self.relevance not in SOURCE_RELEVANCE_VALUES:
            raise ValueError(f"invalid source relevance: {self.relevance}")


@dataclass(frozen=True)
class CommentRecord:
    comment_id: str
    comment_text: str
    video_id: str
    channel_id: str
    channel_name: str
    video_title: str
    source_url: str
    published_at: str = ""
    like_count: Optional[int] = None
    retrieval_order: int = 0
    contributor_id: str = ""

    @classmethod
    def from_mapping(cls, row: Mapping[str, Any]) -> "CommentRecord":
        return cls(
            comment_id=str(row["comment_id"]),
            comment_text=str(row.get("comment_text", "")),
            video_id=str(row["video_id"]),
            channel_id=str(row.get("channel_id", "")),
            channel_name=str(row.get("channel_name", row.get("video_channel", ""))),
            video_title=str(row.get("video_title", "")),
            source_url=str(row.get("source_url", row.get("video_url", ""))),
            published_at=str(row.get("published_at", row.get("comment_published_at", ""))),
            like_count=_optional_int(row.get("like_count")),
            retrieval_order=int(row.get("retrieval_order", 0) or 0),
            contributor_id=str(row.get("contributor_id", "")),
        )


@dataclass(frozen=True)
class CommentPage:
    video_id: str
    comments: List[CommentRecord]
    next_page_token: Optional[str]
    accessible: bool = True
    inaccessible_reason: str = ""


@dataclass(frozen=True)
class CommentAnalysis:
    comment_id: str
    relevance: str
    evidence_basis: str
    richness: str
    language: str
    reason_short: str

    qualification: Mapping[str, Any] = field(default_factory=dict)
    market_metadata: Sequence[Mapping[str, Any]] = field(default_factory=tuple)

    def validate(self) -> None:
        if self.relevance not in RELEVANCE_VALUES:
            raise ValueError(f"invalid comment relevance: {self.relevance}")
        if self.evidence_basis not in EVIDENCE_BASIS_VALUES:
            raise ValueError(f"invalid evidence basis: {self.evidence_basis}")
        if self.richness not in RICHNESS_VALUES:
            raise ValueError(f"invalid richness: {self.richness}")


@dataclass
class SourceState:
    video: VideoMetadata
    assessment: SourceAssessment
    next_page_token: Optional[str] = None
    started: bool = False
    exhausted: bool = False
    inaccessible: bool = False
    inaccessible_reason: str = ""
    raw_collected: int = 0
    substantive_analyzed: int = 0
    primary_count: int = 0

    @property
    def primary_rate(self) -> float:
        return self.primary_count / self.substantive_analyzed if self.substantive_analyzed else 0.0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "video": asdict(self.video),
            "assessment": asdict(self.assessment),
            "next_page_token": self.next_page_token,
            "started": self.started,
            "exhausted": self.exhausted,
            "inaccessible": self.inaccessible,
            "inaccessible_reason": self.inaccessible_reason,
            "raw_collected": self.raw_collected,
            "substantive_analyzed": self.substantive_analyzed,
            "primary_count": self.primary_count,
        }

    @classmethod
    def from_mapping(cls, row: Mapping[str, Any]) -> "SourceState":
        return cls(
            video=VideoMetadata.from_mapping(row["video"]),
            assessment=SourceAssessment(**row["assessment"]),
            next_page_token=row.get("next_page_token"),
            started=bool(row.get("started")),
            exhausted=bool(row.get("exhausted")),
            inaccessible=bool(row.get("inaccessible")),
            inaccessible_reason=str(row.get("inaccessible_reason", "")),
            raw_collected=int(row.get("raw_collected", 0)),
            substantive_analyzed=int(row.get("substantive_analyzed", 0)),
            primary_count=int(row.get("primary_count", 0)),
        )


def stable_evidence_id(comment: CommentRecord) -> str:
    raw = f"{comment.video_id}\0{comment.comment_id}".encode("utf-8")
    return "AI-" + hashlib.sha256(raw).hexdigest()[:20].upper()


def _optional_int(value: Any) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
