from __future__ import annotations

import csv
import hashlib
import json
import random
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from .environment import load_env_file, require_credentials
from .experiment3_selection import select_validation_videos
from .experiment3_youtube import Experiment3YouTubeClient
from .output import write_csv, write_json


SELECTED_COLUMNS = [
    "selection_rank", "selection_slot_id", "selection_stratum", "selection_subtopic",
    "selection_primary_angle", "selection_signals", "meets_preferred_comment_threshold",
    "selection_fallback", "selection_reason", "relevance_gate_pass", "experiment2b_rank", "rank_score", "video_id",
    "video_url", "title", "channel_id", "channel_title", "published_date", "duration_minutes",
    "view_count", "comment_count", "subscriber_count", "channel_country", "india_signal_level",
    "india_signals", "content_format_labels", "family_ids", "family_names", "query_groups",
    "relevance_rule", "relevance_reason", "relevance_positive_evidence",
]

RAW_COMMENT_COLUMNS = [
    "evidence_id", "comment_id", "thread_id", "comment_text", "comment_text_source_field",
    "video_id", "video_url", "video_title", "video_channel", "comment_published_at",
    "comment_updated_at", "like_count", "is_top_level", "parent_comment_id",
    "thread_total_reply_count", "api_order", "retrieval_page", "position_in_page",
    "retrieval_order_within_video", "retrieval_timestamp",
]

CLEANED_COMMENT_COLUMNS = [
    *RAW_COMMENT_COLUMNS, "is_empty", "is_exact_duplicate", "duplicate_of_evidence_id",
    "is_url_only", "has_meaningful_text", "deterministic_flags", "eligible_for_review",
]

REVIEW_COLUMNS = [
    "sample_order", "evidence_id", "comment_text", "video_id", "video_url", "video_title",
    "video_channel", "comment_published_at", "like_count", "selection_stratum",
    "selection_subtopic", "sampling_stratum", "sample_seed", "lived_experience_relevant",
    "concrete_or_specific", "language_usable", "notes",
]

