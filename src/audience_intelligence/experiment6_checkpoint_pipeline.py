from __future__ import annotations

import json
import math
import statistics
from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from .environment import load_env_file, require_credentials
from .experiment4_openai import estimate_cost
from .experiment6_finalize_pipeline import _interpret_results, projected_classification_cost
from .experiment6_openai import (
    PAIN_SIGNAL_TYPES, QUALIFICATION_INSTRUCTIONS, QUALIFICATION_SCHEMA,
    Experiment6StructuredClient,
)
from .experiment6_pipeline import (
    RAW_COMMENT_COLUMNS, analyze, api_config, read_csv, read_json, sha256, utc_now,
)
from .experiment6_resume_pipeline import _qualification_items
from .output import write_csv, write_json


RAW_CLASSIFICATION_FIELDS = [
    "raw_objective_relevance", "raw_relevance_basis", "raw_creative_signal_class",
    "raw_pain_signal_types", "raw_reason_short",
]
FINAL_CLASSIFICATION_FIELDS = [
    "objective_relevance", "relevance_basis", "creative_signal_class",
    "pain_signal_types", "reason_short", "normalization_applied",
    "normalization_reason", "classification_status", "classification_batch_id",
    "repair_attempted",
]
CLASSIFIED_COLUMNS = RAW_COMMENT_COLUMNS + RAW_CLASSIFICATION_FIELDS + FINAL_CLASSIFICATION_FIELDS
VIDEO_RESULT_COLUMNS = [
    "yield_rank", "video_id", "video_url", "video_title", "video_channel", "probe_group",
    "probe_selection_rank", "predicted_signal_potential", "india_source_relevance",
    "content_type", "comments_classified", "primary_pain_signal_count",
    "primary_pain_signal_rate", "secondary_journey_outcome_count", "low_value_count",
    "direct_primary_count", "context_supported_primary_count", "normalization_count",
    "normalization_rate", "needs_human_review_count", "primary_evidence_ids",
    "recommended_for_experiment_07",
]
NON_RELEVANT = {"DIFFERENT_PROBLEM", "INSUFFICIENT_EVIDENCE"}


def _usage_from_response(response: Mapping[str, Any], pricing: Mapping[str, Any]) -> Dict[str, Any]:
    usage = response.get("usage", {}) or {}
    input_tokens = int(usage.get("input_tokens", 0) or 0)
    output_tokens = int(usage.get("output_tokens", 0) or 0)
    cached_tokens = int((usage.get("input_tokens_details", {}) or {}).get("cached_tokens", 0) or 0)
    reasoning_tokens = int((usage.get("output_tokens_details", {}) or {}).get("reasoning_tokens", 0) or 0)
    return {
        "model_calls": 1, "request_attempts": 1, "retries": 0,
        "input_tokens": input_tokens, "cached_input_tokens": cached_tokens,
        "output_tokens": output_tokens, "reasoning_output_tokens": reasoning_tokens,
        "estimated_cost_usd": round(estimate_cost(input_tokens, cached_tokens, output_tokens, pricing), 8),
        "actual_models_returned": [str(response.get("model", ""))] if response.get("model") else [],
        "errors": [],
    }


