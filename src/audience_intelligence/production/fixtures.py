from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from .models import (
    CommentAnalysis,
    CommentPage,
    CommentRecord,
    ResearchRequest,
    SearchFamily,
    SourceAssessment,
    TopicInterpretation,
    VideoMetadata,
)


def load_fixture(path: Path) -> Dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("production fixture must be an object")
    return payload


class FixtureSemanticProvider:
    provider_name = "fixture"
    model_name = "fixture-semantic-model"

    def __init__(self, payload: Mapping[str, Any]) -> None:
        self.payload = payload
        self.calls: List[Dict[str, Any]] = []
        self.analyzed_comment_ids: List[str] = []
        self._spend_ceiling: Optional[float] = None
        self._estimated_spend = 0.0

    def configure_spend_limit(
        self, cost_purpose: str, ceiling_usd: float, spent_so_far_usd: float = 0.0
    ) -> None:
        self._spend_ceiling = ceiling_usd if cost_purpose == "TEST" else None
        self._estimated_spend = spent_so_far_usd

    def estimated_spend_usd(self) -> float:
        return self._estimated_spend

    def interpret_topic(self, request: ResearchRequest) -> TopicInterpretation:
        self._record("topic_interpretation", 1)
        return TopicInterpretation(**self.payload["interpretation"])

    def plan_searches(
        self, request: ResearchRequest, interpretation: TopicInterpretation, family_count: int
    ) -> List[SearchFamily]:
        self._record("semantic_search_planning", 1)
        rows = [SearchFamily(**row) for row in self.payload["search_families"]]
        return rows[:family_count]

    def assess_sources(
        self,
        request: ResearchRequest,
        interpretation: TopicInterpretation,
        videos: Sequence[VideoMetadata],
    ) -> List[SourceAssessment]:
        self._record("source_relevance", len(videos))
        configured = self.payload["source_assessments"]
        return [SourceAssessment(video_id=video.video_id, **configured[video.video_id]) for video in videos]

    def analyze_comments(
        self,
        request: ResearchRequest,
        interpretation: TopicInterpretation,
        comments: Sequence[CommentRecord],
    ) -> List[CommentAnalysis]:
        ids = [comment.comment_id for comment in comments]
        repeated = set(ids).intersection(self.analyzed_comment_ids)
        if repeated:
            raise AssertionError(f"fixture classifier received a comment twice: {sorted(repeated)}")
        self.analyzed_comment_ids.extend(ids)
        self._record("comment_analysis", len(comments))
        configured = self.payload["comment_analyses"]
        return [CommentAnalysis(comment_id=comment.comment_id, **configured[comment.comment_id]) for comment in comments]

    def telemetry(self) -> List[Dict[str, Any]]:
        return list(self.calls)

    def _record(self, stage: str, comments: int) -> None:
        call_cost = float(self.payload.get("mock_cost_per_call_usd", 0.0))
        if self._spend_ceiling is not None and self._estimated_spend >= self._spend_ceiling:
            raise RuntimeError("TEST model spend ceiling already reached")
        self._estimated_spend += call_cost
        self.calls.append(
            {
                "provider": self.provider_name,
                "model": self.model_name,
                "stage": stage,
                "input_tokens": comments * 10,
                "cached_input_tokens": 0,
                "output_tokens": comments * 3,
                "reasoning_tokens": 0,
                "provider_reported_cost_usd": 0.0,
                "estimated_cost_usd": call_cost,
                "wall_clock_seconds": 0.001,
                "comments_processed": comments if stage == "comment_analysis" else 0,
            }
        )


class FixtureConversationGateway:
    platform_name = "youtube_fixture"

    def __init__(self, payload: Mapping[str, Any]) -> None:
        self.payload = payload
        self.calls: List[Dict[str, Any]] = []
        self.page_calls_by_video: Dict[str, int] = {}

    def discover_videos(
        self,
        families: Sequence[SearchFamily],
        market: str,
        results_per_family: int,
    ) -> List[VideoMetadata]:
        self.calls.append({"stage": "discovery", "call_count": 1, "network": False})
        self.calls.append({
            "stage": "discovery_summary",
            "raw_videos_discovered": int(
                self.payload.get("raw_videos_discovered", len(self.payload["videos"]))
            ),
            "network": False,
        })
        return [VideoMetadata.from_mapping(row) for row in self.payload["videos"]]

    def fetch_comment_page(
        self,
        video: VideoMetadata,
        page_token: Optional[str],
        page_size: int,
        order: str,
    ) -> CommentPage:
        offset = int(page_token or 0)
        self.page_calls_by_video[video.video_id] = self.page_calls_by_video.get(video.video_id, 0) + 1
        self.calls.append(
            {"stage": "comment_page", "video_id": video.video_id, "offset": offset, "network": False}
        )
        inaccessible = set(self.payload.get("inaccessible_video_ids", []))
        if video.video_id in inaccessible:
            return CommentPage(video.video_id, [], None, False, "COMMENTS_DISABLED_FIXTURE")
        pages = self.payload.get("comment_pages", {}).get(video.video_id, [])
        flattened = [row for page in pages for row in page]
        if offset >= len(flattened):
            return CommentPage(video.video_id, [], None, True, "")
        rows = flattened[offset:offset + page_size]
        comments = [
            CommentRecord.from_mapping(
                {
                    **row,
                    "video_id": video.video_id,
                    "channel_id": video.channel_id,
                    "channel_name": video.channel_name,
                    "video_title": video.title,
                    "source_url": video.source_url,
                }
            )
            for row in rows
        ]
        next_offset = offset + len(rows)
        next_token = str(next_offset) if next_offset < len(flattened) else None
        return CommentPage(video.video_id, comments, next_token)

    def telemetry(self) -> List[Dict[str, Any]]:
        return list(self.calls)
