from __future__ import annotations

import csv
import hashlib
import json
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from .environment import load_env_file, require_credentials
from .experiment4_openai import OpenAIClassifierError, SpendLimitError
from .experiment5_classifier import (
    CLASSIFIER_INSTRUCTIONS,
    CLASSIFIER_SCHEMA,
    CREATIVE_CLASSES,
    PAIN_SIGNAL_TYPES,
    Experiment5TerraClassifier,
)
from .output import write_csv, write_json


ANCHORS: List[Tuple[str, str, List[str]]] = [
    ("I eat very less but still weight is same what to do", "PRIMARY_PAIN_SIGNAL", ["effort_result_contradiction"]),
    ("Ghar ka khana khati hu phir bhi weight kam nahi hota", "PRIMARY_PAIN_SIGNAL", ["effort_result_contradiction"]),
    ("Emotional binging makes it difficult to maintain my weight", "PRIMARY_PAIN_SIGNAL", ["maintenance_difficulty", "behavioral_barrier"]),
    ("I tried so many diets but every time the weight comes back", "PRIMARY_PAIN_SIGNAL", ["failed_attempt", "regain"]),
    ("PCOS hai kuch bhi karu weight kam nahi hota", "PRIMARY_PAIN_SIGNAL", ["condition_linked_weight_difficulty"]),
    ("Perimenopause started and within two months I suddenly gained weight", "PRIMARY_PAIN_SIGNAL", ["condition_linked_weight_difficulty"]),
    ("I miss my old self. I feel exhausted trying to lose this weight", "PRIMARY_PAIN_SIGNAL", ["identity_or_body_distress", "emotional_consequence"]),
    ("People treated me completely differently after I lost weight", "PRIMARY_PAIN_SIGNAL", ["social_consequence"]),
    ("I lost 28 kg, but before that I tried every diet and it always came back", "PRIMARY_PAIN_SIGNAL", ["failed_attempt", "regain"]),
    ("I lost 15 kg through diet and walking", "SECONDARY_JOURNEY_OUTCOME", []),
    ("Started at 88kg and now I'm 75kg", "SECONDARY_JOURNEY_OUTCOME", []),
    ("I followed this diet and lost 9 kg", "SECONDARY_JOURNEY_OUTCOME", []),
    ("Great video sir", "LOW_VALUE", []),
    ("Very inspiring, thank you", "LOW_VALUE", []),
    ("I will try this diet", "LOW_VALUE", []),
]

E5_COLUMNS = ["creative_signal_class", "pain_signal_types", "experiment5_reason_short"]
VIDEO_COLUMNS = [
    "primary_rank", "video_id", "video_url", "video_title", "video_channel", "probe_content_type",
    "comments_classified", "primary_pain_signal_count", "secondary_journey_outcome_count",
    "low_value_count", "primary_pain_signal_rate", "primary_evidence_ids", "is_top_15",
]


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


def _cost_projection(anchor_usage: Mapping[str, Any], full_items: int) -> Dict[str, Any]:
    anchor_cost = float(anchor_usage.get("estimated_cost_usd", 0.0))
    projected_full = anchor_cost * full_items / len(ANCHORS)
    return {
        "basis": "Observed 15-anchor Terra cost per item scaled to all 1,144 comments; conservative because full batches are larger and repeated instructions may be cached.",
        "full_run_comments": full_items,
        "projected_additional_full_run_cost_usd": round(projected_full, 8),
        "projected_total_experiment5_cost_usd": round(anchor_cost + projected_full, 8),
    }


def _snapshot(config: Mapping[str, Any], source_path: Path) -> Dict[str, Any]:
    classifier = config["classifier"]
    return {
        "experiment_id": config["experiment_id"],
        "created_at": utc_now(),
        "source_file": {"path": str(source_path), "sha256": _sha256(source_path)},
        "model": classifier["model"],
        "reasoning_effort": classifier["reasoning_effort"],
        "text_verbosity": classifier["text_verbosity"],
        "batch_size": classifier["batch_size"],
        "responses_api_endpoint": "https://api.openai.com/v1/responses",
        "store": False,
        "instructions": CLASSIFIER_INSTRUCTIONS,
        "structured_output_schema": CLASSIFIER_SCHEMA,
        "creative_signal_classes": CREATIVE_CLASSES,
        "pain_signal_types": PAIN_SIGNAL_TYPES,
        "anchors": [
            {
                "anchor_id": f"A{index:02d}",
                "comment_text": text,
                "expected_creative_signal_class": expected_class,
                "expected_pain_signal_types": expected_types,
            }
            for index, (text, expected_class, expected_types) in enumerate(ANCHORS, 1)
        ],
        "pricing_per_million_tokens_usd": classifier["pricing_per_million_tokens_usd"],
        "pricing_source": classifier["pricing_source"],
        "structured_output_source": classifier["structured_output_source"],
        "spend_limit_usd": classifier["spend_limit_usd"],
    }


