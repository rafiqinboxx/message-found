from __future__ import annotations

import csv
import hashlib
import json
import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from .environment import load_env_file, require_credentials
from .experiment3_pipeline import stable_evidence_id
from .experiment3_youtube import Experiment3YouTubeClient
from .experiment4_openai import (
    CLASSIFIER_INSTRUCTIONS,
    CLASSIFIER_SCHEMA,
    OpenAIResponsesClassifier,
)
from .experiment4_selection import CONTENT_TYPES, select_probe_videos
from .output import write_csv, write_json


COMPARISON_AI_COLUMNS = [
    "ai_personal_experience_present", "ai_useful_for_analysis", "ai_contains_question",
    "ai_reason_short", "personal_label_agreement", "disagreement_type",
    "experience_bearing_question", "terse_or_broken_language_signal",
    "hinglish_or_romanised_hindi_signal", "indic_script_signal", "possible_over_inference",
]

REVIEW_CASE_COLUMNS = [
    "review_priority", "review_reasons", "evidence_id", "comment_text", "video_id", "video_url",
    "video_title", "video_channel", "lived_experience_relevant", "concrete_or_specific",
    "language_usable", "notes", *COMPARISON_AI_COLUMNS,
]

PROBE_SELECTED_COLUMNS = [
    "probe_selection_rank", "probe_content_type", "probe_primary_origin", "included_from_experiment3",
    "probe_selection_fallback", "probe_selection_reason", "experiment2b_rank", "video_id", "video_url",
    "title", "channel_id", "channel_title", "published_date", "duration_minutes", "view_count",
    "comment_count", "subscriber_count", "channel_country", "india_signal_level", "india_signals",
    "content_format_labels", "family_ids", "family_names", "query_groups", "relevance_rule",
    "relevance_reason", "rank_score", "why_ranked",
]

PROBE_COMMENT_COLUMNS = [
    "evidence_id", "comment_id", "thread_id", "comment_text", "comment_text_source_field",
    "video_id", "video_url", "video_title", "video_channel", "comment_published_at",
    "comment_updated_at", "like_count", "is_top_level", "parent_comment_id",
    "thread_total_reply_count", "api_order", "retrieval_page", "position_in_page",
    "retrieval_order_within_video", "retrieval_timestamp", "probe_content_type",
    "ai_personal_experience_present", "ai_useful_for_analysis", "ai_contains_question",
    "ai_reason_short", "experience_bearing_question", "useful_experience_bearing_question",
    "classification_source",
]

RICHNESS_COLUMNS = [
    "probe_selection_rank", "video_id", "video_url", "title", "channel_id", "channel_title",
    "probe_content_type", "included_from_experiment3", "comments_retrieved",
    "personal_experience_count", "personal_experience_rate", "useful_for_analysis_count",
    "useful_for_analysis_rate", "question_count", "experience_bearing_question_count",
    "useful_experience_bearing_question_count", "useful_comment_evidence_ids",
    "experience_question_evidence_ids", "specific_comments_making_promising",
]

ROMANISED_HINDI = re.compile(
    r"(?i)\b(?:mera|meri|mere|mujhe|maine|main|hum|hamara|kya|kaise|kyu|kyun|nahi|nahin|"
    r"hai|hain|hoon|karna|karo|karu|raha|rahi|wala|wali|bhai|didi|aap|apka|apki)\b"
)
QUESTION_WORDS = re.compile(r"(?i)\b(?:how|what|why|when|where|which|can|could|should|would|is|are|do|does|did|kya|kaise|kyu|kyun)\b")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _read_json(path: Path) -> Dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _read_csv(path: Path) -> List[Dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _headers(path: Path) -> List[str]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle).fieldnames or [])


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _yes(value: Any) -> bool:
    return str(value).strip().casefold() == "yes"


def _indic_script(text: str) -> bool:
    return any(
        "DEVANAGARI" in unicodedata.name(character, "")
        or "TAMIL" in unicodedata.name(character, "")
        or "TELUGU" in unicodedata.name(character, "")
        or "BENGALI" in unicodedata.name(character, "")
        or "GUJARATI" in unicodedata.name(character, "")
        or "GURMUKHI" in unicodedata.name(character, "")
        or "KANNADA" in unicodedata.name(character, "")
        or "MALAYALAM" in unicodedata.name(character, "")
        for character in text
    )


