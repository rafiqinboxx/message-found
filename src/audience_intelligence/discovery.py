from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Mapping, Sequence


MATCH_COLUMNS = [
    "experiment_id",
    "family_id",
    "family_name",
    "family_category",
    "query",
    "rank",
    "video_id",
    "result_title",
    "result_channel_id",
    "result_channel_title",
    "result_published_at",
    "fetch_timestamp",
]

CANDIDATE_COLUMNS = [
    "experiment_id",
    "video_id",
    "video_url",
    "title",
    "description",
    "channel_id",
    "channel_title",
    "published_at",
    "duration_iso8601",
    "view_count",
    "comment_count",
    "search_family_count",
    "query_appearance_count",
    "search_family_ids",
    "search_family_names",
    "search_queries",
    "best_result_rank",
    "metadata_fetch_timestamp",
]

REVIEW_COLUMNS = CANDIDATE_COLUMNS + [
    "sample_reason",
    "on_topic",
    "india_relevant",
    "english_relevant",
    "notes",
]


def add_experiment_id(
    matches: Sequence[Mapping[str, Any]], experiment_id: str
) -> List[Dict[str, Any]]:
    return [{"experiment_id": experiment_id, **dict(match)} for match in matches]


def deduplicate_candidates(
    matches: Sequence[Mapping[str, Any]],
    video_details: Mapping[str, Mapping[str, Any]],
    experiment_id: str,
) -> List[Dict[str, Any]]:
    origins: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for match in matches:
        origins[str(match["video_id"])].append(match)

    candidates: List[Dict[str, Any]] = []
    for video_id, video_matches in origins.items():
        detail = dict(video_details.get(video_id, {}))
        first_match = video_matches[0]
        family_ids = list(dict.fromkeys(str(item["family_id"]) for item in video_matches))
        family_names = list(dict.fromkeys(str(item["family_name"]) for item in video_matches))
        queries = list(dict.fromkeys(str(item["query"]) for item in video_matches))
        candidate = {
            "experiment_id": experiment_id,
            "video_id": video_id,
            "video_url": f"https://www.youtube.com/watch?v={video_id}",
            "title": detail.get("title", first_match.get("result_title", "")),
            "description": detail.get("description", ""),
            "channel_id": detail.get(
                "channel_id", first_match.get("result_channel_id", "")
            ),
            "channel_title": detail.get(
                "channel_title", first_match.get("result_channel_title", "")
            ),
            "published_at": detail.get(
                "published_at", first_match.get("result_published_at", "")
            ),
            "duration_iso8601": detail.get("duration_iso8601", ""),
            "view_count": detail.get("view_count"),
            "comment_count": detail.get("comment_count"),
            "search_family_count": len(set(family_ids)),
            "query_appearance_count": len(video_matches),
            "search_family_ids": " | ".join(family_ids),
            "search_family_names": " | ".join(family_names),
            "search_queries": " | ".join(queries),
            "best_result_rank": min(int(item["rank"]) for item in video_matches),
            "metadata_fetch_timestamp": detail.get("metadata_fetch_timestamp", ""),
        }
        candidates.append(candidate)
    return sorted(candidates, key=lambda row: str(row["video_id"]))