def _validate_source(config: Mapping[str, Any]) -> Tuple[Path, List[Dict[str, str]]]:
    source_path = Path(config["source_probe_comments"])
    if not source_path.is_file():
        raise FileNotFoundError(f"Missing Experiment 4B source file: {source_path}")
    rows = _read_csv(source_path)
    if len(rows) != 1144:
        raise ValueError(f"Expected 1,144 Experiment 4B probe comments, found {len(rows)}")
    required = {
        "evidence_id", "comment_text", "video_id", "video_url", "video_title", "video_channel",
        "retrieval_order_within_video", "probe_content_type",
    }
    missing = sorted(required - set(_headers(source_path)))
    if missing:
        raise ValueError(f"Source is missing required fields: {', '.join(missing)}")
    evidence_ids = [row["evidence_id"] for row in rows]
    if len(set(evidence_ids)) != len(evidence_ids):
        raise ValueError("Experiment 4B source contains duplicate evidence IDs")
    return source_path, rows


def run_anchor_gate(config_path: Path, env_path: Path = Path(".env")) -> Dict[str, Any]:
    config = _read_json(config_path)
    source_path, _ = _validate_source(config)
    load_env_file(env_path)
    api_key = require_credentials(["OPENAI_API_KEY"])["OPENAI_API_KEY"]
    output_dir = Path(config["output_directory"])
    output_dir.mkdir(parents=True, exist_ok=True)
    write_json(output_dir / "classifier_config_snapshot.json", _snapshot(config, source_path))
    classifier = Experiment5TerraClassifier(api_key, config["classifier"])
    items = [
        {"item_id": f"A{index:02d}", "comment_text": text}
        for index, (text, _, _) in enumerate(ANCHORS, 1)
    ]
    started = utc_now()
    results = classifier.classify(items)
    by_id = {str(row["item_id"]): row for row in results}
    audited: List[Dict[str, Any]] = []
    for index, (text, expected_class, expected_types) in enumerate(ANCHORS, 1):
        anchor_id = f"A{index:02d}"
        actual = by_id[anchor_id]
        actual_types = list(actual["pain_signal_types"])
        passed = (
            actual["creative_signal_class"] == expected_class
            and sorted(actual_types) == sorted(expected_types)
        )
        audited.append({
            "anchor_id": anchor_id,
            "comment_text": text,
            "expected_creative_signal_class": expected_class,
            "actual_creative_signal_class": actual["creative_signal_class"],
            "expected_pain_signal_types": expected_types,
            "actual_pain_signal_types": actual_types,
            "reason_short": actual["reason_short"],
            "passed": passed,
        })
    passed_count = sum(bool(row["passed"]) for row in audited)
    status = "anchor_gate_passed" if passed_count == len(ANCHORS) else "anchor_gate_failed_stop"
    log = {
        "experiment_id": config["experiment_id"],
        "status": status,
        "anchor_started_at": started,
        "anchor_completed_at": utc_now(),
        "anchor_gate": {
            "required_passes": len(ANCHORS),
            "passed": passed_count,
            "failed": len(ANCHORS) - passed_count,
            "results": audited,
        },
        "classifier": {
            "requested_model": config["classifier"]["model"],
            "reasoning_effort": config["classifier"]["reasoning_effort"],
            "responses_api": True,
            "structured_output": True,
            "usage": classifier.usage.to_dict(),
        },
        "youtube_api_calls": 0,
        "full_classification_started": False,
        "outputs": [
            str(output_dir / "classifier_config_snapshot.json"),
            str(output_dir / "run_log.json"),
        ],
    }
    write_json(output_dir / "run_log.json", log)
    return log


def _merge(row: Mapping[str, Any], result: Mapping[str, Any]) -> Dict[str, Any]:
    output = dict(row)
    ordered_types = [pain_type for pain_type in PAIN_SIGNAL_TYPES if pain_type in result["pain_signal_types"]]
    output.update({
        "creative_signal_class": str(result["creative_signal_class"]),
        "pain_signal_types": " | ".join(ordered_types),
        "experiment5_reason_short": str(result["reason_short"]),
    })
    return output


