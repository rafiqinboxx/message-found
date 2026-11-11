from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from audience_intelligence.output import write_csv, write_json
from audience_intelligence.production.provider_common import ProviderSpendLimitError

from .classifier import XEvidenceClassifier
from .cleaning import clean_posts, select_balanced
from .config import ResearchConcept, XDiagnosticConfig, X_POST_READ_USD, X_USER_READ_USD
from .models import Classification, ContextObject, EvidenceUnit, XPost, stable_evidence_id
from .pagination import SearchPage, collect_controlled_pages
from .query_plan import (
    XQuery, build_conversation_expansion_queries, build_query_plan,
    lint_conversation_expansion_template, lint_query_plan, query_rows,
    repair_x_query_syntax,
)
from .transport import XDiagnosticGateway, XReadError


EVIDENCE_COLUMNS = (
    "evidence_id", "post_id", "source", "object_type", "verbatim_evidence",
    "created_at", "source_url", "conversation_id", "query_ids",
    "concept_ids", "market_signals", "diagnostic_flags", "context_json",
    "relevance", "evidence_basis", "richness", "language",
    "consequence_or_outcome", "reason_short",
)
REVIEW_COLUMNS = EVIDENCE_COLUMNS + (
    "review_sample_reason", "human_verified_primary", "human_notes",
)
NOTEBOOK_COLUMNS = (
    "evidence_id", "source", "object_type", "VERBATIM_EVIDENCE",
    "CONTEXT_FOR_INTERPRETATION", "research_concept", "query_provenance",
    "source_url", "source_timestamp", "conversation_id", "independence_unit_id",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def run_diagnostic(
    config: XDiagnosticConfig, gateway: XDiagnosticGateway,
    classifier: XEvidenceClassifier,
    *, now: datetime | None = None,
) -> Mapping[str, Any]:
    config.validate()
    output_dir = config.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    started_at = utc_now()
    run_log: Dict[str, Any] = {
        "diagnostic_id": config.diagnostic_id, "status": "RUNNING",
        "started_at": started_at,
        "stages": [], "errors": [],
    }
    query_repairs: List[Dict[str, Any]] = []
    write_json(output_dir / "run_log.json", run_log)
    write_json(output_dir / "config_snapshot.json", config.snapshot())
    plan = build_query_plan(
        config.concepts,
        anchor_results=config.anchor_results_per_query,
        direct_reply_results=config.direct_reply_results_per_query,
        quote_results=config.quote_results_per_query,
    )
    lint_query_plan(plan)
    lint_conversation_expansion_template()
    write_json(output_dir / "query_repairs.json", query_repairs)
    write_json(output_dir / "query_plan.json", {
        "status": "PLANNED",
        "queries": query_rows(plan),
        "conversation_expansion": {
            "rule": "Up to one non-lexical reply query per concept around topical anchors with observable reply capacity.",
            "anchors_per_concept": config.anchors_per_concept,
            "results_per_query": config.conversation_results_per_query,
        },
        "pagination": {
            "pages_by_discovery_role": dict(config.pagination_pages_by_role),
            "post_resources_by_discovery_role": dict(config.pagination_posts_by_role),
            "checkpoint_file": "discovery_checkpoint.json",
        },
    })

    point = now or datetime.now(timezone.utc)
    buffered_end = point.astimezone(timezone.utc) - timedelta(seconds=30)
    end_time = buffered_end.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    start_time = (buffered_end - timedelta(days=config.lookback_days)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    try:
        posts, included, raw_hit_count, actual_plan, pagination = _discover(
            plan, gateway, start_time=start_time, end_time=end_time,
            concepts=config.concepts,
            anchors_per_concept=config.anchors_per_concept,
            conversation_results_per_query=config.conversation_results_per_query,
            query_repairs=query_repairs,
            pagination_pages_by_role=config.pagination_pages_by_role,
            pagination_posts_by_role=config.pagination_posts_by_role,
            checkpoint_path=output_dir / "discovery_checkpoint.json",
        )
        write_json(output_dir / "query_repairs.json", query_repairs)
        write_json(output_dir / "query_plan.json", {
            "status": "EXECUTED", "queries": query_rows(actual_plan),
            "window": {"start_time": start_time, "end_time": end_time},
            "pagination": pagination,
        })
        run_log["stages"].append({
            "stage": "discovery", "completed_at": utc_now(),
            "raw_hits": raw_hit_count, "unique_posts": len(posts),
            "pagination": pagination,
        })
        write_json(output_dir / "run_log.json", run_log)
        write_csv(output_dir / "raw_posts.csv", [_raw_post_row(post) for post in posts], _raw_columns())

        cleaned, rejected = clean_posts(posts)
        selected_posts = select_balanced(
            cleaned, target=config.target_substantive_units,
            max_per_conversation=config.max_units_per_conversation,
        )
        evidence, contexts = _attach_context(
            selected_posts,
            {**{post.post_id: post for post in posts}, **included},
            gateway, max_context_reads=config.max_context_reads,
        )
        write_csv(output_dir / "deterministic_rejections.csv", rejected, ("post_id", "conversation_id", "reason"))
        write_csv(output_dir / "context_objects.csv", [item.to_dict() for item in contexts], (
            "evidence_id", "context_post_id", "role", "text", "created_at",
            "source_url", "available",
        ))
        run_log["stages"].append({
            "stage": "preparation", "completed_at": utc_now(),
            "cleaned_posts": len(cleaned), "retained_evidence_units": len(evidence),
            "context_objects": len(contexts),
        })
        x_cost = _x_resource_summary(gateway.telemetry())
        projected_total = x_cost["estimated_x_cost_usd"] + config.max_model_spend_usd
        run_log["stages"].append({
            "stage": "pre_model_spend_guard", "completed_at": utc_now(),
            **x_cost, "maximum_model_spend_usd": config.max_model_spend_usd,
            "projected_maximum_total_spend_usd": round(projected_total, 6),
            "total_spend_ceiling_usd": config.max_total_spend_usd,
        })
        write_json(output_dir / "run_log.json", run_log)

        if projected_total > config.max_total_spend_usd:
            raise ProviderSpendLimitError(
                "observed X resource cost plus maximum Gemini spend exceeds total diagnostic ceiling"
            )

        classifications = classifier.classify(
            evidence, topic=config.topic, market=config.target_market,
            company_name=config.company_name, sector_context=config.sector_context,
        )
        rows = _joined_rows(evidence, classifications)
        write_csv(output_dir / "evidence_candidates.csv", rows, EVIDENCE_COLUMNS)
        primary = [row for row in rows if row["relevance"] == "PRIMARY"]
        write_csv(output_dir / "primary_candidates.csv", primary, EVIDENCE_COLUMNS)
        review = _review_rows(rows, config.non_primary_review_sample, config.review_seed)
        write_csv(output_dir / "human_review.csv", review, REVIEW_COLUMNS)
        # Starts empty by design: only explicit human YES decisions may enter it.
        write_csv(output_dir / "notebooklm_verified_primary.csv", [], NOTEBOOK_COLUMNS)
        metrics = _metrics(raw_hit_count, posts, rejected, rows, contexts)
        write_json(output_dir / "metrics.json", metrics)
        telemetry = _telemetry(gateway.telemetry(), classifier.telemetry(), query_repairs)
        write_json(output_dir / "telemetry.json", telemetry)
        run_log.update({
            "status": "COMPLETED", "completed_at": utc_now(), "metrics": metrics,
            "query_repair_count": len(query_repairs),
            "verified_primary_notebooklm_rows": 0,
            "next_step": "Human-review human_review.csv, then run --finalize-review locally.",
        })
        write_json(output_dir / "run_log.json", run_log)
        return run_log
    except Exception as exc:
        write_json(output_dir / "query_repairs.json", query_repairs)
        run_log.update({
            "status": "STOPPED", "completed_at": utc_now(),
            "query_repair_count": len(query_repairs),
            "errors": [{"type": type(exc).__name__, "message": str(exc)[:1000]}],
        })
        write_json(output_dir / "run_log.json", run_log)
        write_json(
            output_dir / "telemetry.json",
            _telemetry(gateway.telemetry(), classifier.telemetry(), query_repairs),
        )
        raise


def finalize_notebooklm_export(review_path: Path, output_path: Path) -> int:
    with review_path.open(encoding="utf-8", newline="") as handle:
        review_rows = list(csv.DictReader(handle))
    ids: set[str] = set()
    output: List[Dict[str, Any]] = []
    for row in review_rows:
        decision = row.get("human_verified_primary", "").strip().upper()
        if decision not in {"", "YES", "NO"}:
            raise ValueError("human_verified_primary must be blank, YES, or NO")
        if decision != "YES":
            continue
        evidence_id = row["evidence_id"]
        if evidence_id in ids:
            raise ValueError(f"duplicate verified evidence_id: {evidence_id}")
        ids.add(evidence_id)
        output.append({
            "evidence_id": evidence_id, "source": "X",
            "object_type": row["object_type"],
            "VERBATIM_EVIDENCE": row["verbatim_evidence"],
            "CONTEXT_FOR_INTERPRETATION": row["context_json"],
            "research_concept": row["concept_ids"],
            "query_provenance": row["query_ids"], "source_url": row["source_url"],
            "source_timestamp": row["created_at"],
            "conversation_id": row["conversation_id"],
            "independence_unit_id": f"X-CONVERSATION:{row['conversation_id']}",
        })
    write_csv(output_path, output, NOTEBOOK_COLUMNS)
    return len(output)


def _discover(
    plan: Sequence[XQuery], gateway: XDiagnosticGateway, *, start_time: str,
    end_time: str, concepts: Sequence[ResearchConcept], anchors_per_concept: int,
    conversation_results_per_query: int, query_repairs: List[Dict[str, Any]],
    pagination_pages_by_role: Optional[Mapping[str, int]] = None,
    pagination_posts_by_role: Optional[Mapping[str, int]] = None,
    checkpoint_path: Optional[Path] = None,
    continuation_target: int = 0, continuation_attempts: int = 0,
    recovery_check=None, recovery_event=None, stop_on: Tuple[type, ...] = (),
) -> Tuple[List[XPost], Dict[str, XPost], int, List[XQuery], Dict[str, Any]]:
    """`stop_on` (live runs): exception types meaning a run-level capacity bound refused the next page before dispatch.
    Discovery then stops and keeps every post already retrieved (checkpointed per page) instead of discarding them."""
    by_id: Dict[str, XPost] = {}
    included: Dict[str, XPost] = {}
    raw_hits = 0
    executed_plan: List[XQuery] = []
    checkpoint = _load_discovery_checkpoint(checkpoint_path, start_time, end_time)
    states = checkpoint["queries"]
    capacity_stop: List[str] = []

    class _CapacityStop(Exception):
        pass

    def execute(queries: Sequence[XQuery], continuation=False) -> None:
        nonlocal raw_hits
        for query in queries:
            executable_query = query.query
            syntax_retries = 0
            while True:
                try:
                    if capacity_stop:
                        raise _CapacityStop()
                    found, expansion, query_hits = _execute_paginated_query(
                        gateway, query=replace(query, query=executable_query),
                        start_time=start_time, end_time=end_time,
                        maximum_pages=(int(states[query.query_id]["pages_read"])+1 if continuation else int((pagination_pages_by_role or {}).get(query.discovery_role, 1))),
                        maximum_posts=(len(states[query.query_id]["posts"])+query.max_results if continuation else int((pagination_posts_by_role or {}).get(query.discovery_role, query.max_results))),
                        states=states, checkpoint=checkpoint,
                        checkpoint_path=checkpoint_path,
                    )
                    break
                except stop_on as exc:
                    # The refused page was never dispatched. Keep this query's already-retrieved posts and stop discovery.
                    state = states.get(query.query_id, {})
                    state.update(completed=True, bounded_stop=True)
                    capacity_stop.append(str(exc))
                    checkpoint["capacity_stop"] = str(exc)
                    _persist_discovery_checkpoint(checkpoint_path, checkpoint)
                    found = [XPost.from_dict(row) for row in state.get("posts", [])]
                    expansion = {post.post_id: post for post in (XPost.from_dict(row) for row in state.get("included", []))}
                    query_hits = int(state.get("raw_hits", 0))
                    break
                except XReadError:
                    operation = dict(gateway.telemetry()[-1]) if gateway.telemetry() else {}
                    if (
                        int(operation.get("http_status", 0) or 0) != 400
                        or not _is_query_parser_error(operation.get("x_error", {}))
                        or syntax_retries >= 2
                    ):
                        raise
                    repaired, reason = repair_x_query_syntax(executable_query)
                    if not reason or repaired == executable_query:
                        raise
                    syntax_retries += 1
                    query_repairs.append({
                        "query_id": query.query_id,
                        "concept_id": query.concept_id,
                        "original_query": executable_query,
                        "safe_x_error": operation.get("x_error", {}),
                        "repaired_query": repaired,
                        "reason_for_repair": reason,
                        "syntax_retry_count": syntax_retries,
                        "semantic_research_intent_changed": False,
                    })
                    executable_query = repaired
                    states.pop(query.query_id, None)
                    _persist_discovery_checkpoint(checkpoint_path, checkpoint)
            raw_hits += query_hits
            included.update(expansion)
            executed_plan.append(replace(query, query=executable_query))
            for post in found:
                current = by_id.get(post.post_id)
                query_ids = set(current.query_ids if current else ()) | {query.query_id}
                concept_ids = set(current.concept_ids if current else ()) | {query.concept_id}
                by_id[post.post_id] = replace(
                    post, query_ids=tuple(sorted(query_ids)), concept_ids=tuple(sorted(concept_ids)),
                )
            if capacity_stop:
                raise _CapacityStop()

    def execute_until_bound(queries: Sequence[XQuery], continuation=False) -> bool:
        try:
            execute(queries, continuation=continuation)
        except _CapacityStop:
            pass
        return bool(capacity_stop)

    if execute_until_bound(plan):
        return _discovery_result(by_id, included, raw_hits, executed_plan, states, checkpoint, checkpoint_path, capacity_stop[0])
    viable_anchors, _ = clean_posts(list(by_id.values()))
    conversation_plan = build_conversation_expansion_queries(
        viable_anchors, concepts,
        anchors_per_concept=anchors_per_concept,
        results_per_query=conversation_results_per_query,
    )
    if execute_until_bound(conversation_plan):
        return _discovery_result(by_id, included, raw_hits, executed_plan, states, checkpoint, checkpoint_path, capacity_stop[0])
    # One shared durable allowance, not a larger page limit on every query.
    recoveries = checkpoint.setdefault("recoveries", [])
    for action in recoveries:
        if action["outcome"] != "PENDING": continue
        state = states[action["query_id"]]
        if state["pages_read"] <= action["pages_before"]:
            query = next(q for q in [*plan,*conversation_plan] if q.query_id == action["query_id"])
            if recovery_check is None or not recovery_check(query): break
            state["completed"] = False
            if execute_until_bound([query], continuation=True):  # same immutable token/request; ledger replay or refusal
                action["outcome"] = "CAPACITY_STOP"
                _persist_discovery_checkpoint(checkpoint_path, checkpoint)
                if recovery_event: recovery_event(dict(action))
                return _discovery_result(by_id, included, raw_hits, executed_plan, states, checkpoint, checkpoint_path, capacity_stop[0])
        action["outcome"] = "COMPLETED"
        _persist_discovery_checkpoint(checkpoint_path, checkpoint)
        if recovery_event: recovery_event(dict(action))
    while continuation_target and len(clean_posts(list(by_id.values()))[0]) < continuation_target:
        if len(recoveries) >= continuation_attempts:
            break
        used = {item["query_id"] for item in recoveries}
        candidates = [q for q in [*plan, *conversation_plan]
                      if q.query_id not in used and states.get(q.query_id, {}).get("next_token")]
        if not candidates:
            break
        query = candidates[0]
        if recovery_check is None or not recovery_check(query):
            if recovery_event: recovery_event({"cause":"COLLECTION_BOUND", "action":"CONTINUE_PAGE", "outcome":"LIMIT_REFUSED"})
            break
        state = states[query.query_id]
        action = {"cause":"COLLECTION_BOUND", "action":"CONTINUE_PAGE", "query_id":query.query_id,
                  "token":state["next_token"], "pages_before":state["pages_read"], "outcome":"PENDING"}
        recoveries.append(action)
        _persist_discovery_checkpoint(checkpoint_path, checkpoint)
        if recovery_event: recovery_event(dict(action))
        before = len(by_id)
        state["completed"] = False
        try:
            stopped = execute_until_bound([query], continuation=True)
        except Exception:
            action["outcome"] = "STOPPED_UNRESOLVED"
            _persist_discovery_checkpoint(checkpoint_path, checkpoint)
            if recovery_event: recovery_event(dict(action))
            raise
        if stopped:
            action.update(outcome="CAPACITY_STOP", new_unique_posts=len(by_id)-before)
            _persist_discovery_checkpoint(checkpoint_path, checkpoint)
            if recovery_event: recovery_event(dict(action))
            return _discovery_result(by_id, included, raw_hits, executed_plan, states, checkpoint, checkpoint_path, capacity_stop[0])
        action.update(outcome="COMPLETED", new_unique_posts=len(by_id)-before)
        _persist_discovery_checkpoint(checkpoint_path, checkpoint)
        if recovery_event: recovery_event(dict(action))
        if len(by_id) == before:
            break  # no repeated unsuccessful recovery
    return _discovery_result(by_id, included, raw_hits, executed_plan, states, checkpoint, checkpoint_path, None)


def _discovery_result(by_id, included, raw_hits, executed_plan, states, checkpoint, checkpoint_path, capacity_stop):
    raw_hits = sum(int(v.get("raw_hits", 0)) for v in states.values())
    posts = list(by_id.values())
    timestamps = sorted(post.created_at for post in posts if post.created_at)
    months = sorted({value[:7] for value in timestamps if len(value) >= 7})
    query_summary = {
        query_id: {
            "pages_read": int(state.get("pages_read", 0)),
            "posts_retained": len(state.get("posts", [])),
            "raw_hits": int(state.get("raw_hits", 0)),
            "next_token": str(state.get("next_token", "")),
            "exhausted": bool(state.get("exhausted", False)),
            "bounded_stop": bool(state.get("bounded_stop", False)),
        }
        for query_id, state in sorted(states.items())
    }
    pagination = {
        "checkpoint_path": str(checkpoint_path) if checkpoint_path else "",
        "query_state": query_summary,
        "temporal_months": months,
        "oldest_post_timestamp": timestamps[0] if timestamps else "",
        "newest_post_timestamp": timestamps[-1] if timestamps else "",
        **({"capacity_stop": capacity_stop} if capacity_stop else {}),
    }
    checkpoint["completed"] = True
    checkpoint["summary"] = pagination
    _persist_discovery_checkpoint(checkpoint_path, checkpoint)
    return posts, included, raw_hits, executed_plan, pagination


def _load_discovery_checkpoint(
    path: Optional[Path], start_time: str, end_time: str,
) -> Dict[str, Any]:
    empty: Dict[str, Any] = {
        "version": 1, "window": {"start_time": start_time, "end_time": end_time},
        "queries": {}, "completed": False,
    }
    if not path or not path.exists():
        return empty
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty
    if loaded.get("window") != empty["window"] or not isinstance(loaded.get("queries"), dict):
        return empty
    return loaded


def _persist_discovery_checkpoint(path: Optional[Path], checkpoint: Mapping[str, Any]) -> None:
    if path:
        write_json(path, checkpoint)


def _execute_paginated_query(
    gateway: XDiagnosticGateway, *, query: XQuery, start_time: str, end_time: str,
    maximum_pages: int, maximum_posts: int, states: Dict[str, Any],
    checkpoint: Dict[str, Any], checkpoint_path: Optional[Path],
) -> Tuple[List[XPost], Dict[str, XPost], int]:
    state = dict(states.get(query.query_id, {}))
    if state and state.get("query") != query.query:
        state = {}
    state.setdefault("query", query.query)
    state.setdefault("concept_id", query.concept_id)
    state.setdefault("discovery_role", query.discovery_role)
    state.setdefault("pages_read", 0)
    state.setdefault("next_token", "")
    state.setdefault("posts", [])
    state.setdefault("included", [])
    state.setdefault("raw_hits", 0)
    states[query.query_id] = state

    if not state.get("completed"):
        remaining_pages = maximum_pages - int(state["pages_read"])
        existing_posts = {str(row["post_id"]): XPost.from_dict(row) for row in state["posts"]}
        remaining_posts = maximum_posts - len(existing_posts)
        if remaining_pages > 0 and remaining_posts > 0:
            def fetch_page(token: str) -> SearchPage:
                return gateway.search_full_archive_page(
                    query.query, start_time=start_time, end_time=end_time,
                    max_results=query.max_results, query_id=query.query_id,
                    concept_id=query.concept_id, next_token=token,
                )

            def record_page(page: SearchPage, _page_number: int) -> None:
                post_map = {str(row["post_id"]): row for row in state["posts"]}
                for post in page.posts:
                    if post.post_id not in post_map and len(post_map) < maximum_posts:
                        post_map[post.post_id] = post.to_dict()
                included_map = {str(row["post_id"]): row for row in state["included"]}
                for post in page.included.values():
                    included_map.setdefault(post.post_id, post.to_dict())
                state["posts"] = list(post_map.values())
                state["included"] = list(included_map.values())
                state["pages_read"] = int(state["pages_read"]) + 1
                state["raw_hits"] = int(state["raw_hits"]) + len(page.posts)
                state["next_token"] = page.next_token
                state["exhausted"] = not bool(page.next_token)
                state["bounded_stop"] = bool(page.next_token) and (
                    int(state["pages_read"]) >= maximum_pages or len(post_map) >= maximum_posts
                )
                state["completed"] = state["exhausted"] or state["bounded_stop"]
                states[query.query_id] = state
                _persist_discovery_checkpoint(checkpoint_path, checkpoint)

            collect_controlled_pages(
                fetch_page, maximum_pages=remaining_pages,
                maximum_posts=remaining_posts, resume_token=str(state["next_token"]),
                on_page=record_page,
            )
        state["completed"] = bool(state.get("exhausted")) or (
            int(state["pages_read"]) >= maximum_pages or len(state["posts"]) >= maximum_posts
        )
        state["bounded_stop"] = bool(state.get("next_token")) and bool(state["completed"])
        states[query.query_id] = state
        _persist_discovery_checkpoint(checkpoint_path, checkpoint)

    return (
        [XPost.from_dict(row) for row in state["posts"]],
        {post.post_id: post for post in (XPost.from_dict(row) for row in state["included"])},
        int(state["raw_hits"]),
    )


def _is_query_parser_error(error: Any) -> bool:
    text = json.dumps(error, ensure_ascii=False).casefold()
    markers = (
        "mismatched input", "no viable alternative", "query parser",
        "unsupported character", "invalid query", "syntax",
    )
    return any(marker in text for marker in markers)


def _attach_context(
    posts: Sequence[XPost], included: Mapping[str, XPost], gateway: XDiagnosticGateway,
    *, max_context_reads: int,
) -> Tuple[List[EvidenceUnit], List[ContextObject]]:
    requested: List[str] = []
    for post in posts:
        direct = [reference.post_id for reference in post.references if reference.reference_type in {"replied_to", "quoted"}]
        if post.conversation_id != post.post_id:
            direct.append(post.conversation_id)
        requested.extend(item for item in direct if item not in included)
    lookup_ids = list(dict.fromkeys(requested))[:max_context_reads]
    fetched: Dict[str, XPost] = {}
    for offset in range(0, len(lookup_ids), 100):
        for post in gateway.lookup_posts(lookup_ids[offset: offset + 100]):
            fetched[post.post_id] = post
    context_by_id = {**included, **fetched}
    evidence: List[EvidenceUnit] = []
    all_context: List[ContextObject] = []
    for post in posts:
        evidence_id = stable_evidence_id(post.post_id)
        roles: List[Tuple[str, str]] = []
        for reference in post.references:
            if reference.reference_type == "replied_to":
                roles.append(("PARENT", reference.post_id))
            elif reference.reference_type == "quoted":
                roles.append(("QUOTED", reference.post_id))
        if post.conversation_id != post.post_id:
            roles.append(("ROOT", post.conversation_id))
        unique_roles = list(dict.fromkeys(roles))
        context_rows: List[ContextObject] = []
        for role, context_id in unique_roles:
            found = context_by_id.get(context_id)
            row = ContextObject(
                evidence_id=evidence_id, context_post_id=context_id, role=role,
                text=found.text if found else "",
                created_at=found.created_at if found else "",
                source_url=found.source_url if found else f"https://x.com/i/web/status/{context_id}",
                available=found is not None,
            )
            context_rows.append(row)
            all_context.append(row)
        flags: List[str] = []
        if any(not row.available for row in context_rows):
            flags.append("CONTEXT_UNAVAILABLE")
        if post.object_type == "QUOTE" and not any(role == "QUOTED" for role, _ in unique_roles):
            flags.append("QUOTED_CONTEXT_NOT_RETRIEVED_COST_CONTROL")
        evidence.append(EvidenceUnit(
            evidence_id=evidence_id, post=post, context=tuple(context_rows),
            diagnostic_flags=tuple(flags), market_signals=_market_signals(post.text),
        ))
    return evidence, all_context


def _market_signals(text: str) -> Tuple[str, ...]:
    lowered = text.casefold()
    signals: List[str] = []
    if re.search(r"\b(?:india|indian|delhi|mumbai|bengaluru|bangalore|chennai|hyderabad|pune|kolkata)\b", lowered):
        signals.append("INDIA_TEXT_REFERENCE")
    if "₹" in text or re.search(r"\b(?:lakh|lakhs|crore|crores|inr|emi|sip)\b", lowered):
        signals.append("INDIA_FINANCIAL_VOCABULARY")
    if not signals:
        signals.append("QUERY_PROVENANCE_ONLY")
    return tuple(signals)


def _joined_rows(evidence: Sequence[EvidenceUnit], classifications: Sequence[Classification]) -> List[Dict[str, Any]]:
    by_id = {item.evidence_id: item for item in classifications}
    rows: List[Dict[str, Any]] = []
    for item in evidence:
        classification = by_id[item.evidence_id]
        rows.append({
            "evidence_id": item.evidence_id, "post_id": item.post.post_id,
            "source": "X", "object_type": item.post.object_type,
            "verbatim_evidence": item.post.text,
            "created_at": item.post.created_at, "source_url": item.post.source_url,
            "conversation_id": item.post.conversation_id,
            "query_ids": " | ".join(item.post.query_ids),
            "concept_ids": " | ".join(item.post.concept_ids),
            "market_signals": " | ".join(item.market_signals),
            "diagnostic_flags": " | ".join(item.diagnostic_flags),
            "context_json": json.dumps([context.to_dict() for context in item.context], ensure_ascii=False),
            **classification.to_dict(),
        })
    return rows


def _review_rows(rows: Sequence[Mapping[str, Any]], non_primary_count: int, seed: str) -> List[Dict[str, Any]]:
    primary = [dict(row) for row in rows if row["relevance"] == "PRIMARY"]
    non_primary = [dict(row) for row in rows if row["relevance"] != "PRIMARY"]
    random.Random(seed).shuffle(non_primary)
    output: List[Dict[str, Any]] = []
    for row in primary:
        output.append({**row, "review_sample_reason": "ALL_MODEL_PRIMARY", "human_verified_primary": "", "human_notes": ""})
    for row in non_primary[:non_primary_count]:
        output.append({**row, "review_sample_reason": "SEEDED_NON_PRIMARY_CHECK", "human_verified_primary": "", "human_notes": ""})
    return output


def _metrics(raw_hits: int, unique_posts: Sequence[XPost], rejected: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]], contexts: Sequence[ContextObject]) -> Dict[str, Any]:
    total = len(rows)
    relevance = Counter(str(row["relevance"]) for row in rows)
    object_types = Counter(str(row["object_type"]) for row in rows)
    primary_by_type = Counter(str(row["object_type"]) for row in rows if row["relevance"] == "PRIMARY")
    conversations = Counter(str(row["conversation_id"]) for row in rows)
    primary_conversations = Counter(str(row["conversation_id"]) for row in rows if row["relevance"] == "PRIMARY")
    rejected_reasons = Counter(str(row["reason"]) for row in rejected)
    explicit_market = sum("QUERY_PROVENANCE_ONLY" not in str(row["market_signals"]) for row in rows)
    concept_counts: Counter[str] = Counter()
    for row in rows:
        concept_counts.update(part.strip() for part in str(row["concept_ids"]).split("|") if part.strip())
    primary_total = relevance["PRIMARY"]
    return {
        "raw_search_hits": raw_hits, "unique_posts_discovered": len(unique_posts),
        "deterministic_noise_removed": len(rejected),
        "substantive_units_classified": total,
        "classification_distribution": dict(relevance),
        "primary_yield_percent": round(100 * primary_total / total, 2) if total else 0.0,
        "promotion_noise_count": rejected_reasons["OBVIOUS_FINANCE_OR_COURSE_PROMOTION"],
        "duplicate_copied_count": rejected_reasons["DUPLICATE_OR_COPIED_CONTENT"],
        "promotion_noise_rate_percent_of_unique_discovered": round(
            100 * rejected_reasons["OBVIOUS_FINANCE_OR_COURSE_PROMOTION"] / len(unique_posts), 2
        ) if unique_posts else 0.0,
        "duplicate_copied_rate_percent_of_unique_discovered": round(
            100 * rejected_reasons["DUPLICATE_OR_COPIED_CONTENT"] / len(unique_posts), 2
        ) if unique_posts else 0.0,
        "rejection_reasons": dict(rejected_reasons),
        "object_type_distribution": dict(object_types),
        "primary_yield_by_object_type": {
            key: round(100 * primary_by_type[key] / count, 2) if count else 0.0
            for key, count in object_types.items()
        },
        "direct_vs_context_supported": dict(Counter(
            str(row["evidence_basis"]) for row in rows if row["relevance"] == "PRIMARY"
        )),
        "consequence_or_outcome_primary_count": sum(
            row["relevance"] == "PRIMARY" and row["consequence_or_outcome"] == "YES" for row in rows
        ),
        "context_required_rate_percent": round(100 * sum(row["evidence_basis"] == "CONTEXT_SUPPORTED" for row in rows) / total, 2) if total else 0.0,
        "unavailable_context_objects": sum(not row.available for row in contexts),
        "unavailable_context_rate_percent": round(100 * sum(not row.available for row in contexts) / len(contexts), 2) if contexts else 0.0,
        "conversation_count": len(conversations),
        "largest_conversation_concentration_percent": _largest_concentration(conversations, total),
        "primary_conversation_count": len(primary_conversations),
        "primary_largest_conversation_concentration_percent": _largest_concentration(primary_conversations, primary_total),
        "india_market_signals": dict(Counter(
            signal.strip() for row in rows for signal in str(row["market_signals"]).split("|") if signal.strip()
        )),
        "explicit_india_signal_count": explicit_market,
        "explicit_india_signal_rate_percent": round(100 * explicit_market / total, 2) if total else 0.0,
        "research_concept_distribution": dict(concept_counts),
    }


