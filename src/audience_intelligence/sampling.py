from __future__ import annotations

import hashlib
from collections import Counter
from datetime import datetime
from typing import Any, Dict, Iterable, List, Mapping, MutableMapping, Sequence, Set, Tuple


def _family_ids(candidate: Mapping[str, Any]) -> Set[str]:
    return {item.strip() for item in str(candidate.get("search_family_ids", "")).split("|") if item.strip()}


def _rank_bucket(candidate: Mapping[str, Any]) -> str:
    rank = int(candidate.get("best_result_rank") or 999)
    if rank <= 10:
        return "rank_01_10"
    if rank <= 25:
        return "rank_11_25"
    return "rank_26_50"


def _date_bucket(candidate: Mapping[str, Any]) -> str:
    raw = str(candidate.get("published_at", ""))
    try:
        year = int(raw[:4])
    except (TypeError, ValueError):
        return "date_unknown"
    if year <= 2018:
        return "date_to_2018"
    if year <= 2021:
        return "date_2019_2021"
    if year <= 2024:
        return "date_2022_2024"
    return "date_2025_plus"


def _comment_bucket(candidate: Mapping[str, Any]) -> str:
    value = candidate.get("comment_count")
    if value is None or value == "":
        return "comments_unknown"
    count = int(value)
    if count == 0:
        return "comments_0"
    if count < 100:
        return "comments_1_99"
    if count < 1000:
        return "comments_100_999"
    return "comments_1000_plus"


def _tie_breaker(video_id: str, seed: int) -> str:
    return hashlib.sha256(f"{seed}:{video_id}".encode("utf-8")).hexdigest()


def select_review_sample(
    candidates: Sequence[Mapping[str, Any]], sample_size: int, seed: int
) -> List[Dict[str, Any]]:
    """Deterministically select a diverse, inspectable sample without relevance scoring."""
    if sample_size <= 0:
        return []
    pool = [dict(candidate) for candidate in candidates]
    target = min(sample_size, len(pool))
    selected: List[Dict[str, Any]] = []
    selected_ids: Set[str] = set()
    covered_families: Set[str] = set()
    channel_counts: Counter[str] = Counter()
    rank_counts: Counter[str] = Counter()
    date_counts: Counter[str] = Counter()
    comment_counts: Counter[str] = Counter()

    all_families = sorted(set().union(*(_family_ids(row) for row in pool)) if pool else set())

    def choose(reason: str, required_family: str = "") -> bool:
        eligible = [
            row
            for row in pool
            if str(row["video_id"]) not in selected_ids
            and (not required_family or required_family in _family_ids(row))
        ]
        if not eligible:
            return False

        def score(row: Mapping[str, Any]) -> Tuple[Any, ...]:
            channel = str(row.get("channel_id") or row.get("channel_title") or "unknown")
            new_families = len(_family_ids(row) - covered_families)
            return (
                -new_families,
                channel_counts[channel],
                rank_counts[_rank_bucket(row)],
                date_counts[_date_bucket(row)],
                comment_counts[_comment_bucket(row)],
                int(row.get("best_result_rank") or 999),
                _tie_breaker(str(row["video_id"]), seed),
            )

        chosen = min(eligible, key=score)
        chosen["sample_reason"] = reason
        for review_field in ("on_topic", "india_relevant", "english_relevant", "notes"):
            chosen[review_field] = ""
        selected.append(chosen)
        selected_ids.add(str(chosen["video_id"]))
        covered_families.update(_family_ids(chosen))
        channel = str(chosen.get("channel_id") or chosen.get("channel_title") or "unknown")
        channel_counts[channel] += 1
        rank_counts[_rank_bucket(chosen)] += 1
        date_counts[_date_bucket(chosen)] += 1
        comment_counts[_comment_bucket(chosen)] += 1
        return True

    for family_id in all_families:
        if len(selected) >= target:
            break
        if family_id not in covered_families:
            choose(f"search-family coverage: {family_id}", required_family=family_id)

    while len(selected) < target:
        if not choose("diversity fill across channel/rank/date/comment bands"):
            break
    return selected
