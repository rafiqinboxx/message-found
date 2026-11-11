from __future__ import annotations

import json
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from .experiment2_config import Experiment2Config, load_core_angles
from .experiment2_models import (
    CANDIDATE_COLUMNS,
    CHANNEL_COLUMNS,
    MATCH_COLUMNS,
    RANKED_COLUMNS,
    REVIEW_COLUMNS,
    SearchSpec,
)
from .experiment2_ranking import (
    build_candidates,
    channel_rows,
    rank_candidates,
    select_review_sample,
)
from .experiment2_youtube import Experiment2YouTubeClient
from .models import SearchFamily
from .output import write_csv, write_json


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def build_search_specs(
    config: Experiment2Config,
    core_families: Sequence[SearchFamily],
    window_key: str,
    include_supplementary: bool,
) -> List[SearchSpec]:
    window = config.search[window_key]
    window_prefix = "primary" if window_key == "primary_window" else "backfill"
    specs: List[SearchSpec] = []
    for family in core_families:
        for duration_filter in config.search["core_duration_filters"]:
            specs.append(
                SearchSpec(
                    search_id=f"{window_prefix}-core-{family.family_id}-{duration_filter}",
                    query_group="core_pm_approved",
                    source_type="core_angle",
                    family_id=family.family_id,
                    family_name=family.name,
                    query=family.query,
                    discovery_window=window["label"],
                    published_after=window["published_after"],
                    published_before=window["published_before"],
                    duration_filter=duration_filter,
                )
            )
    if include_supplementary:
        duration_filter = config.search["supplementary_duration_filter"]
        for item in config.search["supplementary_searches"]:
            specs.append(
                SearchSpec(
                    search_id=f"{window_prefix}-{item['query_id']}-{duration_filter}",
                    query_group="supplementary_long_form",
                    source_type="supplementary",
                    family_id=item["query_id"],
                    family_name=item["name"],
                    query=item["query"],
                    discovery_window=window["label"],
                    published_after=window["published_after"],
                    published_before=window["published_before"],
                    duration_filter=duration_filter,
                )
            )
    return specs


def _enrich_new_records(
    client: Experiment2YouTubeClient,
    matches: Sequence[Mapping[str, Any]],
    video_details: Dict[str, Dict[str, Any]],
    channel_details: Dict[str, Dict[str, Any]],
) -> None:
    new_video_ids = [
        video_id
        for video_id in dict.fromkeys(str(match["video_id"]) for match in matches)
        if video_id not in video_details
    ]
    if new_video_ids:
        video_details.update(client.fetch_video_details(new_video_ids))
    new_channel_ids = [
        channel_id
        for channel_id in dict.fromkeys(
            str(detail.get("channel_id", "")) for detail in video_details.values()
        )
        if channel_id and channel_id not in channel_details
    ]
    if new_channel_ids:
        channel_details.update(client.fetch_channel_details(new_channel_ids))


def _candidate_metrics(
    candidates: Sequence[Mapping[str, Any]], ranked: Sequence[Mapping[str, Any]]
) -> Dict[str, Any]:
    comments = [
        int(row["comment_count"])
        for row in candidates
        if row.get("comment_count") not in (None, "")
    ]
    positive_comments = [value for value in comments if value > 0]
    primary = [row for row in candidates if not row["is_backfill_only"]]
    backfill = [row for row in candidates if row["is_backfill_only"]]
    return {
        "unique_videos": len(candidates),
        "unique_channels": len({row["channel_id"] for row in candidates if row["channel_id"]}),
        "primary_window_videos": len(primary),
        "primary_window_percentage": round(100 * len(primary) / len(candidates), 1)
        if candidates
        else 0.0,
        "backfill_only_videos": len(backfill),
        "excluded_shorts_or_very_short": sum(
            "shorts_or_very_short_under_5_minutes" in str(row["exclusion_reasons"])
            for row in candidates
        ),
        "videos_with_positive_comments": len(positive_comments),
        "median_comment_count_when_available": statistics.median(comments) if comments else None,
        "median_positive_comment_count": statistics.median(positive_comments)
        if positive_comments
        else None,
        "videos_with_explicit_india_signals": sum(
            bool(row["explicit_india_signal"]) for row in candidates
        ),
        "ranked_candidates": len(ranked),
        "ranked_long_form_or_conversation_candidates": sum(
            bool(row["long_form_or_conversation_candidate"]) for row in ranked
        ),
    }