def _largest_concentration(counts: Counter[str], total: int) -> float:
    return round(100 * max(counts.values(), default=0) / total, 2) if total else 0.0


def _telemetry(
    x_rows: Sequence[Mapping[str, Any]], model_rows: Sequence[Mapping[str, Any]],
    query_repairs: Sequence[Mapping[str, Any]] = (),
) -> Dict[str, Any]:
    x_attempts = sum(int(row.get("api_attempts", 0) or 0) for row in x_rows)
    model_calls = sum(int(row.get("api_call_count", 0) or 0) for row in model_rows)
    model_cost = sum(float(row.get("provider_reported_cost_usd") or row.get("estimated_cost_usd") or 0) for row in model_rows)
    x_resources = _x_resource_summary(x_rows)
    return {
        "x": {
            "requests_including_retries": x_attempts,
            **x_resources,
            "wait_seconds": sum(float(row.get("wait_seconds", 0) or 0) for row in x_rows),
            "billing_note": (
                "Conservative resource-observation estimate at $0.005/Post and $0.010/User. "
                "X may deduplicate repeated reads of the same resource within a 24-hour UTC period; "
                "this estimate does not assume that discount."
            ),
            "query_repairs": list(query_repairs),
            "operations": list(x_rows),
        },
        "gemini": {
            "api_calls_including_retries": model_calls,
            "input_tokens": sum(int(row.get("input_tokens", 0) or 0) for row in model_rows),
            "cached_input_tokens": sum(int(row.get("cached_input_tokens", 0) or 0) for row in model_rows),
            "output_tokens": sum(int(row.get("output_tokens", 0) or 0) for row in model_rows),
            "reasoning_tokens": sum(int(row.get("reasoning_tokens", 0) or 0) for row in model_rows),
            "estimated_or_reported_cost_usd": model_cost,
            "operations": list(model_rows),
        },
    }