URL_PATTERN = re.compile(r"(?i)\b(?:https?://|www\.)\S+")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _read_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _read_csv(path: Path) -> List[Dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def stable_evidence_id(comment_id: str) -> str:
    return "E3-" + hashlib.sha256(comment_id.encode("utf-8")).hexdigest()[:20].upper()


def clean_comments(rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    first_by_exact_text: Dict[str, str] = {}
    cleaned: List[Dict[str, Any]] = []
    for source in rows:
        row = dict(source)
        text = str(row.get("comment_text", ""))
        stripped = text.strip()
        is_empty = not stripped
        duplicate_of = first_by_exact_text.get(text, "") if not is_empty else ""
        is_duplicate = bool(duplicate_of)
        if not is_empty and not is_duplicate:
            first_by_exact_text[text] = str(row["evidence_id"])
        without_urls = URL_PATTERN.sub("", stripped)
        is_url_only = bool(URL_PATTERN.search(stripped)) and not any(character.isalnum() for character in without_urls)
        has_meaningful = any(character.isalnum() for character in without_urls)
        flags = []
        if is_empty:
            flags.append("empty_comment")
        if is_duplicate:
            flags.append("exact_duplicate")
        if is_url_only:
            flags.append("url_only")
        if not is_empty and not has_meaningful:
            flags.append("no_meaningful_text")
        row.update(
            {
                "is_empty": is_empty,
                "is_exact_duplicate": is_duplicate,
                "duplicate_of_evidence_id": duplicate_of,
                "is_url_only": is_url_only,
                "has_meaningful_text": has_meaningful,
                "deterministic_flags": " | ".join(flags),
                "eligible_for_review": not flags,
            }
        )
        cleaned.append(row)
    return cleaned


def stratified_review_sample(
    cleaned: Sequence[Mapping[str, Any]], selected: Sequence[Mapping[str, Any]], sample_size: int, seed: int
) -> List[Dict[str, Any]]:
    eligible_by_video: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for row in cleaned:
        if bool(row["eligible_for_review"]):
            eligible_by_video[str(row["video_id"])].append(dict(row))
    rng = random.Random(seed)
    for video_id, rows in eligible_by_video.items():
        random.Random(f"{seed}:{video_id}").shuffle(rows)
    video_order = [str(row["video_id"]) for row in selected]
    positions = Counter()
    chosen: List[Dict[str, Any]] = []
    while len(chosen) < sample_size:
        progressed = False
        for video_id in video_order:
            index = positions[video_id]
            pool = eligible_by_video.get(video_id, [])
            if index >= len(pool):
                continue
            chosen.append(pool[index])
            positions[video_id] += 1
            progressed = True
            if len(chosen) >= sample_size:
                break
        if not progressed:
            break
    if len(chosen) < sample_size:
        raise ValueError(f"Only {len(chosen)} review-eligible comments available for requested sample of {sample_size}")
    rng.shuffle(chosen)
    selected_by_video = {str(row["video_id"]): row for row in selected}
    review = []
    for order, row in enumerate(chosen, 1):
        video = selected_by_video[str(row["video_id"])]
        review.append(
            {
                "sample_order": order,
                "evidence_id": row["evidence_id"],
                "comment_text": row["comment_text"],
                "video_id": row["video_id"],
                "video_url": row["video_url"],
                "video_title": row["video_title"],
                "video_channel": row["video_channel"],
                "comment_published_at": row["comment_published_at"],
                "like_count": row["like_count"],
                "selection_stratum": video["selection_stratum"],
                "selection_subtopic": video["selection_subtopic"],
                "sampling_stratum": f"video_id={row['video_id']}",
                "sample_seed": seed,
                "lived_experience_relevant": "",
                "concrete_or_specific": "",
                "language_usable": "",
                "notes": "",
            }
        )
    return review


def run_experiment3(config_path: Path, env_path: Path = Path(".env")) -> Dict[str, Any]:
    config = _read_json(config_path)
    source_path = Path(str(config["source_candidates"]))
    output_dir = Path(str(config["output_directory"]))
    source_rows = _read_csv(source_path)
    if len(source_rows) != int(config["expected_source_candidate_count"]):
        raise ValueError(f"Expected {config['expected_source_candidate_count']} source candidates, found {len(source_rows)}")
    selected = select_validation_videos(source_rows, config["selection"])
    output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(output_dir / "selected_videos.csv", selected, SELECTED_COLUMNS)

    load_env_file(env_path)
    api_key = require_credentials(["YOUTUBE_API_KEY"])["YOUTUBE_API_KEY"]
    comments_config = config["comments"]
    client = Experiment3YouTubeClient(
        api_key=api_key,
        order=str(comments_config["api_order"]),
        text_format=str(comments_config["text_format"]),
        page_size=int(comments_config["page_size"]),
        maximum_per_video=int(comments_config["maximum_per_video"]),
        timeout_seconds=int(comments_config["request_timeout_seconds"]),
        maximum_retries=int(comments_config["maximum_retries"]),
    )
    raw_comments: List[Dict[str, Any]] = []
    per_video: List[Dict[str, Any]] = []
    for video in selected:
        comments, metrics = client.collect_video_comments(video)
        for comment in comments:
            comment["evidence_id"] = stable_evidence_id(str(comment["comment_id"]))
        raw_comments.extend(comments)
        per_video.append(metrics)
    if len({row["evidence_id"] for row in raw_comments}) != len(raw_comments):
        raise ValueError("Duplicate stable evidence IDs detected")

    cleaned = clean_comments(raw_comments)
    review_config = config["review"]
    review = stratified_review_sample(
        cleaned, selected, int(review_config["sample_size"]), int(review_config["random_seed"])
    )
    write_csv(output_dir / "raw_comments.csv", raw_comments, RAW_COMMENT_COLUMNS)
    write_csv(output_dir / "cleaned_comments.csv", cleaned, CLEANED_COMMENT_COLUMNS)
    write_csv(output_dir / "qualification_review_sample.csv", review, REVIEW_COLUMNS)

    flag_counts = Counter(
        flag
        for row in cleaned
        for flag in str(row["deterministic_flags"]).split(" | ")
        if flag
    )
    flagged_rows = sum(bool(row["deterministic_flags"]) for row in cleaned)
    eligible_count = sum(bool(row["eligible_for_review"]) for row in cleaned)
    target_minimum = int(comments_config["target_minimum_total"])
    target_maximum = int(comments_config["target_maximum_total"])
    deviations = []
    if len(raw_comments) < target_minimum:
        deviations.append(f"raw corpus {len(raw_comments)} was below target minimum {target_minimum}")
    if len(raw_comments) > target_maximum:
        deviations.append(f"raw corpus {len(raw_comments)} exceeded target maximum {target_maximum}")
    if any(not bool(row["meets_preferred_comment_threshold"]) for row in selected):
        deviations.append("one or more selected videos had fewer than 100 existing comments")
    if any(str(row["selection_fallback"]) != "none" for row in selected):
        deviations.append("one or more selection slots required a documented fallback")

    run_log = {
        "experiment_id": config["experiment_id"],
        "status": "completed",
        "completed_at": utc_now(),
        "source_file": str(source_path),
        "source_candidate_count": len(source_rows),
        "selection_method": "24 deterministic slots: six each for condition-specific, struggle/failure/regain, personal journey/transformation, and podcast/interview/conversation; unused channels are preferred before Experiment 2B rank is used as the tie-breaker; minimum 100 comments preferred; maximum two videos per channel.",
        "videos_selected": len(selected),
        "unique_channels_selected": len({row["channel_id"] for row in selected}),
        "selection_stratum_counts": dict(Counter(str(row["selection_stratum"]) for row in selected)),
        "selected_videos": [{"selection_rank": row["selection_rank"], "video_id": row["video_id"], "channel_title": row["channel_title"], "selection_stratum": row["selection_stratum"], "selection_subtopic": row["selection_subtopic"], "existing_comment_count": int(row.get("comment_count") or 0)} for row in selected],
        "retrieval_method": {"resource": "YouTube Data API v3 commentThreads.list", "top_level_only": True, "replies_retrieved": False, "order": comments_config["api_order"], "text_format": comments_config["text_format"], "page_size": comments_config["page_size"], "maximum_per_video": comments_config["maximum_per_video"]},
        "comments_retrieved_per_video": per_video,
        "total_raw_comments": len(raw_comments),
        "cleaned_rows_preserved": len(cleaned),
        "review_eligible_after_flags": eligible_count,
        "flagged_rows": flagged_rows,
        "deterministic_flag_counts": dict(flag_counts),
        "qualification_sample_size": len(review),
        "qualification_sample_seed": review_config["random_seed"],
        "api_request_count": client.request_count,
        "api_errors": client.failures,
        "retry_count": client.retry_count,
        "quota_issues": client.quota_issues,
        "methodological_deviations": deviations,
        "llm_or_ai_calls": 0,
        "demographic_inferences": 0,
        "outputs": [str(output_dir / name) for name in ("selected_videos.csv", "raw_comments.csv", "cleaned_comments.csv", "qualification_review_sample.csv", "run_log.json")],
    }
    write_json(output_dir / "run_log.json", run_log)
    return run_log