def _video_results(rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    grouped: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row["video_id"])].append(row)
    output: List[Dict[str, Any]] = []
    for video_id, video_rows in grouped.items():
        first = video_rows[0]
        total = len(video_rows)
        primary_rows = [row for row in video_rows if row["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"]
        secondary = sum(row["creative_signal_class"] == "SECONDARY_JOURNEY_OUTCOME" for row in video_rows)
        low_value = sum(row["creative_signal_class"] == "LOW_VALUE" for row in video_rows)
        output.append({
            "primary_rank": 0,
            "video_id": video_id,
            "video_url": first["video_url"],
            "video_title": first["video_title"],
            "video_channel": first["video_channel"],
            "probe_content_type": first["probe_content_type"],
            "comments_classified": total,
            "primary_pain_signal_count": len(primary_rows),
            "secondary_journey_outcome_count": secondary,
            "low_value_count": low_value,
            "primary_pain_signal_rate": len(primary_rows) / total if total else 0.0,
            "primary_evidence_ids": " | ".join(str(row["evidence_id"]) for row in primary_rows),
            "is_top_15": False,
        })
    output.sort(key=lambda row: (
        -int(row["primary_pain_signal_count"]),
        -float(row["primary_pain_signal_rate"]),
        str(row["video_id"]),
    ))
    for index, row in enumerate(output, 1):
        row["primary_rank"] = index
        row["is_top_15"] = index <= 15
    return output


def _summary(rows: Sequence[Mapping[str, Any]], video_rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    class_counts = Counter(str(row["creative_signal_class"]) for row in rows)
    class_summary = {
        creative_class: {
            "count": class_counts[creative_class],
            "percentage": class_counts[creative_class] / len(rows),
        }
        for creative_class in CREATIVE_CLASSES
    }
    pain_counts: Counter[str] = Counter()
    for row in rows:
        if row["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL":
            pain_counts.update(part for part in str(row["pain_signal_types"]).split(" | ") if part)
    primary_counts = [int(row["primary_pain_signal_count"]) for row in video_rows]
    by_content: Dict[str, Any] = {}
    for content_type in sorted({str(row["probe_content_type"]) for row in rows}):
        content_rows = [row for row in rows if row["probe_content_type"] == content_type]
        primary = sum(row["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL" for row in content_rows)
        by_content[content_type] = {
            "comments": len(content_rows),
            "primary_pain_signal_count": primary,
            "primary_pain_signal_rate": primary / len(content_rows),
        }
    top_15 = [
        {
            "rank": int(row["primary_rank"]),
            "video_id": row["video_id"],
            "video_url": row["video_url"],
            "video_title": row["video_title"],
            "video_channel": row["video_channel"],
            "probe_content_type": row["probe_content_type"],
            "primary_pain_signal_count": int(row["primary_pain_signal_count"]),
            "comments_classified": int(row["comments_classified"]),
            "primary_pain_signal_rate": float(row["primary_pain_signal_rate"]),
        }
        for row in video_rows[:15]
    ]
    return {
        "classification_distribution": class_summary,
        "primary_pain_signal_type_distribution": {
            pain_type: pain_counts[pain_type] for pain_type in PAIN_SIGNAL_TYPES
        },
        "video_primary_signal_distribution": {
            "videos_total": len(video_rows),
            "at_least_1_primary": sum(value >= 1 for value in primary_counts),
            "at_least_2_primary": sum(value >= 2 for value in primary_counts),
            "at_least_3_primary": sum(value >= 3 for value in primary_counts),
            "at_least_5_primary": sum(value >= 5 for value in primary_counts),
            "median_primary_comments_per_video": statistics.median(primary_counts),
        },
        "primary_rate_by_content_type": by_content,
        "top_15_videos_by_primary_count": top_15,
    }


def _validate_outputs(
    source_rows: Sequence[Mapping[str, Any]],
    classified: Sequence[Mapping[str, Any]],
    primary: Sequence[Mapping[str, Any]],
    videos: Sequence[Mapping[str, Any]],
) -> Dict[str, bool]:
    source_by_id = {str(row["evidence_id"]): row for row in source_rows}
    class_counts = Counter(str(row["creative_signal_class"]) for row in classified)
    return {
        "classified_row_count_1144": len(classified) == 1144,
        "evidence_ids_preserved_in_source_order": [row["evidence_id"] for row in classified] == [row["evidence_id"] for row in source_rows],
        "raw_comment_text_unchanged": all(source_by_id[str(row["evidence_id"])]["comment_text"] == row["comment_text"] for row in classified),
        "every_comment_has_exactly_one_valid_class": sum(class_counts.values()) == 1144 and set(class_counts) <= set(CREATIVE_CLASSES),
        "primary_subset_exact": [row["evidence_id"] for row in primary] == [row["evidence_id"] for row in classified if row["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"],
        "primary_rows_have_pain_types": all(bool(row["pain_signal_types"]) for row in primary),
        "non_primary_rows_have_no_pain_types": all(not row["pain_signal_types"] for row in classified if row["creative_signal_class"] != "PRIMARY_PAIN_SIGNAL"),
        "pain_types_are_from_fixed_list": all(
            part in PAIN_SIGNAL_TYPES
            for row in classified
            for part in str(row["pain_signal_types"]).split(" | ") if part
        ),
        "all_60_videos_present": len(videos) == 60,
        "per_video_counts_reconcile": all(
            int(row["primary_pain_signal_count"]) + int(row["secondary_journey_outcome_count"]) + int(row["low_value_count"])
            == int(row["comments_classified"])
            for row in videos
        ),
        "top_15_exact": sum(bool(row["is_top_15"]) for row in videos) == 15,
    }


def run_full(config_path: Path, env_path: Path = Path(".env")) -> Dict[str, Any]:
    config = _read_json(config_path)
    output_dir = Path(config["output_directory"])
    log_path = output_dir / "run_log.json"
    if not log_path.is_file():
        raise ValueError("Experiment 5 anchor run log is missing")
    log = _read_json(log_path)
    if log.get("status") != "anchor_gate_passed":
        raise ValueError("Full Experiment 5 run is blocked because the 15/15 anchor gate did not pass")
    source_path, source_rows = _validate_source(config)
    projection = _cost_projection(log["classifier"]["usage"], len(source_rows))
    log["full_run_cost_projection"] = projection
    write_json(log_path, log)
    spend_limit = float(config["classifier"]["spend_limit_usd"])
    if projection["projected_total_experiment5_cost_usd"] > spend_limit:
        log["status"] = "stopped_before_full_run_cost_projection"
        write_json(log_path, log)
        return log
    load_env_file(env_path)
    api_key = require_credentials(["OPENAI_API_KEY"])["OPENAI_API_KEY"]
    classifier = Experiment5TerraClassifier(api_key, config["classifier"], initial_usage=log["classifier"]["usage"])
    items = [{"item_id": row["evidence_id"], "comment_text": row["comment_text"]} for row in source_rows]
    log["full_classification_started"] = True
    log["full_classification_started_at"] = utc_now()
    write_json(log_path, log)
    try:
        results = classifier.classify(items)
    except (OpenAIClassifierError, SpendLimitError) as exc:
        log["status"] = "full_classification_failed_stop"
        log["stopped_at"] = utc_now()
        log["classifier"]["usage"] = classifier.usage.to_dict()
        log["terminal_error"] = {"type": type(exc).__name__, "message": str(exc)[:600]}
        write_json(log_path, log)
        raise
    by_id = {str(row["item_id"]): row for row in results}
    classified = [_merge(row, by_id[str(row["evidence_id"])]) for row in source_rows]
    primary = [row for row in classified if row["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"]
    videos = _video_results(classified)
    validations = _validate_outputs(source_rows, classified, primary, videos)
    if not all(validations.values()):
        raise ValueError(f"Experiment 5 output validation failed: {validations}")
    source_headers = _headers(source_path)
    write_csv(output_dir / "creative_signal_classification.csv", classified, source_headers + E5_COLUMNS)
    write_csv(output_dir / "primary_pain_comments.csv", primary, source_headers + E5_COLUMNS)
    write_csv(output_dir / "video_primary_signal_results.csv", videos, VIDEO_COLUMNS)
    summary = _summary(classified, videos)
    log.update({
        "status": "completed",
        "completed_at": utc_now(),
        "youtube_api_calls": 0,
        "source_counts": {"probe_comments": len(source_rows), "videos": len(videos)},
        "classifier": {
            **log["classifier"],
            "usage": classifier.usage.to_dict(),
            "full_run_model_calls": classifier.usage.model_calls - int(log["classifier"]["usage"].get("model_calls", 0)),
        },
        "results": summary,
        "validation": validations,
        "source_sha256_after_run": _sha256(source_path),
        "methodological_deviations": [],
        "outputs": [str(output_dir / name) for name in (
            "creative_signal_classification.csv",
            "primary_pain_comments.csv",
            "video_primary_signal_results.csv",
            "classifier_config_snapshot.json",
            "run_log.json",
        )],
    })
    write_json(log_path, log)
    return log
