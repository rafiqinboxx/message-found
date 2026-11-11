from __future__ import annotations

import csv
import hashlib
import json
import math
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from .environment import load_env_file, require_credentials
from .experiment4_openai import estimate_cost
from .experiment6_openai import (
    EVALUATION_INSTRUCTIONS, EVALUATION_SCHEMA, PAIN_SIGNAL_TYPES,
    QUALIFICATION_INSTRUCTIONS, QUALIFICATION_SCHEMA, Experiment6StructuredClient,
)
from .experiment6_pipeline import (
    CLASSIFIED_COLUMNS, RAW_COMMENT_COLUMNS, VIDEO_RESULT_COLUMNS,
    analyze, api_config, read_csv, read_json, sha256, utc_now,
)
from .output import write_csv, write_json


CANONICAL_FIXED_LITERALS = [
    ("A1", "I eat very less but still weight is same what to do", ""),
    ("A2", "Ghar ka khana khati hu phir bhi weight kam nahi hota", ""),
    ("A3", "Agar main kuch nahi khaun toh mujhe raat ko neend nahi aati", "video explicitly about fasting/liquid dieting for weight loss"),
    ("A4", "Hostel mess food is bad and I can't afford outside food every day. It is difficult to maintain diet or exercise", "weight-loss video"),
    ("A5", "I tried every diet and every time normal life starts again the weight comes back", ""),
    ("A6", "I lost 15 kg through walking and diet", ""),
    ("A7", "I eat a lot but my weight does not increase", ""),
    ("A8", "Great video sir", ""),
    ("A9", "Best diet for weight loss?", ""),
    ("A10", "I don't even feel like going outside or getting ready anymore", "video specifically discussing emotional effects of being called fat / obesity"),
]


class AnchorLiteralMismatch(RuntimeError):
    pass


def _write_log(path: Path, payload: Mapping[str, Any]) -> None:
    write_json(path, dict(payload))


def _runtime_anchors(anchor_config: Mapping[str, Any]) -> List[Dict[str, Any]]:
    return [dict(row) for row in anchor_config.get("anchors", [])]


