from __future__ import annotations

import csv
import hashlib
import json
import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from .environment import load_env_file, require_credentials
from .experiment4b_classifier import CLASSIFIER_V2_INSTRUCTIONS, CLASSIFIER_V2_SCHEMA, Experiment4BTerraClassifier
from .output import write_csv, write_json


ANCHORS: List[Tuple[str, str, str]] = [
    ("No doctor. I do hysterectomy. No weight loss.", "Yes", "Yes"),
    ("I eat home food but still my weight is not reducing what should I do", "Yes", "Yes"),
    ("Eating less but weight not moving", "Yes", "Yes"),
    ("I have hernia so cannot exercise, belly fat 100 cm, how lose weight", "Yes", "Yes"),
    ("Age 39 weight 84 height 5.6 how lose", "Yes", "No"),
    ("I am 40 years old and 83 kg", "Yes", "No"),
    ("I want to lose 10 kg", "Yes", "No"),
    ("I lost 20 kg", "Yes", "No"),
    ("101 kg to 78 with salad, roti, walking and exercise", "Yes", "Yes"),
    ("I got my period after 10 months", "No", "Not evaluated"),
    ("I did yoga for three days and my periods came back", "No", "Not evaluated"),
    ("I removed my gallbladder what should I eat", "No", "Not evaluated"),
    ("I am underweight BMI 14 please make weight gain video", "No", "Not evaluated"),
    ("Best diet for weight loss?", "No", "Not evaluated"),
    ("Great podcast sir", "No", "Not evaluated"),
]

V2_COLUMNS = [
    "terra_personal_experience_present", "terra_useful_for_analysis", "terra_contains_question",
    "terra_reason_short", "personal_changed_from_luna", "useful_changed_from_luna",
    "experience_bearing_question_v2", "useful_experience_bearing_question_v2",
]

RICHNESS_V2_COLUMNS = [
    "video_id", "video_url", "video_title", "video_channel", "probe_content_type",
    "comments_retrieved", "luna_personal_count", "terra_personal_count", "personal_count_delta",
    "luna_useful_count", "terra_useful_count", "useful_count_delta", "luna_useful_rate",
    "terra_useful_rate", "useful_rate_delta", "luna_experience_question_count",
    "terra_experience_question_count", "luna_useful_experience_question_count",
    "terra_useful_experience_question_count", "terra_useful_evidence_ids",
    "substantial_richness_change", "substantial_change_reason",
]

ROMANISED_HINDI = re.compile(
    r"(?i)\b(?:mera|meri|mere|mujhe|muje|maine|main|hum|hamara|kya|kaise|kyu|kyun|nahi|nahin|"
    r"hai|hain|hoon|karna|karo|karu|raha|rahi|wala|wali|bhai|didi|aap|apka|apki|kam|kru|krna)\b"
)
WEIGHT_TERMS = re.compile(r"(?i)\b(?:weight|wazan|vajan|fat|obes|bmi|kg|kgs|kilo|slim|belly|lose|loss|lost|kam)\b")
PERIOD_TERMS = re.compile(r"(?i)\b(?:periods?|menstrual|menses)\b")
GALLBLADDER_TERMS = re.compile(r"(?i)\b(?:gallbladder|gall bladder)\b")
UNDERWEIGHT_TERMS = re.compile(
    r"(?i)\b(?:underweight|bulking|bulk up)\b|"
    r"\b(?:want|need|trying|try|please|how)\b.{0,30}\b(?:gain weight|weight gain)\b|"
    r"\b(?:gain weight|weight gain)\b.{0,30}\b(?:diet|video|plan|tips)\b"
)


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
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _bool(value: Any) -> bool:
    return str(value).strip().casefold() == "true"


def _cost_projection(anchor_usage: Mapping[str, Any], unique_full_items: int) -> Dict[str, Any]:
    anchors = len(ANCHORS)
    projected_full = float(anchor_usage.get("estimated_cost_usd", 0.0)) * unique_full_items / anchors
    return {
        "basis": "Observed 15-anchor Terra cost per item scaled to unique full-run comments; conservative because full batches are larger and repeated instructions may be cached.",
        "unique_full_run_comments": unique_full_items,
        "projected_additional_full_run_cost_usd": round(projected_full, 8),
        "projected_total_experiment4b_cost_usd": round(float(anchor_usage.get("estimated_cost_usd", 0.0)) + projected_full, 8),
    }


