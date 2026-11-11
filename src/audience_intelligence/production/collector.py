from __future__ import annotations
from audience_intelligence.depth import counting_contract
from audience_intelligence.qualification import provider_version, qualifies_row

import math
import time
from collections import defaultdict
from dataclasses import asdict
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from .checkpoint import CheckpointStore
from .cleaning import clean_comments
from .config import ProductionConfig
from .interfaces import ConversationGateway, SemanticProvider
from .models import CommentAnalysis, CommentRecord, ResearchRequest, SourceState, TopicInterpretation


class AdaptiveRetainedCollector:
    """Breadth-first retained collection followed by observed-yield top-ups.

    Every substantive comment in either phase is classified once and retained.
    There is no disposable probe or later reclassification stage.
    """

    def __init__(self, config: ProductionConfig, provider: SemanticProvider,
                 gateway: ConversationGateway, checkpoints: CheckpointStore,
                 *, instrumentation: Any | None = None) -> None:
        self.config = config
        self.provider = provider
        self.gateway = gateway
        self.checkpoints = checkpoints
        self.instrumentation = instrumentation

    def _depth_count(self, state):
        if getattr(self.provider, 'screened_depth', False):
            return self.provider.persisted_screened_count()
        if not getattr(self.provider, 'qualified_depth', False):
            return len(state['analyzed_rows'])
        from audience_intelligence.qualification import qualifies
        return sum(qualifies_row(row, self.provider)
                   for row in state['analyzed_rows'])

    def collect(self, request: ResearchRequest, interpretation: TopicInterpretation,
                initial_states: Sequence[SourceState], *, expand=None) -> Dict[str, Any]:
        latest = self.checkpoints.load_latest_round()
        from audience_intelligence.qualification import VERSION
        version = counting_contract(self.provider)
        if latest and latest.get('counting_contract', 'legacy-screened') != version:
            raise ValueError('checkpoint counting contract changed; historical replay is not qualification')
        state = self._restore(latest, initial_states)
        pending = self.checkpoints.load_pending_round()
        if pending and pending.get('counting_contract', 'legacy-screened') != version:
            raise ValueError('pending checkpoint counting contract changed')
        if pending:
            self._timed_commit_pending(request, interpretation, state, pending)
        if not state["breadth_source_ids"]:
            state["breadth_source_ids"] = self._select_breadth_sources(
                state["source_states"], self.config.breadth_source_target
            )

        while self._depth_count(state) < request.depth:
            if state["phase"] == "BREADTH":
                started = time.monotonic()
                payload = self._next_breadth_round(state, request.depth)
                self._record_duration("breadth_comment_collection", started)
                if payload is None:
                    state["phase"] = "ADAPTIVE_TOP_UP"
                    continue
            else:
                started = time.monotonic()
                payload = self._next_adaptive_round(state, request.depth)
                stage = self._adaptive_stage(payload, "collection")
                self._record_duration(stage, started)
                if payload is None:
                    # Incremental discovery (new runs): only while the screened allocation is unmet and no source can
                    # supply more. New sources enter the next committed round; [] means discovery is exhausted.
                    if expand is not None:
                        known = {source.video.video_id for source in state["source_states"]}
                        added = [source for source in expand(known) if source.video.video_id not in known]
                        if added:
                            state["source_states"].extend(added)
                            continue
                    break
            self.checkpoints.save_pending_round(payload)
            self._timed_commit_pending(request, interpretation, state, payload)
        return state

    def _timed_commit_pending(
        self, request: ResearchRequest, interpretation: TopicInterpretation,
        state: Dict[str, Any], pending: Mapping[str, Any],
    ) -> None:
        started = time.monotonic()
        self._commit_pending(request, interpretation, state, pending)
        stage = (
            "breadth_comment_ai_analysis"
            if pending.get("phase") == "BREADTH"
            else self._adaptive_stage(pending, "ai_analysis")
        )
        self._record_duration(stage, started)
        progress = getattr(self.instrumentation, "progress", None)
        if callable(progress):
            progress(self._depth_count(state))

    @staticmethod
    def _adaptive_stage(payload: Optional[Mapping[str, Any]], suffix: str) -> str:
        traces = list((payload or {}).get("collection_trace", []))
        bases = {str(row.get("selection_basis", "")) for row in traces}
        prefix = "observation_bootstrap" if bases == {"BOOTSTRAP_WITHOUT_YIELD"} else "adaptive"
        return f"{prefix}_{suffix}"

    def _record_duration(self, stage: str, started: float) -> None:
        record = getattr(self.instrumentation, "record_duration", None)
        if callable(record):
            record(stage, time.monotonic() - started)

    def _next_breadth_round(self, state: Dict[str, Any], depth: int) -> Optional[Dict[str, Any]]:
        by_id = {source.video.video_id: source for source in state["source_states"]}
        while state["breadth_cursor"] < len(state["breadth_source_ids"]):
            video_id = state["breadth_source_ids"][state["breadth_cursor"]]
            state["breadth_cursor"] += 1
            source = by_id.get(video_id)
            if source is None or source.exhausted or source.inaccessible:
                continue
            target = min(self.config.breadth_comments_per_source,
                         depth - self._depth_count(state))
            if target <= 0:
                return None
            comments, rejected, trace = self._collect_from_source(state, source, target)
            return self._pending_payload(state, comments, rejected, trace, "BREADTH")
        return None

    def _next_adaptive_round(self, state: Dict[str, Any], depth: int) -> Optional[Dict[str, Any]]:
        remaining = depth - self._depth_count(state)
        target = min(self.config.adaptive_round_substantive_target, remaining)
        if target <= 0:
            return None
        comments: List[CommentRecord] = []
        rejected: List[Dict[str, str]] = []
        trace: List[Dict[str, Any]] = []
        attempted: Set[str] = set()
        planned_by_source: Dict[str, int] = defaultdict(int)
        while len(comments) < target:
            active_landscape = [source for source in state["source_states"]
                                if not source.exhausted and not source.inaccessible]
            if not active_landscape:
                break
            concentration_cap = self._effective_concentration_cap(active_landscape)
            # Apply the same soft diversity preference to the current retained
            # allocation, not only to the already committed corpus. This keeps a
            # single source from consuming a whole round while alternatives exist.
            round_source_cap = max(
                self.config.adaptive_source_chunk_size,
                math.ceil(target * concentration_cap),
            )
            candidates = []
            for source in active_landscape:
                video_id = source.video.video_id
                if video_id in attempted or planned_by_source[video_id] >= round_source_cap:
                    continue
                # Comments already collected in this uncommitted round have not
                # been classified, so their yield is unavailable. Once a bootstrap
                # reaches the observation minimum, wait for the round commit before
                # considering that source again using observed yield.
                if (source.substantive_analyzed < self.config.yield_observation_minimum
                        and source.substantive_analyzed + planned_by_source[video_id]
                        >= self.config.yield_observation_minimum):
                    continue
                candidates.append(source)
            if getattr(self.gateway,'recency_reference',None):
                recent = [s for s in candidates if self._recency_priority(s.video)]
                if recent: candidates = recent
            remaining_in_round = target - len(comments)
            source = self._choose_source(
                candidates, len(state["analyzed_rows"]) + len(comments),
                min(self.config.adaptive_source_chunk_size, remaining_in_round),
                planned_by_source=planned_by_source,
                concentration_population=active_landscape,
            )
            if source is None:
                break
            video_id = source.video.video_id
            effective_observations = source.substantive_analyzed + planned_by_source[video_id]
            if source.substantive_analyzed < self.config.yield_observation_minimum:
                bootstrap_needed = self.config.yield_observation_minimum - effective_observations
                chunk_target = min(self.config.adaptive_source_chunk_size, bootstrap_needed)
                selection_basis = "BOOTSTRAP_WITHOUT_YIELD"
            else:
                chunk_target = self.config.adaptive_source_chunk_size
                selection_basis = "OBSERVED_YIELD_ELIGIBLE"
            chunk_target = min(
                remaining_in_round,
                chunk_target,
                round_source_cap - planned_by_source[video_id],
            )
            if chunk_target <= 0:
                attempted.add(video_id)
                continue
            planned_before = planned_by_source[video_id]
            kept, page_rejected, page_trace = self._collect_from_source(
                state, source, chunk_target
            )
            for row in page_trace:
                row.update({
                    "selection_basis": selection_basis,
                    "yield_observation_minimum": self.config.yield_observation_minimum,
                    "committed_observations_at_selection": source.substantive_analyzed,
                    "in_round_planned_before_chunk": planned_before,
                    "bounded_chunk_target": chunk_target,
                    "round_source_allocation_cap": round_source_cap,
                })
            comments.extend(kept)
            planned_by_source[video_id] += len(kept)
            rejected.extend(page_rejected)
            trace.extend(page_trace)
            if not kept:
                attempted.add(video_id)
        if not comments and not trace:
            return None
        return self._pending_payload(state, comments, rejected, trace, "ADAPTIVE_TOP_UP")

    def _collect_from_source(self, state: Dict[str, Any], source: SourceState,
                             target: int) -> Tuple[List[CommentRecord], List[Dict[str, str]], List[Dict[str, Any]]]:
        kept: List[CommentRecord] = []
        rejected: List[Dict[str, str]] = []
        trace: List[Dict[str, Any]] = []
        no_progress_pages = 0
        while len(kept) < target and not source.exhausted and not source.inaccessible:
            page = self.gateway.fetch_comment_page(
                source.video, source.next_page_token if source.started else None,
                min(self.config.comment_page_size, target - len(kept)), self.config.comment_order,
            )
            source.started = True
            if not page.accessible:
                source.inaccessible = True
                source.inaccessible_reason = page.inaccessible_reason or "COMMENTS_INACCESSIBLE"
                trace.append({"video_id": source.video.video_id, "status": "INACCESSIBLE",
                              "reason": source.inaccessible_reason})
                break
            source.next_page_token = page.next_page_token
            source.exhausted = page.next_page_token is None
            source.raw_collected += len(page.comments)
            state["raw_comment_count"] += len(page.comments)
            unseen: List[CommentRecord] = []
            for comment in page.comments:
                if comment.comment_id in state["seen_comment_ids"]:
                    rejected.append({"comment_id": comment.comment_id, "video_id": comment.video_id,
                                     "reason": "DUPLICATE_COMMENT_ID"})
                else:
                    state["seen_comment_ids"].add(comment.comment_id)
                    unseen.append(comment)
            cleaned, page_rejected = clean_comments(unseen, state["seen_texts"])
            remaining = target - len(kept)
            kept.extend(cleaned[:remaining])
            rejected.extend(page_rejected)
            trace.append({
                "video_id": source.video.video_id, "raw_fetched": len(page.comments),
                "substantive_retained": min(len(cleaned), remaining),
                "reach_at_selection": source.video.view_count,
                "observed_primary_rate_before_round": source.primary_rate,
            })
            no_progress_pages = no_progress_pages + 1 if not cleaned else 0
            if no_progress_pages >= 3:
                break
        return kept, rejected, trace

    def _pending_payload(self, state: Dict[str, Any], comments: Sequence[CommentRecord],
                         rejected: Sequence[Mapping[str, str]], trace: Sequence[Mapping[str, Any]],
                         phase: str) -> Dict[str, Any]:
        return {
            "round_index": int(state["round_index"]) + 1, "phase": phase,
            "comments": [asdict(comment) for comment in comments],
            "junk_rejections": [dict(row) for row in rejected],
            "collection_trace": [dict(row) for row in trace],
            "source_states": [source.as_dict() for source in state["source_states"]],
            "seen_comment_ids": sorted(state["seen_comment_ids"]),
            "seen_texts": sorted(state["seen_texts"]),
            "raw_comment_count": state["raw_comment_count"],
            "breadth_source_ids": list(state["breadth_source_ids"]),
            "breadth_cursor": state["breadth_cursor"],
            "model_spend_usd": self._provider_spend(),
            "counting_contract": counting_contract(self.provider),
        }

    def _commit_pending(self, request: ResearchRequest, interpretation: TopicInterpretation,
                        state: Dict[str, Any], pending: Mapping[str, Any]) -> None:
        comments = [CommentRecord.from_mapping(row) for row in pending.get("comments", [])]
        duplicates = [comment.comment_id for comment in comments
                      if comment.comment_id in state["analysis_ids"]]
        if duplicates:
            raise ValueError(f"comments would be classified twice: {duplicates[:3]}")
        analyses = [CommentAnalysis(**row) for row in pending.get("partial_analyses", [])]
        partial_ids = {analysis.comment_id for analysis in analyses}
        remaining = [comment for comment in comments if comment.comment_id not in partial_ids]
        # One comment too large for a classification request on its own is left
        # unclassified (its provider records the original text) rather than failing
        # the whole source. It is not screened and is never truncated.
        oversized_check = getattr(self.provider, "classification_oversized", None)
        oversized = {comment.comment_id for comment in remaining
                     if oversized_check and oversized_check(request, interpretation, comment)}
        if oversized:
            video_of = {comment.comment_id: comment.video_id for comment in comments}
            remaining = [comment for comment in remaining if comment.comment_id not in oversized]
            comments = [comment for comment in comments if comment.comment_id not in oversized]
            pending = {**pending, "junk_rejections": [*pending.get("junk_rejections", []), *[
                {"comment_id": comment_id, "video_id": video_of[comment_id],
                 "reason": "OVERSIZED_FOR_CLASSIFICATION_REQUEST"} for comment_id in sorted(oversized)
                if not any(row.get("comment_id") == comment_id and row.get("reason") == "OVERSIZED_FOR_CLASSIFICATION_REQUEST"
                           for row in pending.get("junk_rejections", []))]]}
        for offset in range(0, len(remaining), self.config.comment_analysis_batch_size):
            batch = remaining[offset:offset + self.config.comment_analysis_batch_size]
            try:
                returned = self.provider.analyze_comments(request, interpretation, batch)
            except Exception:
                self.checkpoints.save_pending_round({
                    **{key: value for key, value in pending.items() if key != "status"},
                    "partial_analyses": [asdict(analysis) for analysis in analyses],
                    "model_spend_usd": self._provider_spend(),
            "counting_contract": counting_contract(self.provider),
                })
                raise
            self._validate_analysis_batch(batch, returned)
            analyses.extend(returned)
            self.checkpoints.save_pending_round({
                **{key: value for key, value in pending.items() if key != "status"},
                "partial_analyses": [asdict(analysis) for analysis in analyses],
                "model_spend_usd": self._provider_spend(),
            "counting_contract": counting_contract(self.provider),
            })

        by_id = {analysis.comment_id: analysis for analysis in analyses}
        for comment in comments:
            analysis = by_id[comment.comment_id]
            state["analyzed_rows"].append({**asdict(comment), **asdict(analysis)})
            state["analysis_ids"].add(comment.comment_id)
        state["junk_rejections"].extend(pending.get("junk_rejections", []))
        state["round_index"] = int(pending["round_index"])
        state["rounds"].append({
            "round_index": state["round_index"], "phase": pending.get("phase", "ADAPTIVE_TOP_UP"),
            "substantive_comments_retained": len(comments),
            "primary_count": sum(item.relevance == "PRIMARY" for item in analyses),
            "source_fetches": list(pending.get("collection_trace", [])),
        })
        state["source_states"] = [SourceState.from_mapping(row) for row in pending["source_states"]]
        updated = {source.video.video_id: source for source in state["source_states"]}
        for source in updated.values():
            source.substantive_analyzed = source.primary_count = 0
        for row in state["analyzed_rows"]:
            source = updated[str(row["video_id"])]
            source.substantive_analyzed += 1
            if getattr(self.provider, 'qualified_depth', False):
                from audience_intelligence.qualification import qualifies
                source.primary_count += int(qualifies_row(row, self.provider))
            else:
                source.primary_count += int(row["relevance"] == "PRIMARY")
        state["seen_comment_ids"] = set(pending["seen_comment_ids"])
        state["seen_texts"] = set(pending["seen_texts"])
        state["raw_comment_count"] = int(pending["raw_comment_count"])
        state["breadth_source_ids"] = list(pending.get("breadth_source_ids", []))
        state["breadth_cursor"] = int(pending.get("breadth_cursor", 0))
        state["phase"] = str(pending.get("phase", state["phase"]))
        self.checkpoints.save_round(state["round_index"], self._serialize(state))
        self.checkpoints.mark_pending_committed(state["round_index"])

    def _recency_priority(self, video):
        ref = getattr(self.gateway, 'recency_reference', None)
        if not ref: return 0
        from .recency import decision
        return int(decision(video.publish_date,ref)=='RECENT')

    def _select_breadth_sources(self, sources: Sequence[SourceState], target: int) -> List[str]:
        by_family: Dict[str, List[SourceState]] = defaultdict(list)
        family_order: List[str] = []
        for source in sources:
            family_id = (source.video.search_family_ids or ["unassigned"])[0]
            if family_id not in by_family:
                family_order.append(family_id)
            by_family[family_id].append(source)
        for rows in by_family.values():
            rows.sort(key=lambda row: (self._recency_priority(row.video), row.video.view_count if row.video.view_count is not None else -1),
                      reverse=True)
        # Interleave high/middle/lower reach strata inside each semantic family.
        # Reach affects priority only after relevance; it never removes a source
        # before semantic qualification.
        buckets: Dict[Tuple[str, int], List[SourceState]] = defaultdict(list)
        for family_id, rows in by_family.items():
            for index, row in enumerate(rows):
                stratum = min(2, index * 3 // max(1, len(rows)))
                buckets[(family_id, stratum)].append(row)
        selected: List[str] = []
        selected_ids: Set[str] = set()
        channels: Set[str] = set()
        limit = min(target, len(sources))
        for require_new_channel in (True, False):
            progressed = True
            while progressed and len(selected) < limit:
                progressed = False
                for stratum in (0, 1, 2):
                    for family_id in family_order:
                        candidate = next((row for row in buckets[(family_id, stratum)]
                                          if row.video.video_id not in selected_ids
                                          and (not require_new_channel or row.video.channel_id not in channels)), None)
                        if candidate is None:
                            continue
                        selected.append(candidate.video.video_id)
                        selected_ids.add(candidate.video.video_id)
                        channels.add(candidate.video.channel_id)
                        progressed = True
                        if len(selected) >= limit:
                            break
                    if len(selected) >= limit:
                        break
        return selected

    def _choose_source(
        self,
        sources: Sequence[SourceState],
        total_analyzed: int,
        planned_increment: Optional[int] = None,
        *,
        planned_by_source: Optional[Mapping[str, int]] = None,
        concentration_population: Optional[Sequence[SourceState]] = None,
    ) -> Optional[SourceState]:
        active = [source for source in sources if not source.exhausted and not source.inaccessible]
        if not active:
            return None
        population = [source for source in (concentration_population or active)
                      if not source.exhausted and not source.inaccessible]
        cap = self._effective_concentration_cap(population)
        increment = planned_increment or self.config.comment_page_size
        planned = planned_by_source or {}

        def priority(source: SourceState) -> Tuple[int, int, int, float, float, int]:
            in_round = int(planned.get(source.video.video_id, 0))
            effective_analyzed = source.substantive_analyzed + in_round
            projected_total = max(1, total_analyzed + increment)
            concentration_ok = int(total_analyzed == 0 or
                                   (effective_analyzed + increment) / projected_total <= cap)
            yield_eligible = source.substantive_analyzed >= self.config.yield_observation_minimum
            if not yield_eligible:
                yield_tier = 2
            elif source.primary_rate >= self.config.primary_yield_threshold:
                yield_tier = 3
            else:
                yield_tier = 1
            # Preliminary yield is deliberately erased from every ordering field
            # until the configured observation minimum has been committed.
            yield_sort = source.primary_rate if yield_eligible else 0.0
            # Among under-observed sources, finish the smallest retained
            # bootstrap from the breadth sweep before opening a new source from
            # zero. This is sample-size progress, not a yield signal.
            bootstrap_progress = source.substantive_analyzed if not yield_eligible else 0
            share = effective_analyzed / total_analyzed if total_analyzed else 0.0
            reach = source.video.view_count if source.video.view_count is not None else -1
            return (
                concentration_ok, yield_tier, bootstrap_progress,
                yield_sort, -share, reach,
            )
        return max(active, key=priority)

    def _effective_concentration_cap(self, active: Sequence[SourceState]) -> float:
        desired = self.config.soft_single_video_concentration
        if len(active) >= math.ceil(1 / desired):
            return desired
        return max(desired, 1 / len(active))

    def _provider_spend(self) -> float:
        spend = getattr(self.provider, "estimated_spend_usd", None)
        return float(spend()) if callable(spend) else 0.0

    @staticmethod
    def _validate_analysis_batch(comments: Sequence[CommentRecord],
                                 analyses: Sequence[CommentAnalysis]) -> None:
        expected = [comment.comment_id for comment in comments]
        returned = [analysis.comment_id for analysis in analyses]
        if len(returned) != len(set(returned)) or sorted(expected) != sorted(returned):
            raise ValueError("semantic provider must return every comment exactly once")
        for analysis in analyses:
            analysis.validate()

    @staticmethod
    def _restore(latest: Optional[Mapping[str, Any]], initial: Sequence[SourceState]) -> Dict[str, Any]:
        if not latest:
            return {"round_index": 0, "phase": "BREADTH", "breadth_source_ids": [],
                    "breadth_cursor": 0, "source_states": list(initial), "analyzed_rows": [],
                    "analysis_ids": set(), "seen_comment_ids": set(), "seen_texts": set(),
                    "junk_rejections": [], "raw_comment_count": 0, "rounds": []}
        return {
            "round_index": int(latest.get("round_index", 0)), "phase": str(latest.get("phase", "BREADTH")),
            "breadth_source_ids": list(latest.get("breadth_source_ids", [])),
            "breadth_cursor": int(latest.get("breadth_cursor", 0)),
            "source_states": [SourceState.from_mapping(row) for row in latest.get("source_states", [])],
            "analyzed_rows": list(latest.get("analyzed_rows", [])),
            "analysis_ids": set(latest.get("analysis_ids", [])),
            "seen_comment_ids": set(latest.get("seen_comment_ids", [])),
            "seen_texts": set(latest.get("seen_texts", [])),
            "junk_rejections": list(latest.get("junk_rejections", [])),
            "raw_comment_count": int(latest.get("raw_comment_count", 0)),
            "rounds": list(latest.get("rounds", [])),
        }

    def _serialize(self, state: Mapping[str, Any]) -> Dict[str, Any]:
        return {
            "round_index": state["round_index"], "phase": state["phase"],
            "breadth_source_ids": list(state["breadth_source_ids"]),
            "breadth_cursor": state["breadth_cursor"],
            "source_states": [source.as_dict() for source in state["source_states"]],
            "analyzed_rows": list(state["analyzed_rows"]),
            "analysis_ids": sorted(state["analysis_ids"]),
            "seen_comment_ids": sorted(state["seen_comment_ids"]),
            "seen_texts": sorted(state["seen_texts"]),
            "junk_rejections": list(state["junk_rejections"]),
            "raw_comment_count": state["raw_comment_count"], "rounds": list(state["rounds"]),
            "model_spend_usd": self._provider_spend(),
            "counting_contract": counting_contract(self.provider),
        }
