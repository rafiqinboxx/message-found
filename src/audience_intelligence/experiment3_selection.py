from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Mapping, Sequence, Set, Tuple


PRIMARY_ANGLE_PREFERENCES = {
    "pcos": ("angle-12",),
    "thyroid": ("angle-13",),
    "postpartum": ("angle-11",),
    "midlife": ("angle-14",),
    "thyroid_or_midlife": ("angle-13", "angle-14"),
    "general_difficulty": ("angle-01",),
    "failed_diet": ("angle-03", "angle-04"),
    "regain": ("angle-05",),
    "plateau": ("angle-06",),
    "exercise_without_loss": ("angle-07",),
    "cravings_or_emotional": ("angle-08", "angle-09", "angle-16"),
    "personal": ("angle-02", "angle-15", "angle-18"),
    "conversation": (
        "supplementary-01-weight-loss-podcast",
        "supplementary-02-obesity-podcast",
        "supplementary-03-weight-loss-interview",
        "supplementary-04-personal-journey",
        "supplementary-05-transformation-story",
        "supplementary-06-struggle-discussion",
    ),
}


def _text(row: Mapping[str, Any]) -> str:
    return " ".join(
        str(row.get(field, ""))
        for field in ("title", "description", "tags", "family_names", "content_format_labels")
    ).casefold()


def _origins(row: Mapping[str, Any]) -> Set[str]:
    return {part.strip() for part in str(row.get("family_ids", "")).split("|") if part.strip()}


def candidate_signals(row: Mapping[str, Any]) -> Set[str]:
    text = str(row.get("title", "")).casefold()
    labels = str(row.get("content_format_labels", "")).casefold()
    signals: Set[str] = set()
    if re.search(r"\bpcos\b|\bpcod\b|polycystic", text):
        signals.add("pcos")
    if re.search(r"\bthyroid\b|\bhypothyroid", text):
        signals.add("thyroid")
    if re.search(r"\bpostpartum\b|post[ -]?pregnancy|after pregnancy|c[ -]?section", text):
        signals.add("postpartum")
    if re.search(r"\bmenopause\b|\bperimenopause\b|after 40|midlife", text):
        signals.add("midlife")
    if signals & {"thyroid", "midlife"}:
        signals.add("thyroid_or_midlife")

    if re.search(r"not losing weight|can['’]?t lose weight|losing weight feels impossible|difficulty losing|struggl\w+ (?:to lose|with) weight", text):
        signals.add("general_difficulty")
    if re.search(r"failed? (?:weight loss|diet)|diet(?:s|ing)? fail|why weight loss fails|repeated attempts", text):
        signals.add("failed_diet")
    if re.search(r"weight regain|regain(?:ed|ing)? weight|gained? (?:the )?weight back|keep(?:ing)? weight off|maintain\w*.{0,30}after weight loss|maintain\w*.{0,30}weight loss", text):
        signals.add("regain")
    if re.search(r"weight loss plateau|\bplateau\b|stuck (?:on|in|with).{0,30}weight", text):
        signals.add("plateau")
    if re.search(r"exercise but not losing|gym.{0,30}not losing|not losing weight.{0,50}(?:exercise|gym)|without (?:exercise|workout)|exercise without", text):
        signals.add("exercise_without_loss")
    if re.search(r"food cravings?|emotional eating|food guilt|stress.{0,30}(?:weight|eating)|confidence|self esteem|body image", text):
        signals.add("cravings_or_emotional")

    if re.search(r"\bmy weight loss|\bweight loss journey|\bweight loss story|\b(?:real|personal) (?:weight loss )?transformation|\bi lost \d+|\blost \d+.{0,12}(?:kg|kgs|kilo|lb)|\bfat to fit", text):
        signals.add("personal")
    if any(label in labels for label in ("podcast", "interview", "conversation_or_discussion")):
        signals.add("conversation")
    return signals


