from __future__ import annotations
from audience_intelligence.depth import counting_contract
from audience_intelligence.qualification import provider_version, qualifies_row

from collections import Counter
from contextlib import nullcontext
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from audience_intelligence.output import write_csv, write_json

from .checkpoint import CheckpointStore
from .collector import AdaptiveRetainedCollector
from .config import ProductionConfig
from .interfaces import ConversationGateway, SemanticProvider
from .models import (
    ResearchRequest,
    SearchFamily,
    SourceAssessment,
    SourceState,
    TopicInterpretation,
    VideoMetadata,
    stable_evidence_id,
    CommentRecord,
)
from .telemetry import summarize_model_telemetry


ANALYZED_COLUMNS = [
    "evidence_id", "comment_id", "comment_text", "video_id", "channel_id", "channel_name",
    "video_title", "source_url", "published_at", "like_count", "retrieval_order",
    "relevance", "evidence_basis", "richness", "language", "reason_short",
]
EVIDENCE_COLUMNS = [
    "evidence_id", "verbatim_comment", "video_id", "channel_id", "channel_name",
    "source_title", "source_url", "comment_id", "comment_published_at", "like_count",
    "relevance", "evidence_basis", "richness", "language",
]
SOURCE_COLUMNS = [
    "video_id", "channel_id", "channel_name", "title", "source_url", "description",
    "view_count", "comment_count", "duration_seconds", "publish_date", "search_family_ids",
    "source_relevance", "source_relevance_reason", "comments_accessible", "inaccessible_reason",
    "raw_collected", "substantive_analyzed", "primary_count", "primary_yield_percent",
]
NOTEBOOK_COLUMNS = [
    "evidence_id", "AUDIENCE_COMMENT_VERBATIM", "video_title", "channel", "source_url",
    "relevance_basis",
]
JUNK_COLUMNS = ["comment_id", "video_id", "reason"]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class ProductionRunner:
    MAX_TEST_MODEL_SPEND_USD = 5.0

    def __init__(
        self,
        config: ProductionConfig,
        provider: SemanticProvider,
        gateway: ConversationGateway,
        output_dir: Path,
        *,
        instrumentation: Any | None = None,
        test_spend_ceiling_override_usd: float | None = None,
    ) -> None:
        self.config = config
        self.provider = provider
        self.gateway = gateway
        self.output_dir = output_dir
        self.checkpoints = CheckpointStore(output_dir)
        self.instrumentation = instrumentation
        self.test_spend_ceiling_override_usd = test_spend_ceiling_override_usd
        #: Bounded pre-dispatch re-requests made after a LOCAL contract rejection.
        self._local_retries: list[dict] = []
        #: Incremental YouTube discovery state (new runs only); None for historical runs.
        self._discovery: Dict[str, Any] | None = None

    def run(self, request: ResearchRequest) -> Dict[str, Any]:
        request.validate()
        self.config.validate()
        if (request.cost_purpose == "TEST"
                and self.test_spend_ceiling_override_usd is None
                and self.config.max_model_spend_usd > self.MAX_TEST_MODEL_SPEND_USD):
            raise ValueError(
                "TEST max_model_spend_usd cannot exceed the approved $5.00 ceiling"
            )
        self.output_dir.mkdir(parents=True, exist_ok=True)
        spend_ceiling = (
            self.test_spend_ceiling_override_usd
            if self.test_spend_ceiling_override_usd is not None
            else self.config.max_model_spend_usd
        )
        if spend_ceiling <= 0:
            raise ValueError("model spend ceiling must be positive")
        prepared = self.checkpoints.load_prepared()
        prior_spend = self.checkpoints.load_checkpointed_spend()
        configure_spend = getattr(self.provider, "configure_spend_limit", None)
        if callable(configure_spend):
            configure_spend(
                request.cost_purpose, spend_ceiling, prior_spend
            )
        if prepared:
            self._validate_resume(prepared, request)
            completed = self._completed_result()
            if completed is not None:
                prospective = getattr(self.provider, 'qualified_depth', False)
                if not prospective or request.depth <= completed['metrics']['requested_depth']:
                    return completed
            interpretation, source_states, families = self._restore_prepared(prepared)
            self._discovery = self.checkpoints.load_discovery() or prepared.get("discovery")
        else:
            try:
                with self._measure("ambiguity_semantic_interpretation"):
                    interpretation = self.provider.interpret_topic(request)
            finally:
                self.checkpoints.save_model_spend(self._provider_spend())
            interpretation.validate()
            if interpretation.status == "CLARIFY":
                result = {
                    "status": "clarification_required",
                    "clarification_question": interpretation.clarification_question,
                    "ambiguity_reason": interpretation.ambiguity_reason,
                    "discovery_started": False,
                    "comment_collection_started": False,
                }
                write_json(self.output_dir / "run_state.json", result)
                return result
            try:
                with self._measure("semantic_search_planning"):
                    families = self.provider.plan_searches(
                        request, interpretation, self.config.search_family_count
                    )
                    # SAFE PRE-DISPATCH RECOVERY. The distinctness gate is LOCAL and
                    # runs before any YouTube request is built, so a refusal has cost
                    # nothing but one Sol call. Rather than ending the run, tell the
                    # planner exactly what was wrong and ask once more. Exactly one
                    # retry, and only for a local contract rejection: this never
                    # extends to retrying a billed provider dispatch.
                    try:
                        self._validate_search_plan(families)
                    except ValueError as rejection:
                        self._record_local_retry("semantic_search_planning", str(rejection))
                        families = self.provider.plan_searches(
                            request, interpretation, self.config.search_family_count,
                            correction=(
                                f"The previous plan was refused locally: {rejection}. "
                                "Return one family per approved family, and make every "
                                "concept express its own family's distinct angle so the "
                                "twelve concepts are semantically different from one another."
                            ),
                        )
            finally:
                self.checkpoints.save_model_spend(self._provider_spend())
            self._validate_search_plan(families)
            if self._incremental():
                with self._measure("youtube_discovery_and_metadata"):
                    discovery, deduplicated = self._initial_discovery(families, request)
                raw_discovered = int(discovery["raw_videos_discovered"])
            else:
                with self._measure("youtube_discovery_and_metadata"):
                    discovered = self.gateway.discover_videos(
                        families, request.target_market, self.config.search_results_per_family
                    )
                deduplicated = self._deduplicate(discovered)
                raw_discovered = self._raw_discovery_count(len(discovered))
            videos = self._balanced_candidate_limit(deduplicated, families)
            with self._measure("source_relevance_classification"):
                assessments = self._assess_sources(request, interpretation, videos)
            source_states = self._initial_source_states(videos, assessments)
            relevance_counts = Counter(item.relevance for item in assessments)
            landscape_metrics = {
                "search_families_generated": len(families),
                "raw_videos_discovered": raw_discovered,
                "unique_videos_discovered": len(deduplicated),
                "metadata_candidates_evaluated": len(videos),
                "relevant_sources": relevance_counts.get("RELEVANT", 0),
                "adjacent_sources": relevance_counts.get("ADJACENT", 0),
                "irrelevant_sources": relevance_counts.get("IRRELEVANT", 0),
            }
            prepared = {
                "prepared_at": utc_now(),
                "counting_contract": counting_contract(self.provider),
                "request": asdict(request),
                "config": self.config.as_dict(),
                "interpretation": asdict(interpretation),
                "search_families": [asdict(family) for family in families],
                "videos": [asdict(video) for video in videos],
                "assessments": [asdict(item) for item in assessments],
                "source_states": [source.as_dict() for source in source_states],
                "landscape_metrics": landscape_metrics,
                "model_spend_usd": self._provider_spend(),
            }
            if self._incremental():
                # Every discovered candidate stays available in balanced order; only the first step was assessed.
                first = [video.video_id for video in videos]
                discovery["candidate_order"] = first + [
                    video.video_id for video in self._balanced_candidate_limit(deduplicated, families, limit=len(deduplicated), balance_all=True)
                    if video.video_id not in set(first)]
                discovery["assessments"] = {item.video_id: {"relevance": item.relevance, "reason_short": item.reason_short}
                                            for item in assessments}
                prepared["discovery"] = discovery
                self.checkpoints.save_discovery(discovery)
            self._discovery = prepared.get("discovery")
            self.checkpoints.save_prepared(prepared)

        if not source_states and not self._discovery:
            relevant_found = any(
                row.get("relevance") == "RELEVANT" for row in prepared.get("assessments", [])
            )
            outcome = (
                "INSUFFICIENT_SUBSTANTIVE_COMMENTS"
                if relevant_found
                else "NO_RELEVANT_SOURCES_FOUND"
            )
            with self._measure("evidence_export_generation"):
                return self._finalize(
                    request, interpretation, families, self._empty_collection(), outcome,
                    prepared.get("landscape_metrics", {}),
                )

        collector = AdaptiveRetainedCollector(
            self.config, self.provider, self.gateway, self.checkpoints,
            instrumentation=self.instrumentation,
        )
        expand = (lambda known: self._expand_sources(request, interpretation, families, known)) if self._discovery else None
        with self._measure("retained_comment_collection_total"):
            collection = collector.collect(request, interpretation, source_states, expand=expand)
        landscape = dict(prepared.get("landscape_metrics", {}))
        if self._discovery:
            landscape.update(self._discovery_metrics(self._discovery))
        with self._measure("evidence_export_generation"):
            return self._finalize(
                request, interpretation, families, collection,
                landscape_metrics=landscape,
            )

    # ---- incremental YouTube discovery (new runs; `incremental_discovery`) --------------------------------------
    DISCOVERY_VERSION = "youtube-incremental-discovery-v1"

    def _incremental(self) -> bool:
        return bool(self.config.incremental_discovery and callable(getattr(self.gateway, "search_page", None))
                    and callable(getattr(self.gateway, "video_metadata", None)))

    def _initial_discovery(self, families: Sequence[SearchFamily], request: ResearchRequest):
        """First search page per family (the same requests as before), keeping each family's next-page token."""
        state: Dict[str, Any] = {"version": self.DISCOVERY_VERSION, "families": [], "videos": [], "seen_video_ids": [],
                                 "raw_videos_discovered": 0, "candidate_order": [], "assessments": {}}
        family_by_video: Dict[str, List[str]] = {}
        order: List[str] = []
        for family in families:
            ids, token = self.gateway.search_page(family, request.target_market, self.config.search_results_per_family)
            state["families"].append({"family_id": family.family_id, "pages_read": 1, "tokens_followed": [],
                                      "next_page_token": token if ids else None, "exhausted": not (ids and token)})
            state["raw_videos_discovered"] += len(ids)
            for video_id in ids:
                family_by_video.setdefault(video_id, []).append(family.family_id)
                if video_id not in order:
                    order.append(video_id)
        videos = self.gateway.video_metadata(order, family_by_video) if order else []
        if getattr(self.gateway, "recency_reference", None):
            from .recency import decision
            videos.sort(key=lambda v: decision(v.publish_date, self.gateway.recency_reference) != "RECENT")
        state["seen_video_ids"] = list(order)
        state["videos"] = [asdict(video) for video in videos]
        return state, videos

    def _expand_sources(self, request: ResearchRequest, interpretation: TopicInterpretation,
                        families: Sequence[SearchFamily], known_ids: set) -> List[SourceState]:
        """Called by the collector only while the screened allocation is unmet and no active source remains.

        Returns usable sources not yet in collection: first any already assessed (a resume never repeats work),
        then the next request-sized step of unassessed candidates, then one further search page per family that still
        has a token. Returns [] when every discovered candidate is assessed and every search is exhausted."""
        d = self._discovery
        videos = {row["video_id"]: VideoMetadata.from_mapping(row) for row in d["videos"]}

        def ready() -> List[SourceState]:
            order = [vid for vid in d["candidate_order"] if vid in d["assessments"] and vid not in known_ids]
            assessments = [SourceAssessment(video_id=vid, **d["assessments"][vid]) for vid in order]
            return self._initial_source_states([videos[vid] for vid in order], assessments)

        while True:
            usable = ready()
            if usable:
                return usable
            pending = [vid for vid in d["candidate_order"] if vid not in d["assessments"]]
            if pending:
                batch = [videos[vid] for vid in pending[: self.config.source_relevance_batch_size]]
                with self._measure("source_relevance_classification"):
                    for item in self._assess_sources(request, interpretation, batch):
                        d["assessments"][item.video_id] = {"relevance": item.relevance, "reason_short": item.reason_short}
                self.checkpoints.save_discovery(d)
                continue
            if not self._next_search_pages(d, families, request, videos):
                self.checkpoints.save_discovery(d)
                return []

    def _next_search_pages(self, d: Dict[str, Any], families: Sequence[SearchFamily], request: ResearchRequest,
                           videos: Dict[str, VideoMetadata]) -> bool:
        """Follow at most one next-page token per family, then fetch metadata for newly seen videos.

        The discovery checkpoint is written after every page, so an interruption never re-requests a page already read
        (live requests are also replay-protected by the dispatch ledger). A search ends when its page is empty, carries
        no token, repeats a token already followed, or adds no video not already seen. False when nothing was followed."""
        by_id = {family.family_id: family for family in families}
        followed = bool(d.get("pending_metadata"))
        seen = set(d["seen_video_ids"])
        for row in d["families"]:
            token = row.get("next_page_token")
            if row.get("exhausted") or not token:
                row["exhausted"], row["next_page_token"] = True, None
                continue
            with self._measure("youtube_discovery_and_metadata"):
                ids, next_token = self.gateway.search_page(by_id[row["family_id"]], request.target_market,
                                                           self.config.search_results_per_family, token)
            followed = True
            row["pages_read"] += 1
            row["tokens_followed"].append(token)
            unseen = [video_id for video_id in dict.fromkeys(ids) if video_id not in seen]
            if not unseen or not next_token or next_token == token or next_token in row["tokens_followed"]:
                next_token = None
            row["next_page_token"], row["exhausted"] = next_token, next_token is None
            d["raw_videos_discovered"] += len(ids)
            pending = d.setdefault("pending_metadata", {})
            for video_id in ids:
                if video_id in unseen or video_id in pending:
                    pending.setdefault(video_id, [])
                    if row["family_id"] not in pending[video_id]:
                        pending[video_id].append(row["family_id"])
            seen.update(unseen)
            d["seen_video_ids"] = d["seen_video_ids"] + unseen
            self.checkpoints.save_discovery(d)
        pending = d.get("pending_metadata") or {}
        if pending:
            with self._measure("youtube_discovery_and_metadata"):
                fetched = self.gateway.video_metadata(list(pending), pending)
            for video in fetched:
                if video.video_id not in videos:
                    videos[video.video_id] = video
                    d["videos"].append(asdict(video))
                    d["candidate_order"].append(video.video_id)
            d["pending_metadata"] = {}
            self.checkpoints.save_discovery(d)
        return followed

    @staticmethod
    def _discovery_metrics(d: Mapping[str, Any]) -> Dict[str, Any]:
        counts = Counter(row["relevance"] for row in d["assessments"].values())
        return {
            "discovery_contract": d["version"],
            "raw_videos_discovered": d["raw_videos_discovered"],
            "unique_videos_discovered": len(d["videos"]),
            "metadata_candidates_evaluated": len(d["assessments"]),
            "metadata_candidates_unassessed": len(d["candidate_order"]) - len(d["assessments"]),
            "relevant_sources": counts.get("RELEVANT", 0),
            "adjacent_sources": counts.get("ADJACENT", 0),
            "irrelevant_sources": counts.get("IRRELEVANT", 0),
            "search_pages_read": sum(row["pages_read"] for row in d["families"]),
            "searches_exhausted": sum(bool(row["exhausted"]) for row in d["families"]),
            "searches_with_unfollowed_next_page": sum(bool(row.get("next_page_token")) for row in d["families"]),
        }

    def _measure(self, stage: str):
        measure = getattr(self.instrumentation, "measure", None)
        return measure(stage) if callable(measure) else nullcontext()

    def _finalize(
        self,
        request: ResearchRequest,
        interpretation: TopicInterpretation,
        families: Sequence[SearchFamily],
        collection: Mapping[str, Any],
        forced_outcome: str = "",
        landscape_metrics: Mapping[str, Any] | None = None,
    ) -> Dict[str, Any]:
        analyzed_rows: List[Dict[str, Any]] = []
        for row in collection["analyzed_rows"]:
            comment = CommentRecord.from_mapping(row)
            analyzed_rows.append({"evidence_id": stable_evidence_id(comment), **dict(row)})
        primary = [row for row in analyzed_rows if row["relevance"] == "PRIMARY"]
        prospective = getattr(self.provider, 'qualified_depth', False)
        if prospective:
            from audience_intelligence.qualification import qualifies
            primary = [row for row in primary if qualifies_row(row, self.provider)]
        high_primary = [row for row in primary if row["richness"] == "HIGH"]
        by_video = Counter(str(row["video_id"]) for row in analyzed_rows)
        primary_videos = {str(row["video_id"]) for row in primary}
        primary_channels = {str(row["channel_id"]) for row in primary}
        analyzed_count = len(analyzed_rows)
        primary_rate = len(primary) / analyzed_count if analyzed_count else 0.0
        largest_concentration = max(by_video.values(), default=0) / analyzed_count if analyzed_count else 0.0
        primary_by_video = Counter(str(row["video_id"]) for row in primary)
        largest_primary_concentration = (
            max(primary_by_video.values(), default=0) / len(primary) if primary else 0.0
        )
        analyzed_videos = set(by_video)
        breadth_ids = set(collection.get("breadth_source_ids", []))
        breadth_sampled = len(breadth_ids.intersection(analyzed_videos))
        accessible_relevant = sum(
            source.started and not source.inaccessible for source in collection["source_states"]
        )

        if forced_outcome:
            outcome = forced_outcome
        elif (len(primary) if prospective and not getattr(self.provider, 'screened_depth', False) else analyzed_count) < request.depth:
            outcome = "INSUFFICIENT_SUBSTANTIVE_COMMENTS"
        elif primary_rate < self.config.primary_yield_threshold:
            outcome = "DEPTH_REACHED_EVIDENCE_THIN_AT_PROVISIONAL_THRESHOLD"
        else:
            outcome = "HEALTHY_EVIDENCE_CORPUS_AT_PROVISIONAL_THRESHOLD"

        evidence_rows = [
            {
                "evidence_id": row["evidence_id"],
                "verbatim_comment": row["comment_text"],
                "video_id": row["video_id"],
                "channel_id": row["channel_id"],
                "channel_name": row["channel_name"],
                "source_title": row["video_title"],
                "source_url": row["source_url"],
                "comment_id": row["comment_id"],
                "comment_published_at": row["published_at"],
                "like_count": row["like_count"],
                "relevance": row["relevance"],
                "evidence_basis": row["evidence_basis"],
                "richness": row["richness"],
                "language": row["language"],
            }
            for row in primary
        ]
        notebook_rows = [
            {
                "evidence_id": row["evidence_id"],
                "AUDIENCE_COMMENT_VERBATIM": row["verbatim_comment"],
                "video_title": row["source_title"],
                "channel": row["channel_name"],
                "source_url": row["source_url"],
                "relevance_basis": row["evidence_basis"],
            }
            for row in evidence_rows
        ]
        source_rows = self._source_rows(collection["source_states"])
        provider_calls = self.provider.telemetry()
        platform_calls = self.gateway.telemetry()
        metrics = {
            **dict(landscape_metrics or {}),
            "status": "completed",
            "outcome": outcome,
            "requested_depth": request.depth,
            "raw_comments_retrieved": int(collection["raw_comment_count"]),
            "deterministic_junk_removed": len(collection["junk_rejections"]),
            "substantive_comments_analyzed": analyzed_count,
            "actual_substantive_analyzed": analyzed_count,
            "depth_overshoot": max(0, (len(primary) if prospective and not getattr(self.provider, 'screened_depth', False) else analyzed_count) - request.depth),
            **({'counting_contract': provider_version(self.provider), 'qualified_experiences': len(primary),
                'screened_records': analyzed_count} if prospective else {}),
            "primary_count": len(primary),
            "primary_yield_percent": round(primary_rate * 100, 4),
            "high_richness_primary_count": len(high_primary),
            "contributing_video_count": len(primary_videos),
            "contributing_channel_count": len(primary_channels),
            "largest_single_video_concentration_percent": round(largest_concentration * 100, 4),
            "largest_analyzed_video_concentration_percent": round(largest_concentration * 100, 4),
            "largest_primary_video_concentration_percent": round(largest_primary_concentration * 100, 4),
            "accessible_relevant_sources": accessible_relevant,
            "breadth_sources_sampled": breadth_sampled,
            "sources_with_analyzed_comments": len(analyzed_videos),
            "sources_with_primary": len(primary_videos),
            "channels_with_primary": len(primary_channels),
            "retained_round_count": len(collection["rounds"]),
            "relevance_distribution": dict(Counter(row["relevance"] for row in analyzed_rows)),
            "richness_distribution": dict(Counter(row["richness"] for row in analyzed_rows)),
            "language_distribution": dict(Counter(row["language"] for row in analyzed_rows)),
            "provisional_quality_threshold_used_for_outcome": self.config.primary_yield_threshold,
            "threshold_is_product_truth": False,
        }
        telemetry = {
            "cost_purpose": request.cost_purpose,
            "provider": self.provider.provider_name,
            "model": self.provider.model_name,
            "model_calls": provider_calls,
            "model_summary": summarize_model_telemetry(
                provider_calls, analyzed_count, len(primary), len(high_primary)
            ),
            "platform": self.gateway.platform_name,
            "platform_calls": platform_calls,
            "cumulative_estimated_model_spend_usd": self._provider_spend(),
        }

        write_csv(self.output_dir / "comments_analyzed.csv", analyzed_rows, ANALYZED_COLUMNS)
        write_csv(self.output_dir / "evidence_corpus.csv", evidence_rows, EVIDENCE_COLUMNS)
        write_csv(self.output_dir / "source_metadata.csv", source_rows, SOURCE_COLUMNS)
        write_csv(self.output_dir / "deterministic_junk.csv", collection["junk_rejections"], JUNK_COLUMNS)
        write_csv(self.output_dir / "notebooklm_evidence.csv", notebook_rows, NOTEBOOK_COLUMNS)
        write_json(self.output_dir / "research_request.json", asdict(request))
        write_json(self.output_dir / "search_plan.json", {"families": [asdict(item) for item in families]})
        write_json(self.output_dir / "production_config_snapshot.json", self.config.as_dict())
        write_json(self.output_dir / "corpus_metrics.json", metrics)
        write_json(self.output_dir / "telemetry.json", telemetry)
        self.checkpoints.mark_complete(
            {
                "completed_at": utc_now(),
                "outcome": outcome,
                "substantive_comments_analyzed": analyzed_count,
                "primary_count": len(primary),
            }
        )
        return {"metrics": metrics, "telemetry": telemetry, "output_dir": str(self.output_dir)}

    def _assess_sources(
        self,
        request: ResearchRequest,
        interpretation: TopicInterpretation,
        videos: Sequence[VideoMetadata],
    ) -> List[SourceAssessment]:
        returned: List[SourceAssessment] = []
        for offset in range(0, len(videos), self.config.source_relevance_batch_size):
            batch = videos[offset : offset + self.config.source_relevance_batch_size]
            try:
                assessments = self.provider.assess_sources(request, interpretation, batch)
            finally:
                self.checkpoints.save_model_spend(self._provider_spend())
            expected = {video.video_id for video in batch}
            if {item.video_id for item in assessments} != expected or len(assessments) != len(expected):
                raise ValueError("source relevance provider must return each video exactly once")
            for item in assessments:
                item.validate()
            returned.extend(assessments)
        return returned

    def _initial_source_states(
        self, videos: Sequence[VideoMetadata], assessments: Sequence[SourceAssessment]
    ) -> List[SourceState]:
        assessment_by_id = {item.video_id: item for item in assessments}
        retained = [
            SourceState(video=video, assessment=assessment_by_id[video.video_id])
            for video in videos
            if assessment_by_id[video.video_id].relevance == "RELEVANT"
            and video.comment_count != 0
            and (not getattr(self.gateway,'recency_reference',None) or self.gateway.eligible_video(video))
        ]
        return retained

    def _provider_spend(self) -> float:
        value = getattr(self.provider, "estimated_spend_usd", None)
        if callable(value):
            return float(value())
        return sum(
            float(row.get("estimated_cost_usd", 0.0) or 0.0)
            for row in self.provider.telemetry()
        )

    def _deduplicate(self, videos: Sequence[VideoMetadata]) -> List[VideoMetadata]:
        deduplicated: Dict[str, VideoMetadata] = {}
        for video in videos:
            prior = deduplicated.get(video.video_id)
            if prior is None:
                deduplicated[video.video_id] = video
            else:
                family_ids = list(dict.fromkeys(prior.search_family_ids + video.search_family_ids))
                deduplicated[video.video_id] = VideoMetadata(**{**asdict(prior), "search_family_ids": family_ids})
        return list(deduplicated.values())

    def _balanced_candidate_limit(
        self, videos: Sequence[VideoMetadata], families: Sequence[SearchFamily], limit: int | None = None,
        balance_all: bool = False,
    ) -> List[VideoMetadata]:
        """Cap metadata evaluation without pre-filtering the universe by popularity."""
        limit = min(self.config.metadata_candidate_ceiling if limit is None else limit, len(videos))
        if len(videos) <= limit and not balance_all:
            return list(videos)
        family_order = [family.family_id for family in families]
        buckets: Dict[str, List[VideoMetadata]] = {family_id: [] for family_id in family_order}
        unassigned: List[VideoMetadata] = []
        for video in videos:
            assigned = next((fid for fid in family_order if fid in video.search_family_ids), None)
            (buckets[assigned] if assigned else unassigned).append(video)
        selected: List[VideoMetadata] = []
        selected_ids: set[str] = set()
        progressed = True
        while progressed and len(selected) < limit:
            progressed = False
            for family_id in family_order:
                while buckets[family_id] and buckets[family_id][0].video_id in selected_ids:
                    buckets[family_id].pop(0)
                if buckets[family_id]:
                    video = buckets[family_id].pop(0)
                    selected.append(video)
                    selected_ids.add(video.video_id)
                    progressed = True
                    if len(selected) >= limit:
                        break
        for video in [*unassigned, *videos]:
            if len(selected) >= limit:
                break
            if video.video_id not in selected_ids:
                selected.append(video)
                selected_ids.add(video.video_id)
        return selected

    def _raw_discovery_count(self, fallback: int) -> int:
        for row in reversed(self.gateway.telemetry()):
            if row.get("stage") == "discovery_summary":
                return int(row.get("raw_videos_discovered", fallback))
        return fallback

    def _record_local_retry(self, stage: str, reason: str) -> None:
        """Record a bounded pre-dispatch re-request so it is never invisible.

        Written to the run's own checkpoint directory and, when the runtime supplies
        a recorder, to the dispatch ledger as well.
        """
        entry = {"stage": stage, "reason": reason, "retry": 1, "dispatched_before_retry": False}
        self._local_retries.append(entry)
        write_json(self.output_dir / "local_contract_retries.json", {"retries": self._local_retries})
        recorder = getattr(self.provider, "record_local_retry", None)
        if callable(recorder):
            recorder(entry)

    def _validate_search_plan(self, families: Sequence[SearchFamily]) -> None:
        if len(families) != self.config.search_family_count:
            raise ValueError("semantic planner returned the wrong family count")
        ids = [item.family_id.casefold() for item in families]
        queries = [" ".join(item.query.casefold().split()) for item in families]
        concepts = [" ".join(item.concept.casefold().split()) for item in families]
        if len(set(ids)) != len(ids) or len(set(queries)) != len(queries):
            raise ValueError("semantic planner returned duplicate IDs or queries")
        if len(set(concepts)) < max(2, len(concepts) // 2):
            raise ValueError("semantic planner did not provide meaningfully varied concepts")

    def _validate_resume(self, prepared: Mapping[str, Any], request: ResearchRequest) -> None:
        # The checkpoint guarantees a resumed run continues the SAME research: same
        # topic, market, company, sector and cost purpose. `depth` is a quantity, not
        # an identity, and bounded coordinator reallocation exists precisely to raise
        # it when another source under-delivers. Comparing depth by equality made the
        # two mechanisms mutually exclusive — the topped-up job refused to resume and
        # failed the run. Depth may therefore grow, and only grow: a resumed run may
        # never be given LESS depth than the corpus already prepared for it, which
        # would orphan collected material.
        provider = getattr(self, "provider", None)
        expected_contract = counting_contract(provider)
        if prepared.get("counting_contract", "legacy-screened") != expected_contract:
            raise ValueError("prepared checkpoint counting contract changed")
        checkpointed = dict(prepared.get("request") or {})
        current = asdict(request)
        prior_depth, new_depth = checkpointed.pop("depth", None), current.pop("depth", None)
        if checkpointed != current:
            raise ValueError("resume request does not match the checkpointed request")
        if not isinstance(prior_depth, int) or not isinstance(new_depth, int) or new_depth < prior_depth:
            raise ValueError("resume request may not reduce the checkpointed depth")
        if prepared.get("config") != self.config.as_dict():
            raise ValueError("resume config does not match the checkpointed config")

    def _completed_result(self) -> Dict[str, Any] | None:
        state_path = self.output_dir / "run_state.json"
        metrics_path = self.output_dir / "corpus_metrics.json"
        telemetry_path = self.output_dir / "telemetry.json"
        if not (state_path.is_file() and metrics_path.is_file() and telemetry_path.is_file()):
            return None
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("status") != "completed":
            return None
        return {
            "metrics": json.loads(metrics_path.read_text(encoding="utf-8")),
            "telemetry": json.loads(telemetry_path.read_text(encoding="utf-8")),
            "output_dir": str(self.output_dir),
            "resumed_from_completed_checkpoint": True,
        }

    @staticmethod
    def _restore_prepared(
        prepared: Mapping[str, Any]
    ) -> tuple[TopicInterpretation, List[SourceState], List[SearchFamily]]:
        return (
            TopicInterpretation(**prepared["interpretation"]),
            [SourceState.from_mapping(row) for row in prepared["source_states"]],
            [SearchFamily(**row) for row in prepared["search_families"]],
        )

    @staticmethod
    def _source_rows(states: Sequence[SourceState]) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for state in states:
            video = state.video
            rows.append(
                {
                    "video_id": video.video_id,
                    "channel_id": video.channel_id,
                    "channel_name": video.channel_name,
                    "title": video.title,
                    "source_url": video.source_url,
                    "description": video.description,
                    "view_count": video.view_count,
                    "comment_count": video.comment_count,
                    "duration_seconds": video.duration_seconds,
                    "publish_date": video.publish_date,
                    "search_family_ids": " | ".join(video.search_family_ids),
                    "source_relevance": state.assessment.relevance,
                    "source_relevance_reason": state.assessment.reason_short,
                    "comments_accessible": (
                        False if state.inaccessible else True if state.started else "UNKNOWN"
                    ),
                    "inaccessible_reason": state.inaccessible_reason,
                    "raw_collected": state.raw_collected,
                    "substantive_analyzed": state.substantive_analyzed,
                    "primary_count": state.primary_count,
                    "primary_yield_percent": round(state.primary_rate * 100, 4),
                }
            )
        return rows

    @staticmethod
    def _empty_collection() -> Dict[str, Any]:
        return {
            "round_index": 0,
            "source_states": [],
            "analyzed_rows": [],
            "analysis_ids": set(),
            "seen_comment_ids": set(),
            "seen_texts": set(),
            "junk_rejections": [],
            "raw_comment_count": 0,
            "rounds": [],
            "phase": "BREADTH",
            "breadth_source_ids": [],
            "breadth_cursor": 0,
        }
