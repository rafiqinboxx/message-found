from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence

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


class SemanticProvider(Protocol):
    provider_name: str
    model_name: str

    def interpret_topic(self, request: ResearchRequest) -> TopicInterpretation:
        ...

    def plan_searches(
        self, request: ResearchRequest, interpretation: TopicInterpretation, family_count: int
    ) -> List[SearchFamily]:
        ...

    def assess_sources(
        self,
        request: ResearchRequest,
        interpretation: TopicInterpretation,
        videos: Sequence[VideoMetadata],
    ) -> List[SourceAssessment]:
        ...

    def analyze_comments(
        self,
        request: ResearchRequest,
        interpretation: TopicInterpretation,
        comments: Sequence[CommentRecord],
    ) -> List[CommentAnalysis]:
        ...

    def telemetry(self) -> List[Dict[str, Any]]:
        ...


class ConversationGateway(Protocol):
    platform_name: str

    def discover_videos(
        self,
        families: Sequence[SearchFamily],
        market: str,
        results_per_family: int,
    ) -> List[VideoMetadata]:
        ...

    def fetch_comment_page(
        self,
        video: VideoMetadata,
        page_token: Optional[str],
        page_size: int,
        order: str,
    ) -> CommentPage:
        ...

    def telemetry(self) -> List[Dict[str, Any]]:
        ...
