from __future__ import annotations

import csv
import hashlib
import json
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from .environment import load_env_file, require_credentials
from .experiment3_youtube import Experiment3YouTubeClient
from .experiment6_checkpoint_pipeline import (
    FINAL_CLASSIFICATION_FIELDS, RAW_CLASSIFICATION_FIELDS, _usage_from_response,
    _write_success_checkpoint, load_checkpoint_state, normalize_classification,
)
from .experiment6_openai import (
    PAIN_SIGNAL_TYPES, QUALIFICATION_INSTRUCTIONS, QUALIFICATION_SCHEMA,
    Experiment6StructuredClient,
)
from .experiment6_pipeline import api_config, read_csv, read_json, sha256, utc_now
from .output import write_csv, write_json


SELECTED_COLUMNS = [
    "selection_order", "video_id", "video_url", "title", "channel", "content_type",
    "predicted_signal_potential", "india_source_relevance", "shallow_comments",
    "shallow_primary_count", "shallow_primary_rate", "selection_reason",
]
DEEP_RAW_COLUMNS = [
    "evidence_id", "comment_id", "thread_id", "comment_text", "comment_text_source_field",
    "video_id", "video_url", "video_title", "video_channel", "comment_published_at",
    "comment_updated_at", "like_count", "is_top_level", "parent_comment_id",
    "thread_total_reply_count", "api_order", "retrieval_page", "position_in_page",
    "retrieval_order_within_video", "retrieval_timestamp", "source_experiment",
    "experiment6_existing_comment_id", "experiment6_evidence_id",
    "experiment6_shallow_retrieval_order", "experiment6_objective_relevance",
    "experiment6_relevance_basis", "experiment6_creative_signal_class",
    "experiment7_classification_required", "content_type", "predicted_signal_potential",
    "india_source_relevance",
]
DEEP_CLASSIFIED_COLUMNS = DEEP_RAW_COLUMNS + RAW_CLASSIFICATION_FIELDS + FINAL_CLASSIFICATION_FIELDS
YIELD_COLUMNS = [
    "yield_rank", "video_id", "video_url", "video_title", "video_channel", "content_type",
    "predicted_signal_potential", "india_source_relevance", "experiment6_shallow_comments",
    "experiment6_shallow_primary_count", "experiment6_shallow_primary_rate",
    "deep_comments_retrieved", "experiment6_overlap_comments", "new_deep_comments",
    "new_deep_primary_count", "new_deep_primary_rate", "new_deep_secondary_count",
    "new_deep_low_value_count", "new_deep_direct_primary_count",
    "new_deep_context_supported_primary_count", "productivity_assessment",
    "productivity_reason", "new_primary_evidence_ids",
]
FINAL_CORPUS_COLUMNS = [
    "evidence_id", "comment_id", "comment_text", "video_id", "video_url", "video_title",
    "video_channel", "comment_published_at", "like_count", "relevance_basis",
    "pain_signal_types", "source_experiment", "source_retrieval_order",
]

RAJESH_BRIEF = """Analyse only the supplied audience evidence.

Identify 8–10 recurring lived experiences around difficulty losing or managing excess weight.

Prioritise:

problems
frustrations
contradictions
failed attempts
practical barriers
behavioral barriers
emotional/social consequences

For each recurring lived experience provide:

Lived experience — one short sentence describing WHAT repeatedly happens.
Natural expressions — 2–3 exact evidence quotations that show HOW people naturally describe it.
Underlying tension — one short sentence explaining the tension a marketer should understand.
Evidence IDs.

Keep the output concise.

Do not create personas.

Do not generate campaign strategy.

Do not claim population prevalence.

Do not say “most people” or “X% of consumers” unless the supplied research design supports that claim.

Preserve the distinction between recurring lived experience and individual natural expression.

Rajesh will review this output manually after NotebookLM is run.
"""


def stable_evidence_id(comment_id: str) -> str:
    return "E7-" + hashlib.sha256(comment_id.encode("utf-8")).hexdigest()[:20].upper()