def _signals(row: Mapping[str, Any], ai: Mapping[str, Any]) -> Dict[str, Any]:
    text = str(row.get("comment_text", ""))
    word_count = len(re.findall(r"\w+", text, flags=re.UNICODE))
    human = str(row.get("lived_experience_relevant", "")).strip()
    personal = str(ai["personal_experience_present"])
    useful = str(ai["useful_for_analysis"])
    contains_question = bool(ai["contains_question"])
    terse = word_count <= 10 or str(row.get("language_usable", "")).strip() == "No"
    return {
        "personal_label_agreement": human == personal,
        "disagreement_type": "agreement" if human == personal else ("human_yes_ai_no" if human == "Yes" else "human_no_ai_yes"),
        "experience_bearing_question": personal == "Yes" and contains_question,
        "terse_or_broken_language_signal": terse,
        "hinglish_or_romanised_hindi_signal": bool(ROMANISED_HINDI.search(text)),
        "indic_script_signal": _indic_script(text),
        "possible_over_inference": human == "No" and personal == "Yes",
        "ai_personal_experience_present": personal,
        "ai_useful_for_analysis": useful,
        "ai_contains_question": contains_question,
        "ai_reason_short": str(ai["reason_short"]),
    }


def calibration_metrics(rows: Sequence[Mapping[str, Any]], gate_config: Mapping[str, Any]) -> Dict[str, Any]:
    total = len(rows)
    tp = sum(_yes(r["lived_experience_relevant"]) and _yes(r["ai_personal_experience_present"]) for r in rows)
    fn = sum(_yes(r["lived_experience_relevant"]) and not _yes(r["ai_personal_experience_present"]) for r in rows)
    fp = sum(not _yes(r["lived_experience_relevant"]) and _yes(r["ai_personal_experience_present"]) for r in rows)
    tn = total - tp - fn - fp
    agreement = (tp + tn) / total if total else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    precision = tp / (tp + fp) if tp + fp else 0.0
    fp_rate = fp / (fp + tn) if fp + tn else 0.0
    invalid_dependency = sum(
        r["ai_personal_experience_present"] == "No" and r["ai_useful_for_analysis"] != "Not evaluated"
        for r in rows
    )
    subsets: Dict[str, Any] = {}
    for name, field in (
        ("experience_bearing_questions", "experience_bearing_question"),
        ("terse_or_broken_language", "terse_or_broken_language_signal"),
        ("hinglish_or_romanised_hindi", "hinglish_or_romanised_hindi_signal"),
        ("indic_script", "indic_script_signal"),
        ("possible_over_inference", "possible_over_inference"),
    ):
        subset = [r for r in rows if bool(r[field])]
        subsets[name] = {
            "count": len(subset),
            "agreement_count": sum(bool(r["personal_label_agreement"]) for r in subset),
            "agreement_rate": (sum(bool(r["personal_label_agreement"]) for r in subset) / len(subset)) if subset else None,
        }
    checks = {
        "personal_agreement": agreement >= float(gate_config["minimum_personal_agreement"]),
        "human_yes_recall": recall >= float(gate_config["minimum_human_yes_recall"]),
        "human_no_ai_yes_rate": fp_rate <= float(gate_config["maximum_human_no_ai_yes_rate"]),
        "useful_dependency": invalid_dependency <= int(gate_config["maximum_invalid_useful_dependency_count"]),
    }
    return {
        "rows_evaluated": total,
        "human_yes": tp + fn,
        "human_no": tn + fp,
        "agreement_count": tp + tn,
        "agreement_rate": agreement,
        "human_yes_ai_no": fn,
        "human_no_ai_yes": fp,
        "true_positive": tp,
        "true_negative": tn,
        "human_yes_recall": recall,
        "ai_yes_precision_against_human": precision,
        "human_no_ai_yes_rate": fp_rate,
        "invalid_useful_dependency_count": invalid_dependency,
        "subset_inspection": subsets,
        "gate_checks": checks,
        "gate_passed": all(checks.values()),
    }


