from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
from typing import Any, Dict, Mapping, Sequence


OBJECT_TYPES = {"ORIGINAL", "REPLY", "QUOTE"}
RELEVANCE_VALUES = {"PRIMARY", "SECONDARY", "LOW"}
EVIDENCE_BASES = {"DIRECT", "CONTEXT_SUPPORTED"}
RICHNESS_VALUES = {"HIGH", "MEDIUM", "LOW"}


def stable_evidence_id(post_id: str) -> str:
    digest = hashlib.sha256(f"x\0{post_id}".encode("utf-8")).hexdigest()[:20]
    return f"X-{digest}"


@dataclass(frozen=True)
class Reference:
    reference_type: str
    post_id: str


@dataclass(frozen=True)
class XPost:
    post_id: str
    text: str
    created_at: str
    conversation_id: str
    contributor_id: str = ""
    language: str = ""
    references: Sequence[Reference] = field(default_factory=tuple)
    public_metrics: Mapping[str, int] = field(default_factory=dict)
    query_ids: Sequence[str] = field(default_factory=tuple)
    concept_ids: Sequence[str] = field(default_factory=tuple)

    @property
    def object_type(self) -> str:
        types = {reference.reference_type for reference in self.references}
        if "replied_to" in types:
            return "REPLY"
        if "quoted" in types:
            return "QUOTE"
        # Expansion-free discovery does not return relationship IDs. Query
        # provenance still identifies the mutually exclusive search surface.
        if any(query_id.endswith(("_reply_supplement", "_conversation_replies")) for query_id in self.query_ids):
            return "REPLY"
        if any(query_id.endswith("_quote") for query_id in self.query_ids):
            return "QUOTE"
        return "ORIGINAL"

    @property
    def source_url(self) -> str:
        return f"https://x.com/i/web/status/{self.post_id}"

    def to_dict(self) -> Dict[str, Any]:
        row = asdict(self)
        row["references"] = [asdict(item) for item in self.references]
        return row

    @classmethod
    def from_dict(cls, row: Mapping[str, Any]) -> "XPost":
        return cls(
            post_id=str(row["post_id"]), text=str(row.get("text", "")),
            created_at=str(row.get("created_at", "")),
            conversation_id=str(row.get("conversation_id", row["post_id"])),
            contributor_id=str(row.get("contributor_id", row.get("author_id", ""))),
            language=str(row.get("language", "")),
            references=tuple(Reference(
                reference_type=str(item["reference_type"]), post_id=str(item["post_id"])
            ) for item in row.get("references", [])),
            public_metrics=dict(row.get("public_metrics", {})),
            query_ids=tuple(row.get("query_ids", [])),
            concept_ids=tuple(row.get("concept_ids", [])),
        )


@dataclass(frozen=True)
class ContextObject:
    evidence_id: str
    context_post_id: str
    role: str
    text: str
    created_at: str
    source_url: str
    available: bool

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EvidenceUnit:
    evidence_id: str
    post: XPost
    context: Sequence[ContextObject] = field(default_factory=tuple)
    diagnostic_flags: Sequence[str] = field(default_factory=tuple)
    market_signals: Sequence[str] = field(default_factory=tuple)

    def classification_item(
        self, topic: str, market: str, company_name: str = "",
        sector_context: str = "",
    ) -> Dict[str, Any]:
        return {
            "item_id": self.evidence_id,
            "company_name": company_name,
            "sector_context": sector_context,
            "topic": topic,
            "target_market": market,
            "object_type": self.post.object_type,
            "verbatim_evidence": self.post.text,
            "context_objects": [
                {"role": item.role, "text": item.text}
                for item in self.context if item.available
            ],
            "research_concepts": list(self.post.concept_ids),
            "query_provenance": list(self.post.query_ids),
        }


@dataclass(frozen=True)
class Classification:
    evidence_id: str
    relevance: str
    evidence_basis: str
    richness: str
    language: str
    consequence_or_outcome: str
    reason_short: str

    qualification: Mapping[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if self.relevance not in RELEVANCE_VALUES:
            raise ValueError(f"invalid relevance: {self.relevance}")
        if self.evidence_basis not in EVIDENCE_BASES:
            raise ValueError(f"invalid evidence_basis: {self.evidence_basis}")
        if self.richness not in RICHNESS_VALUES:
            raise ValueError(f"invalid richness: {self.richness}")
        if self.consequence_or_outcome not in {"YES", "NO"}:
            raise ValueError("invalid consequence_or_outcome")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
