from __future__ import annotations

import html
import re
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Set, Tuple


INDIA_TERMS = (
    "india",
    "indian",
    "bharat",
    "desi",
    "भारत",
    "भारतीय",
    "delhi",
    "new delhi",
    "mumbai",
    "maharashtra",
    "bengaluru",
    "bangalore",
    "karnataka",
    "chennai",
    "tamil nadu",
    "hyderabad",
    "telangana",
    "kolkata",
    "west bengal",
    "pune",
    "ahmedabad",
    "gujarat",
    "kerala",
    "kochi",
    "jaipur",
    "rajasthan",
    "lucknow",
    "uttar pradesh",
    "chandigarh",
    "goa",
    "gurgaon",
    "gurugram",
    "noida",
    "indore",
    "bhopal",
    "madhya pradesh",
    "patna",
    "bihar",
    "bhubaneswar",
    "odisha",
    "assam",
    "guwahati",
    "srinagar",
    "jammu",
)


def parse_iso8601_duration(value: str) -> int | None:
    match = re.fullmatch(
        r"P(?:(?P<days>\d+)D)?T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?",
        value or "",
    )
    if not match:
        return None
    parts = {key: int(raw or 0) for key, raw in match.groupdict().items()}
    return (
        parts["days"] * 86400
        + parts["hours"] * 3600
        + parts["minutes"] * 60
        + parts["seconds"]
    )


def _clean_text(value: Any) -> str:
    return " ".join(html.unescape(str(value or "")).split())


def description_preview(value: Any, limit: int) -> str:
    cleaned = _clean_text(value)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 3)].rstrip() + "..."


def _matched_india_terms(value: str) -> List[str]:
    lowered = value.casefold()
    matches = []
    for term in INDIA_TERMS:
        pattern = rf"(?<!\w){re.escape(term.casefold())}(?!\w)"
        if re.search(pattern, lowered):
            matches.append(term)
    return matches


def _format_labels(title: str, description: str) -> List[str]:
    text = f"{title} {description}".casefold()
    labels: List[str] = []
    if re.search(r"\bpodcast\b", text):
        labels.append("podcast")
    if re.search(r"\binterview\b|\bin conversation\b", text):
        labels.append("interview")
    if re.search(r"\bconversation\b|\bdiscussion\b|\broundtable\b", text):
        labels.append("conversation_or_discussion")
    if re.search(r"\bjourney\b|\bmy weight loss\b|\bpersonal story\b|\bexperience\b", text):
        labels.append("personal_journey_or_experience")
    if re.search(r"\btransformation\b|\bbefore and after\b", text):
        labels.append("transformation_story")
    return labels


def _unique(values: Iterable[str]) -> List[str]:
    return list(dict.fromkeys(value for value in values if value))


def _int_or_none(value: Any) -> int | None:
    if value in (None, ""):
        return None
    return int(value)


def _age_days(published_at: str, as_of: str) -> int:
    published = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    reference = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
    return max(0, (reference - published).days)


def _score_recency(age_days: int) -> int:
    if age_days <= 90:
        return 20
    if age_days <= 180:
        return 18
    if age_days <= 270:
        return 16
    if age_days <= 365:
        return 14
    if age_days <= 548:
        return 10
    return 7


def _score_comments(comment_count: int | None) -> int:
    if not comment_count:
        return 0
    if comment_count >= 1000:
        return 15
    if comment_count >= 300:
        return 13
    if comment_count >= 100:
        return 11
    if comment_count >= 30:
        return 9
    if comment_count >= 10:
        return 7
    return 4


def _score_reach(subscriber_count: int | None) -> int:
    if not subscriber_count:
        return 0
    if subscriber_count >= 1_000_000:
        return 10
    if subscriber_count >= 250_000:
        return 8
    if subscriber_count >= 50_000:
        return 6
    if subscriber_count >= 10_000:
        return 4
    return 2