def _snapshot(config: Mapping[str, Any], paths: Sequence[Path]) -> Dict[str, Any]:
    classifier = config["classifier"]
    return {
        "experiment_id": config["experiment_id"], "created_at": utc_now(),
        "source_files": [{"path": str(path), "sha256": _sha256(path)} for path in paths],
        "model": classifier["model"], "reasoning_effort": classifier["reasoning_effort"],
        "text_verbosity": classifier["text_verbosity"], "batch_size": classifier["batch_size"],
        "responses_api_endpoint": "https://api.openai.com/v1/responses", "store": False,
        "instructions": CLASSIFIER_V2_INSTRUCTIONS, "structured_output_schema": CLASSIFIER_V2_SCHEMA,
        "anchor_video_title": config["anchor_video_title"],
        "anchors": [
            {"anchor_id": f"A{index:02d}", "comment_text": text, "expected_personal": personal, "expected_useful": useful}
            for index, (text, personal, useful) in enumerate(ANCHORS, 1)
        ],
        "pricing_per_million_tokens_usd": classifier["pricing_per_million_tokens_usd"],
        "pricing_source": classifier["pricing_source"],
        "structured_output_source": classifier["structured_output_source"],
        "spend_limit_usd": classifier["spend_limit_usd"],
        "context_rule": "comment_text is primary; video_title may resolve shorthand but cannot convert unrelated health evidence into weight-management evidence.",
    }


def run_anchor_gate(config_path: Path, env_path: Path = Path(".env")) -> Dict[str, Any]:
    config = _read_json(config_path)
    source_paths = [Path(config["source_probe_comments"]), Path(config["source_ai_human_comparison"]), Path(config["source_qualification_qc"])]
    missing = [str(path) for path in source_paths if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"Missing Experiment 4B source files: {', '.join(missing)}")
    load_env_file(env_path)
    api_key = require_credentials(["OPENAI_API_KEY"])["OPENAI_API_KEY"]
    output_dir = Path(config["output_directory"])
    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / "classifier_config_snapshot_v2.json", _snapshot(config, source_paths))
    classifier = Experiment4BTerraClassifier(api_key, config["classifier"])
    items = [
        {"item_id": f"A{index:02d}", "comment_text": text, "video_title": str(config["anchor_video_title"])}
        for index, (text, _, _) in enumerate(ANCHORS, 1)
    ]
    started = utc_now()
    results = classifier.classify(items)
    by_id = {str(row["item_id"]): row for row in results}
    audited: List[Dict[str, Any]] = []
    for index, (text, expected_personal, expected_useful) in enumerate(ANCHORS, 1):
        anchor_id = f"A{index:02d}"
        actual = by_id[anchor_id]
        passed = actual["personal_experience_present"] == expected_personal and actual["useful_for_analysis"] == expected_useful
        audited.append({
            "anchor_id": anchor_id, "comment_text": text,
            "expected_personal": expected_personal, "actual_personal": actual["personal_experience_present"],
            "expected_useful": expected_useful, "actual_useful": actual["useful_for_analysis"],
            "contains_question": actual["contains_question"], "reason_short": actual["reason_short"], "passed": passed,
        })
    passed_count = sum(bool(row["passed"]) for row in audited)
    status = "anchor_gate_passed" if passed_count == len(ANCHORS) else "anchor_gate_failed_stop"
    log = {
        "experiment_id": config["experiment_id"], "status": status,
        "anchor_started_at": started, "anchor_completed_at": utc_now(),
        "anchor_gate": {"required_passes": len(ANCHORS), "passed": passed_count, "failed": len(ANCHORS) - passed_count, "results": audited},
        "classifier": {
            "requested_model": config["classifier"]["model"], "reasoning_effort": config["classifier"]["reasoning_effort"],
            "responses_api": True, "structured_output": True, "usage": classifier.usage.to_dict(),
        },
        "youtube_api_calls": 0, "full_reclassification_started": False,
        "outputs": [str(output_dir / "classifier_config_snapshot_v2.json"), str(output_dir / "run_log.json")],
    }
    write_json(output_dir / "run_log.json", log)
    return log