def _assign_primary_angle(
    row: Mapping[str, Any], subtopic: str, angle_counts: Counter[str]
) -> str:
    origins = _origins(row)
    preferred = [origin for origin in PRIMARY_ANGLE_PREFERENCES[subtopic] if origin in origins]
    candidates = preferred or sorted(origins)
    if not candidates:
        return "unassigned"
    return min(candidates, key=lambda value: (angle_counts[value], value))


def select_validation_videos(
    rows: Sequence[Mapping[str, Any]], selection_config: Mapping[str, Any]
) -> List[Dict[str, Any]]:
    required_count = int(selection_config["video_count"])
    preferred_comments = int(selection_config["preferred_minimum_comment_count"])
    maximum_per_channel = int(selection_config["maximum_videos_per_channel"])
    eligible = [
        dict(row)
        for row in rows
        if str(row.get("relevance_gate_pass", "")).casefold() == "true"
    ]
    eligible.sort(key=lambda row: int(row["experiment2b_rank"]))
    signals_by_video = {str(row["video_id"]): candidate_signals(row) for row in eligible}

    selected: List[Dict[str, Any]] = []
    selected_ids: Set[str] = set()
    channel_counts: Counter[str] = Counter()
    angle_counts: Counter[str] = Counter()

    for slot in selection_config["slots"]:
        stratum = str(slot["stratum"])
        subtopic = str(slot["subtopic"])
        exact = [
            row
            for row in eligible
            if str(row["video_id"]) not in selected_ids
            and channel_counts[str(row["channel_id"])] < maximum_per_channel
            and subtopic in signals_by_video[str(row["video_id"])]
        ]
        exact_preferred = [
            row for row in exact if int(row.get("comment_count") or 0) >= preferred_comments
        ]
        pool = exact_preferred or exact
        fallback = "none"
        if not pool:
            if stratum == "podcast_interview_conversation":
                stratum_signals = {"conversation"}
            elif stratum == "personal_journey_transformation":
                stratum_signals = {"personal"}
            elif stratum == "condition_specific":
                stratum_signals = {"pcos", "thyroid", "postpartum", "midlife"}
            else:
                stratum_signals = {"general_difficulty", "failed_diet", "regain", "plateau", "exercise_without_loss", "cravings_or_emotional"}
            pool = [
                row
                for row in eligible
                if str(row["video_id"]) not in selected_ids
                and channel_counts[str(row["channel_id"])] < maximum_per_channel
                and bool(stratum_signals & signals_by_video[str(row["video_id"])])
            ]
            preferred_pool = [
                row for row in pool if int(row.get("comment_count") or 0) >= preferred_comments
            ]
            pool = preferred_pool or pool
            fallback = "stratum_fallback"
        if not pool:
            raise ValueError(f"No candidate available for selection slot {slot['slot_id']}")
        pool.sort(
            key=lambda row: (
                channel_counts[str(row["channel_id"])],
                int(row["experiment2b_rank"]),
            )
        )
        chosen = pool[0]
        primary_angle = _assign_primary_angle(chosen, subtopic, angle_counts)
        angle_counts[primary_angle] += 1
        channel_counts[str(chosen["channel_id"])] += 1
        selected_ids.add(str(chosen["video_id"]))
        output = dict(chosen)
        output.update(
            {
                "selection_rank": len(selected) + 1,
                "selection_slot_id": slot["slot_id"],
                "selection_stratum": stratum,
                "selection_subtopic": subtopic,
                "selection_primary_angle": primary_angle,
                "selection_signals": " | ".join(sorted(signals_by_video[str(chosen["video_id"])])),
                "meets_preferred_comment_threshold": int(chosen.get("comment_count") or 0) >= preferred_comments,
                "selection_fallback": fallback,
                "selection_reason": (
                    f"Passed Experiment 2B gate; deterministic slot={slot['slot_id']}; "
                    f"source-quality rank={chosen['experiment2b_rank']}; existing comments={chosen.get('comment_count') or 0}; "
                    f"primary angle={primary_angle}; channel cap {channel_counts[str(chosen['channel_id'])]}/{maximum_per_channel}."
                ),
            }
        )
        selected.append(output)

    if len(selected) != required_count:
        raise ValueError(f"Expected {required_count} selected videos, got {len(selected)}")
    return selected
