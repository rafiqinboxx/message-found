from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any, Dict, List, Mapping, Protocol, Sequence

from audience_intelligence.qualification import item_schema, INSTRUCTIONS, provider_version, instructions_for
from audience_intelligence.country_free import comment_instructions, plan_instructions

from .models import (
    CommentAnalysis,
    CommentRecord,
    ResearchRequest,
    SearchFamily,
    SourceAssessment,
    TopicInterpretation,
    VideoMetadata,
)
from .provider_contract import (
    COMMENT_INSTRUCTIONS,
    COMMENT_ITEM,
    PLAN_INSTRUCTIONS,
    PLAN_ITEM,
    SOURCE_INSTRUCTIONS,
    SOURCE_ITEM,
    TOPIC_INSTRUCTIONS,
    TOPIC_ITEM,
    StructuredOutputError,
    validate_rows_exactly_once,
    wrapper_schema,
)


class ProviderBoundaryError(RuntimeError):
    def __init__(self, message: str, **telemetry: Any) -> None:
        super().__init__(message)
        self.telemetry = dict(telemetry)


class ProviderSpendLimitError(RuntimeError):
    pass


@dataclass(frozen=True)
class StructuredRequest:
    stage: str
    provider_id: str
    model_id: str
    instructions: str
    schema: Mapping[str, Any]
    schema_name: str
    input_key: str
    items: Sequence[Mapping[str, Any]]
    operating_profile: Mapping[str, Any]
    maximum_retries: int
    request_timeout_seconds: float
    #: Context shared by every item in this request, serialised **once** at the
    #: request level rather than copied into each item. Semantically identical for
    #: the model; the difference is only how many times the same bytes are sent.
    #: Paid smoke run 3 died because a 1,710-byte shared context was duplicated
    #: into all 25 items of one YouTube relevance batch.
    context: Mapping[str, Any] | None = None
    #: Empty for historical requests. The prospective company-understanding stage
    #: permits only the provider's native web_search capability.
    tools: Sequence[Mapping[str, Any]] = field(default_factory=tuple)
    include: Sequence[str] = field(default_factory=tuple)


@dataclass(frozen=True)
class StructuredResponse:
    rows: Sequence[Mapping[str, Any]]
    returned_model: str
    api_call_count: int = 1
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    billable_output_tokens: int | None = None
    provider_reported_cost_usd: float | None = None
    estimated_cost_usd: float | None = None
    pricing_basis: str | None = None
    retries: int = 0
    retry_backoff_seconds: float = 0.0
    timeouts: int = 0
    malformed_responses: int = 0
    rate_limits: int = 0
    provider_errors: int = 0
    attempt_timings: Sequence[Mapping[str, Any]] = field(default_factory=tuple)
    successful_attempt_wait_seconds: float = 0.0
    failed_attempt_wait_seconds: float = 0.0
    metadata: Mapping[str, Any] = field(default_factory=dict)


class StructuredTransport(Protocol):
    def request(self, request: StructuredRequest) -> StructuredResponse:
        ...