def _review_cases(rows: Sequence[Mapping[str, Any]], limit: int) -> List[Dict[str, Any]]:
    cases: List[Dict[str, Any]] = []
    for row in rows:
        reasons: List[str] = []
        if bool(row["experience_bearing_question"]):
            reasons.append("experience_bearing_question")
        if bool(row["terse_or_broken_language_signal"]):
            reasons.append("terse_or_broken_language")
        if bool(row["hinglish_or_romanised_hindi_signal"]):
            reasons.append("hinglish_or_romanised_hindi")
        if bool(row["indic_script_signal"]):
            reasons.append("indic_script")
        if row["lived_experience_relevant"] == "Yes" and row["ai_useful_for_analysis"] == "No":
            reasons.append("human_personal_yes_ai_useful_no")
        supporting_no = sum(row.get(field, "") == "No" for field in ("concrete_or_specific", "language_usable"))
        if row["ai_useful_for_analysis"] == "Yes" and supporting_no >= 1:
            reasons.append("ai_useful_yes_old_supporting_qc_no")
        if bool(row["possible_over_inference"]):
            reasons.append("possible_over_inference")
        if not reasons:
            continue
        priority = (
            6 * ("possible_over_inference" in reasons)
            + 5 * ("human_personal_yes_ai_useful_no" in reasons)
            + 4 * ("experience_bearing_question" in reasons)
            + 3 * ("hinglish_or_romanised_hindi" in reasons or "indic_script" in reasons)
            + 2 * ("ai_useful_yes_old_supporting_qc_no" in reasons)
            + 1 * ("terse_or_broken_language" in reasons)
        )
        output = dict(row)
        output["review_priority"] = priority
        output["review_reasons"] = " | ".join(reasons)
        cases.append(output)
    cases.sort(key=lambda row: (-int(row["review_priority"]), int(row.get("sample_order") or 0), str(row["evidence_id"])))
    return cases[:limit]


def _classifier_snapshot(config: Mapping[str, Any], qc_path: Path, completed_count: int) -> Dict[str, Any]:
    classifier = config["classifier"]
    return {
        "experiment_id": config["experiment_id"],
        "created_at": utc_now(),
        "source_qc_file": str(qc_path),
        "source_qc_sha256": _sha256(qc_path),
        "completed_human_rows": completed_count,
        "model": classifier["model"],
        "reasoning_effort": classifier["reasoning_effort"],
        "text_verbosity": classifier["text_verbosity"],
        "batch_size": classifier["batch_size"],
        "responses_api_endpoint": "https://api.openai.com/v1/responses",
        "store": False,
        "instructions": CLASSIFIER_INSTRUCTIONS,
        "structured_output_schema": CLASSIFIER_SCHEMA,
        "pricing_per_million_tokens_usd": classifier["pricing_per_million_tokens_usd"],
        "pricing_source": classifier["pricing_source"],
        "structured_output_source": classifier["structured_output_source"],
        "spend_limit_usd": classifier["spend_limit_usd"],
        "determinism_controls": [
            "fixed model identifier", "reasoning effort none", "strict JSON schema",
            "fixed instructions", "fixed source-file hash", "fixed batch size and row order",
        ],
    }