def _initial_run_log(config: Experiment2Config) -> Dict[str, Any]:
    return {
        "experiment_id": config.experiment_id,
        "status": "running",
        "started_at": utc_now(),
        "ended_at": None,
        "config": config.as_dict(),
        "searches_executed": 0,
        "primary_searches_executed": 0,
        "backfill_searches_executed": 0,
        "raw_search_results": 0,
        "primary_raw_search_results": 0,
        "backfill_raw_search_results": 0,
        "backfill_used": False,
        "backfill_reason": None,
        "api_failures": [],
        "retry_count": 0,
        "quota_observation": None,
        "deviations_from_planned_methodology": [],
        "methodological_improvements": [
            "Fixed 12-month primary publication window with auditable 13-24 month conditional backfill",
            "Separate medium and long duration API searches prevent Shorts from crowding out substantial results",
            "No spoken-language relevance filter; multilingual Indian videos remain discoverable",
            "Six separately labelled long-form podcast/interview/journey supplementary searches",
            "Video plus channel enrichment including declared country and public subscriber count",
            "Observable India signals preserve unknown country as unknown rather than foreign",
            "Transparent 100-point component ranking and channel-diverse review sampling",
        ],
        "error": None,
    }


def run_experiment2(
    config: Experiment2Config,
    output_dir: Path,
    youtube_api_key: str,
) -> Dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    run_log = _initial_run_log(config)
    client: Experiment2YouTubeClient | None = None
    all_matches: List[Dict[str, Any]] = []
    executed_specs: List[SearchSpec] = []
    video_details: Dict[str, Dict[str, Any]] = {}
    channel_details: Dict[str, Dict[str, Any]] = {}

    try:
        core_families, core_payload, core_sha256 = load_core_angles(config)
        primary_specs = build_search_specs(
            config, core_families, "primary_window", include_supplementary=True
        )
        backfill_specs = build_search_specs(
            config, core_families, "backfill_window", include_supplementary=False
        )
        query_snapshot: Dict[str, Any] = {
            "experiment_id": config.experiment_id,
            "created_at": utc_now(),
            "language_policy": config.brief["video_language_policy"],
            "core_search_source": {
                "path": str(config.core_angles_path),
                "sha256": core_sha256,
                "payload": core_payload,
                "execution_note": "Experiment 2 executes each core family's primary query in medium and long duration bands; preserved alternate queries remain non-executable.",
            },
            "supplementary_searches": config.search["supplementary_searches"],
            "primary_planned_searches": [spec.as_dict() for spec in primary_specs],
            "conditional_backfill_planned_searches": [spec.as_dict() for spec in backfill_specs],
            "ranking": config.ranking,
            "eligibility": config.eligibility,
            "backfill_trigger": config.search["backfill_trigger"],
            "backfill_decision": None,
            "executed_searches": [],
        }
        write_json(output_dir / "query_search_config.json", query_snapshot)

        client = Experiment2YouTubeClient(
            api_key=youtube_api_key,
            region_code=str(config.search["region_code"]),
            order=str(config.search["order"]),
            safe_search=str(config.search["safe_search"]),
            max_results=int(config.search["max_results_per_search"]),
            max_retries=int(config.search["max_retries"]),
        )
        primary_matches = client.execute_searches(primary_specs)
        all_matches.extend(primary_matches)
        executed_specs.extend(primary_specs)
        run_log["primary_searches_executed"] = len(primary_specs)
        run_log["primary_raw_search_results"] = len(primary_matches)
        _enrich_new_records(client, all_matches, video_details, channel_details)

        primary_candidates = build_candidates(
            all_matches,
            video_details,
            channel_details,
            config.experiment_id,
            config.eligibility,
            config.ranking,
            int(config.review["description_preview_characters"]),
        )
        primary_ranked = rank_candidates(primary_candidates)
        explicit_primary = sum(
            bool(row["explicit_india_signal"]) for row in primary_ranked
        )
        trigger = config.search["backfill_trigger"]
        backfill_reasons = []
        if len(primary_ranked) < int(trigger["minimum_eligible_primary_candidates"]):
            backfill_reasons.append(
                f"eligible primary candidates {len(primary_ranked)} below {trigger['minimum_eligible_primary_candidates']}"
            )
        if explicit_primary < int(trigger["minimum_explicit_india_primary_candidates"]):
            backfill_reasons.append(
                f"explicit-India primary candidates {explicit_primary} below {trigger['minimum_explicit_india_primary_candidates']}"
            )

        if backfill_reasons:
            backfill_matches = client.execute_searches(backfill_specs)
            all_matches.extend(backfill_matches)
            executed_specs.extend(backfill_specs)
            run_log["backfill_used"] = True
            run_log["backfill_reason"] = "; ".join(backfill_reasons)
            run_log["backfill_searches_executed"] = len(backfill_specs)
            run_log["backfill_raw_search_results"] = len(backfill_matches)
            _enrich_new_records(client, backfill_matches, video_details, channel_details)
        else:
            run_log["backfill_reason"] = (
                f"not required: {len(primary_ranked)} eligible and {explicit_primary} explicit-India primary candidates met thresholds"
            )

        candidates = build_candidates(
            all_matches,
            video_details,
            channel_details,
            config.experiment_id,
            config.eligibility,
            config.ranking,
            int(config.review["description_preview_characters"]),
        )
        ranked = rank_candidates(candidates)
        review = select_review_sample(
            ranked,
            core_family_ids=[family.family_id for family in core_families],
            supplementary_ids=[item["query_id"] for item in config.search["supplementary_searches"]],
            sample_size=int(config.review["sample_size"]),
            maximum_per_channel=int(
                config.review["maximum_videos_per_channel_before_relaxation"]
            ),
        )

        match_rows = [
            {"experiment_id": config.experiment_id, **match} for match in all_matches
        ]
        write_csv(output_dir / "candidate_universe.csv", candidates, CANDIDATE_COLUMNS)
        write_csv(output_dir / "search_video_matches.csv", match_rows, MATCH_COLUMNS)
        write_csv(
            output_dir / "channel_metadata.csv",
            channel_rows(channel_details, config.experiment_id),
            CHANNEL_COLUMNS,
        )
        write_csv(output_dir / "ranked_candidates.csv", ranked, RANKED_COLUMNS)
        write_csv(output_dir / "discovery_review_sample.csv", review, REVIEW_COLUMNS)

        query_snapshot["backfill_decision"] = {
            "used": run_log["backfill_used"],
            "reason": run_log["backfill_reason"],
        }
        query_snapshot["executed_searches"] = [spec.as_dict() for spec in executed_specs]
        write_json(output_dir / "query_search_config.json", query_snapshot)

        missing_video_metadata = len({row["video_id"] for row in all_matches}) - len(
            video_details
        )
        missing_channel_metadata = len(
            {
                str(detail.get("channel_id", ""))
                for detail in video_details.values()
                if detail.get("channel_id")
            }
        ) - len(channel_details)
        deviations = []
        if missing_video_metadata:
            deviations.append(
                f"videos.list metadata unavailable for {missing_video_metadata} discovered videos"
            )
        if missing_channel_metadata:
            deviations.append(
                f"channels.list metadata unavailable for {missing_channel_metadata} channels"
            )
        if len(review) < int(config.review["sample_size"]):
            deviations.append(
                f"review sample contains {len(review)} because only {len(ranked)} ranked candidates were eligible"
            )

        metrics = _candidate_metrics(candidates, ranked)
        run_log.update(metrics)
        run_log.update(
            {
                "status": "completed",
                "ended_at": utc_now(),
                "searches_executed": client.searches_executed,
                "raw_search_results": client.raw_records,
                "review_sample_size": len(review),
                "api_failures": list(client.failures),
                "retry_count": client.retry_count,
                "api_request_counts": {
                    "search_list": client.searches_executed,
                    "videos_list": client.video_detail_requests,
                    "channels_list": client.channel_detail_requests,
                },
                "quota_observation": "No quota issue observed" if not client.failures else "See api_failures",
                "deviations_from_planned_methodology": deviations,
            }
        )
    except Exception as exc:
        run_log.update({"status": "failed", "ended_at": utc_now(), "error": str(exc)})
        if client is not None:
            run_log.update(
                {
                    "searches_executed": client.searches_executed,
                    "raw_search_results": client.raw_records,
                    "api_failures": list(client.failures),
                    "retry_count": client.retry_count,
                }
            )
        write_json(output_dir / "run_log.json", run_log)
        raise

    write_json(output_dir / "run_log.json", run_log)
    return run_log
