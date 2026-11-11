from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import ExperimentConfig
from .discovery import (
    CANDIDATE_COLUMNS,
    MATCH_COLUMNS,
    REVIEW_COLUMNS,
    add_experiment_id,
    deduplicate_candidates,
)
from .output import write_csv, write_json
from .planner import PlannerResult, create_planner
from .sampling import select_review_sample
from .youtube import DiscoveryResult, YouTubeClient


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def initial_run_log(config: ExperimentConfig, started_at: str) -> Dict[str, Any]:
    return {
        "experiment_id": config.experiment_id,
        "status": "running",
        "started_at": started_at,
        "ended_at": None,
        "config": config.as_dict(),
        "planner": {
            "type": config.planning["type"],
            "source_file": str(config.search_angles_path),
            "source_sha256": None,
            "source_metadata": None,
        },
        "search_families": [],
        "number_of_youtube_searches_executed": 0,
        "number_of_raw_returned_video_records": 0,
        "number_of_unique_videos": 0,
        "review_sample_size": 0,
        "api_failures": [],
        "retry_count": 0,
        "deviations_from_planned_methodology": [],
        "error": None,
    }


def run_pipeline(
    config: ExperimentConfig,
    output_dir: Path,
    youtube_api_key: str,
) -> Dict[str, Any]:
    started_at = utc_now()
    run_log = initial_run_log(config, started_at)
    planner_result: Optional[PlannerResult] = None
    discovery_result: Optional[DiscoveryResult] = None
    youtube: Optional[YouTubeClient] = None
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        planner = create_planner(
            planner_type=str(config.planning["type"]),
            search_angles_path=config.search_angles_path,
        )
        planner_result = planner.generate(
            config.brief, int(config.planning["target_search_families"])
        )
        families_payload = [family.as_dict() for family in planner_result.families]
        run_log["planner"].update(
            {
                "source_file": planner_result.source_identifier,
                "source_sha256": planner_result.source_sha256,
                "source_metadata": planner_result.source_metadata,
            }
        )
        run_log["search_families"] = families_payload
        write_json(
            output_dir / "search_families.json",
            {
                "experiment_id": config.experiment_id,
                "loaded_at": planner_result.loaded_at,
                "research_brief": config.brief.as_dict(),
                "planner": {
                    "type": planner_result.planner_type,
                    "source_file": planner_result.source_identifier,
                    "source_sha256": planner_result.source_sha256,
                    "source_metadata": planner_result.source_metadata,
                },
                "search_families": families_payload,
            },
        )

        youtube = YouTubeClient(
            api_key=youtube_api_key,
            region_code=str(config.youtube["region_code"]),
            relevance_language=str(config.youtube["relevance_language"]),
            order=str(config.youtube["order"]),
            max_results=int(config.youtube["max_results_per_query"]),
            max_retries=int(config.youtube["max_retries"]),
        )
        discovery_result = youtube.discover(planner_result.families)
        matches = add_experiment_id(discovery_result.matches, config.experiment_id)
        candidates = deduplicate_candidates(
            discovery_result.matches,
            discovery_result.video_details,
            config.experiment_id,
        )
        review_sample = select_review_sample(
            candidates,
            sample_size=int(config.review["sample_size"]),
            seed=int(config.review["random_seed"]),
        )

        write_csv(output_dir / "search_video_matches.csv", matches, MATCH_COLUMNS)
        write_csv(output_dir / "candidate_videos.csv", candidates, CANDIDATE_COLUMNS)
        write_csv(output_dir / "discovery_review_sample.csv", review_sample, REVIEW_COLUMNS)

        missing_details = len(candidates) - len(discovery_result.video_details)
        deviations: List[str] = []
        if missing_details:
            deviations.append(
                f"Metadata was unavailable from videos.list for {missing_details} discovered videos; "
                "search-result metadata was retained where possible."
            )
        if len(review_sample) < int(config.review["sample_size"]):
            deviations.append(
                f"Review sample contains {len(review_sample)} videos because only "
                f"{len(candidates)} unique candidates were available."
            )

        run_log.update(
            {
                "status": "completed",
                "ended_at": utc_now(),
                "number_of_youtube_searches_executed": discovery_result.searches_executed,
                "number_of_raw_returned_video_records": discovery_result.raw_records,
                "number_of_unique_videos": len(candidates),
                "review_sample_size": len(review_sample),
                "api_failures": discovery_result.api_failures,
                "retry_count": discovery_result.retry_count,
                "deviations_from_planned_methodology": deviations,
            }
        )
    except Exception as exc:
        run_log.update({"status": "failed", "ended_at": utc_now(), "error": str(exc)})
        if discovery_result is not None:
            run_log["api_failures"] = discovery_result.api_failures
            run_log["retry_count"] = discovery_result.retry_count
        elif youtube is not None:
            run_log["number_of_youtube_searches_executed"] = youtube.searches_executed
            run_log["number_of_raw_returned_video_records"] = youtube.raw_records
            run_log["api_failures"] = list(youtube.failures)
            run_log["retry_count"] = youtube.retry_count
        write_json(output_dir / "run_log.json", run_log)
        raise

    write_json(output_dir / "run_log.json", run_log)
    return run_log