def _validate_sources(config: Mapping[str, Any]) -> Tuple[List[Dict[str, str]], List[Dict[str, str]], List[Dict[str, str]]]:
    probe_path = Path(config["source_probe_comments"])
    comparison_path = Path(config["source_ai_human_comparison"])
    qc_path = Path(config["source_qualification_qc"])
    probe = _read_csv(probe_path)
    comparison = _read_csv(comparison_path)
    qc = _read_csv(qc_path)
    if len(probe) != 1144 or len(comparison) != 149:
        raise ValueError(f"Unexpected source counts: probe={len(probe)}, comparison={len(comparison)}")
    completed_qc = {row["evidence_id"]: row for row in qc if str(row.get("lived_experience_relevant", "")).strip()}
    if len(completed_qc) != 149:
        raise ValueError(f"Expected 149 completed QC rows, found {len(completed_qc)}")
    for row in comparison:
        original = completed_qc.get(row["evidence_id"])
        if original is None or original["comment_text"] != row["comment_text"]:
            raise ValueError(f"QC/comparison provenance mismatch for {row['evidence_id']}")
    return probe, comparison, qc


def _merge_v2(row: Mapping[str, Any], result: Mapping[str, Any]) -> Dict[str, Any]:
    output = dict(row)
    personal = str(result["personal_experience_present"])
    useful = str(result["useful_for_analysis"])
    question = bool(result["contains_question"])
    luna_personal = str(row.get("ai_personal_experience_present", ""))
    luna_useful = str(row.get("ai_useful_for_analysis", ""))
    output.update({
        "terra_personal_experience_present": personal,
        "terra_useful_for_analysis": useful,
        "terra_contains_question": question,
        "terra_reason_short": str(result["reason_short"]),
        "personal_changed_from_luna": personal != luna_personal,
        "useful_changed_from_luna": useful != luna_useful,
        "experience_bearing_question_v2": personal == "Yes" and question,
        "useful_experience_bearing_question_v2": useful == "Yes" and question,
    })
    return output


def _richness(probe: Sequence[Mapping[str, Any]], thresholds: Mapping[str, Any]) -> List[Dict[str, Any]]:
    grouped: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for row in probe:
        grouped[str(row["video_id"])].append(row)
    output: List[Dict[str, Any]] = []
    for video_id, rows in grouped.items():
        first = rows[0]
        total = len(rows)
        luna_personal = sum(row["ai_personal_experience_present"] == "Yes" for row in rows)
        terra_personal = sum(row["terra_personal_experience_present"] == "Yes" for row in rows)
        luna_useful = sum(row["ai_useful_for_analysis"] == "Yes" for row in rows)
        terra_useful_rows = [row for row in rows if row["terra_useful_for_analysis"] == "Yes"]
        terra_useful = len(terra_useful_rows)
        luna_rate = luna_useful / total if total else 0.0
        terra_rate = terra_useful / total if total else 0.0
        count_delta = terra_useful - luna_useful
        rate_delta = terra_rate - luna_rate
        substantial = abs(count_delta) >= int(thresholds["minimum_absolute_useful_count_delta"]) or abs(rate_delta) >= float(thresholds["minimum_absolute_useful_rate_delta"])
        reason = ""
        if substantial:
            reason = f"Terra useful count changed {count_delta:+d}; useful rate changed {rate_delta:+.3f}."
        output.append({
            "video_id": video_id, "video_url": first["video_url"], "video_title": first["video_title"],
            "video_channel": first["video_channel"], "probe_content_type": first["probe_content_type"],
            "comments_retrieved": total, "luna_personal_count": luna_personal,
            "terra_personal_count": terra_personal, "personal_count_delta": terra_personal - luna_personal,
            "luna_useful_count": luna_useful, "terra_useful_count": terra_useful,
            "useful_count_delta": count_delta, "luna_useful_rate": luna_rate,
            "terra_useful_rate": terra_rate, "useful_rate_delta": rate_delta,
            "luna_experience_question_count": sum(_bool(row["experience_bearing_question"]) for row in rows),
            "terra_experience_question_count": sum(bool(row["experience_bearing_question_v2"]) for row in rows),
            "luna_useful_experience_question_count": sum(_bool(row["useful_experience_bearing_question"]) for row in rows),
            "terra_useful_experience_question_count": sum(bool(row["useful_experience_bearing_question_v2"]) for row in rows),
            "terra_useful_evidence_ids": " | ".join(str(row["evidence_id"]) for row in terra_useful_rows),
            "substantial_richness_change": substantial, "substantial_change_reason": reason,
        })
    output.sort(key=lambda row: str(row["video_id"]))
    return output


