from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Mapping, Sequence, Set

from .experiment3_selection import candidate_signals


CONTENT_TYPES = (
    "condition_specific",
    "struggle_failure_regain",
    "personal_journey_transformation",
    "podcast_interview_conversation",
)

TYPE_SIGNALS = {
    "condition_specific": {"pcos", "thyroid", "postpartum", "midlife", "thyroid_or_midlife"},
    "struggle_failure_regain": {
        "general_difficulty", "failed_diet", "regain", "plateau",
        "exercise_without_loss", "cravings_or_emotional",
    },
    "personal_journey_transformation": {"personal"},
    "podcast_interview_conversation": {"conversation"},
}


def _origins(row: Mapping[str, Any]) -> List[str]:
    return sorted({part.strip() for part in str(row.get("family_ids", "")).split("|") if part.strip()})


def _primary_origin(row: Mapping[str, Any], counts: Counter[str]) -> str:
    origins = _origins(row)
    if not origins:
        return "unassigned"
    return min(origins, key=lambda value: (counts[value], value))


def _matching_type(row: Mapping[str, Any], content_type: str) -> bool:
    return bool(candidate_signals(row) & TYPE_SIGNALS[content_type])


def select_probe_videos(
    source_rows: Sequence[Mapping[str, Any]],
    experiment3_rows: Sequence[Mapping[str, Any]],
    config: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    total = int(config["video_count"])
    include_e3 = int(config["experiment3_video_count"])
    maximum_per_channel = int(config["maximum_videos_per_channel"])
    target_per_type = int(config["target_per_content_type"])
    preferred_comments = int(config["preferred_existing_comment_count"])
    eligible = [dict(row) for row in source_rows if str(row.get("relevance_gate_pass", "")).casefold() == "true"]
    eligible.sort(key=lambda row: int(row["experiment2b_rank"]))
    by_id = {str(row["video_id"]): row for row in eligible}

    selected: List[Dict[str, Any]] = []
    selected_ids: Set[str] = set()
    channel_counts: Counter[str] = Counter()
    type_counts: Counter[str] = Counter()
    origin_counts: Counter[str] = Counter()

    def add(row: Mapping[str, Any], content_type: str, continuity: bool, fallback: str = "none") -> None:
        video_id = str(row["video_id"])
        channel_id = str(row["channel_id"])
        if video_id in selected_ids or channel_counts[channel_id] >= maximum_per_channel:
            raise ValueError(f"Invalid duplicate/channel-cap selection for {video_id}")
        origin = _primary_origin(row, origin_counts)
        origin_counts[origin] += 1
        type_counts[content_type] += 1
        channel_counts[channel_id] += 1
        selected_ids.add(video_id)
        output = dict(row)
        output.update({
            "probe_selection_rank": len(selected) + 1,
            "probe_content_type": content_type,
            "probe_primary_origin": origin,
            "included_from_experiment3": continuity,
            "probe_selection_fallback": fallback,
            "probe_selection_reason": (
                f"Passed Experiment 2B gate; {'included Experiment 3 validation video' if continuity else 'deterministic diversity addition'}; "
                f"content type={content_type}; Experiment 2B rank={row['experiment2b_rank']}; "
                f"existing comments={row.get('comment_count') or 0}; primary origin={origin}; "
                f"channel cap={channel_counts[channel_id]}/{maximum_per_channel}."
            ),
        })
        selected.append(output)

    if len(experiment3_rows) != include_e3:
        raise ValueError(f"Expected {include_e3} Experiment 3 videos, found {len(experiment3_rows)}")
    for prior in sorted(experiment3_rows, key=lambda row: int(row["selection_rank"])):
        source = by_id.get(str(prior["video_id"]))
        if source is None:
            raise ValueError(f"Experiment 3 video missing from Experiment 2B source: {prior['video_id']}")
        add(source, str(prior["selection_stratum"]), True)

    while len(selected) < total:
        progressed = False
        for content_type in CONTENT_TYPES:
            if type_counts[content_type] >= target_per_type:
                continue
            pool = [
                row for row in eligible
                if str(row["video_id"]) not in selected_ids
                and channel_counts[str(row["channel_id"])] < maximum_per_channel
                and _matching_type(row, content_type)
            ]
            if not pool:
                continue
            pool.sort(key=lambda row: (
                channel_counts[str(row["channel_id"])],
                0 if int(row.get("comment_count") or 0) >= preferred_comments else 1,
                min((origin_counts[o] for o in _origins(row)), default=0),
                int(row["experiment2b_rank"]),
            ))
            add(pool[0], content_type, False)
            progressed = True
            if len(selected) >= total:
                break
        if not progressed:
            break
    if len(selected) < total:
        remaining = [
            row for row in eligible
            if str(row["video_id"]) not in selected_ids
            and channel_counts[str(row["channel_id"])] < maximum_per_channel
        ]
        for row in remaining:
            matches = [content_type for content_type in CONTENT_TYPES if _matching_type(row, content_type)]
            content_type = min(matches or list(CONTENT_TYPES), key=lambda value: (type_counts[value], value))
            add(row, content_type, False, "balanced_type_fallback")
            if len(selected) >= total:
                break
    if len(selected) != total:
        raise ValueError(f"Expected {total} probe videos, selected {len(selected)}")
    return selected