def _score_depth(duration_seconds: int | None, labels: Sequence[str]) -> int:
    if duration_seconds is None:
        duration_score = 0
    elif duration_seconds >= 2400:
        duration_score = 15
    elif duration_seconds >= 1200:
        duration_score = 14
    elif duration_seconds >= 480:
        duration_score = 11
    elif duration_seconds >= 300:
        duration_score = 7
    else:
        duration_score = 0
    if any(label in labels for label in ("podcast", "interview", "conversation_or_discussion")):
        format_score = 5
    elif any(label in labels for label in ("personal_journey_or_experience", "transformation_story")):
        format_score = 3
    else:
        format_score = 0
    return min(20, duration_score + format_score)


def build_candidates(
    matches: Sequence[Mapping[str, Any]],
    video_details: Mapping[str, Mapping[str, Any]],
    channel_details: Mapping[str, Mapping[str, Any]],
    experiment_id: str,
    eligibility_config: Mapping[str, Any],
    ranking_config: Mapping[str, Any],
    preview_characters: int,
) -> List[Dict[str, Any]]:
    origins: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for match in matches:
        origins[str(match["video_id"])].append(match)

    as_of = str(ranking_config["as_of"])
    min_duration = int(eligibility_config["minimum_duration_seconds"])
    require_comments = bool(eligibility_config["require_positive_comment_count"])
    specialized_terms = [
        str(term).casefold() for term in eligibility_config["specialized_topic_exclusions"]
    ]
    candidates: List[Dict[str, Any]] = []

    for video_id, video_matches in origins.items():
        detail = dict(video_details.get(video_id, {}))
        first = video_matches[0]
        channel_id = str(detail.get("channel_id") or first.get("result_channel_id", ""))
        channel = dict(channel_details.get(channel_id, {}))
        title = _clean_text(detail.get("title") or first.get("result_title", ""))
        description = str(detail.get("description", ""))
        channel_title = _clean_text(
            channel.get("channel_title")
            or detail.get("channel_title")
            or first.get("result_channel_title", "")
        )
        channel_description = str(channel.get("channel_description", ""))
        tags_list = [str(tag) for tag in detail.get("tags", [])]
        published_at = str(detail.get("published_at") or first.get("result_published_at", ""))
        duration_iso = str(detail.get("duration_iso8601", ""))
        duration_seconds = parse_iso8601_duration(duration_iso)
        comment_count = _int_or_none(detail.get("comment_count"))
        subscriber_count = _int_or_none(channel.get("subscriber_count"))
        age_days = _age_days(published_at, as_of)

        title_terms = _matched_india_terms(title)
        description_terms = _matched_india_terms(description)
        tag_terms = _matched_india_terms(" ".join(tags_list))
        channel_terms = _matched_india_terms(f"{channel_title} {channel_description}")
        matched_terms = _unique(title_terms + description_terms + tag_terms + channel_terms)
        channel_country = str(channel.get("channel_country", ""))
        country_is_india = channel_country.upper() == "IN"
        video_has_explicit_geo = bool(title_terms or description_terms or tag_terms)
        channel_has_explicit_geo = bool(channel_terms)
        query_has_geo = any(
            _matched_india_terms(str(match.get("query", ""))) for match in video_matches
        )
        india_score = min(
            25,
            (16 if country_is_india else 0)
            + (6 if video_has_explicit_geo else 0)
            + (5 if channel_has_explicit_geo else 0)
            + (1 if query_has_geo else 0),
        )
        explicit_india = country_is_india or video_has_explicit_geo or channel_has_explicit_geo
        india_level = "explicit" if explicit_india else ("search-origin-only" if query_has_geo else "unknown")
        india_signals = [
            f"channel_country={channel_country.upper() if channel_country else 'unknown'}"
        ]
        if title_terms:
            india_signals.append("title_terms=" + ",".join(title_terms))
        if description_terms:
            india_signals.append("description_terms=" + ",".join(description_terms))
        if tag_terms:
            india_signals.append("tag_terms=" + ",".join(tag_terms))
        if channel_terms:
            india_signals.append("channel_terms=" + ",".join(channel_terms))
        if query_has_geo:
            india_signals.append("india_focused_search_origin")

        labels = _format_labels(title, description)
        long_form_candidate = bool(
            (duration_seconds is not None and duration_seconds >= 1200)
            or any(
                label in labels
                for label in (
                    "podcast",
                    "interview",
                    "conversation_or_discussion",
                    "personal_journey_or_experience",
                )
            )
        )
        combined_topic_text = f"{title} {description}".casefold()
        specialized_matches = [term for term in specialized_terms if term in combined_topic_text]
        exclusions: List[str] = []
        if duration_seconds is None:
            exclusions.append("duration_unavailable")
        elif duration_seconds < min_duration:
            exclusions.append("shorts_or_very_short_under_5_minutes")
        if require_comments and comment_count is None:
            exclusions.append("comment_count_unavailable")
        elif require_comments and comment_count <= 0:
            exclusions.append("no_comment_activity")
        if specialized_matches:
            exclusions.append("specialized_topic=" + ",".join(specialized_matches))
        eligible = not exclusions

        core_ids = _unique(
            str(item.get("family_id", ""))
            for item in video_matches
            if item.get("source_type") == "core_angle"
        )
        supplementary_ids = _unique(
            str(item.get("family_id", ""))
            for item in video_matches
            if item.get("source_type") == "supplementary"
        )
        best_rank = min(int(item["rank_within_search"]) for item in video_matches)
        distinct_queries = _unique(str(item["query"]) for item in video_matches)
        research_score = min(
            10,
            5
            + (2 if len(distinct_queries) > 1 else 0)
            + (3 if best_rank <= 10 else 2 if best_rank <= 25 else 1),
        )
        recency_score = _score_recency(age_days)
        depth_score = _score_depth(duration_seconds, labels)
        comment_score = _score_comments(comment_count)
        reach_score = _score_reach(subscriber_count)
        score = (
            india_score
            + recency_score
            + depth_score
            + comment_score
            + reach_score
            + research_score
        )
        discovery_windows = _unique(str(item["discovery_window"]) for item in video_matches)
        primary = "primary_last_12_months" in discovery_windows
        duration_minutes = round(duration_seconds / 60, 1) if duration_seconds is not None else None
        why_parts = [
            f"India {india_score}/25 ({india_level})",
            f"recency {recency_score}/20 ({age_days} days)",
            f"depth {depth_score}/20 ({duration_minutes if duration_minutes is not None else 'unknown'} min)",
            f"comments {comment_score}/15 ({comment_count if comment_count is not None else 'unavailable'})",
            f"reach {reach_score}/10 ({subscriber_count if subscriber_count is not None else 'unknown'} subscribers)",
            f"research {research_score}/10 (best search rank {best_rank})",
        ]
        if labels:
            why_parts.append("formats=" + ",".join(labels))

        candidates.append(
            {
                "experiment_id": experiment_id,
                "video_id": video_id,
                "video_url": f"https://www.youtube.com/watch?v={video_id}",
                "title": title,
                "description": description,
                "description_preview": description_preview(description, preview_characters),
                "channel_id": channel_id,
                "channel_title": channel_title,
                "channel_country": channel_country or "unknown",
                "subscriber_count": subscriber_count,
                "hidden_subscriber_count": bool(channel.get("hidden_subscriber_count", False)),
                "channel_view_count": _int_or_none(channel.get("channel_view_count")),
                "channel_video_count": _int_or_none(channel.get("channel_video_count")),
                "published_at": published_at,
                "published_date": published_at[:10],
                "age_days": age_days,
                "discovery_window": "primary_last_12_months" if primary else "backfill_13_to_24_months",
                "is_backfill_only": not primary,
                "duration_iso8601": duration_iso,
                "duration_seconds": duration_seconds,
                "duration_minutes": duration_minutes,
                "view_count": _int_or_none(detail.get("view_count")),
                "comment_count": comment_count,
                "default_language": detail.get("default_language", ""),
                "default_audio_language": detail.get("default_audio_language", ""),
                "tags": " | ".join(tags_list),
                "search_appearance_count": len(video_matches),
                "distinct_query_count": len(distinct_queries),
                "core_angle_count": len(core_ids),
                "supplementary_query_count": len(supplementary_ids),
                "family_ids": " | ".join(_unique(core_ids + supplementary_ids)),
                "family_names": " | ".join(
                    _unique(str(item["family_name"]) for item in video_matches)
                ),
                "search_ids": " | ".join(
                    _unique(str(item["search_id"]) for item in video_matches)
                ),
                "search_queries": " | ".join(distinct_queries),
                "query_groups": " | ".join(
                    _unique(str(item["query_group"]) for item in video_matches)
                ),
                "duration_filters": " | ".join(
                    _unique(str(item["duration_filter"]) for item in video_matches)
                ),
                "best_search_rank": best_rank,
                "india_signal_level": india_level,
                "explicit_india_signal": explicit_india,
                "india_signals": " | ".join(india_signals),
                "india_matched_terms": " | ".join(matched_terms),
                "content_format_labels": " | ".join(labels),
                "long_form_or_conversation_candidate": long_form_candidate,
                "eligible_for_ranked_universe": eligible,
                "exclusion_reasons": " | ".join(exclusions),
                "score_india_relevance": india_score,
                "score_recency": recency_score,
                "score_video_depth_and_format": depth_score,
                "score_comment_activity": comment_score,
                "score_creator_reach": reach_score,
                "score_research_relevance": research_score,
                "rank_score": score,
                "score_breakdown": (
                    f"india={india_score};recency={recency_score};depth_format={depth_score};"
                    f"comments={comment_score};creator_reach={reach_score};research={research_score}"
                ),
                "why_ranked": "; ".join(why_parts),
                "metadata_fetch_timestamp": detail.get("metadata_fetch_timestamp", ""),
            }
        )
    return sorted(candidates, key=lambda row: str(row["video_id"]))