def run_part_a(config_path: Path, env_path: Path = Path(".env")) -> Dict[str, Any]:
    config = _read_json(config_path)
    qc_path = Path(config["human_qc_file"])
    output_dir = Path(config["output_directory"])
    if not qc_path.is_file():
        raise FileNotFoundError(f"Missing human QC input: {qc_path}")
    rows = _read_csv(qc_path)
    required = {"evidence_id", "comment_text", "lived_experience_relevant", "concrete_or_specific", "language_usable"}
    missing = required - set(_headers(qc_path))
    if missing:
        raise ValueError(f"Human QC input missing columns: {', '.join(sorted(missing))}")
    completed = [dict(row) for row in rows if str(row.get("lived_experience_relevant", "")).strip()]
    invalid_labels = sorted({str(row["lived_experience_relevant"]).strip() for row in completed} - {"Yes", "No"})
    if invalid_labels:
        raise ValueError(f"Unsupported completed human labels: {', '.join(invalid_labels)}")
    if not completed:
        raise ValueError("Human QC input contains no completed lived_experience_relevant rows")
    load_env_file(env_path)
    credentials = require_credentials(["OPENAI_API_KEY", "YOUTUBE_API_KEY"])
    output_dir.mkdir(parents=True, exist_ok=True)
    snapshot = _classifier_snapshot(config, qc_path, len(completed))
    write_json(output_dir / "classifier_config_snapshot.json", snapshot)
    classifier = OpenAIResponsesClassifier(credentials["OPENAI_API_KEY"], config["classifier"])
    started_at = utc_now()
    try:
        ai_rows = classifier.classify([
            {"item_id": str(row["evidence_id"]), "comment_text": str(row["comment_text"])}
            for row in completed
        ])
        by_id = {str(row["item_id"]): row for row in ai_rows}
        comparison: List[Dict[str, Any]] = []
        for source in completed:
            output = dict(source)
            output.update(_signals(source, by_id[str(source["evidence_id"])]))
            comparison.append(output)
        metrics = calibration_metrics(comparison, config["calibration_gate"])
        review_cases = _review_cases(comparison, int(config["pm_review_case_limit"]))
        comparison_columns = _headers(qc_path) + COMPARISON_AI_COLUMNS
        write_csv(output_dir / "ai_human_comparison.csv", comparison, comparison_columns)
        write_csv(output_dir / "ai_human_review_cases.csv", review_cases, REVIEW_CASE_COLUMNS)
        status = "part_a_completed_gate_passed" if metrics["gate_passed"] else "part_a_completed_gate_failed"
        run_log = {
            "experiment_id": config["experiment_id"],
            "status": status,
            "part_a_started_at": started_at,
            "part_a_completed_at": utc_now(),
            "human_qc": {
                "source_file": str(qc_path), "source_sha256": _sha256(qc_path),
                "source_rows": len(rows), "completed_rows_evaluated": len(completed),
            },
            "classifier": {
                "requested_model": config["classifier"]["model"],
                "reasoning_effort": config["classifier"]["reasoning_effort"],
                "responses_api": True, "structured_output": True,
                "batch_size": config["classifier"]["batch_size"],
                "usage": classifier.usage.to_dict(),
            },
            "calibration": metrics,
            "pm_review_cases": len(review_cases),
            "part_b_started": False,
            "youtube_api_requests": 0,
            "methodological_deviations": [],
            "outputs": [
                str(output_dir / "ai_human_comparison.csv"),
                str(output_dir / "ai_human_review_cases.csv"),
                str(output_dir / "classifier_config_snapshot.json"),
                str(output_dir / "run_log.json"),
            ],
        }
        write_json(output_dir / "run_log.json", run_log)
        return run_log
    except Exception as exc:
        run_log = {
            "experiment_id": config["experiment_id"], "status": "part_a_failed",
            "part_a_started_at": started_at, "failed_at": utc_now(),
            "failure_type": type(exc).__name__, "failure_message": str(exc),
            "classifier": {"requested_model": config["classifier"]["model"], "usage": classifier.usage.to_dict()},
            "part_b_started": False, "youtube_api_requests": 0,
            "outputs": [str(output_dir / "classifier_config_snapshot.json"), str(output_dir / "run_log.json")],
        }
        write_json(output_dir / "run_log.json", run_log)
        raise


def _part_b_cost_estimate(part_a_usage: Mapping[str, Any], part_a_rows: int, expected_comments: int) -> Dict[str, Any]:
    factor = expected_comments / max(1, part_a_rows)
    estimated = float(part_a_usage.get("estimated_cost_usd", 0.0)) * factor
    return {
        "basis": "Part A measured token cost per classified comment scaled to the maximum planned probe corpus; conservative because repeated instructions may receive prompt-cache discounts.",
        "expected_probe_comments": expected_comments,
        "estimated_additional_openai_cost_usd": round(estimated, 8),
        "projected_total_experiment4_cost_usd": round(float(part_a_usage.get("estimated_cost_usd", 0.0)) + estimated, 8),
    }


