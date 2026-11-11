from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict


@dataclass(frozen=True)
class SearchSpec:
    search_id: str
    query_group: str
    source_type: str
    family_id: str
    family_name: str
    query: str
    discovery_window: str
    published_after: str
    published_before: str
    duration_filter: str

    def as_dict(self) -> Dict[str, Any]:
        return {
            "search_id": self.search_id,
            "query_group": self.query_group,
            "source_type": self.source_type,
            "family_id": self.family_id,
            "family_name": self.family_name,
            "query": self.query,
            "discovery_window": self.discovery_window,
            "published_after": self.published_after,
            "published_before": self.published_before,
            "duration_filter": self.duration_filter,
        }


MATCH_COLUMNS = [
    "experiment_id",
    "search_id",
    "query_group",
    "source_type",
    "family_id",
    "family_name",
    "query",
    "discovery_window",
    "published_after",
    "published_before",
    "duration_filter",
    "rank_within_search",
    "video_id",
    "result_title",
    "result_channel_id",
    "result_channel_title",
    "result_published_at",
    "fetch_timestamp",
]

CHANNEL_COLUMNS = [
    "experiment_id",
    "channel_id",
    "channel_title",
    "channel_description",
    "channel_country",
    "subscriber_count",
    "hidden_subscriber_count",
    "channel_view_count",
    "channel_video_count",
    "uploads_playlist_id",
    "metadata_fetch_timestamp",
]

CANDIDATE_COLUMNS = [
    "experiment_id",
    "video_id",
    "video_url",
    "title",
    "description",
    "description_preview",
    "channel_id",
    "channel_title",
    "channel_country",
    "subscriber_count",
    "hidden_subscriber_count",
    "channel_view_count",
    "channel_video_count",
    "published_at",
    "published_date",
    "age_days",
    "discovery_window",
    "is_backfill_only",
    "duration_iso8601",
    "duration_seconds",
    "duration_minutes",
    "view_count",
    "comment_count",
    "default_language",
    "default_audio_language",
    "tags",
    "search_appearance_count",
    "distinct_query_count",
    "core_angle_count",
    "supplementary_query_count",
    "family_ids",
    "family_names",
    "search_ids",
    "search_queries",
    "query_groups",
    "duration_filters",
    "best_search_rank",
    "india_signal_level",
    "explicit_india_signal",
    "india_signals",
    "india_matched_terms",
    "content_format_labels",
    "long_form_or_conversation_candidate",
    "eligible_for_ranked_universe",
    "exclusion_reasons",
    "score_india_relevance",
    "score_recency",
    "score_video_depth_and_format",
    "score_comment_activity",
    "score_creator_reach",
    "score_research_relevance",
    "rank_score",
    "score_breakdown",
    "why_ranked",
    "metadata_fetch_timestamp",
]

RANKED_COLUMNS = [
    "rank",
    *CANDIDATE_COLUMNS,
]

REVIEW_COLUMNS = [
    "rank",
    "rank_score",
    "title",
    "channel_title",
    "published_date",
    "age_days",
    "discovery_window",
    "duration_iso8601",
    "duration_minutes",
    "view_count",
    "comment_count",
    "subscriber_count",
    "channel_country",
    "india_signal_level",
    "india_signals",
    "content_format_labels",
    "family_names",
    "query_groups",
    "why_ranked",
    "why_selected",
    "description_preview",
    "video_url",
    "on_topic",
    "india_relevant",
    "notes",
]