def rank_candidates(candidates: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    eligible = [dict(row) for row in candidates if row["eligible_for_ranked_universe"]]
    eligible.sort(
        key=lambda row: (
            -int(row["rank_score"]),
            -int(row.get("comment_count") or 0),
            -int(row.get("subscriber_count") or 0),
            int(row["age_days"]),
            str(row["video_id"]),
        )
    )
    for rank, row in enumerate(eligible, 1):
        row["rank"] = rank
    return eligible


def select_review_sample(
    ranked: Sequence[Mapping[str, Any]],
    core_family_ids: Sequence[str],
    supplementary_ids: Sequence[str],
    sample_size: int,
    maximum_per_channel: int,
) -> List[Dict[str, Any]]:
    selected: List[Dict[str, Any]] = []
    selected_ids: Set[str] = set()
    channel_counts: Counter[str] = Counter()

    def origins(row: Mapping[str, Any]) -> Set[str]:
        return {part.strip() for part in str(row["family_ids"]).split("|") if part.strip()}

    def add(row: Mapping[str, Any], reason: str) -> None:
        chosen = dict(row)
        chosen["why_selected"] = reason
        chosen["on_topic"] = ""
        chosen["india_relevant"] = ""
        chosen["notes"] = ""
        selected.append(chosen)
        selected_ids.add(str(chosen["video_id"]))
        channel_counts[str(chosen["channel_id"])] += 1

    def choose_for_origin(origin_id: str, label: str) -> None:
        for row in ranked:
            if str(row["video_id"]) in selected_ids or origin_id not in origins(row):
                continue
            if channel_counts[str(row["channel_id"])] >= maximum_per_channel:
                continue
            add(row, label)
            return

    for family_id in core_family_ids:
        if len(selected) >= sample_size:
            break
        choose_for_origin(family_id, f"top-ranked coverage for core angle {family_id}")
    for query_id in supplementary_ids:
        if len(selected) >= sample_size:
            break
        choose_for_origin(query_id, f"top-ranked coverage for supplementary search {query_id}")

    for row in ranked:
        if len(selected) >= sample_size:
            break
        if str(row["video_id"]) in selected_ids:
            continue
        if channel_counts[str(row["channel_id"])] >= maximum_per_channel:
            continue
        add(row, "highest remaining transparent rank with channel-diversity cap")
    for row in ranked:
        if len(selected) >= sample_size:
            break
        if str(row["video_id"]) not in selected_ids:
            add(row, "highest remaining transparent rank after channel-cap relaxation")
    return selected


def channel_rows(
    channel_details: Mapping[str, Mapping[str, Any]], experiment_id: str
) -> List[Dict[str, Any]]:
    return sorted(
        ({"experiment_id": experiment_id, **dict(row)} for row in channel_details.values()),
        key=lambda row: str(row["channel_id"]),
    )
