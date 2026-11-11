from __future__ import annotations

import csv
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Set

from .experiment2_ranking import description_preview
from .experiment2b_relevance import evaluate_relevance, gate_definition
from .output import write_csv, write_json

GATE_COLUMNS = ["relevance_gate_pass", "relevance_rule", "relevance_reason", "relevance_positive_evidence", "relevance_negative_evidence", "relevance_evidence_fields"]

REVIEW_COLUMNS = [
    "experiment2b_rank", "experiment2_rank", "rank_score", *GATE_COLUMNS,
    "title", "channel_title", "published_date", "age_days", "discovery_window",
    "duration_iso8601", "duration_minutes", "view_count", "comment_count",
    "subscriber_count", "channel_country", "india_signal_level", "india_signals",
    "content_format_labels", "family_ids", "family_names", "query_groups", "why_ranked",
    "why_selected", "description_preview", "video_url", "on_topic", "india_relevant", "notes",
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _load_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _read_csv(path: Path) -> tuple[List[Dict[str, str]], List[str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
        if reader.fieldnames is None:
            raise ValueError(f"CSV has no header: {path}")
        return rows, list(reader.fieldnames)


def _spreadsheet_safe(value: Any) -> Any:
    if isinstance(value, str) and value.startswith("="):
        return "'" + value
    return value


def _output_row(source: Mapping[str, Any], experiment_id: str, gate_columns: Mapping[str, Any]) -> Dict[str, Any]:
    output = {"experiment_id": experiment_id, "source_experiment_id": source.get("experiment_id", ""), "experiment2_rank": int(source["rank"]), **dict(gate_columns)}
    output.update({_key: _spreadsheet_safe(value) for _key, value in source.items() if _key not in {"rank", "experiment_id"}})
    return output


def _origins(row: Mapping[str, Any]) -> Set[str]:
    return {part.strip() for part in str(row.get("family_ids", "")).split("|") if part.strip()}


def select_diverse_review_sample(ranked: Sequence[Mapping[str, Any]], sample_size: int, maximum_per_channel: int) -> List[Dict[str, Any]]:
    selected: List[Dict[str, Any]] = []
    selected_ids: Set[str] = set()
    channel_counts: Counter[str] = Counter()

    def add(row: Mapping[str, Any], reason: str) -> None:
        chosen = dict(row)
        chosen.update({"why_selected": reason, "on_topic": "", "india_relevant": "", "notes": ""})
        selected.append(chosen)
        selected_ids.add(str(chosen["video_id"]))
        channel_counts[str(chosen["channel_id"])] += 1

    def choose(origin: str, reason: str) -> None:
        for row in ranked:
            if str(row["video_id"]) in selected_ids or origin not in _origins(row):
                continue
            if channel_counts[str(row["channel_id"])] >= maximum_per_channel:
                continue
            add(row, reason)
            return

    for angle_number in range(1, 19):
        origin = f"angle-{angle_number:02d}"
        choose(origin, f"top eligible source-quality rank for core angle {origin}")
    for supplement_number in range(1, 7):
        prefix = f"supplementary-{supplement_number:02d}-"
        origin = next((candidate_origin for row in ranked for candidate_origin in _origins(row) if candidate_origin.startswith(prefix)), "")
        if origin:
            choose(origin, f"top eligible source-quality rank for supplementary search {origin}")
    for row in ranked:
        if len(selected) >= sample_size:
            break
        if str(row["video_id"]) not in selected_ids and channel_counts[str(row["channel_id"])] < maximum_per_channel:
            add(row, "highest remaining eligible source-quality rank with channel-diversity cap")
    for row in ranked:
        if len(selected) >= sample_size:
            break
        if str(row["video_id"]) not in selected_ids:
            add(row, "highest remaining eligible source-quality rank after channel-cap relaxation")
    return selected


def run_experiment2b(config_path: Path) -> Dict[str, Any]:
    config = _load_json(config_path)
    source_path = Path(str(config["source_ranked_candidates"]))
    output_dir = Path(str(config["output_directory"]))
    output_dir.mkdir(parents=True, exist_ok=True)
    source_rows, source_columns = _read_csv(source_path)
    expected_count = int(config["expected_source_candidate_count"])
    if len(source_rows) != expected_count:
        raise ValueError(f"Expected {expected_count} Experiment 2 ranked candidates, found {len(source_rows)}")

    experiment_id = str(config["experiment_id"])
    lead_chars = int(config["description_lead_characters"])
    passed: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    for source in source_rows:
        gate = evaluate_relevance(source, lead_chars)
        output = _output_row(source, experiment_id, gate.as_columns())
        (passed if gate.passed else rejected).append(output)
    passed.sort(key=lambda row: int(row["experiment2_rank"]))
    rejected.sort(key=lambda row: int(row["experiment2_rank"]))
    for rank, row in enumerate(passed, 1):
        row["experiment2b_rank"] = rank

    review_config = config["review"]
    review = select_diverse_review_sample(passed, int(review_config["sample_size"]), int(review_config["maximum_videos_per_channel_before_relaxation"]))
    for row in review:
        row["description_preview"] = description_preview(row.get("description", ""), int(review_config["description_preview_characters"]))

    common_prefix = ["experiment_id", "source_experiment_id", "experiment2_rank", *GATE_COLUMNS]
    remaining = [column for column in source_columns if column not in {"rank", "experiment_id"}]
    passed_columns = ["experiment2b_rank", *common_prefix, *remaining]
    rejected_columns = [*common_prefix, *remaining]
    source_count = len(source_rows)
    formula_like_source_cells_escaped = sum(
        isinstance(value, str) and value.startswith("=")
        for row in source_rows
        for value in row.values()
    )
    pass_percentage = round(100 * len(passed) / source_count, 1)
    fail_percentage = round(100 * len(rejected) / source_count, 1)
    comparison = [{
        "experiment_id": experiment_id, "source_ranked_candidates": source_count,
        "passed_relevance_gate": len(passed), "failed_relevance_gate": len(rejected),
        "pass_percentage": pass_percentage, "fail_percentage": fail_percentage,
        "review_sample_size": len(review), "gate_version": config["gate_version"],
    }]

    filtered_path = output_dir / "filtered_ranked_candidates.csv"
    rejected_path = output_dir / "rejected_candidates.csv"
    review_path = output_dir / "discovery_review_sample.csv"
    comparison_path = output_dir / "relevance_gate_comparison.csv"
    write_csv(filtered_path, passed, passed_columns)
    write_csv(rejected_path, rejected, rejected_columns)
    write_csv(review_path, review, REVIEW_COLUMNS)
    write_csv(comparison_path, comparison, list(comparison[0]))

    write_json(output_dir / "relevance_gate_config.json", {
        "experiment_id": experiment_id, "created_at": utc_now(), "source_file": str(source_path),
        "source_candidate_count": source_count, "description_lead_characters": lead_chars,
        "ranking_policy": "Apply the hard relevance gate first, then preserve Experiment 2 source-quality ordering and scores without recomputation.",
        "review_sampling_policy": "Cover each available core and supplementary origin once where possible, then fill by preserved source-quality rank with a two-video-per-channel cap before relaxation.",
        "gate_definition": gate_definition(),
    })
    rejection_counts = Counter(str(row["relevance_rule"]) for row in rejected)
    run_log = {
        "experiment_id": experiment_id, "status": "completed", "completed_at": utc_now(),
        "source_file": str(source_path), "source_candidate_count": source_count,
        "passed_relevance_gate": len(passed), "failed_relevance_gate": len(rejected),
        "pass_percentage": pass_percentage, "fail_percentage": fail_percentage,
        "review_sample_size": len(review), "rejection_reason_counts": dict(sorted(rejection_counts.items())),
        "formula_like_source_cells_escaped_for_csv_safety": formula_like_source_cells_escaped,
        "network_requests_made": 0, "youtube_api_calls": 0, "comments_retrieved": 0, "llm_or_ai_calls": 0,
        "outputs": [str(filtered_path), str(rejected_path), str(review_path), str(comparison_path), str(output_dir / "relevance_gate_config.json"), str(output_dir / "run_log.json")],
    }
    write_json(output_dir / "run_log.json", run_log)
    return run_log
