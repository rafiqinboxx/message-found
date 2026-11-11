from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Dict, Mapping, Sequence

from .environment import load_env_file, require_credentials
from .experiment4_openai import estimate_cost
from .experiment6_openai import QUALIFICATION_INSTRUCTIONS, QUALIFICATION_SCHEMA, Experiment6StructuredClient
from .experiment6_pipeline import (
    CLASSIFIED_COLUMNS, VIDEO_RESULT_COLUMNS, analyze, api_config, read_csv, read_json, sha256, utc_now,
)
from .experiment6_resume_pipeline import _merge_classifications, _qualification_items
from .output import write_csv, write_json


def current_cumulative_spend(log: Mapping[str, Any]) -> float:
    original_stages = sum(float(row.get("estimated_cost_usd", 0.0)) for row in log.get("openai_stages", {}).values())
    invalid_anchor = float(log.get("anchor_gate", {}).get("usage", {}).get("estimated_cost_usd", 0.0))
    corrected_anchor = float(log.get("continuation", {}).get("corrected_anchor_gate", {}).get("usage", {}).get("estimated_cost_usd", 0.0))
    return round(original_stages + invalid_anchor + corrected_anchor, 8)


def projected_classification_cost(client: Experiment6StructuredClient, full_items: Sequence[Mapping[str, str]], corrected_anchor_usage: Mapping[str, Any], corrected_anchor_payload: Mapping[str, Any], current_spend: float, ceiling: float) -> Dict[str, Any]:
    anchor_input_tokens = int(corrected_anchor_usage["input_tokens"])
    anchor_output_tokens = int(corrected_anchor_usage["output_tokens"])
    anchor_payload_chars = len(json.dumps(corrected_anchor_payload, ensure_ascii=False, separators=(",", ":")))
    projected_input_tokens = 0.0
    for start in range(0, len(full_items), client.batch_size):
        payload = client._payload(full_items[start:start + client.batch_size])
        projected_input_tokens += anchor_input_tokens * len(json.dumps(payload, ensure_ascii=False, separators=(",", ":"))) / max(1, anchor_payload_chars)
    projected_output_tokens = anchor_output_tokens * len(full_items) / 10
    projected_cost = estimate_cost(math.ceil(projected_input_tokens), 0, math.ceil(projected_output_tokens), client.pricing)
    projected_total = current_spend + projected_cost
    return {"calculated_at": utc_now(), "basis": "Actual corrected 10-anchor usage scaled to the exact serialized payload size of each planned 25-comment batch; output tokens scaled per item; zero cached tokens assumed.", "current_cumulative_experiment6_spend_usd": current_spend, "comments": len(full_items), "batch_size": client.batch_size, "batches": math.ceil(len(full_items) / client.batch_size), "projected_input_tokens": math.ceil(projected_input_tokens), "projected_output_tokens": math.ceil(projected_output_tokens), "projected_incremental_cost_usd": round(projected_cost, 8), "projected_experiment6_total_usd": round(projected_total, 8), "ceiling_usd": ceiling, "headroom_usd": round(ceiling - projected_total, 8), "passed": projected_total <= ceiling, "accounting_note": "The corrected anchor cost is already included in current cumulative spend and is not counted again."}


def _interpret_results(results: Mapping[str, Any]) -> Dict[str, Any]:
    high = results["group_comparison"]["AI_HIGH_POTENTIAL"]
    control = results["group_comparison"]["AI_LOW_POTENTIAL_CONTROL"]
    rate_difference = float(high["primary_rate"]) - float(control["primary_rate"])
    median_difference = float(high["median_primary_count_per_video"] or 0) - float(control["median_primary_count_per_video"] or 0)
    materially_outperformed = rate_difference >= 0.05 and median_difference > 0
    all_video_counts = [int(row["primary_pain_signal_count"]) for row in results["top_10_sources_for_experiment_07"]]
    pain_rich = sum(count >= 3 for count in all_video_counts) >= 5 and any(count >= 5 for count in all_video_counts)
    return {"material_outperformance_criterion": "HIGH must exceed controls by at least 5 percentage points in PRIMARY comment rate and have a higher median PRIMARY count per video.", "high_minus_control_primary_rate_percentage_points": rate_difference * 100, "high_minus_control_median_primary_count": median_difference, "did_high_potential_materially_outperform_controls": materially_outperformed, "pain_rich_discovery_criterion": "At least five of the top ten sources contain at least 3 PRIMARY comments in the shallow probe, including at least one with 5 or more.", "did_fresh_discovery_find_pain_rich_sources": pain_rich}