def normalize_classification(row: Mapping[str, Any], batch_id: str) -> Dict[str, Any]:
    raw_relevance = str(row["objective_relevance"])
    raw_basis = str(row["relevance_basis"])
    raw_class = str(row["creative_signal_class"])
    raw_pains = [str(value) for value in row.get("pain_signal_types", [])]
    raw_reason = str(row["reason_short"])
    relevance, basis, creative, pains = raw_relevance, raw_basis, raw_class, list(raw_pains)
    rules: List[str] = []
    diagnostic: List[str] = []

    if relevance in NON_RELEVANT:
        changed = basis != "NOT_APPLICABLE" or creative != "LOW_VALUE" or bool(pains)
        basis, creative, pains = "NOT_APPLICABLE", "LOW_VALUE", []
        if changed:
            rules.append("RULE_A_NON_RELEVANT")
    if creative != "PRIMARY_PAIN_SIGNAL" and pains:
        pains = []
        rules.append("RULE_B_NON_PRIMARY_EMPTY_PAIN_TYPES")
    if creative == "PRIMARY_PAIN_SIGNAL" and not pains:
        diagnostic.append("PRIMARY_WITHOUT_SUBTYPE")

    status = "CLASSIFIED"
    if relevance == "RELEVANT" and basis == "NOT_APPLICABLE":
        status = "REPAIR_REQUIRED"
        diagnostic.append("RELEVANT_WITH_NOT_APPLICABLE_BASIS")
    reasons = rules + diagnostic
    return {
        "item_id": str(row["item_id"]),
        "raw_objective_relevance": raw_relevance,
        "raw_relevance_basis": raw_basis,
        "raw_creative_signal_class": raw_class,
        "raw_pain_signal_types": raw_pains,
        "raw_reason_short": raw_reason,
        "objective_relevance": relevance,
        "relevance_basis": basis,
        "creative_signal_class": creative,
        "pain_signal_types": pains,
        "reason_short": raw_reason,
        "normalization_applied": bool(rules),
        "normalization_reason": " | ".join(reasons),
        "classification_status": status,
        "classification_batch_id": batch_id,
        "repair_attempted": False,
    }


def _checkpoint_files(checkpoint_dir: Path) -> List[Path]:
    return sorted(checkpoint_dir.glob("batch_*.json")) + sorted(checkpoint_dir.glob("repair_*.json"))


def load_checkpoint_state(
    checkpoint_dir: Path, raw_ids: Sequence[str]
) -> tuple[Dict[str, Dict[str, Any]], Dict[str, Dict[str, Any]], Dict[str, Any]]:
    final_rows: Dict[str, Dict[str, Any]] = {}
    pending_repairs: Dict[str, Dict[str, Any]] = {}
    usage_totals: Dict[str, Any] = {
        "model_calls": 0, "request_attempts": 0, "retries": 0, "input_tokens": 0,
        "cached_input_tokens": 0, "output_tokens": 0, "reasoning_output_tokens": 0,
        "estimated_cost_usd": 0.0, "actual_models_returned": [], "errors": [],
    }
    successful_batches = 0
    repair_files = 0
    for path in _checkpoint_files(checkpoint_dir):
        payload = read_json(path)
        if path.name.startswith("batch_"):
            successful_batches += 1
        else:
            repair_files += 1
        for key in ("model_calls", "request_attempts", "retries", "input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens"):
            usage_totals[key] += int(payload.get("token_usage", {}).get(key, 0) or 0)
        usage_totals["estimated_cost_usd"] += float(payload.get("estimated_cost_usd", 0.0) or 0.0)
        usage_totals["actual_models_returned"].extend(payload.get("token_usage", {}).get("actual_models_returned", []))
        for row in payload.get("normalized_response", []):
            evidence_id = str(row["item_id"])
            if path.name.startswith("repair_"):
                pending_repairs.pop(evidence_id, None)
                final_rows[evidence_id] = dict(row)
            elif row.get("classification_status") == "REPAIR_REQUIRED":
                pending_repairs[evidence_id] = dict(row)
            else:
                final_rows[evidence_id] = dict(row)
    allowed = set(raw_ids)
    unknown = (set(final_rows) | set(pending_repairs)) - allowed
    if unknown:
        raise ValueError(f"Checkpoint state contains unknown evidence IDs: {sorted(unknown)[:5]}")
    usage_totals["estimated_cost_usd"] = round(usage_totals["estimated_cost_usd"], 8)
    usage_totals["actual_models_returned"] = sorted(set(usage_totals["actual_models_returned"]))
    return final_rows, pending_repairs, {
        "usage": usage_totals, "successful_batch_count": successful_batches,
        "repair_checkpoint_count": repair_files,
    }