def _x_resource_summary(x_rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    search_posts = sum(int(row.get("search_result_post_resources", 0) or 0) for row in x_rows)
    lookup_posts = sum(int(row.get("lookup_post_resources", 0) or 0) for row in x_rows)
    included_posts = sum(int(row.get("included_post_resources", 0) or 0) for row in x_rows)
    users = sum(int(row.get("user_resources", 0) or 0) for row in x_rows)
    total_posts = search_posts + lookup_posts + included_posts
    return {
        "search_result_post_resources": search_posts,
        "lookup_post_resources": lookup_posts,
        "included_post_resources": included_posts,
        "user_resources": users,
        "total_post_resources_observed": total_posts,
        "total_user_resources_observed": users,
        "estimated_x_cost_usd": round(
            total_posts * X_POST_READ_USD + users * X_USER_READ_USD, 6
        ),
    }


def _raw_post_row(post: XPost) -> Dict[str, Any]:
    return {
        "post_id": post.post_id, "text": post.text,
        "created_at": post.created_at, "conversation_id": post.conversation_id,
        "contributor_id": post.contributor_id,
        "language": post.language, "object_type": post.object_type,
        "source_url": post.source_url, "query_ids": " | ".join(post.query_ids),
        "concept_ids": " | ".join(post.concept_ids),
        "references_json": json.dumps([{"type": item.reference_type, "id": item.post_id} for item in post.references]),
        "public_metrics_json": json.dumps(post.public_metrics),
    }


def _raw_columns() -> Tuple[str, ...]:
    return (
        "post_id", "text", "created_at", "conversation_id", "contributor_id",
        "language", "object_type", "source_url", "query_ids", "concept_ids",
        "references_json", "public_metrics_json",
    )