def _probe_evidence_id(comment_id: str, e3_map: Mapping[str, str]) -> str:
    if comment_id in e3_map:
        return e3_map[comment_id]
    return "E4P-" + hashlib.sha256(comment_id.encode("utf-8")).hexdigest()[:20].upper()


def _content_type_summary(richness: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    summary: Dict[str, Any] = {}
    for content_type in CONTENT_TYPES:
        rows = [row for row in richness if row["probe_content_type"] == content_type]
        rates = [float(row["useful_for_analysis_rate"]) for row in rows]
        summary[content_type] = {
            "video_count": len(rows),
            "total_comments": sum(int(row["comments_retrieved"]) for row in rows),
            "total_useful_comments": sum(int(row["useful_for_analysis_count"]) for row in rows),
            "median_useful_rate": statistics.median(rates) if rates else None,
            "mean_useful_rate": statistics.mean(rates) if rates else None,
        }
    return summary


def run_part_b(config_path: Path, env_path: Path = Path(".env")) -> Dict[str, Any]:
    config = _read_json(config_path)
    output_dir = Path(config["output_directory"])
    run_log_path = output_dir / "run_log.json"
    if not run_log_path.is_file():
        raise ValueError("Part A run log is missing")
    run_log = _read_json(run_log_path)
    if run_log.get("status") != "part_a_completed_gate_passed":
        raise ValueError("Part B is blocked because Part A did not complete with a passing calibration gate")
    comparison = _read_csv(output_dir / "ai_human_comparison.csv")
    source_rows = _read_csv(Path(config["source_candidates"]))
    e3_selected = _read_csv(Path(config["experiment3_selected_videos"]))
    e3_raw = _read_csv(Path(config["experiment3_raw_comments"]))
    load_env_file(env_path)
    credentials = require_credentials(["OPENAI_API_KEY", "YOUTUBE_API_KEY"])
    probe_config = config["probe"]
    selected = select_probe_videos(source_rows, e3_selected, probe_config)
    write_csv(output_dir / "probe_selected_videos.csv", selected, PROBE_SELECTED_COLUMNS)

    maximum_comments = int(probe_config["video_count"]) * int(probe_config["maximum_top_level_comments_per_video"])
    part_a_usage = run_log["classifier"]["usage"]
    pre_probe_estimate = _part_b_cost_estimate(part_a_usage, len(comparison), maximum_comments)
    run_log["part_b_pre_probe_cost_estimate"] = pre_probe_estimate
    run_log["part_b_started"] = False
    write_json(run_log_path, run_log)
    if pre_probe_estimate["projected_total_experiment4_cost_usd"] > float(config["classifier"]["spend_limit_usd"]):
        run_log["status"] = "stopped_before_part_b_cost_projection"
        write_json(run_log_path, run_log)
        return run_log

    client = Experiment3YouTubeClient(
        api_key=credentials["YOUTUBE_API_KEY"], order=str(probe_config["api_order"]),
        text_format=str(probe_config["text_format"]),
        page_size=int(probe_config["maximum_top_level_comments_per_video"]),
        maximum_per_video=int(probe_config["maximum_top_level_comments_per_video"]),
        timeout_seconds=int(probe_config["request_timeout_seconds"]),
        maximum_retries=int(probe_config["maximum_retries"]),
    )
    run_log["part_b_started"] = True
    run_log["part_b_started_at"] = utc_now()
    raw_comments: List[Dict[str, Any]] = []
    per_video_retrieval: List[Dict[str, Any]] = []
    selected_by_id = {str(row["video_id"]): row for row in selected}
    e3_evidence_by_comment_id = {str(row["comment_id"]): str(row["evidence_id"]) for row in e3_raw}
    for video in selected:
        comments, metrics = client.collect_video_comments(video)
        for comment in comments:
            comment_id = str(comment["comment_id"])
            comment["evidence_id"] = _probe_evidence_id(comment_id, e3_evidence_by_comment_id)
            comment["probe_content_type"] = video["probe_content_type"]
        raw_comments.extend(comments)
        per_video_retrieval.append(metrics)
    if len({str(row["evidence_id"]) for row in raw_comments}) != len(raw_comments):
        raise ValueError("Duplicate probe evidence IDs detected")

    refined_estimate = _part_b_cost_estimate(part_a_usage, len(comparison), len(raw_comments))
    run_log["part_b_post_retrieval_cost_estimate"] = refined_estimate
    run_log["youtube"] = {
        "resource": "YouTube Data API v3 commentThreads.list", "top_level_only": True,
        "replies_retrieved": False, "order": probe_config["api_order"],
        "ordering_caveat": "API order=relevance is a documented API ordering and is not claimed to reproduce the YouTube website's Top comments ranking.",
        "maximum_per_video": probe_config["maximum_top_level_comments_per_video"],
        "deep_pagination": False, "request_count": client.request_count, "retry_count": client.retry_count,
        "errors": client.failures, "quota_issues": client.quota_issues,
        "per_video": per_video_retrieval,
    }
    write_json(run_log_path, run_log)
    if refined_estimate["projected_total_experiment4_cost_usd"] > float(config["classifier"]["spend_limit_usd"]):
        run_log["status"] = "stopped_after_probe_before_model_calls_cost_projection"
        write_json(run_log_path, run_log)
        return run_log

    comparison_by_id = {str(row["evidence_id"]): row for row in comparison}
    to_classify: List[Dict[str, str]] = []
    classifications: Dict[str, Dict[str, Any]] = {}
    for row in raw_comments:
        evidence_id = str(row["evidence_id"])
        prior = comparison_by_id.get(evidence_id)
        if prior is not None and str(prior["comment_text"]) == str(row["comment_text"]):
            classifications[evidence_id] = {
                "personal_experience_present": prior["ai_personal_experience_present"],
                "useful_for_analysis": prior["ai_useful_for_analysis"],
                "contains_question": str(prior["ai_contains_question"]).casefold() == "true",
                "reason_short": prior["ai_reason_short"],
                "classification_source": "reused_part_a_same_evidence_and_text",
            }
        else:
            to_classify.append({"item_id": evidence_id, "comment_text": str(row["comment_text"])})
    classifier = OpenAIResponsesClassifier(credentials["OPENAI_API_KEY"], config["classifier"], initial_usage=part_a_usage)
    new_ai = classifier.classify(to_classify)
    for row in new_ai:
        classifications[str(row["item_id"])] = {
            **row, "classification_source": "part_b_responses_api",
        }
    probe_comments: List[Dict[str, Any]] = []
    for source in raw_comments:
        row = dict(source)
        ai = classifications[str(row["evidence_id"])]
        personal = str(ai["personal_experience_present"])
        useful = str(ai["useful_for_analysis"])
        contains_question = bool(ai["contains_question"])
        row.update({
            "ai_personal_experience_present": personal,
            "ai_useful_for_analysis": useful,
            "ai_contains_question": contains_question,
            "ai_reason_short": str(ai["reason_short"]),
            "experience_bearing_question": personal == "Yes" and contains_question,
            "useful_experience_bearing_question": useful == "Yes" and contains_question,
            "classification_source": ai["classification_source"],
        })
        probe_comments.append(row)
    write_csv(output_dir / "probe_comments.csv", probe_comments, PROBE_COMMENT_COLUMNS)

    comments_by_video: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in probe_comments:
        comments_by_video[str(row["video_id"])].append(row)
    richness: List[Dict[str, Any]] = []
    for video in selected:
        video_id = str(video["video_id"])
        rows = comments_by_video.get(video_id, [])
        count = len(rows)
        personal_rows = [row for row in rows if row["ai_personal_experience_present"] == "Yes"]
        useful_rows = [row for row in rows if row["ai_useful_for_analysis"] == "Yes"]
        question_rows = [row for row in rows if bool(row["ai_contains_question"])]
        experience_questions = [row for row in rows if bool(row["experience_bearing_question"])]
        useful_questions = [row for row in rows if bool(row["useful_experience_bearing_question"])]
        useful_ids = [str(row["evidence_id"]) for row in useful_rows]
        question_ids = [str(row["evidence_id"]) for row in experience_questions]
        richness.append({
            **{column: video.get(column, "") for column in RICHNESS_COLUMNS},
            "comments_retrieved": count,
            "personal_experience_count": len(personal_rows),
            "personal_experience_rate": len(personal_rows) / count if count else 0.0,
            "useful_for_analysis_count": len(useful_rows),
            "useful_for_analysis_rate": len(useful_rows) / count if count else 0.0,
            "question_count": len(question_rows),
            "experience_bearing_question_count": len(experience_questions),
            "useful_experience_bearing_question_count": len(useful_questions),
            "useful_comment_evidence_ids": " | ".join(useful_ids),
            "experience_question_evidence_ids": " | ".join(question_ids),
            "specific_comments_making_promising": " | ".join(useful_ids[:8]),
        })
    write_csv(output_dir / "video_richness_results.csv", richness, RICHNESS_COLUMNS)

    useful_counts = [int(row["useful_for_analysis_count"]) for row in richness]
    useful_rates = [float(row["useful_for_analysis_rate"]) for row in richness]
    distribution = {
        "0": sum(value == 0 for value in useful_counts),
        "1_plus": sum(value >= 1 for value in useful_counts),
        "2_plus": sum(value >= 2 for value in useful_counts),
        "3_plus": sum(value >= 3 for value in useful_counts),
        "5_plus": sum(value >= 5 for value in useful_counts),
        "8_plus": sum(value >= 8 for value in useful_counts),
    }
    content_summary = _content_type_summary(richness)
    run_log.update({
        "status": "completed", "completed_at": utc_now(),
        "youtube_api_requests": client.request_count,
        "probe_selection": {
            "videos_selected": len(selected),
            "experiment3_videos_included": sum(str(row["included_from_experiment3"]).casefold() == "true" for row in selected),
            "unique_channels": len({str(row["channel_id"]) for row in selected}),
            "content_type_counts": dict(Counter(str(row["probe_content_type"]) for row in selected)),
            "maximum_videos_per_channel": max(Counter(str(row["channel_id"]) for row in selected).values()),
        },
        "probe_comments": {
            "total_retrieved": len(probe_comments),
            "newly_classified": len(to_classify),
            "part_a_classifications_reused": len(probe_comments) - len(to_classify),
            "personal_experience_count": sum(row["ai_personal_experience_present"] == "Yes" for row in probe_comments),
            "useful_for_analysis_count": sum(row["ai_useful_for_analysis"] == "Yes" for row in probe_comments),
            "question_count": sum(bool(row["ai_contains_question"]) for row in probe_comments),
            "experience_bearing_question_count": sum(bool(row["experience_bearing_question"]) for row in probe_comments),
            "useful_experience_bearing_question_count": sum(bool(row["useful_experience_bearing_question"]) for row in probe_comments),
        },
        "classifier": {
            **run_log["classifier"],
            "usage": classifier.usage.to_dict(),
            "part_b_new_model_calls": classifier.usage.model_calls - int(part_a_usage.get("model_calls", 0)),
        },
        "video_richness": {
            "median_useful_comment_count": statistics.median(useful_counts) if useful_counts else 0,
            "median_useful_rate": statistics.median(useful_rates) if useful_rates else 0,
            "distribution_by_useful_comments_per_20": distribution,
            "content_type_summary": content_summary,
        },
        "methodological_deviations": [
            *list(run_log.get("methodological_deviations", [])),
            "gpt-5.6-luna currently exposes only the alias as its listed snapshot identifier; the exact returned model identifiers are recorded in usage.",
        ],
        "outputs": [
            str(output_dir / name) for name in (
                "ai_human_comparison.csv", "ai_human_review_cases.csv", "probe_selected_videos.csv",
                "probe_comments.csv", "video_richness_results.csv", "classifier_config_snapshot.json", "run_log.json",
            )
        ],
    })
    write_json(run_log_path, run_log)
    return run_log