def _write_progress(
    path: Path, raw_ids: Sequence[str], final_rows: Mapping[str, Any], pending_repairs: Mapping[str, Any],
    state: Mapping[str, Any], failed_batches: Sequence[Mapping[str, Any]], started_at: str,
) -> Dict[str, Any]:
    completed = [evidence_id for evidence_id in raw_ids if evidence_id in final_rows]
    remaining = [evidence_id for evidence_id in raw_ids if evidence_id not in final_rows]
    payload = {
        "experiment_id": "experiment_06", "recovery": "checkpointed_final_classification",
        "total_evidence_ids": len(raw_ids), "completed_evidence_ids": completed,
        "remaining_evidence_ids": remaining, "pending_repair_evidence_ids": sorted(pending_repairs),
        "successful_batch_count": int(state["successful_batch_count"]),
        "successful_repair_count": int(state["repair_checkpoint_count"]),
        "failed_batch_count": len(failed_batches), "failed_batches": list(failed_batches),
        "cumulative_new_classification_cost_usd": round(float(state["usage"]["estimated_cost_usd"]), 8),
        "new_classification_usage": dict(state["usage"]), "started_at": started_at,
        "updated_at": utc_now(), "completed_at": utc_now() if not remaining else None,
    }
    write_json(path, payload)
    return payload


def _next_batch_number(checkpoint_dir: Path) -> int:
    numbers = []
    for path in checkpoint_dir.glob("batch_*.json"):
        try:
            numbers.append(int(path.stem.split("_")[1]))
        except (IndexError, ValueError):
            continue
    return max(numbers, default=0) + 1


def _write_success_checkpoint(
    path: Path, batch_id: str, evidence_ids: Sequence[str], raw_response: Mapping[str, Any],
    normalized_rows: Sequence[Mapping[str, Any]], usage: Mapping[str, Any], repair_count: int,
) -> None:
    write_json(path, {
        "batch_id": batch_id, "evidence_ids": list(evidence_ids),
        "raw_api_response": dict(raw_response), "normalized_response": list(normalized_rows),
        "model_returned": str(raw_response.get("model", "")), "token_usage": dict(usage),
        "estimated_cost_usd": float(usage["estimated_cost_usd"]),
        "normalization_count": sum(bool(row["normalization_applied"]) for row in normalized_rows),
        "repair_count": repair_count, "completion_timestamp": utc_now(),
    })


def _merge_usage(existing: Mapping[str, Any], addition: Mapping[str, Any]) -> Dict[str, Any]:
    result = deepcopy(dict(existing))
    for key in ("model_calls", "request_attempts", "retries", "input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens"):
        result[key] = int(result.get(key, 0)) + int(addition.get(key, 0))
    result["estimated_cost_usd"] = round(float(result.get("estimated_cost_usd", 0.0)) + float(addition.get("estimated_cost_usd", 0.0)), 8)
    result["actual_models_returned"] = sorted(set(result.get("actual_models_returned", [])) | set(addition.get("actual_models_returned", [])))
    result["errors"] = list(result.get("errors", [])) + list(addition.get("errors", []))
    return result


def _checkpoint_projection(
    config: Mapping[str, Any], client: Experiment6StructuredClient,
    missing_items: Sequence[Mapping[str, str]], existing_spend: float, ceiling: float,
    output_dir: Path,
) -> Dict[str, Any]:
    corrected_usage = read_json(output_dir / "run_log.json")["continuation"]["corrected_anchor_gate"]["usage"]
    anchor_snapshot = read_json(output_dir / "classifier_config_snapshot.json")["corrected_anchor_continuation"]
    anchor_rows = anchor_snapshot["fixed_anchor_config"]["anchors"]
    anchor_items = [{
        "item_id": str(row["anchor_id"]), "research_objective": str(config["research"]["objective"]),
        "comment_text": str(row["comment_text"]), "video_title": str(row["video_title"]),
    } for row in anchor_rows]
    base = projected_classification_cost(
        client, missing_items, corrected_usage, client._payload(anchor_items), existing_spend, ceiling,
    )
    per_repair = float(corrected_usage["estimated_cost_usd"]) / max(1, len(anchor_items))
    repair_items = int(config["openai"].get("checkpointed_recovery_repair_reserve_items", 5))
    repair_reserve = per_repair * repair_items
    projected_total = float(base["projected_experiment6_total_usd"]) + repair_reserve
    return {
        **base,
        "basis": base["basis"] + " Includes a five-item targeted-repair contingency based on corrected-anchor cost per item.",
        "projected_repair_items": repair_items,
        "projected_repair_reserve_usd": round(repair_reserve, 8),
        "projected_incremental_cost_with_repair_reserve_usd": round(float(base["projected_incremental_cost_usd"]) + repair_reserve, 8),
        "projected_experiment6_total_with_repair_reserve_usd": round(projected_total, 8),
        "headroom_after_repair_reserve_usd": round(ceiling - projected_total, 8),
        "passed": projected_total <= ceiling,
    }