def _read_csv(path: Path) -> List[Dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _truthy(value: Any) -> bool:
    return value is True or str(value).strip().lower() == "true"


def select_sources(config: Mapping[str, Any], exp6_dir: Path) -> List[Dict[str, Any]]:
    requested = [str(value) for value in config["selected_video_ids"]]
    results = {row["video_id"]: row for row in _read_csv(exp6_dir / "video_probe_yield_results.csv")}
    selected_meta = {row["video_id"]: row for row in _read_csv(exp6_dir / "selected_probe_videos.csv")}
    if len(requested) != 7 or len(set(requested)) != 7:
        raise ValueError("Experiment 7 requires exactly seven unique PM-selected video IDs")
    missing = [video_id for video_id in requested if video_id not in results or video_id not in selected_meta]
    if missing:
        raise ValueError(f"Selected Experiment 7 videos are absent from Experiment 6: {missing}")
    rows: List[Dict[str, Any]] = []
    for order, video_id in enumerate(requested, 1):
        source, meta = results[video_id], selected_meta[video_id]
        if source["india_source_relevance"] != "STRONG":
            raise ValueError(f"PM-selected source {video_id} is not India-STRONG in Experiment 6")
        rows.append({
            "selection_order": order, "video_id": video_id, "video_url": source["video_url"],
            "title": source["video_title"], "channel": source["video_channel"],
            "content_type": source["content_type"], "predicted_signal_potential": source["predicted_signal_potential"],
            "india_source_relevance": source["india_source_relevance"],
            "shallow_comments": int(source["comments_classified"]),
            "shallow_primary_count": int(source["primary_pain_signal_count"]),
            "shallow_primary_rate": float(source["primary_pain_signal_rate"]),
            "selection_reason": "PM-specified Experiment 6 shallow-probe winner with STRONG India-source relevance.",
            "channel_title": meta["channel_title"],
        })
    return rows


def collect_deep_comments(
    config: Mapping[str, Any], selected: Sequence[Mapping[str, Any]], youtube_key: str,
    exp6_classified: Sequence[Mapping[str, str]],
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    youtube = config["youtube"]
    client = Experiment3YouTubeClient(
        youtube_key, str(youtube["order"]), str(youtube["text_format"]), int(youtube["page_size"]),
        int(youtube["maximum_per_video"]), int(youtube["timeout_seconds"]), int(youtube["maximum_retries"]),
    )
    exp6_by_comment = {str(row["comment_id"]): row for row in exp6_classified}
    selected_by_id = {str(row["video_id"]): row for row in selected}
    rows: List[Dict[str, Any]] = []
    per_video: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for source in selected:
        video = {
            "video_id": source["video_id"], "video_url": source["video_url"],
            "title": source["title"], "channel_title": source["channel"],
        }
        comments, audit = client.collect_video_comments(video)
        duplicate_count = 0
        for comment in comments:
            comment_id = str(comment["comment_id"])
            if comment_id in seen:
                duplicate_count += 1
                continue
            seen.add(comment_id)
            prior = exp6_by_comment.get(comment_id)
            meta = selected_by_id[str(comment["video_id"])]
            rows.append({
                **dict(comment),
                "evidence_id": prior["evidence_id"] if prior else stable_evidence_id(comment_id),
                "source_experiment": "experiment_06_existing" if prior else "experiment_07_new",
                "experiment6_existing_comment_id": bool(prior),
                "experiment6_evidence_id": prior["evidence_id"] if prior else "",
                "experiment6_shallow_retrieval_order": prior["retrieval_order_within_video"] if prior else "",
                "experiment6_objective_relevance": prior["objective_relevance"] if prior else "",
                "experiment6_relevance_basis": prior["relevance_basis"] if prior else "",
                "experiment6_creative_signal_class": prior["creative_signal_class"] if prior else "",
                "experiment7_classification_required": not bool(prior),
                "content_type": meta["content_type"],
                "predicted_signal_potential": meta["predicted_signal_potential"],
                "india_source_relevance": meta["india_source_relevance"],
            })
        audit["duplicates_removed"] = duplicate_count
        audit["experiment6_overlap"] = sum(
            str(row["video_id"]) == str(source["video_id"]) and bool(row["experiment6_existing_comment_id"])
            for row in rows
        )
        audit["new_comment_ids"] = sum(
            str(row["video_id"]) == str(source["video_id"]) and not bool(row["experiment6_existing_comment_id"])
            for row in rows
        )
        per_video.append(audit)
    return rows, per_video, {
        "commentThreads_list_requests": client.request_count,
        "estimated_quota_units": client.request_count * int(youtube["quota_units_per_request"]),
        "retries": client.retry_count, "api_errors": client.failures,
        "quota_issues": client.quota_issues,
    }


def _classification_items(config: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, str]]:
    return [{
        "item_id": str(row["evidence_id"]), "research_objective": str(config["research_objective"]),
        "comment_text": str(row["comment_text"]), "video_title": str(row["video_title"]),
    } for row in rows]


def project_cost(config: Mapping[str, Any], new_count: int, exp6_summary: Mapping[str, Any]) -> Dict[str, Any]:
    prior = exp6_summary["api_and_cost"]["recovery_usage"]
    prior_comments = int(exp6_summary["reconciliation"]["classified_rows"])
    cost_per_comment = float(prior["estimated_cost_usd"]) / prior_comments
    input_per_comment = int(prior["input_tokens"]) / prior_comments
    output_per_comment = int(prior["output_tokens"]) / prior_comments
    reserve = int(config["openai"]["repair_reserve_items"])
    projected_count = new_count + reserve
    projected_cost = cost_per_comment * projected_count
    ceiling = float(config["openai"]["spend_limit_usd"])
    return {
        "calculated_at": utc_now(),
        "basis": "Actual Experiment 6 checkpointed Terra classification usage per comment, scaled to all new Experiment 7 comments plus a five-item repair reserve; same 25-comment batch design, prompt, schema, model, and reasoning effort.",
        "new_comments": new_count, "batch_size": int(config["openai"]["batch_size"]),
        "planned_batches": (new_count + int(config["openai"]["batch_size"]) - 1) // int(config["openai"]["batch_size"]),
        "repair_reserve_items": reserve, "projected_input_tokens": round(input_per_comment * projected_count),
        "projected_output_tokens": round(output_per_comment * projected_count),
        "projected_incremental_cost_usd": round(projected_cost, 8), "ceiling_usd": ceiling,
        "headroom_usd": round(ceiling - projected_cost, 8), "passed": projected_cost <= ceiling,
    }


def _write_progress(
    path: Path, raw_ids: Sequence[str], final_rows: Mapping[str, Any], pending: Mapping[str, Any],
    state: Mapping[str, Any], failed: Sequence[Mapping[str, Any]], started_at: str,
) -> Dict[str, Any]:
    completed = [value for value in raw_ids if value in final_rows]
    remaining = [value for value in raw_ids if value not in final_rows]
    payload = {
        "experiment_id": "experiment_07", "total_new_evidence_ids": len(raw_ids),
        "completed_evidence_ids": completed, "remaining_evidence_ids": remaining,
        "pending_repair_evidence_ids": sorted(pending),
        "successful_batch_count": int(state["successful_batch_count"]),
        "successful_repair_count": int(state["repair_checkpoint_count"]),
        "failed_batch_count": len(failed), "failed_batches": list(failed),
        "cumulative_openai_cost_usd": float(state["usage"]["estimated_cost_usd"]),
        "openai_usage": dict(state["usage"]), "started_at": started_at, "updated_at": utc_now(),
        "completed_at": utc_now() if not remaining else None,
    }
    write_json(path, payload)
    return payload


def classify_new_comments(
    config: Mapping[str, Any], rows: Sequence[Mapping[str, Any]], api_key: str,
    output_dir: Path,
) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    checkpoint_dir = output_dir / "classification_checkpoints"
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    progress_path = output_dir / "classification_progress.json"
    raw_ids = [str(row["evidence_id"]) for row in rows]
    if len(raw_ids) != len(set(raw_ids)):
        raise ValueError("New Experiment 7 evidence IDs are not unique")
    final_rows, pending, state = load_checkpoint_state(checkpoint_dir, raw_ids)
    prior_progress = read_json(progress_path) if progress_path.is_file() else {}
    failed = list(prior_progress.get("failed_batches", []))
    started_at = str(prior_progress.get("started_at", utc_now()))
    _write_progress(progress_path, raw_ids, final_rows, pending, state, failed, started_at)
    openai_config = {
        "model": config["openai"]["model"], "reasoning_effort": config["openai"]["reasoning_effort"],
        "text_verbosity": config["openai"]["text_verbosity"], "batch_size": config["openai"]["batch_size"],
        "maximum_retries": config["openai"]["maximum_retries"],
        "request_timeout_seconds": config["openai"]["request_timeout_seconds"],
        "maximum_output_tokens": config["openai"]["maximum_output_tokens"],
        "spend_limit_usd": config["openai"]["spend_limit_usd"],
        "pricing_per_million_tokens_usd": config["openai"]["pricing_per_million_tokens_usd"],
    }
    client = Experiment6StructuredClient(
        api_key, openai_config, instructions=QUALIFICATION_INSTRUCTIONS, schema=QUALIFICATION_SCHEMA,
        schema_name="experiment6_comment_qualification", input_key="comments",
        input_fields=["item_id", "research_objective", "comment_text", "video_title"],
        initial_usage=state["usage"],
    )
    item_by_id = {str(item["item_id"]): item for item in _classification_items(config, rows)}
    next_batch = max([int(path.stem.split("_")[1]) for path in checkpoint_dir.glob("batch_*.json")] or [0]) + 1

    def refresh() -> None:
        state["usage"] = client.usage.to_dict()
        _write_progress(progress_path, raw_ids, final_rows, pending, state, failed, started_at)

    def guard(item_count: int) -> None:
        calls = max(1, int(client.usage.model_calls))
        average = float(client.usage.estimated_cost_usd) / calls
        next_cost = max(0.025, average) if item_count > 1 else max(0.003, average / 10)
        if float(client.usage.estimated_cost_usd) + next_cost > float(config["openai"]["spend_limit_usd"]):
            raise RuntimeError("Stopped before the next Terra call because projected Experiment 7 spend would exceed $1.50")

    def repair(evidence_id: str) -> None:
        guard(1)
        repair_id = f"repair_{evidence_id}"
        repair_rows, response = client.request_items_with_raw([item_by_id[evidence_id]])
        normalized = normalize_classification(repair_rows[0], repair_id)
        normalized["repair_attempted"] = True
        if normalized["classification_status"] == "REPAIR_REQUIRED":
            normalized["classification_status"] = "NEEDS_HUMAN_REVIEW"
            normalized["normalization_reason"] = " | ".join(filter(None, [normalized["normalization_reason"], "TARGETED_REPAIR_UNRESOLVED"]))
        usage = _usage_from_response(response, client.pricing)
        _write_success_checkpoint(checkpoint_dir / f"{repair_id}.json", repair_id, [evidence_id], response, [normalized], usage, 1)
        final_rows[evidence_id] = normalized
        pending.pop(evidence_id, None)
        state["repair_checkpoint_count"] += 1
        refresh()

    for evidence_id in list(pending):
        repair(evidence_id)
    missing = [item_by_id[value] for value in raw_ids if value not in final_rows and value not in pending]
    for start in range(0, len(missing), client.batch_size):
        batch = missing[start:start + client.batch_size]
        batch_id = f"batch_{next_batch:03d}"
        next_batch += 1
        evidence_ids = [str(item["item_id"]) for item in batch]
        guard(len(batch))
        try:
            returned, response = client.request_items_with_raw(batch)
        except Exception as exc:
            failed.append({"batch_id": batch_id, "evidence_ids": evidence_ids, "failed_at": utc_now(), "error_type": type(exc).__name__, "error_message": client._safe_message(exc)})
            refresh()
            raise
        normalized_rows = [normalize_classification(row, batch_id) for row in returned]
        usage = _usage_from_response(response, client.pricing)
        _write_success_checkpoint(checkpoint_dir / f"{batch_id}.json", batch_id, evidence_ids, response, normalized_rows, usage, 0)
        state["successful_batch_count"] += 1
        for normalized in normalized_rows:
            evidence_id = str(normalized["item_id"])
            if normalized["classification_status"] == "REPAIR_REQUIRED":
                pending[evidence_id] = normalized
            else:
                final_rows[evidence_id] = normalized
        refresh()
        for evidence_id in [value for value in evidence_ids if value in pending]:
            repair(evidence_id)
    refresh()
    if len(final_rows) != len(raw_ids) or pending:
        raise ValueError("Experiment 7 checkpoint reconciliation is incomplete")
    classified: List[Dict[str, Any]] = []
    by_id = {str(row["evidence_id"]): row for row in rows}
    for evidence_id in raw_ids:
        result = final_rows[evidence_id]
        merged = {**dict(by_id[evidence_id]), **dict(result)}
        merged.pop("item_id", None)
        merged["raw_pain_signal_types"] = " | ".join(result["raw_pain_signal_types"])
        merged["pain_signal_types"] = " | ".join(result["pain_signal_types"])
        classified.append(merged)
    return classified, read_json(progress_path)


def assess_productivity(count: int, rate: float, config: Mapping[str, Any]) -> tuple[str, str]:
    thresholds = config["productivity_thresholds"]
    if count >= int(thresholds["strong_min_new_primary_count"]) and rate >= float(thresholds["strong_min_new_primary_rate"]):
        return "REMAINED_STRONGLY_PRODUCTIVE", "At least 5 new PRIMARY comments and at least a 10% new-deep PRIMARY rate."
    if count >= int(thresholds["moderate_min_new_primary_count"]) and rate >= float(thresholds["moderate_min_new_primary_rate"]):
        return "REMAINED_MODERATELY_PRODUCTIVE", "At least 2 new PRIMARY comments and a rate at or above the Experiment 6 low-potential-control baseline."
    return "COLLAPSED_AFTER_SHALLOW_PROBE", "Did not meet the predeclared moderate productivity floor."


def build_yield_results(
    config: Mapping[str, Any], selected: Sequence[Mapping[str, Any]], deep_raw: Sequence[Mapping[str, Any]],
    classified: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    raw_by_video: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    classified_by_video: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for row in deep_raw:
        raw_by_video[str(row["video_id"])].append(row)
    for row in classified:
        classified_by_video[str(row["video_id"])].append(row)
    results: List[Dict[str, Any]] = []
    for source in selected:
        video_id = str(source["video_id"])
        raw_rows, rows = raw_by_video[video_id], classified_by_video[video_id]
        primary = [row for row in rows if row["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"]
        rate = len(primary) / len(rows) if rows else 0.0
        assessment, reason = assess_productivity(len(primary), rate, config)
        results.append({
            "video_id": video_id, "video_url": source["video_url"], "video_title": source["title"],
            "video_channel": source["channel"], "content_type": source["content_type"],
            "predicted_signal_potential": source["predicted_signal_potential"],
            "india_source_relevance": source["india_source_relevance"],
            "experiment6_shallow_comments": source["shallow_comments"],
            "experiment6_shallow_primary_count": source["shallow_primary_count"],
            "experiment6_shallow_primary_rate": source["shallow_primary_rate"],
            "deep_comments_retrieved": len(raw_rows),
            "experiment6_overlap_comments": sum(_truthy(row["experiment6_existing_comment_id"]) for row in raw_rows),
            "new_deep_comments": len(rows), "new_deep_primary_count": len(primary),
            "new_deep_primary_rate": rate,
            "new_deep_secondary_count": sum(row["creative_signal_class"] == "SECONDARY_JOURNEY_OUTCOME" for row in rows),
            "new_deep_low_value_count": sum(row["creative_signal_class"] == "LOW_VALUE" for row in rows),
            "new_deep_direct_primary_count": sum(row["relevance_basis"] == "DIRECT" for row in primary),
            "new_deep_context_supported_primary_count": sum(row["relevance_basis"] == "CONTEXT_SUPPORTED" for row in primary),
            "productivity_assessment": assessment, "productivity_reason": reason,
            "new_primary_evidence_ids": " | ".join(str(row["evidence_id"]) for row in primary),
        })
    results.sort(key=lambda row: (-int(row["new_deep_primary_count"]), -float(row["new_deep_primary_rate"]), int(next(source["selection_order"] for source in selected if source["video_id"] == row["video_id"]))))
    for rank, row in enumerate(results, 1):
        row["yield_rank"] = rank
    return results


def build_final_corpus(
    exp6_classified: Sequence[Mapping[str, str]], deep_classified: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for source, source_name in ((exp6_classified, "experiment_06"), (deep_classified, "experiment_07")):
        for row in source:
            if row["creative_signal_class"] != "PRIMARY_PAIN_SIGNAL":
                continue
            comment_id = str(row["comment_id"])
            if comment_id in seen:
                continue
            seen.add(comment_id)
            rows.append({
                "evidence_id": row["evidence_id"], "comment_id": comment_id,
                "comment_text": row["comment_text"], "video_id": row["video_id"],
                "video_url": row["video_url"], "video_title": row["video_title"],
                "video_channel": row["video_channel"], "comment_published_at": row["comment_published_at"],
                "like_count": row["like_count"], "relevance_basis": row["relevance_basis"],
                "pain_signal_types": row["pain_signal_types"], "source_experiment": source_name,
                "source_retrieval_order": row["retrieval_order_within_video"],
            })
    return rows


def notebooklm_markdown(rows: Sequence[Mapping[str, Any]]) -> str:
    parts = [
        "# Experiment 7 — Primary Audience Evidence\n",
        "This file contains verbatim audience comments and source provenance only. No AI-written interpretation is included.\n",
    ]
    for row in rows:
        comment = str(row["comment_text"])
        longest = max([len(match.group(0)) for match in re.finditer(r"`+", comment)] + [0])
        fence = "`" * max(4, longest + 1)
        parts.extend([
            f"## {row['evidence_id']}\n",
            f"- Video: {row['video_title']}\n",
            f"- Channel: {row['video_channel']}\n",
            f"- Source: {row['video_url']}\n",
            f"- Relevance basis: {row['relevance_basis']}\n",
            f"{fence}text\n{comment}\n{fence}\n",
        ])
    return "\n".join(parts).rstrip() + "\n"


def summarize(
    config: Mapping[str, Any], selected: Sequence[Mapping[str, Any]], deep_raw: Sequence[Mapping[str, Any]],
    classified: Sequence[Mapping[str, Any]], yield_results: Sequence[Mapping[str, Any]],
    final_corpus: Sequence[Mapping[str, Any]], projection: Mapping[str, Any], progress: Mapping[str, Any],
    youtube: Mapping[str, Any], input_hashes: Mapping[str, str], output_dir: Path,
) -> Dict[str, Any]:
    new_primary = [row for row in classified if row["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"]
    exp6_primary_count = sum(row["source_experiment"] == "experiment_06" for row in final_corpus)
    direct = sum(row["relevance_basis"] == "DIRECT" for row in final_corpus)
    context = sum(row["relevance_basis"] == "CONTEXT_SUPPORTED" for row in final_corpus)
    pains: Counter[str] = Counter()
    for row in final_corpus:
        pains.update(value for value in str(row["pain_signal_types"]).split(" | ") if value)
    productivity = Counter(str(row["productivity_assessment"]) for row in yield_results)
    thresholds = config["final_validation_thresholds"]
    growth = len(new_primary) / exp6_primary_count if exp6_primary_count else 0.0
    productive_sources = productivity["REMAINED_STRONGLY_PRODUCTIVE"] + productivity["REMAINED_MODERATELY_PRODUCTIVE"]
    new_primary_videos = len({row["video_id"] for row in new_primary})
    probe_expand_pass = len(new_primary) >= int(thresholds["minimum_new_primary_comments"]) and productive_sources >= int(thresholds["minimum_productive_sources"])
    synthesis_improvement = len(new_primary) >= int(thresholds["minimum_new_primary_comments"]) and growth >= float(thresholds["minimum_final_corpus_growth_rate"]) and new_primary_videos >= int(thresholds["minimum_new_primary_source_videos"])
    normalizations = sum(str(row["normalization_applied"]).lower() == "true" for row in classified)
    human_review = sum(row["classification_status"] == "NEEDS_HUMAN_REVIEW" for row in classified)
    return {
        "experiment_id": "experiment_07", "status": "completed", "completed_at": utc_now(),
        "scope": {"selected_sources": len(selected), "new_discovery_calls": 0, "anchor_calls": 0, "notebooklm_runs": 0},
        "selection": list(selected),
        "deep_collection": {
            "comments_retrieved": len(deep_raw),
            "experiment6_comment_id_overlaps": sum(_truthy(row["experiment6_existing_comment_id"]) for row in deep_raw),
            "new_comment_ids_classified": len(classified), "per_video": list(yield_results),
            "youtube_usage": dict(youtube),
        },
        "classification": {
            "distribution": dict(Counter(str(row["creative_signal_class"]) for row in classified)),
            "new_primary_count": len(new_primary),
            "direct_primary_count": sum(row["relevance_basis"] == "DIRECT" for row in new_primary),
            "context_supported_primary_count": sum(row["relevance_basis"] == "CONTEXT_SUPPORTED" for row in new_primary),
            "normalizations_applied": normalizations, "targeted_repairs": int(progress["successful_repair_count"]),
            "unresolved_human_review_rows": human_review, "checkpoint_progress": dict(progress),
        },
        "probe_expand_test": {
            "productivity_distribution": dict(productivity),
            "passed": probe_expand_pass,
            "answer": "YES" if probe_expand_pass else "NO",
            "criterion": "At least 25 new PRIMARY comments and at least five of seven sources remaining strongly or moderately productive.",
            "interpretation": "Deep rates are evaluated for practical productivity and are not required to equal shallow rates.",
        },
        "final_primary_validation_corpus": {
            "total_primary_evidence": len(final_corpus), "experiment6_primary_evidence": exp6_primary_count,
            "new_experiment7_primary_evidence": len(new_primary), "corpus_growth_rate": growth,
            "unique_videos": len({row["video_id"] for row in final_corpus}),
            "unique_channels": len({row["video_channel"] for row in final_corpus}),
            "direct_count": direct, "context_supported_count": context,
            "pain_signal_type_distribution": {value: pains[value] for value in PAIN_SIGNAL_TYPES},
            "population_prevalence_claimed": False,
            "sampling_caveat": "Relevance-ordered top-level comments from selected India-relevant YouTube sources; not a population sample.",
        },
        "marketer_synthesis_value_test": {
            "passed": synthesis_improvement, "answer": "MATERIALLY_IMPROVED" if synthesis_improvement else "NOT_MATERIALLY_IMPROVED",
            "criterion": "At least 25 new PRIMARY comments, at least 20% corpus growth, and new PRIMARY evidence from at least four selected videos.",
            "new_primary_source_videos": new_primary_videos,
        },
        "openai_cost": {"projection": dict(projection), "actual_usage": dict(progress["openai_usage"]), "actual_cost_usd": progress["cumulative_openai_cost_usd"], "ceiling_usd": config["openai"]["spend_limit_usd"]},
        "audit": {"experiment6_input_hashes_before": dict(input_hashes), "experiment6_input_hashes_after": {path: sha256(Path(path)) for path in input_hashes}, "previous_outputs_modified": False},
        "outputs": [str(output_dir / name) for name in (
            "selected_deep_sources.csv", "deep_comments_raw.csv", "deep_comments_classified.csv",
            "deep_primary_pain_comments.csv", "deep_source_yield_results.csv",
            "final_primary_validation_corpus.csv", "notebooklm_primary_evidence.md",
            "rajesh_checkin_02_instructions.md", "experiment_07_summary.json", "run_log.json",
        )],
    }


def run_experiment7(config_path: Path, env_path: Path = Path(".env")) -> Dict[str, Any]:
    config = read_json(config_path)
    output_dir = Path(config["output_directory"])
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = output_dir / "run_log.json"
    started_at = utc_now()
    exp6_dir = Path(config["experiment6_directory"])
    protected_paths = [
        exp6_dir / "selected_probe_videos.csv", exp6_dir / "probe_comments_raw.csv",
        exp6_dir / "probe_comments_classified.csv", exp6_dir / "video_probe_yield_results.csv",
        exp6_dir / "experiment_06_summary.json", exp6_dir / "run_log.json",
    ]
    input_hashes = {str(path): sha256(path) for path in protected_paths}
    prior_log = read_json(log_path) if log_path.is_file() else {}
    selected = select_sources(config, exp6_dir)
    write_csv(output_dir / "selected_deep_sources.csv", selected, SELECTED_COLUMNS)
    exp6_classified = _read_csv(exp6_dir / "probe_comments_classified.csv")
    log: Dict[str, Any] = {
        "experiment_id": "experiment_07", "status": "running", "started_at": started_at,
        "scope": {"youtube_search_calls": 0, "candidate_evaluation_calls": 0, "anchor_calls": 0, "notebooklm_runs": 0},
        "input_hashes_before": input_hashes, "selected_video_ids": config["selected_video_ids"],
        "outputs_created": [str(output_dir / "selected_deep_sources.csv")], "errors": [],
    }
    write_json(log_path, log)
    load_env_file(env_path)
    credentials = require_credentials(["YOUTUBE_API_KEY", "OPENAI_API_KEY"])
    raw_path = output_dir / "deep_comments_raw.csv"
    if raw_path.is_file() and prior_log.get("youtube", {}).get("collection_completed"):
        deep_raw = _read_csv(raw_path)
        youtube_audit = dict(prior_log["youtube"])
        log["youtube"] = youtube_audit
        log["outputs_created"].append(str(raw_path))
        write_json(log_path, log)
    else:
        deep_raw, per_video, youtube_usage = collect_deep_comments(config, selected, credentials["YOUTUBE_API_KEY"], exp6_classified)
        write_csv(raw_path, deep_raw, DEEP_RAW_COLUMNS)
        youtube_audit = {**youtube_usage, "collection_completed": True, "per_video": per_video}
        log["youtube"] = youtube_audit
        log["outputs_created"].append(str(raw_path))
        write_json(log_path, log)
    new_rows = [row for row in deep_raw if str(row["experiment7_classification_required"]).lower() == "true"]
    exp6_summary = read_json(exp6_dir / "experiment_06_summary.json")
    projection = project_cost(config, len(new_rows), exp6_summary)
    log["openai_cost_projection"] = projection
    write_json(log_path, log)
    if not projection["passed"]:
        log.update({"status": "stopped_projected_openai_cost_exceeds_ceiling", "completed_at": utc_now()})
        write_json(log_path, log)
        return log
    snapshot = read_json(exp6_dir / "classifier_config_snapshot.json")
    accepted = snapshot["corrected_anchor_continuation"]
    if accepted["qualification_prompt_exact"] != QUALIFICATION_INSTRUCTIONS or accepted["qualification_schema"] != QUALIFICATION_SCHEMA:
        raise ValueError("Experiment 7 classifier prompt/schema no longer matches accepted Experiment 6 configuration")
    classified, progress = classify_new_comments(config, new_rows, credentials["OPENAI_API_KEY"], output_dir)
    deep_primary = [row for row in classified if row["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"]
    yield_results = build_yield_results(config, selected, deep_raw, classified)
    final_corpus = build_final_corpus(exp6_classified, classified)
    write_csv(output_dir / "deep_comments_classified.csv", classified, DEEP_CLASSIFIED_COLUMNS)
    write_csv(output_dir / "deep_primary_pain_comments.csv", deep_primary, DEEP_CLASSIFIED_COLUMNS)
    write_csv(output_dir / "deep_source_yield_results.csv", yield_results, YIELD_COLUMNS)
    write_csv(output_dir / "final_primary_validation_corpus.csv", final_corpus, FINAL_CORPUS_COLUMNS)
    (output_dir / "notebooklm_primary_evidence.md").write_text(notebooklm_markdown(final_corpus), encoding="utf-8")
    (output_dir / "rajesh_checkin_02_instructions.md").write_text("# Rajesh Check-in #2 — NotebookLM Analysis Brief\n\n" + RAJESH_BRIEF, encoding="utf-8")
    summary = summarize(config, selected, deep_raw, classified, yield_results, final_corpus, projection, progress, youtube_audit, input_hashes, output_dir)
    if summary["audit"]["experiment6_input_hashes_before"] != summary["audit"]["experiment6_input_hashes_after"]:
        raise ValueError("A protected Experiment 6 input changed during Experiment 7")
    write_json(output_dir / "experiment_07_summary.json", summary)
    log.update({
        "status": "completed", "completed_at": summary["completed_at"], "youtube": youtube_audit,
        "openai": summary["openai_cost"], "classification": summary["classification"],
        "results": summary, "input_hashes_after": summary["audit"]["experiment6_input_hashes_after"],
        "outputs_created": summary["outputs"],
    })
    write_json(log_path, log)
    return log
