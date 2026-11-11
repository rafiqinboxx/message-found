from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Dict, Mapping, Sequence


X_POST_READ_USD = 0.005
X_USER_READ_USD = 0.010


@dataclass(frozen=True)
class ResearchConcept:
    concept_id: str
    label: str
    base_query: str


@dataclass(frozen=True)
class XDiagnosticConfig:
    diagnostic_id: str
    company_name: str
    sector_context: str
    topic: str
    target_market: str
    output_dir: Path
    lookback_days: int
    target_substantive_units: int
    anchor_results_per_query: int
    direct_reply_results_per_query: int
    quote_results_per_query: int
    anchors_per_concept: int
    conversation_results_per_query: int
    pagination_pages_by_role: Mapping[str, int]
    pagination_posts_by_role: Mapping[str, int]
    max_context_reads: int
    max_units_per_conversation: int
    non_primary_review_sample: int
    review_seed: str
    classifier_batch_size: int
    provider: str
    model: str
    operating_profile: Mapping[str, Any]
    maximum_retries: int
    request_timeout_seconds: float
    max_model_spend_usd: float
    max_total_spend_usd: float
    pricing_per_million_tokens_usd: Mapping[str, float]
    pricing_basis: str
    concepts: Sequence[ResearchConcept]

    def validate(self) -> None:
        if not self.diagnostic_id or not self.company_name or not self.sector_context:
            raise ValueError("diagnostic_id, company_name and sector_context are required")
        if not self.topic or not self.target_market:
            raise ValueError("topic and target_market are required")
        if not 1 <= self.target_substantive_units <= 1000:
            raise ValueError("target_substantive_units must be between 1 and 1000")
        result_limits = (
            self.anchor_results_per_query, self.direct_reply_results_per_query,
            self.quote_results_per_query, self.conversation_results_per_query,
        )
        if any(not 10 <= value <= 100 for value in result_limits):
            raise ValueError("all X query result limits must be between 10 and 100")
        if not 1 <= self.anchors_per_concept <= 10:
            raise ValueError("anchors_per_concept must be between 1 and 10")
        if self.lookback_days <= 0 or self.classifier_batch_size <= 0:
            raise ValueError("lookback_days and classifier_batch_size must be positive")
        if self.max_model_spend_usd <= 0 or self.max_total_spend_usd > 5:
            raise ValueError("diagnostic spend settings must be positive and at most $5 total")
        roles = {
            "TOPICAL_ANCHOR", "DIRECT_REPLY_SUPPLEMENT",
            "QUOTE_CONTRIBUTION", "ANCHOR_CONVERSATION_EXPANSION",
        }
        if set(self.pagination_pages_by_role) != roles or set(self.pagination_posts_by_role) != roles:
            raise ValueError("pagination bounds must cover every X discovery role")
        if any(int(value) <= 0 for value in self.pagination_pages_by_role.values()):
            raise ValueError("pagination page bounds must be positive")
        if any(int(value) < 10 for value in self.pagination_posts_by_role.values()):
            raise ValueError("pagination post bounds must permit at least one X page")
        per_page_by_role = {
            "TOPICAL_ANCHOR": self.anchor_results_per_query,
            "DIRECT_REPLY_SUPPLEMENT": self.direct_reply_results_per_query,
            "QUOTE_CONTRIBUTION": self.quote_results_per_query,
            "ANCHOR_CONVERSATION_EXPANSION": self.conversation_results_per_query,
        }
        for role in roles:
            billable_ceiling = int(self.pagination_pages_by_role[role]) * int(per_page_by_role[role])
            if int(self.pagination_posts_by_role[role]) < billable_ceiling:
                raise ValueError(f"pagination post cap undercounts possible returned resources for {role}")
        maximum_post_resources = (
            len(self.concepts) * sum(int(value) for value in self.pagination_posts_by_role.values())
            + self.max_context_reads
        )
        maximum_x_spend = maximum_post_resources * X_POST_READ_USD
        if maximum_x_spend + self.max_model_spend_usd > self.max_total_spend_usd:
            raise ValueError("configured maximum X resources plus model spend exceed total diagnostic ceiling")
        approved = {
            "google_gemini": "gemini-3.6-flash",
            "openai": "gpt-5.6-sol",
        }
        if approved.get(self.provider) != self.model:
            raise ValueError("X qualification provider/model is not an approved configured pair")
        parameters = self.operating_profile.get("parameters", {})
        required_parameter = "thinking_config" if self.provider == "google_gemini" else "reasoning_effort"
        if not isinstance(parameters, dict) or required_parameter not in parameters:
            raise ValueError(f"an explicit {self.provider} {required_parameter} is required")
        ids = [item.concept_id for item in self.concepts]
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("concept IDs must be present and unique")

    def snapshot(self) -> Dict[str, Any]:
        return {
            **self.__dict__,
            "output_dir": str(self.output_dir),
            "concepts": [item.__dict__ for item in self.concepts],
        }


def load_config(path: Path) -> XDiagnosticConfig:
    raw = json.loads(path.read_text(encoding="utf-8"))
    config = XDiagnosticConfig(
        diagnostic_id=str(raw["diagnostic_id"]),
        company_name=str(raw["company_name"]), sector_context=str(raw["sector_context"]),
        topic=str(raw["topic"]),
        target_market=str(raw["target_market"]), output_dir=Path(raw["output_dir"]),
        lookback_days=int(raw["lookback_days"]),
        target_substantive_units=int(raw["target_substantive_units"]),
        anchor_results_per_query=int(raw["anchor_results_per_query"]),
        direct_reply_results_per_query=int(raw["direct_reply_results_per_query"]),
        quote_results_per_query=int(raw["quote_results_per_query"]),
        anchors_per_concept=int(raw["anchors_per_concept"]),
        conversation_results_per_query=int(raw["conversation_results_per_query"]),
        pagination_pages_by_role={
            str(key): int(value) for key, value in raw["pagination_pages_by_role"].items()
        },
        pagination_posts_by_role={
            str(key): int(value) for key, value in raw["pagination_posts_by_role"].items()
        },
        max_context_reads=int(raw["max_context_reads"]),
        max_units_per_conversation=int(raw["max_units_per_conversation"]),
        non_primary_review_sample=int(raw["non_primary_review_sample"]),
        review_seed=str(raw["review_seed"]),
        classifier_batch_size=int(raw["classifier_batch_size"]),
        provider=str(raw["classifier"]["provider"]), model=str(raw["classifier"]["model"]),
        operating_profile=dict(raw["classifier"]["operating_profile"]),
        maximum_retries=int(raw["classifier"]["maximum_retries"]),
        request_timeout_seconds=float(raw["classifier"]["request_timeout_seconds"]),
        max_model_spend_usd=float(raw["classifier"]["max_model_spend_usd"]),
        max_total_spend_usd=float(raw["max_total_spend_usd"]),
        pricing_per_million_tokens_usd=dict(raw["classifier"]["pricing_per_million_tokens_usd"]),
        pricing_basis=str(raw["classifier"]["pricing_basis"]),
        concepts=tuple(ResearchConcept(**item) for item in raw["concepts"]),
    )
    config.validate()
    return config