def assert_fixed_anchor_literals(anchors: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    expected = [{"anchor_id": aid, "comment_text": text, "video_title": title} for aid, text, title in CANONICAL_FIXED_LITERALS]
    actual = [{"anchor_id": str(row.get("anchor_id", "")), "comment_text": str(row.get("comment_text", "")), "video_title": str(row.get("video_title", ""))} for row in anchors]
    mismatches: List[Dict[str, Any]] = []
    if len(actual) != len(expected):
        mismatches.append({"field": "anchor_count", "expected": len(expected), "actual": len(actual)})
    for index in range(max(len(expected), len(actual))):
        exp = expected[index] if index < len(expected) else None
        got = actual[index] if index < len(actual) else None
        if exp == got:
            continue
        if exp is None or got is None:
            mismatches.append({"index": index, "expected": exp, "actual": got})
            continue
        for field in ("anchor_id", "comment_text", "video_title"):
            if exp[field] != got[field]:
                mismatches.append({"index": index, "anchor_id": exp["anchor_id"], "field": field, "expected": exp[field], "actual": got[field]})
    result = {"checked_at": utc_now(), "passed": not mismatches, "comparison": "byte-for-byte Python string equality", "canonical_anchor_count": len(expected), "runtime_anchor_count": len(actual), "mismatches": mismatches}
    if mismatches:
        raise AnchorLiteralMismatch(json.dumps(result, ensure_ascii=False))
    return result


def _anchor_items(config: Mapping[str, Any], anchors: Sequence[Mapping[str, Any]]) -> List[Dict[str, str]]:
    return [{"item_id": str(row["anchor_id"]), "research_objective": str(config["research"]["objective"]), "comment_text": str(row["comment_text"]), "video_title": str(row["video_title"])} for row in anchors]


def evaluate_corrected_gate(anchors: Sequence[Mapping[str, Any]], results: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    by_id = {str(row["item_id"]): dict(row) for row in results}
    cases: List[Dict[str, Any]] = []
    hard_failures: List[str] = []
    warnings: List[Dict[str, Any]] = []
    for anchor in anchors:
        aid = str(anchor["anchor_id"]); actual = by_id[aid]
        expected_relevance = str(anchor["expected_objective_relevance"])
        expected_basis = str(anchor["expected_relevance_basis"])
        expected_class = str(anchor["expected_creative_signal_class"])
        expected_pains = set(anchor["expected_pain_signal_types"])
        actual_pains = set(actual["pain_signal_types"])
        failures: List[str] = []
        notes: List[str] = []
        if actual["objective_relevance"] != expected_relevance:
            failures.append("objective_relevance_mismatch")
        if actual["creative_signal_class"] != expected_class:
            failures.append("creative_signal_class_mismatch")
        if expected_relevance in {"DIFFERENT_PROBLEM", "INSUFFICIENT_EVIDENCE"} and actual["relevance_basis"] != "NOT_APPLICABLE":
            failures.append("critical_nonrelevant_basis_mismatch")
        if expected_relevance == "RELEVANT" and actual["relevance_basis"] != expected_basis:
            warning = {"anchor_id": aid, "type": "relevance_basis_disagreement", "expected": expected_basis, "actual": actual["relevance_basis"]}
            warnings.append(warning); notes.append("relevance_basis_warning")
        if expected_class == "PRIMARY_PAIN_SIGNAL":
            missing = sorted(expected_pains - actual_pains)
            additional = sorted(actual_pains - expected_pains)
            if missing:
                failures.append("missing_expected_pain_types:" + "|".join(missing))
            if additional:
                note = {"anchor_id": aid, "type": "additional_pain_types", "additional": additional}
                warnings.append(note); notes.append("additional_compatible_pain_type_note")
        elif actual_pains:
            failures.append("non_primary_returned_pain_types")
        if failures:
            hard_failures.append(aid)
        cases.append({"anchor_id": aid, "hard_gate_passed": not failures, "hard_failures": failures, "diagnostic_notes": notes,
            "expected": {"objective_relevance": expected_relevance, "relevance_basis": expected_basis, "creative_signal_class": expected_class, "pain_signal_types": sorted(expected_pains)}, "actual": actual})
    return {"completed_at": utc_now(), "passed": not hard_failures, "hard_failure_anchor_ids": hard_failures, "warning_count": len(warnings), "warnings": warnings, "cases": cases,
        "semantics": {"hard_gate_fields": ["objective_relevance", "creative_signal_class"], "nonrelevant_basis_hard_gate": "NOT_APPLICABLE", "relevant_basis_disagreement": "warning_only", "primary_pain_types": "expected_subset_required; additional types noted", "non_primary_pain_types": "must_be_empty"}}


def _existing_spend(log: Mapping[str, Any]) -> float:
    stages = log.get("openai_stages", {})
    return round(sum(float(stage.get("estimated_cost_usd", 0.0)) for stage in stages.values()) + float(log.get("anchor_gate", {}).get("usage", {}).get("estimated_cost_usd", 0.0)), 8)


def _qualification_items(config: Mapping[str, Any], comments: Sequence[Mapping[str, Any]]) -> List[Dict[str, str]]:
    return [{"item_id": str(row["evidence_id"]), "research_objective": str(config["research"]["objective"]), "comment_text": str(row["comment_text"]), "video_title": str(row["video_title"])} for row in comments]


def project_full_cost(client: Experiment6StructuredClient, anchor_items: Sequence[Mapping[str, str]], full_items: Sequence[Mapping[str, str]], existing_spend: float, ceiling: float) -> Dict[str, Any]:
    usage = client.usage
    anchor_payload_chars = len(json.dumps(client._payload(anchor_items), ensure_ascii=False, separators=(",", ":")))
    batch_size = client.batch_size
    projected_input_tokens = 0.0
    for start in range(0, len(full_items), batch_size):
        payload_chars = len(json.dumps(client._payload(full_items[start:start + batch_size]), ensure_ascii=False, separators=(",", ":")))
        projected_input_tokens += usage.input_tokens * payload_chars / max(1, anchor_payload_chars)
    projected_output_tokens = usage.output_tokens * len(full_items) / max(1, len(anchor_items))
    projected_additional = estimate_cost(math.ceil(projected_input_tokens), 0, math.ceil(projected_output_tokens), client.pricing)
    projected_total = existing_spend + usage.estimated_cost_usd + projected_additional
    return {"calculated_at": utc_now(), "basis": "Actual corrected 10-anchor request usage, scaled by exact serialized input-payload size for each planned 25-comment batch; output tokens scaled per classified item; cached tokens conservatively assumed zero.", "existing_experiment6_spend_usd": existing_spend, "corrected_anchor_actual_cost_usd": round(usage.estimated_cost_usd, 8), "comments": len(full_items), "planned_batch_size": batch_size, "planned_batches": math.ceil(len(full_items) / batch_size), "projected_input_tokens": math.ceil(projected_input_tokens), "projected_output_tokens": math.ceil(projected_output_tokens), "projected_additional_comment_qualification_cost_usd": round(projected_additional, 8), "projected_experiment6_total_usd": round(projected_total, 8), "revised_ceiling_usd": ceiling, "passed": projected_total <= ceiling}


def _merge_classifications(comments: Sequence[Mapping[str, Any]], results: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    by_id = {str(row["item_id"]): row for row in results}
    if set(by_id) != {str(row["evidence_id"]) for row in comments}:
        raise ValueError("Comment qualification did not return every evidence ID exactly once")
    return [{**dict(comment), "objective_relevance": by_id[str(comment["evidence_id"])]["objective_relevance"], "relevance_basis": by_id[str(comment["evidence_id"])]["relevance_basis"], "creative_signal_class": by_id[str(comment["evidence_id"])]["creative_signal_class"], "pain_signal_types": " | ".join(by_id[str(comment["evidence_id"])]["pain_signal_types"]), "qualification_reason_short": by_id[str(comment["evidence_id"])]["reason_short"]} for comment in comments]


def _classifier_snapshot(path: Path, config: Mapping[str, Any], anchor_config: Mapping[str, Any], assertion: Mapping[str, Any], gate: Mapping[str, Any], usage: Mapping[str, Any]) -> None:
    previous = read_json(path) if path.is_file() else {}
    previous["corrected_anchor_continuation"] = {"created_at": utc_now(), "implementation_correction_only": True, "classifier_prompt_changed": False, "model": config["openai"]["model"], "reasoning_effort": config["openai"]["reasoning_effort"], "qualification_prompt_exact": QUALIFICATION_INSTRUCTIONS, "qualification_schema": QUALIFICATION_SCHEMA, "fixed_anchor_config": anchor_config, "pre_call_literal_assertion": assertion, "revised_gate_result": gate, "usage": dict(usage)}
    write_json(path, previous)


def _summary(config: Mapping[str, Any], prior_summary: Mapping[str, Any], continuation: Mapping[str, Any], result_summary: Mapping[str, Any], classified_count: int, primary_count: int, total_cost: float) -> Dict[str, Any]:
    return {"experiment_id": "experiment_06", "status": "completed_after_fixed_anchor_continuation", "completed_at": utc_now(),
        "original_stopped_run": {"status": prior_summary.get("status", "stopped_anchor_gate_failed"), "implementation_bug": "Six fixed anchor inputs were paraphrased in the original run.", "history_preserved_in": "run_log.json anchor_gate and classifier_config_snapshot.json first_completed_anchor_run"},
        "continuation": {"new_discovery_performed": False, "youtube_calls": 0, "raw_comment_source": config["resume_raw_comments"], "raw_comments_reused": classified_count, "fixed_anchor_literal_assertion": continuation["fixed_anchor_literal_assertion"], "corrected_anchor_gate": continuation["corrected_anchor_gate"], "revised_gate_semantics": continuation["corrected_anchor_gate"]["semantics"], "cost_projection": continuation["cost_projection"], "continued_to_full_classification": True},
        "discovery": prior_summary.get("discovery", {}), "probe": {**prior_summary.get("probe", {}), "comments_classified": classified_count, "primary_pain_comments": primary_count}, "results": dict(result_summary),
        "historical_experiment5_orientation_only": {"source": config["historical_experiment5_log"], "caveat": "Directional historical comparison only — discovery strategy and qualification rules changed, so this is not a controlled comparison."},
        "api_and_cost": {"openai_total_estimated_cost_usd": round(total_cost, 8), "revised_openai_spend_ceiling_usd": config["openai"]["continuation_total_spend_limit_usd"], "continuation_openai_usage": continuation["openai_usage"], "continuation_youtube_requests": 0},
        "methodological_notes": ["The corrected anchor run was executed once after a byte-for-byte literal assertion.", "Relevant DIRECT versus CONTEXT_SUPPORTED disagreements are diagnostic warnings, not hard failures.", "Expected PRIMARY pain types are required; compatible additional types are retained and noted."]}


def resume_experiment6(config_path: Path, env_path: Path = Path(".env")) -> Dict[str, Any]:
    config = read_json(config_path); output_dir = Path(config["output_directory"]); log_path = output_dir / "run_log.json"
    if not log_path.is_file(): raise FileNotFoundError(f"Missing original Experiment 6 run log: {log_path}")
    log = read_json(log_path)
    if log.get("continuation", {}).get("corrected_anchor_gate", {}).get("completed_at"):
        raise RuntimeError("A corrected Experiment 6 anchor run is already recorded; refusing to rerun")
    original_status = str(log.get("status", "")); original_completed_at = str(log.get("completed_at", "")); prior_summary = read_json(output_dir / "experiment_06_summary.json")
    raw_path = Path(config["resume_raw_comments"]); comments = read_csv(raw_path)
    if len(comments) != 734: raise ValueError(f"Expected 734 existing raw comments, found {len(comments)}")
    if len({row["evidence_id"] for row in comments}) != 734: raise ValueError("Existing raw corpus does not contain 734 unique evidence IDs")
    raw_hash_before = sha256(raw_path)
    anchor_path = Path(config["fixed_anchor_config"]); anchor_config = read_json(anchor_path); anchors = _runtime_anchors(anchor_config)
    continuation: Dict[str, Any] = {"started_at": utc_now(), "original_run_status": original_status, "original_run_completed_at": original_completed_at, "implementation_bug": "Original anchor harness paraphrased six fixed inputs.", "implementation_fix": "Runtime anchor inputs now load from an explicit config and are asserted against canonical PM literals before the API call.", "classifier_prompt_changed": False, "new_discovery_performed": False, "youtube_requests": 0, "raw_comment_source": str(raw_path), "raw_comment_sha256_before": raw_hash_before, "raw_comment_count": len(comments), "corrected_anchor_rerun_count": 0}
    try:
        assertion = assert_fixed_anchor_literals(anchors); continuation["fixed_anchor_literal_assertion"] = assertion
    except AnchorLiteralMismatch as exc:
        continuation["fixed_anchor_literal_assertion"] = json.loads(str(exc)); continuation["status"] = "stopped_literal_mismatch_before_openai"; continuation["completed_at"] = utc_now(); log["continuation"] = continuation; _write_log(log_path, log); return log
    log["continuation"] = continuation; _write_log(log_path, log)
    load_env_file(env_path); api_key = require_credentials(["OPENAI_API_KEY"])["OPENAI_API_KEY"]
    existing_spend = _existing_spend(log); ceiling = float(config["openai"]["continuation_total_spend_limit_usd"]); remaining = ceiling - existing_spend
    client_config = api_config(config, batch_size=int(config["openai"]["qualification_batch_size"]), max_output=int(config["openai"]["qualification_maximum_output_tokens"]), spend_limit=remaining)
    client = Experiment6StructuredClient(api_key, client_config, instructions=QUALIFICATION_INSTRUCTIONS, schema=QUALIFICATION_SCHEMA, schema_name="experiment6_comment_qualification", input_key="comments", input_fields=["item_id", "research_objective", "comment_text", "video_title"])
    anchor_items = _anchor_items(config, anchors); anchor_results = client.request_items(anchor_items); continuation["corrected_anchor_rerun_count"] = 1
    gate = evaluate_corrected_gate(anchors, anchor_results); gate["usage"] = client.usage.to_dict(); continuation["corrected_anchor_gate"] = gate
    _classifier_snapshot(output_dir / "classifier_config_snapshot.json", config, anchor_config, assertion, gate, client.usage.to_dict())
    log["continuation"] = continuation; _write_log(log_path, log)
    if not gate["passed"]:
        continuation["status"] = "stopped_corrected_anchor_hard_gate_failed"; continuation["continued_to_full_classification"] = False; continuation["completed_at"] = utc_now(); log["continuation"] = continuation; log["status"] = "stopped_corrected_anchor_hard_gate_failed"; _write_log(log_path, log); return log
    full_items = _qualification_items(config, comments); projection = project_full_cost(client, anchor_items, full_items, existing_spend, ceiling); continuation["cost_projection"] = projection
    log["continuation"] = continuation; _write_log(log_path, log)
    if not projection["passed"]:
        continuation["status"] = "stopped_projected_cost_exceeds_revised_ceiling"; continuation["continued_to_full_classification"] = False; continuation["completed_at"] = utc_now(); log["continuation"] = continuation; log["status"] = continuation["status"]; _write_log(log_path, log); return log
    results = client.classify(full_items); classified = _merge_classifications(comments, results)
    primary = [row for row in classified if row["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"]
    selected = read_csv(output_dir / "selected_probe_videos.csv"); video_results, result_summary = analyze(classified, selected)
    write_csv(output_dir / "probe_comments_classified.csv", classified, CLASSIFIED_COLUMNS)
    write_csv(output_dir / "primary_pain_comments.csv", primary, CLASSIFIED_COLUMNS)
    write_csv(output_dir / "video_probe_yield_results.csv", video_results, VIDEO_RESULT_COLUMNS)
    total_cost = existing_spend + float(client.usage.estimated_cost_usd)
    if total_cost > ceiling: raise RuntimeError("Actual Experiment 6 OpenAI spend exceeded the revised $1.80 ceiling")
    continuation.update({"status": "completed", "continued_to_full_classification": True, "completed_at": utc_now(), "openai_usage": client.usage.to_dict(), "existing_spend_before_continuation_usd": existing_spend, "total_experiment6_estimated_spend_usd": round(total_cost, 8), "raw_comment_sha256_after": sha256(raw_path), "outputs_created": [str(output_dir / name) for name in ["probe_comments_classified.csv", "primary_pain_comments.csv", "video_probe_yield_results.csv"]], "results": result_summary})
    summary = _summary(config, prior_summary, continuation, result_summary, len(classified), len(primary), total_cost); write_json(output_dir / "experiment_06_summary.json", summary)
    log["original_stopped_run"] = {"status": original_status, "completed_at": original_completed_at, "anchor_gate_field_preserved": "anchor_gate", "methodological_deviations_preserved": deepcopy(log.get("methodological_deviations", []))}
    log["status"] = "completed_after_fixed_anchor_continuation"; log["openai_spend_ceiling_usd"] = ceiling; log["continuation"] = continuation; log["completed_at"] = utc_now(); log["results"] = summary
    created = set(log.get("outputs_created", [])); created.update(continuation["outputs_created"]); created.update([str(output_dir / "experiment_06_summary.json"), str(log_path)]); log["outputs_created"] = sorted(created); log["outputs_not_created_due_to_anchor_stop"] = []
    _write_log(log_path, log); return log