def _summary(probe: Sequence[Mapping[str, Any]], richness: Sequence[Mapping[str, Any]], comparison: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    def counts(rows: Sequence[Mapping[str, Any]], prefix: str) -> Dict[str, int]:
        if prefix == "luna":
            personal, useful, question, useful_question = "ai_personal_experience_present", "ai_useful_for_analysis", "experience_bearing_question", "useful_experience_bearing_question"
        else:
            personal, useful, question, useful_question = "terra_personal_experience_present", "terra_useful_for_analysis", "experience_bearing_question_v2", "useful_experience_bearing_question_v2"
        return {
            "personal_experience_count": sum(row[personal] == "Yes" for row in rows),
            "useful_for_analysis_count": sum(row[useful] == "Yes" for row in rows),
            "experience_bearing_question_count": sum(_bool(row[question]) for row in rows),
            "useful_experience_bearing_question_count": sum(_bool(row[useful_question]) for row in rows),
        }
    luna = counts(probe, "luna")
    terra = counts(probe, "terra")
    useful_counts = [int(row["terra_useful_count"]) for row in richness]
    useful_rates = [float(row["terra_useful_rate"]) for row in richness]
    distribution = {
        "0": sum(value == 0 for value in useful_counts), "1_plus": sum(value >= 1 for value in useful_counts),
        "2_plus": sum(value >= 2 for value in useful_counts), "3_plus": sum(value >= 3 for value in useful_counts),
        "5_plus": sum(value >= 5 for value in useful_counts), "8_plus": sum(value >= 8 for value in useful_counts),
    }
    content: Dict[str, Any] = {}
    for content_type in sorted({str(row["probe_content_type"]) for row in richness}):
        rows = [row for row in richness if row["probe_content_type"] == content_type]
        content[content_type] = {
            "video_count": len(rows),
            "luna_median_useful_rate": statistics.median(float(row["luna_useful_rate"]) for row in rows),
            "terra_median_useful_rate": statistics.median(float(row["terra_useful_rate"]) for row in rows),
            "terra_total_useful": sum(int(row["terra_useful_count"]) for row in rows),
        }
    human_agreement = sum(row["terra_personal_experience_present"] == row["lived_experience_relevant"] for row in comparison)
    human_yes_ai_no = sum(row["lived_experience_relevant"] == "Yes" and row["terra_personal_experience_present"] == "No" for row in comparison)
    human_no_ai_yes = sum(row["lived_experience_relevant"] == "No" and row["terra_personal_experience_present"] == "Yes" for row in comparison)
    return {
        "experiment4_luna": luna, "experiment4b_terra": terra,
        "delta_terra_minus_luna": {key: terra[key] - luna[key] for key in luna},
        "video_richness": {
            "median_useful_comment_count": statistics.median(useful_counts),
            "median_useful_rate": statistics.median(useful_rates),
            "distribution": distribution, "content_type_medians": content,
        },
        "human_qc_comparison": {
            "rows": len(comparison), "agreement_count": human_agreement,
            "agreement_rate": human_agreement / len(comparison),
            "human_yes_terra_no": human_yes_ai_no, "human_no_terra_yes": human_no_ai_yes,
        },
    }


def _inspection(
    probe: Sequence[Mapping[str, Any]],
    comparison: Sequence[Mapping[str, Any]],
    richness: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    combined: Dict[str, Dict[str, Any]] = {}
    for source_name, source_rows in (("probe", probe), ("human_qc", comparison)):
        for source in source_rows:
            evidence_id = str(source["evidence_id"])
            row = combined.setdefault(evidence_id, {**dict(source), "source_views": []})
            row["source_views"].append(source_name)

    def category(name: str, predicate) -> Dict[str, Any]:
        rows = [row for row in combined.values() if predicate(row)]
        return {
            "name": name, "comments": len(rows),
            "probe_rows": sum("probe" in row["source_views"] for row in rows),
            "human_qc_rows": sum("human_qc" in row["source_views"] for row in rows),
            "luna_personal_yes": sum(row["ai_personal_experience_present"] == "Yes" for row in rows),
            "terra_personal_yes": sum(row["terra_personal_experience_present"] == "Yes" for row in rows),
            "luna_useful_yes": sum(row["ai_useful_for_analysis"] == "Yes" for row in rows),
            "terra_useful_yes": sum(row["terra_useful_for_analysis"] == "Yes" for row in rows),
            "evidence_ids": [str(row["evidence_id"]) for row in rows],
        }
    period_only = category(
        "period_only",
        lambda row: bool(PERIOD_TERMS.search(str(row["comment_text"]))) and not bool(WEIGHT_TERMS.search(str(row["comment_text"]))),
    )
    gallbladder_only = category(
        "gallbladder_only",
        lambda row: bool(GALLBLADDER_TERMS.search(str(row["comment_text"]))) and not bool(WEIGHT_TERMS.search(str(row["comment_text"]))),
    )
    underweight = category(
        "underweight_or_intentional_weight_gain",
        lambda row: bool(UNDERWEIGHT_TERMS.search(str(row["comment_text"])))
        and not bool(re.search(r"(?i)\b(?:regain|gained? (?:the )?weight back|put (?:the )?weight back)\b", str(row["comment_text"]))),
    )
    bare_measurements = category(
        "bare_age_height_weight",
        lambda row: bool(re.search(r"(?i)\b(?:age|years?|height|ht|weight|wt|kg)\b", str(row["comment_text"])))
        and len(re.findall(r"\w+", str(row["comment_text"]), flags=re.UNICODE)) <= 12
        and not bool(re.search(r"(?i)\b(?:lose|loss|lost|reduce|reducing|kam|diet|exercise|walk|because|but|still|cannot|can't)\b", str(row["comment_text"]))),
    )
    terse_hinglish_questions = category(
        "terse_hinglish_questions",
        lambda row: len(re.findall(r"\w+", str(row["comment_text"]), flags=re.UNICODE)) <= 18
        and bool(ROMANISED_HINDI.search(str(row["comment_text"])))
        and _bool(row["terra_contains_question"]),
    )
    barrier_questions = [
        row for row in probe
        if _bool(row["terra_contains_question"])
        and row["terra_personal_experience_present"] == "Yes"
        and row["terra_useful_for_analysis"] == "Yes"
    ]
    satvic = next((row for row in richness if row["video_id"] == "zRWUrWPWD2Y"), None)
    substantial = sorted(
        [dict(row) for row in richness if _bool(row["substantial_richness_change"])],
        key=lambda row: (int(row["useful_count_delta"]), str(row["video_id"])),
    )
    return {
        "satvic_yoga_video_zRWUrWPWD2Y": satvic,
        "categories": [period_only, gallbladder_only, underweight, bare_measurements, terse_hinglish_questions],
        "meaningful_weight_barrier_questions": {
            "count": len(barrier_questions),
            "evidence_ids": [str(row["evidence_id"]) for row in barrier_questions],
        },
        "substantial_richness_change_video_count": len(substantial),
        "substantial_richness_change_videos": substantial,
    }


def run_full(config_path: Path, env_path: Path = Path(".env")) -> Dict[str, Any]:
    config = _read_json(config_path)
    output_dir = Path(config["output_directory"])
    log_path = output_dir / "run_log.json"
    if not log_path.is_file():
        raise ValueError("Experiment 4B anchor run log is missing")
    log = _read_json(log_path)
    if log.get("status") != "anchor_gate_passed":
        raise ValueError("Full Experiment 4B run is blocked because the 15/15 anchor gate did not pass")
    probe, comparison, _ = _validate_sources(config)
    all_rows = [("qc", row) for row in comparison] + [("probe", row) for row in probe]
    unique_items: Dict[str, Dict[str, str]] = {}
    for _, row in all_rows:
        evidence_id = str(row["evidence_id"])
        item = {"item_id": evidence_id, "comment_text": str(row["comment_text"]), "video_title": str(row["video_title"])}
        previous = unique_items.get(evidence_id)
        if previous and previous != item:
            raise ValueError(f"Conflicting duplicate evidence item: {evidence_id}")
        unique_items[evidence_id] = item
    projection = _cost_projection(log["classifier"]["usage"], len(unique_items))
    log["full_run_cost_projection"] = projection
    write_json(log_path, log)
    if projection["projected_total_experiment4b_cost_usd"] > float(config["classifier"]["spend_limit_usd"]):
        log["status"] = "stopped_before_full_run_cost_projection"
        write_json(log_path, log)
        return log
    load_env_file(env_path)
    api_key = require_credentials(["OPENAI_API_KEY"])["OPENAI_API_KEY"]
    classifier = Experiment4BTerraClassifier(api_key, config["classifier"], initial_usage=log["classifier"]["usage"])
    log["full_reclassification_started"] = True
    log["full_reclassification_started_at"] = utc_now()
    write_json(log_path, log)
    results = classifier.classify(list(unique_items.values()))
    by_id = {str(row["item_id"]): row for row in results}
    comparison_v2 = [_merge_v2(row, by_id[str(row["evidence_id"])]) for row in comparison]
    probe_v2 = [_merge_v2(row, by_id[str(row["evidence_id"])]) for row in probe]
    richness_v2 = _richness(probe_v2, config["substantial_change"])
    comparison_columns = _headers(Path(config["source_ai_human_comparison"])) + V2_COLUMNS
    probe_columns = _headers(Path(config["source_probe_comments"])) + V2_COLUMNS
    write_csv(output_dir / "ai_human_comparison_v2.csv", comparison_v2, comparison_columns)
    write_csv(output_dir / "probe_comments_v2.csv", probe_v2, probe_columns)
    write_csv(output_dir / "video_richness_results_v2.csv", richness_v2, RICHNESS_V2_COLUMNS)
    summary = _summary(probe_v2, richness_v2, comparison_v2)
    inspection = _inspection(probe_v2, comparison_v2, richness_v2)
    log.update({
        "status": "completed", "completed_at": utc_now(), "youtube_api_calls": 0,
        "source_counts": {"probe_comments": len(probe), "human_qc_comparison": len(comparison), "unique_comments_classified_in_full_run": len(unique_items)},
        "classifier": {**log["classifier"], "usage": classifier.usage.to_dict(), "full_run_model_calls": classifier.usage.model_calls - int(log["classifier"]["usage"].get("model_calls", 0))},
        "results": summary, "scope_inspection": inspection,
        "comparison_caveat": "Experiment 4B changes both the qualification specification and the model, so differences are not a controlled Luna-versus-Terra benchmark.",
        "methodological_deviations": [
            "The listed gpt-5.6-terra snapshot identifier is the alias; actual returned model identifiers are recorded.",
        ],
        "outputs": [str(output_dir / name) for name in (
            "ai_human_comparison_v2.csv", "probe_comments_v2.csv", "video_richness_results_v2.csv",
            "classifier_config_snapshot_v2.json", "run_log.json",
        )],
    })
    write_json(log_path, log)
    return log


def refresh_local_analysis(config_path: Path) -> Dict[str, Any]:
    """Rebuild derived summaries from completed 4B CSVs without any API call."""
    config = _read_json(config_path)
    output_dir = Path(config["output_directory"])
    log_path = output_dir / "run_log.json"
    log = _read_json(log_path)
    if log.get("status") != "completed":
        raise ValueError("Experiment 4B must be completed before refreshing local analysis")
    comparison_v2 = _read_csv(output_dir / "ai_human_comparison_v2.csv")
    probe_v2 = _read_csv(output_dir / "probe_comments_v2.csv")
    richness_v2 = _read_csv(output_dir / "video_richness_results_v2.csv")
    log["results"] = _summary(probe_v2, richness_v2, comparison_v2)
    log["scope_inspection"] = _inspection(probe_v2, comparison_v2, richness_v2)
    log["local_analysis_refreshed_at"] = utc_now()
    write_json(log_path, log)
    return log
