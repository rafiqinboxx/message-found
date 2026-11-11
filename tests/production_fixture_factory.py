from __future__ import annotations

from typing import Any, Dict, List


def make_landscape_fixture(*, source_count: int = 60, sparse: bool = False) -> Dict[str, Any]:
    family_count = 12
    families = [
        {
            "family_id": f"F{index + 1:02d}",
            "concept": f"semantic lived-experience concept {index + 1}",
            "query": f"type 2 diabetes India experience concept {index + 1}",
            "source_format_intent": "conversation",
        }
        for index in range(family_count)
    ]
    videos: List[Dict[str, Any]] = []
    assessments: Dict[str, Dict[str, str]] = {}
    pages: Dict[str, List[List[Dict[str, Any]]]] = {}
    analyses: Dict[str, Dict[str, str]] = {}
    inaccessible: List[str] = []
    relevant_count = source_count if sparse else source_count - 8

    for source_index in range(source_count):
        video_id = f"landscape_{source_index:03d}"
        relevant = source_index < relevant_count
        videos.append({
            "video_id": video_id,
            "channel_id": f"channel_{source_index:03d}",
            "channel_name": f"Fixture Channel {source_index:03d}",
            "title": f"Living with Type 2 diabetes source {source_index:03d}",
            "description": "A semantic patient, family or expert conversation about daily management.",
            "view_count": max(500, 5_000_000 - source_index * 80_000),
            "comment_count": 2000 if source_index == 10 and not sparse else (
                25 if source_index in {48, 49} and not sparse else 500
            ),
            "duration_seconds": 1800,
            "publish_date": "2026-06-01",
            "source_url": f"https://www.youtube.com/watch?v={video_id}",
            "search_family_ids": [f"F{source_index % family_count + 1:02d}"],
        })
        if not relevant:
            relevance = "ADJACENT" if source_index < source_count - 4 else "IRRELEVANT"
            assessments[video_id] = {"relevance": relevance, "reason_short": "Fixture boundary source."}
            continue
        assessments[video_id] = {
            "relevance": "RELEVANT",
            "reason_short": "Substantively about lived Type 2 diabetes management.",
        }
        if not sparse and source_index in {50, 51}:
            inaccessible.append(video_id)
            continue

        rows: List[Dict[str, Any]] = []
        if sparse:
            comment_total = 450
        elif source_index == 10:
            # Adversarially large and productive: it must not monopolize a
            # retained adaptive allocation while broad alternatives exist.
            comment_total = 600
        elif source_index in {48, 49}:
            comment_total = 25
        else:
            comment_total = 130
        for comment_index in range(comment_total):
            comment_id = f"c_{source_index:03d}_{comment_index:04d}"
            if comment_index % 37 == 0:
                rows.append({
                    "comment_id": comment_id,
                    "comment_text": "🔥🔥",
                    "published_at": "2026-07-01",
                    "like_count": 0,
                })
                continue
            if sparse:
                primary = (comment_index + source_index) % (4 + source_index) == 0
            elif source_index < 10:
                primary = comment_index % 50 == 1
            elif source_index < 40:
                primary = comment_index % 5 == 1
            else:
                primary = comment_index % 10 == 1
            if primary:
                text = f"Source {source_index}: I follow the routine but work and family meals still disrupt my sugar every week {comment_index}."
                relevance, richness = "PRIMARY", "MEDIUM"
                reason = "Specific recurring management friction."
            else:
                text = f"Source {source_index} relevant discussion comment {comment_index}."
                relevance, richness = "LOW", "LOW"
                reason = "Relevant conversation without lived evidence."
            rows.append({
                "comment_id": comment_id,
                "comment_text": text,
                "published_at": "2026-07-01",
                "like_count": comment_index % 7,
            })
            analyses[comment_id] = {
                "relevance": relevance,
                "evidence_basis": "DIRECT",
                "richness": richness,
                "language": "English",
                "reason_short": reason,
            }
        pages[video_id] = [rows[index:index + 50] for index in range(0, len(rows), 50)]

    return {
        "interpretation": {
            "status": "PROCEED",
            "interpreted_topic": "day-to-day lived experience of managing Type 2 diabetes",
            "ambiguity_reason": "",
            "clarification_question": "",
        },
        "search_families": families,
        "raw_videos_discovered": source_count * 7,
        "videos": videos,
        "source_assessments": assessments,
        "inaccessible_video_ids": inaccessible,
        "comment_pages": pages,
        "comment_analyses": analyses,
    }