def finalize_experiment6(config_path: Path, env_path: Path = Path(".env")) -> Dict[str, Any]:
    config = read_json(config_path); output_dir = Path(config["output_directory"]); log_path = output_dir / "run_log.json"; log = read_json(log_path)
    if log.get("final_continuation", {}).get("classification_started_at"):
        raise RuntimeError("Final Experiment 6 classification is already recorded; refusing to rerun")
    corrected = log.get("continuation", {})
    if corrected.get("corrected_anchor_rerun_count") != 1 or not corrected.get("corrected_anchor_gate", {}).get("completed_at"):
        raise RuntimeError("Stored corrected anchor result is missing or does not record exactly one corrected run")
    raw_path = Path(config["resume_raw_comments"]); comments = read_csv(raw_path)
    if len(comments) != 734 or len({row["evidence_id"] for row in comments}) != 734:
        raise ValueError("Expected 734 existing raw comments with unique evidence IDs")
    raw_hash = sha256(raw_path)
    if raw_hash != corrected.get("raw_comment_sha256_before"):
        raise ValueError("Existing raw-comment corpus hash changed after the corrected anchor run")
    current_spend = current_cumulative_spend(log); ceiling = float(config["openai"]["continuation_total_spend_limit_usd"])
    if round(current_spend, 6) != 1.111216:
        raise ValueError(f"Stored cumulative spend {current_spend} does not match the PM-approved $1.111216 continuation baseline")
    client_config = api_config(config, batch_size=int(config["openai"]["qualification_batch_size"]), max_output=int(config["openai"]["qualification_maximum_output_tokens"]), spend_limit=ceiling-current_spend)
    client = Experiment6StructuredClient("preflight-placeholder", client_config, instructions=QUALIFICATION_INSTRUCTIONS, schema=QUALIFICATION_SCHEMA, schema_name="experiment6_comment_qualification", input_key="comments", input_fields=["item_id", "research_objective", "comment_text", "video_title"])
    full_items = _qualification_items(config, comments)
    anchor_snapshot = read_json(output_dir / "classifier_config_snapshot.json")["corrected_anchor_continuation"]
    anchor_config = anchor_snapshot["fixed_anchor_config"]["anchors"]
    anchor_items = [{"item_id": str(row["anchor_id"]), "research_objective": str(config["research"]["objective"]), "comment_text": str(row["comment_text"]), "video_title": str(row["video_title"])} for row in anchor_config]
    projection = projected_classification_cost(client, full_items, corrected["corrected_anchor_gate"]["usage"], client._payload(anchor_items), current_spend, ceiling)
    final: Dict[str, Any] = {"started_at": utc_now(), "pm_decision": "PASS WITH DIAGNOSTIC WARNINGS", "pm_gate_change": "Individual pain_signal_types agreement was demoted from hard-gate to diagnostic status after the corrected stopped run.", "classifier_prompt_changed": False, "anchor_api_calls": 0, "youtube_api_calls": 0, "raw_comment_source": str(raw_path), "raw_comment_sha256_before": raw_hash, "raw_comments": len(comments), "cost_projection": projection, "classification_started": False}
    log["final_continuation"] = final; write_json(log_path, log)
    if not projection["passed"]:
        final.update({"status": "stopped_projected_cost_exceeds_ceiling", "completed_at": utc_now()}); log["status"] = final["status"]; log["final_continuation"] = final; log["completed_at"] = final["completed_at"]; write_json(log_path, log); return log
    load_env_file(env_path); api_key = require_credentials(["OPENAI_API_KEY"])["OPENAI_API_KEY"]
    client._api_key = api_key
    final["classification_started"] = True; final["classification_started_at"] = utc_now(); log["final_continuation"] = final; write_json(log_path, log)
    try:
        api_results = client.classify(full_items)
    except Exception as exc:
        final.update({"status": "failed_during_comment_classification", "completed_at": utc_now(), "error": {"type": type(exc).__name__, "message": str(exc)[:800]}, "openai_usage": client.usage.to_dict()}); log["status"] = final["status"]; log["final_continuation"] = final; log["completed_at"] = final["completed_at"]; write_json(log_path, log); raise
    classified = _merge_classifications(comments, api_results); primary = [row for row in classified if row["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"]
    selected = read_csv(output_dir / "selected_probe_videos.csv"); video_results, results = analyze(classified, selected); interpretation = _interpret_results(results)
    write_csv(output_dir / "probe_comments_classified.csv", classified, CLASSIFIED_COLUMNS)
    write_csv(output_dir / "primary_pain_comments.csv", primary, CLASSIFIED_COLUMNS)
    write_csv(output_dir / "video_probe_yield_results.csv", video_results, VIDEO_RESULT_COLUMNS)
    total_cost = current_spend + float(client.usage.estimated_cost_usd)
    if total_cost > ceiling:
        raise RuntimeError("Actual Experiment 6 spend exceeded the $1.80 ceiling")
    final.update({"status": "completed", "completed_at": utc_now(), "classification_completed": True, "comments_classified": len(classified), "primary_comments": len(primary), "openai_usage": client.usage.to_dict(), "total_experiment6_estimated_spend_usd": round(total_cost, 8), "raw_comment_sha256_after": sha256(raw_path), "results": results, "interpretation": interpretation, "outputs_created": [str(output_dir/name) for name in ["probe_comments_classified.csv", "primary_pain_comments.csv", "video_probe_yield_results.csv"]]})
    previous_summary = read_json(output_dir / "experiment_06_summary.json"); historical = read_json(Path(config["historical_experiment5_log"]))
    summary = {"experiment_id": "experiment_06", "status": "completed", "completed_at": final["completed_at"], "audit_history": {"original_stopped_run": previous_summary.get("original_stopped_run"), "corrected_stopped_run": {"status": previous_summary.get("status"), "corrected_anchor_gate": previous_summary.get("continuation", {}).get("corrected_anchor_gate")}, "final_pm_decision": final["pm_decision"], "final_gate_semantics": {"hard": ["objective_relevance", "creative_signal_class", "non-relevant must be LOW_VALUE with NOT_APPLICABLE", "non-PRIMARY must have no pain types"], "diagnostic_only": ["DIRECT vs CONTEXT_SUPPORTED", "missing/additional individual pain_signal_types for correctly PRIMARY comments"]}, "classifier_prompt_changed": False, "additional_anchor_calls": 0}, "discovery": previous_summary.get("discovery", {}), "probe": {**previous_summary.get("probe", {}), "comments_classified": len(classified), "primary_pain_comments": len(primary)}, "results": results, "answers": interpretation, "experiment_07_candidates": results["top_10_sources_for_experiment_07"], "historical_experiment5_orientation_only": {"label": "Directional historical comparison only — discovery strategy and qualification rules changed, so this is not a controlled comparison.", "classification_distribution": historical.get("results", {}).get("classification_distribution")}, "api_and_cost": {"current_spend_before_final_classification_usd": current_spend, "projection": projection, "final_classification_usage": client.usage.to_dict(), "total_experiment6_estimated_spend_usd": round(total_cost, 8), "ceiling_usd": ceiling, "youtube_calls_in_final_continuation": 0}}
    write_json(output_dir / "experiment_06_summary.json", summary)
    snapshot = read_json(output_dir / "classifier_config_snapshot.json"); snapshot["final_pm_gate_interpretation"] = {"recorded_at": utc_now(), "decision": final["pm_decision"], "prompt_or_schema_changed": False, "anchor_rerun": False, "semantics": summary["audit_history"]["final_gate_semantics"]}; write_json(output_dir / "classifier_config_snapshot.json", snapshot)
    log["corrected_stopped_run"] = {"status": "stopped_corrected_anchor_hard_gate_failed", "history_preserved_in": "continuation", "pm_reinterpreted_as": final["pm_decision"]}; log["final_continuation"] = final; log["status"] = "completed"; log["completed_at"] = final["completed_at"]; log["results"] = summary; created = set(log.get("outputs_created", [])); created.update(final["outputs_created"]); log["outputs_created"] = sorted(created); log["outputs_not_created_due_to_anchor_stop"] = []; write_json(log_path, log)
    return log