class StructuredProductionProvider:
    """Provider-neutral implementation of the frozen V3 semantic contract."""

    provider_name = ""
    qualified_depth = False
    #: New runs (`classification_contract` = CLASSIFICATION_ITEM_ID_CONTRACT): source-relevance and comment-analysis
    #: schemas restrict `item_id` to the request's own IDs. Off for historical runs (their request bytes are unchanged).
    classification_item_id_enum = False

    def __init__(
        self,
        model: str,
        transport: StructuredTransport,
        *,
        operating_profile: Mapping[str, Any],
        maximum_retries: int = 2,
        request_timeout_seconds: float = 90,
    ) -> None:
        if not model.strip():
            raise ValueError("model is required")
        if not operating_profile or not str(operating_profile.get("profile_id", "")).strip():
            raise ValueError("an explicit operating_profile with profile_id is required")
        self.model_name = model
        self.transport = transport
        self.operating_profile = dict(operating_profile)
        self.maximum_retries = int(maximum_retries)
        self.request_timeout_seconds = float(request_timeout_seconds)
        self._telemetry: List[Dict[str, Any]] = []
        self._spend_ceiling: float | None = None
        self._estimated_spend = 0.0

    def configure_spend_limit(
        self, cost_purpose: str, ceiling_usd: float, spent_so_far_usd: float = 0.0
    ) -> None:
        self._spend_ceiling = ceiling_usd if cost_purpose == "TEST" else None
        self._estimated_spend = float(spent_so_far_usd)

    def estimated_spend_usd(self) -> float:
        return self._estimated_spend

    def interpret_topic(self, request: ResearchRequest) -> TopicInterpretation:
        rows = self._call(
            stage="topic_interpretation",
            instructions=TOPIC_INSTRUCTIONS,
            item_schema=TOPIC_ITEM,
            schema_name="production_topic_interpretation",
            input_key="topics",
            items=[{
                "item_id": "topic", "company_name": request.company_name,
                "sector_context": request.sector_context, "keyword": request.keyword,
                "target_market": request.target_market,
            }],
        )
        row = rows[0]
        result = TopicInterpretation(
            status=row["status"], interpreted_topic=row["interpreted_topic"],
            ambiguity_reason=row["ambiguity_reason"],
            clarification_question=row["clarification_question"],
        )
        result.validate()
        return result

    def plan_searches(
        self, request: ResearchRequest, interpretation: TopicInterpretation, family_count: int,
        correction: str = "",
    ) -> List[SearchFamily]:
        """Plan the search families.

        ``correction`` is non-empty only on a single bounded re-request after a
        LOCAL contract gate refused the first plan. It tells the model exactly what
        was wrong. Because it enters the request items, the operation key changes and
        the ledger treats it as a distinct attempt rather than replaying the first.
        No provider dispatch has been made against the rejected plan, so this costs
        one Sol call and risks nothing.
        """
        item_schema = {
            **PLAN_ITEM,
            "properties": {
                **PLAN_ITEM["properties"],
                "families": {
                    **PLAN_ITEM["properties"]["families"],
                    "minItems": family_count,
                    "maxItems": family_count,
                },
            },
        }
        rows = self._call(
            stage="semantic_search_planning",
            instructions=plan_instructions(PLAN_INSTRUCTIONS, provider_version(self) if getattr(self, 'qualified_depth', False) else None),
            item_schema=item_schema,
            schema_name="production_search_planning",
            input_key="research_requests",
            items=[{
                "item_id": "plan", "keyword": request.keyword,
                "company_name": request.company_name,
                "sector_context": request.sector_context,
                "interpreted_topic": interpretation.interpreted_topic,
                "target_market": request.target_market, "family_count": str(family_count),
                **({"correction_required": correction} if correction else {}),
            }],
        )
        families = [SearchFamily(**row) for row in rows[0]["families"]]
        family_ids = [row.family_id for row in families]
        if len(set(family_ids)) != len(family_ids):
            raise StructuredOutputError("search planning returned duplicate family IDs")
        return families

    def source_items(
        self,
        request: ResearchRequest,
        interpretation: TopicInterpretation,
        videos: Sequence[VideoMetadata],
    ) -> List[Dict[str, Any]]:
        """The source-relevance items for these videos. One definition, reused."""
        return [{
            "item_id": video.video_id,
            "company_name": request.company_name,
            "sector_context": request.sector_context,
            "keyword": request.keyword,
            "interpreted_topic": interpretation.interpreted_topic,
            "target_market": request.target_market,
            "title": video.title,
            "description": video.description,
            "search_family_ids": " | ".join(video.search_family_ids),
        } for video in videos]

    def build_source_request(
        self,
        request: ResearchRequest,
        interpretation: TopicInterpretation,
        videos: Sequence[VideoMetadata],
        *,
        context: Mapping[str, Any] | None = None,
    ) -> StructuredRequest:
        """The request `assess_sources` would send, so its size can be measured.

        Mirrors ``XEvidenceClassifier.build_request``, which is what
        ``pack_x_sol_batches`` measures on the X side.
        """
        items = self.source_items(request, interpretation, videos)
        return StructuredRequest(
            stage="source_relevance", provider_id=self.provider_name,
            model_id=self.model_name, instructions=SOURCE_INSTRUCTIONS,
            schema=wrapper_schema(SOURCE_ITEM, count=len(items), item_ids=self._item_ids(items)),
            schema_name="production_source_relevance",
            input_key="sources", items=items, context=context,
            operating_profile=self.operating_profile,
            maximum_retries=self.maximum_retries,
            request_timeout_seconds=self.request_timeout_seconds,
        )

    def assess_sources(
        self,
        request: ResearchRequest,
        interpretation: TopicInterpretation,
        videos: Sequence[VideoMetadata],
    ) -> List[SourceAssessment]:
        items = self.source_items(request, interpretation, videos)
        rows = self._call(
            stage="source_relevance", instructions=SOURCE_INSTRUCTIONS,
            item_schema=SOURCE_ITEM, schema_name="production_source_relevance",
            input_key="sources", items=items,
        )
        results = [SourceAssessment(
            video_id=row["item_id"], relevance=row["relevance"],
            reason_short=row["reason_short"],
        ) for row in rows]
        for result in results:
            result.validate()
        return results

    def comment_items(
        self,
        request: ResearchRequest,
        interpretation: TopicInterpretation,
        comments: Sequence[CommentRecord],
    ) -> List[Dict[str, Any]]:
        """The comment-analysis items for these comments. One definition, reused."""
        return [{
            "item_id": comment.comment_id,
            "company_name": request.company_name,
            "sector_context": request.sector_context,
            "keyword": request.keyword,
            "interpreted_topic": interpretation.interpreted_topic,
            "target_market": request.target_market,
            "comment_text": comment.comment_text,
            "video_title": comment.video_title,
        } for comment in comments]

    def build_comment_request(
        self,
        request: ResearchRequest,
        interpretation: TopicInterpretation,
        comments: Sequence[CommentRecord],
        *,
        context: Mapping[str, Any] | None = None,
    ) -> StructuredRequest:
        """The request `analyze_comments` would send, so its size can be measured."""
        items = self.comment_items(request, interpretation, comments)
        return StructuredRequest(
            stage="comment_analysis", provider_id=self.provider_name,
            model_id=self.model_name, instructions=comment_instructions(COMMENT_INSTRUCTIONS, provider_version(self) if self.qualified_depth else None) + (instructions_for(provider_version(self)) if self.qualified_depth else ""),
            schema=wrapper_schema(item_schema(COMMENT_ITEM, self.qualified_depth, provider_version(self)), count=len(items),
                                  item_ids=self._item_ids(items)),
            schema_name="production_comment_analysis",
            input_key="comments", items=items, context=context,
            operating_profile=self.operating_profile,
            maximum_retries=self.maximum_retries,
            request_timeout_seconds=self.request_timeout_seconds,
        )

    def analyze_comments(
        self,
        request: ResearchRequest,
        interpretation: TopicInterpretation,
        comments: Sequence[CommentRecord],
    ) -> List[CommentAnalysis]:
        items = self.comment_items(request, interpretation, comments)
        rows = self._call(
            stage="comment_analysis", instructions=comment_instructions(COMMENT_INSTRUCTIONS, provider_version(self) if self.qualified_depth else None) + (instructions_for(provider_version(self)) if self.qualified_depth else ""),
            item_schema=item_schema(COMMENT_ITEM, self.qualified_depth, provider_version(self)), schema_name="production_comment_analysis",
            input_key="comments", items=items,
        )
        results = [CommentAnalysis(
            comment_id=row["item_id"], relevance=row["relevance"],
            evidence_basis=row["evidence_basis"], richness=row["richness"],
            language=row["language"], reason_short=row["reason_short"],
            qualification=row.get("qualification", {}),
        ) for row in rows]
        for result in results:
            result.validate()
        return results

    def telemetry(self) -> List[Dict[str, Any]]:
        return list(self._telemetry)

    def _item_ids(self, items: Sequence[Mapping[str, Any]], stage: str = "") -> List[str] | None:
        if not self.classification_item_id_enum or (stage and stage not in {"source_relevance", "comment_analysis"}):
            return None
        return [str(item["item_id"]) for item in items]

    def _call(
        self,
        *,
        stage: str,
        instructions: str,
        item_schema: Mapping[str, Any],
        schema_name: str,
        input_key: str,
        items: Sequence[Mapping[str, Any]],
        context: Mapping[str, Any] | None = None,
    ) -> List[Dict[str, Any]]:
        if self._spend_ceiling is not None and self._estimated_spend >= self._spend_ceiling:
            raise ProviderSpendLimitError(
                f"TEST model spend ceiling already reached before {stage}"
            )
        maximum_api_calls = self.maximum_retries + 1
        api_calls_used = 0
        malformed_retry_index = 0
        while api_calls_used < maximum_api_calls:
            remaining_http_retries = max(0, maximum_api_calls - api_calls_used - 1)
            request = StructuredRequest(
                stage=stage, provider_id=self.provider_name, model_id=self.model_name,
                instructions=instructions,
                schema=wrapper_schema(item_schema, count=len(items), item_ids=self._item_ids(items, stage)),
                schema_name=schema_name, input_key=input_key, items=items,
                context=context,
                operating_profile=self.operating_profile,
                maximum_retries=remaining_http_retries,
                request_timeout_seconds=self.request_timeout_seconds,
            )
            started = time.perf_counter()
            response: StructuredResponse | None = None
            try:
                response = self.transport.request(request)
                api_calls_used += max(1, int(response.api_call_count or 1))
                if not _model_matches(self.model_name, response.returned_model):
                    raise ProviderBoundaryError(
                        f"returned model mismatch: requested={self.model_name}, "
                        f"returned={response.returned_model or '[missing]'}",
                        api_call_count=response.api_call_count,
                    )
                # The schema actually sent (including any per-request ID enum) plus exact completeness and uniqueness.
                rows = validate_rows_exactly_once(
                    list(response.rows), [str(item["item_id"]) for item in items],
                    request.schema["properties"]["classifications"]["items"],
                )
            except Exception as exc:
                elapsed = time.perf_counter() - started
                details = dict(getattr(exc, "telemetry", {}))
                if response is None:
                    api_calls_used += max(1, int(details.get("api_call_count", 1) or 1))
                malformed = isinstance(exc, StructuredOutputError)
                can_retry_malformed = malformed and api_calls_used < maximum_api_calls
                retry_delay = float(2**malformed_retry_index) if can_retry_malformed else 0.0
                if can_retry_malformed:
                    malformed_retry_index += 1
                prior_retries = int(
                    details.get(
                        "retries", response.retries if response is not None else 0
                    ) or 0
                )
                prior_backoff = float(
                    details.get(
                        "retry_backoff_seconds",
                        response.retry_backoff_seconds if response is not None else 0.0,
                    ) or 0.0
                )
                self._telemetry.append(self._telemetry_row(
                    stage, len(items), elapsed, response=response, failed=True,
                    overrides={
                        **details,
                        "retries": prior_retries + int(can_retry_malformed),
                        "retry_backoff_seconds": prior_backoff + retry_delay,
                        "model_response_retries": int(can_retry_malformed),
                        "malformed_responses": max(
                            int(details.get("malformed_responses", 0) or 0), int(malformed)
                        ),
                        "provider_errors": max(
                            int(details.get("provider_errors", 0) or 0), int(not malformed)
                        ),
                    },
                ))
                if response is not None:
                    self._add_response_cost(response)
                if not can_retry_malformed:
                    raise
                if (
                    self._spend_ceiling is not None
                    and self._estimated_spend >= self._spend_ceiling
                ):
                    raise ProviderSpendLimitError(
                        f"TEST model spend ceiling already reached before retrying {stage}"
                    ) from exc
                time.sleep(retry_delay)
                continue
            elapsed = time.perf_counter() - started
            self._add_response_cost(response)
            self._telemetry.append(self._telemetry_row(
                stage, len(items), elapsed, response=response, failed=False,
                overrides={"model_response_retries": 0},
            ))
            return rows
        raise AssertionError("unreachable structured-response retry loop")

    def _add_response_cost(self, response: StructuredResponse) -> None:
        known = response.provider_reported_cost_usd
        if known is None:
            known = response.estimated_cost_usd
        if known is not None:
            self._estimated_spend += float(known)

    def _telemetry_row(
        self,
        stage: str,
        item_count: int,
        elapsed: float,
        *,
        response: StructuredResponse | None,
        failed: bool,
        overrides: Mapping[str, Any] | None = None,
    ) -> Dict[str, Any]:
        values: Dict[str, Any] = {
            "api_call_count": 0, "input_tokens": None, "cached_input_tokens": None,
            "output_tokens": None, "reasoning_tokens": None,
            "billable_output_tokens": None,
            "provider_reported_cost_usd": None, "estimated_cost_usd": None,
            "pricing_basis": None, "retries": 0, "retry_backoff_seconds": 0.0,
            "timeouts": 0, "malformed_responses": 0, "rate_limits": 0,
            "provider_errors": 0,
            "attempt_timings": (), "successful_attempt_wait_seconds": 0.0,
            "failed_attempt_wait_seconds": 0.0,
        }
        if response is not None:
            for name in values:
                values[name] = getattr(response, name)
            metadata = dict(response.metadata or {})
            values.update({
                "transport_transformations": list(
                    metadata.get("transport_transformations", []) or []
                ),
                "verbal_constraint_preserved": bool(
                    metadata.get("verbal_constraint_preserved", False)
                ),
                "canonical_post_validation": bool(
                    metadata.get("canonical_post_validation", False)
                ),
            })
        if overrides:
            values.update(overrides)
        return {
            "provider": self.provider_name,
            "model": self.model_name,
            "returned_model": response.returned_model if response else "",
            "operating_profile": self.operating_profile,
            "stage": stage,
            **values,
            "wall_clock_seconds": elapsed,
            "items_requested": item_count,
            "comments_processed": item_count if stage == "comment_analysis" and not failed else 0,
            "failed": failed,
        }


def _model_matches(requested: str, returned: str) -> bool:
    normalized = returned.removeprefix("models/")
    return bool(returned) and normalized == requested


def validate_operating_profile(
    profile: Mapping[str, Any], *, required: set[str], allowed: set[str]
) -> None:
    parameters = profile.get("parameters")
    if not isinstance(parameters, dict):
        raise ValueError("operating_profile.parameters must be an object")
    missing = sorted(required - set(parameters))
    unexpected = sorted(set(parameters) - allowed)
    if missing:
        raise ValueError("operating profile missing provider settings: " + ", ".join(missing))
    if unexpected:
        raise ValueError("unsupported provider operating settings: " + ", ".join(unexpected))