def _merge_for_csv(
    comments: Sequence[Mapping[str, Any]], classifications: Mapping[str, Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    merged: List[Dict[str, Any]] = []
    for comment in comments:
        result = classifications[str(comment["evidence_id"])]
        row = {**dict(comment), **dict(result)}
        row.pop("item_id", None)
        row["raw_pain_signal_types"] = " | ".join(result["raw_pain_signal_types"])
        row["pain_signal_types"] = " | ".join(result["pain_signal_types"])
        merged.append(row)
    return merged


def _augment_analysis(
    classified: Sequence[Mapping[str, Any]], videos: List[Dict[str, Any]], results: Dict[str, Any],
) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    by_video: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for row in classified:
        by_video[str(row["video_id"])].append(row)
    for video in videos:
        rows = by_video[str(video["video_id"])]
        normalized = sum(str(row["normalization_applied"]).lower() == "true" for row in rows)
        video["normalization_count"] = normalized
        video["normalization_rate"] = normalized / len(rows) if rows else 0
        video["needs_human_review_count"] = sum(row["classification_status"] == "NEEDS_HUMAN_REVIEW" for row in rows)
    for group, stats in results["group_comparison"].items():
        rows = [row for row in classified if row["probe_group"] == group]
        count = sum(str(row["normalization_applied"]).lower() == "true" for row in rows)
        stats["normalization_count"] = count
        stats["normalization_rate"] = count / len(rows) if rows else 0
    by_yield = sorted(videos, key=lambda row: int(row["yield_rank"]))
    keys = (
        "yield_rank", "video_id", "video_url", "video_title", "video_channel", "probe_group",
        "content_type", "india_source_relevance", "predicted_signal_potential", "comments_classified",
        "primary_pain_signal_count", "primary_pain_signal_rate", "direct_primary_count",
        "context_supported_primary_count",
    )
    results["top_10_sources_for_experiment_07"] = [{key: row[key] for key in keys} for row in by_yield[:10]]
    recommended = [row for row in by_yield[:10] if row["india_source_relevance"] in {"STRONG", "MODERATE"}][:7]
    recommended_ids = {str(row["video_id"]) for row in recommended}
    for row in videos:
        row["recommended_for_experiment_07"] = str(row["video_id"]) in recommended_ids
    results["recommended_7_for_experiment_07"] = [{key: row[key] for key in keys} for row in recommended]
    results["normalization"] = {
        "count": sum(str(row["normalization_applied"]).lower() == "true" for row in classified),
        "rate": sum(str(row["normalization_applied"]).lower() == "true" for row in classified) / len(classified),
        "primary_without_subtype": sum("PRIMARY_WITHOUT_SUBTYPE" in str(row["normalization_reason"]) for row in classified),
        "needs_human_review": sum(row["classification_status"] == "NEEDS_HUMAN_REVIEW" for row in classified),
    }
    return videos, results


def _pm_answers(results: Mapping[str, Any]) -> Dict[str, Any]:
    interpretation = _interpret_results(results)
    primary_total = int(results["classification_distribution"]["PRIMARY_PAIN_SIGNAL"]["count"])
    high_better = bool(interpretation["did_high_potential_materially_outperform_controls"])
    pain_rich = bool(interpretation["did_fresh_discovery_find_pain_rich_sources"])
    if pain_rich and high_better:
        front_end = "SUPPORTED"
        explanation = "Fresh discovery found pain-rich sources and HIGH predictions met the predefined material-outperformance rule."
    elif pain_rich:
        front_end = "PARTIALLY_SUPPORTED"
        explanation = "Fresh discovery plus shallow probing found pain-rich sources, but the HIGH-vs-control prediction layer did not meet the predefined material-outperformance rule."
    else:
        front_end = "NOT_SUPPORTED"
        explanation = "The shallow probe did not meet the predefined pain-rich discovery criterion."
    return {
        "A_did_fresh_discovery_find_useful_primary_signals": {"answer": primary_total > 0, "primary_comments": primary_total, "pain_rich_criterion_met": pain_rich},
        "B_did_high_potential_materially_outperform_controls": {"answer": high_better, **interpretation},
        "C_front_end_product_evidence": {"answer": front_end, "explanation": explanation},
        "D_top_10_fresh_videos": results["top_10_sources_for_experiment_07"],
        "recommended_7_for_selective_deep_collection": results["recommended_7_for_experiment_07"],
    }


def _reconcile(
    raw_path: Path, original_hash: str, comments: Sequence[Mapping[str, Any]],
    classified: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    raw_ids = [str(row["evidence_id"]) for row in comments]
    final_ids = [str(row["evidence_id"]) for row in classified]
    if len(classified) != 734 or len(set(final_ids)) != 734 or set(final_ids) != set(raw_ids):
        raise ValueError("Final classification does not contain exactly the 734 raw evidence IDs once each")
    raw_by_id = {str(row["evidence_id"]): str(row["comment_text"]) for row in comments}
    if any(str(row["comment_text"]) != raw_by_id[str(row["evidence_id"])] for row in classified):
        raise ValueError("Raw comment text changed during reconciliation")
    if sha256(raw_path) != original_hash:
        raise ValueError("Raw comment corpus SHA changed during recovery")
    for row in classified:
        if row["objective_relevance"] in NON_RELEVANT:
            if row["creative_signal_class"] != "LOW_VALUE" or row["relevance_basis"] != "NOT_APPLICABLE":
                raise ValueError("Non-relevant dependency reconciliation failed")
        if row["creative_signal_class"] != "PRIMARY_PAIN_SIGNAL" and row["pain_signal_types"]:
            raise ValueError("Non-PRIMARY dependency reconciliation failed")
    return {
        "passed": True, "raw_rows": len(comments), "classified_rows": len(classified),
        "unique_raw_evidence_ids": len(set(raw_ids)), "unique_classified_evidence_ids": len(set(final_ids)),
        "duplicate_classifications": len(final_ids) - len(set(final_ids)), "raw_comment_text_unchanged": True,
        "raw_corpus_sha_before": original_hash, "raw_corpus_sha_after": sha256(raw_path),
        "dependency_rules_enforced": True,
    }


def recover_experiment6(config_path: Path, env_path: Path = Path(".env")) -> Dict[str, Any]:
    config = read_json(config_path)
    output_dir = Path(config["output_directory"])
    checkpoint_dir = output_dir / "classification_checkpoints"
    checkpoint_dir.mkdir(parents=True, exist_ok=True)
    progress_path = output_dir / "classification_progress.json"
    log_path = output_dir / "run_log.json"
    log = read_json(log_path)
    raw_path = Path(config["resume_raw_comments"])
    comments = read_csv(raw_path)
    raw_ids = [str(row["evidence_id"]) for row in comments]
    if len(comments) != 734 or len(set(raw_ids)) != 734:
        raise ValueError("Expected exactly 734 unique raw evidence IDs")
    original_hash = "121e865ec44a5f4a9c10ab47a5f556075d87f1366c504a75a462657b5ad2f914"
    if sha256(raw_path) != original_hash:
        raise ValueError("Raw Experiment 6 corpus SHA does not match the accepted source")
    if log.get("continuation", {}).get("corrected_anchor_rerun_count") != 1:
        raise ValueError("Stored corrected anchor history is missing")
    if not log.get("final_continuation", {}).get("classification_started_at"):
        raise ValueError("Stored first full-classification failure history is missing")

    existing_spend = float(config["openai"]["checkpointed_recovery_existing_spend_usd"])
    recorded_spend = float(log["final_continuation"]["cumulative_experiment6_estimated_spend_usd"])
    if round(existing_spend, 6) != round(recorded_spend, 6):
        raise ValueError("Configured recovery spend baseline does not match the preserved failed-run history")
    ceiling = float(config["openai"]["checkpointed_recovery_total_spend_limit_usd"])
    final_rows, pending_repairs, state = load_checkpoint_state(checkpoint_dir, raw_ids)
    failed_batches = list(read_json(progress_path).get("failed_batches", [])) if progress_path.is_file() else []
    started_at = read_json(progress_path).get("started_at", utc_now()) if progress_path.is_file() else utc_now()
    state["failed_batch_count"] = len(failed_batches)
    _write_progress(progress_path, raw_ids, final_rows, pending_repairs, state, failed_batches, started_at)

    missing_comments = [row for row in comments if str(row["evidence_id"]) not in final_rows and str(row["evidence_id"]) not in pending_repairs]
    missing_items = _qualification_items(config, missing_comments)
    client_config = api_config(
        config, batch_size=int(config["openai"]["qualification_batch_size"]),
        max_output=int(config["openai"]["qualification_maximum_output_tokens"]),
        spend_limit=ceiling - existing_spend,
    )
    client = Experiment6StructuredClient(
        "preflight-placeholder", client_config, instructions=QUALIFICATION_INSTRUCTIONS,
        schema=QUALIFICATION_SCHEMA, schema_name="experiment6_comment_qualification",
        input_key="comments", input_fields=["item_id", "research_objective", "comment_text", "video_title"],
        initial_usage=state["usage"],
    )
    projection = _checkpoint_projection(config, client, missing_items, existing_spend + float(state["usage"]["estimated_cost_usd"]), ceiling, output_dir)
    recovery: Dict[str, Any] = {
        "started_at": started_at, "status": "preflight_complete", "model": config["openai"]["model"],
        "reasoning_effort": config["openai"]["reasoning_effort"], "classifier_prompt_changed": False,
        "structured_output_schema_changed": False, "youtube_api_calls": 0, "anchor_api_calls": 0,
        "existing_cumulative_experiment6_spend_usd": existing_spend,
        "authorized_cumulative_ceiling_usd": ceiling, "fresh_cost_projection": projection,
        "raw_comment_source": str(raw_path), "raw_comment_sha256_before": original_hash,
        "checkpoint_directory": str(checkpoint_dir), "progress_manifest": str(progress_path),
    }
    log["checkpointed_recovery"] = recovery
    write_json(log_path, log)
    if not projection["passed"]:
        recovery.update({"status": "stopped_projected_cost_exceeds_ceiling", "completed_at": utc_now()})
        log["checkpointed_recovery"] = recovery
        write_json(log_path, log)
        return log
    if not missing_items and not pending_repairs and len(final_rows) != 734:
        raise ValueError("Checkpoint state is incomplete but has no actionable evidence IDs")
    if missing_items or pending_repairs:
        load_env_file(env_path)
        client._api_key = require_credentials(["OPENAI_API_KEY"])["OPENAI_API_KEY"]
    recovery["classification_started_at"] = utc_now()
    recovery["status"] = "running"
    write_json(log_path, log)

    comment_by_id = {str(row["evidence_id"]): row for row in comments}
    item_by_id = {str(item["item_id"]): item for item in _qualification_items(config, comments)}
    batch_number = _next_batch_number(checkpoint_dir)

    def refresh_state() -> None:
        nonlocal state
        state["usage"] = client.usage.to_dict()
        _write_progress(progress_path, raw_ids, final_rows, pending_repairs, state, failed_batches, started_at)

    def budget_guard(planned_items: int) -> None:
        completed_calls = max(1, int(client.usage.model_calls))
        average_call_cost = float(client.usage.estimated_cost_usd) / completed_calls
        projected_next = max(0.025, average_call_cost) if planned_items > 1 else max(0.003, average_call_cost / 10)
        if existing_spend + float(client.usage.estimated_cost_usd) + projected_next > ceiling:
            raise RuntimeError("Stopped before next model call because conservative projected spend would exceed $2.75")

    try:
        for evidence_id in list(pending_repairs):
            budget_guard(1)
            repair_id = f"repair_{evidence_id}"
            rows, raw_response = client.request_items_with_raw([item_by_id[evidence_id]])
            normalized = normalize_classification(rows[0], repair_id)
            normalized["repair_attempted"] = True
            if normalized["classification_status"] == "REPAIR_REQUIRED":
                normalized["classification_status"] = "NEEDS_HUMAN_REVIEW"
                normalized["normalization_reason"] = " | ".join(filter(None, [normalized["normalization_reason"], "TARGETED_REPAIR_UNRESOLVED"]))
            usage = _usage_from_response(raw_response, client.pricing)
            _write_success_checkpoint(checkpoint_dir / f"{repair_id}.json", repair_id, [evidence_id], raw_response, [normalized], usage, 1)
            final_rows[evidence_id] = normalized
            pending_repairs.pop(evidence_id, None)
            state["repair_checkpoint_count"] += 1
            refresh_state()

        for start in range(0, len(missing_items), client.batch_size):
            batch = missing_items[start:start + client.batch_size]
            batch_id = f"batch_{batch_number:03d}"
            batch_number += 1
            budget_guard(len(batch))
            evidence_ids = [str(item["item_id"]) for item in batch]
            try:
                rows, raw_response = client.request_items_with_raw(batch)
            except Exception as exc:
                failed_batches.append({"batch_id": batch_id, "evidence_ids": evidence_ids, "failed_at": utc_now(), "error_type": type(exc).__name__, "error_message": client._safe_message(exc)})
                refresh_state()
                raise
            normalized_rows = [normalize_classification(row, batch_id) for row in rows]
            usage = _usage_from_response(raw_response, client.pricing)
            _write_success_checkpoint(checkpoint_dir / f"{batch_id}.json", batch_id, evidence_ids, raw_response, normalized_rows, usage, 0)
            state["successful_batch_count"] += 1
            for normalized in normalized_rows:
                evidence_id = str(normalized["item_id"])
                if normalized["classification_status"] == "REPAIR_REQUIRED":
                    pending_repairs[evidence_id] = normalized
                else:
                    final_rows[evidence_id] = normalized
            refresh_state()
            for evidence_id in [eid for eid in evidence_ids if eid in pending_repairs]:
                budget_guard(1)
                repair_id = f"repair_{evidence_id}"
                repair_rows, repair_response = client.request_items_with_raw([item_by_id[evidence_id]])
                repaired = normalize_classification(repair_rows[0], repair_id)
                repaired["repair_attempted"] = True
                if repaired["classification_status"] == "REPAIR_REQUIRED":
                    repaired["classification_status"] = "NEEDS_HUMAN_REVIEW"
                    repaired["normalization_reason"] = " | ".join(filter(None, [repaired["normalization_reason"], "TARGETED_REPAIR_UNRESOLVED"]))
                repair_usage = _usage_from_response(repair_response, client.pricing)
                _write_success_checkpoint(checkpoint_dir / f"{repair_id}.json", repair_id, [evidence_id], repair_response, [repaired], repair_usage, 1)
                final_rows[evidence_id] = repaired
                pending_repairs.pop(evidence_id, None)
                state["repair_checkpoint_count"] += 1
                refresh_state()
    except Exception as exc:
        recovery.update({
            "status": "stopped_during_checkpointed_classification", "stopped_at": utc_now(),
            "error": {"type": type(exc).__name__, "message": client._safe_message(exc)},
            "new_classification_usage": client.usage.to_dict(),
            "cumulative_experiment6_spend_usd": round(existing_spend + float(client.usage.estimated_cost_usd), 8),
        })
        log["checkpointed_recovery"] = recovery
        write_json(log_path, log)
        raise

    refresh_state()
    if len(final_rows) != 734 or pending_repairs:
        raise ValueError("Checkpointed classification ended without 734 final rows")
    classified = _merge_for_csv(comments, final_rows)
    reconciliation = _reconcile(raw_path, original_hash, comments, classified)
    selected = read_csv(output_dir / "selected_probe_videos.csv")
    video_results, results = analyze(classified, selected)
    video_results, results = _augment_analysis(classified, video_results, results)
    primary = [row for row in classified if row["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"]
    answers = _pm_answers(results)

    write_csv(output_dir / "probe_comments_classified.csv", classified, CLASSIFIED_COLUMNS)
    write_csv(output_dir / "primary_pain_comments.csv", primary, CLASSIFIED_COLUMNS)
    write_csv(output_dir / "video_probe_yield_results.csv", video_results, VIDEO_RESULT_COLUMNS)

    total_cost = round(existing_spend + float(client.usage.estimated_cost_usd), 8)
    if total_cost > ceiling:
        raise RuntimeError("Actual cumulative Experiment 6 spend exceeded $2.75")
    completed_at = utc_now()
    recovery.update({
        "status": "completed", "completed_at": completed_at, "continuation_proceeded": True,
        "new_classification_usage": client.usage.to_dict(), "new_classification_cost_usd": round(float(client.usage.estimated_cost_usd), 8),
        "cumulative_experiment6_spend_usd": total_cost, "remaining_authorized_headroom_usd": round(ceiling - total_cost, 8),
        "normalizations_applied": results["normalization"]["count"],
        "targeted_repairs": int(state["repair_checkpoint_count"]),
        "unresolved_human_review_rows": results["normalization"]["needs_human_review"],
        "reconciliation": reconciliation, "results": results, "pm_answers": answers,
        "outputs_created": [str(output_dir / name) for name in ("probe_comments_classified.csv", "primary_pain_comments.csv", "video_probe_yield_results.csv")],
    })
    prior_summary = read_json(output_dir / "experiment_06_summary.json")
    prior_audit = prior_summary.get("audit_history", {})
    summary = {
        "experiment_id": "experiment_06", "status": "completed_after_checkpointed_recovery", "completed_at": completed_at,
        "audit_history": {
            "original_anchor_stop": prior_audit.get("original_anchor_stop") or prior_summary.get("original_stopped_run") or {
                "status": "stopped_anchor_gate_failed",
                "implementation_bug": "Six fixed anchor inputs were paraphrased before the model call.",
                "anchor_gate": deepcopy(log.get("anchor_gate", {})),
            },
            "corrected_anchor_stop": prior_audit.get("corrected_anchor_stop") or prior_summary.get("continuation", {}) or deepcopy(log.get("continuation", {})),
            "pm_reinterpretation": "Accepted corrected anchor as PASS WITH DIAGNOSTIC WARNINGS; subtype agreement demoted to diagnostic.",
            "first_full_classification_attempt": prior_audit.get("first_full_classification_attempt") or deepcopy(log.get("final_continuation", {})),
            "lost_uncheckpointed_batches": "Approximately 20 successful batches were lost because the prior implementation committed only after full-corpus completion.",
            "dependency_validation_failure": log.get("final_continuation", {}).get("error"),
            "checkpointed_recovery": {"implemented": True, "prompt_changed": False, "schema_changed": False, "anchor_calls": 0, "youtube_calls": 0},
        },
        "discovery": prior_summary.get("discovery", {}),
        "probe": {**prior_summary.get("probe", {}), "comments_classified": len(classified), "primary_pain_comments": len(primary)},
        "results": results, "pm_decision_answers": answers,
        "experiment_07_candidates": results["top_10_sources_for_experiment_07"],
        "recommended_7_for_experiment_07": results["recommended_7_for_experiment_07"],
        "reconciliation": reconciliation,
        "api_and_cost": {
            "existing_spend_before_recovery_usd": existing_spend, "fresh_projection": projection,
            "recovery_usage": client.usage.to_dict(), "recovery_cost_usd": round(float(client.usage.estimated_cost_usd), 8),
            "total_experiment6_estimated_spend_usd": total_cost, "ceiling_usd": ceiling,
            "youtube_calls_in_recovery": 0, "anchor_calls_in_recovery": 0,
        },
    }
    write_json(output_dir / "experiment_06_summary.json", summary)
    log["checkpointed_recovery"] = recovery
    log["status"] = "completed_after_checkpointed_recovery"
    log["completed_at"] = completed_at
    log["results"] = summary
    created = set(log.get("outputs_created", []))
    created.update(recovery["outputs_created"])
    created.update([str(checkpoint_dir), str(progress_path), str(output_dir / "experiment_06_summary.json"), str(log_path)])
    log["outputs_created"] = sorted(created)
    write_json(log_path, log)
    return log
