from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

import requests

from .experiment2_models import SearchSpec
from .youtube import YouTubeClient, utc_now


def _optional_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class Experiment2YouTubeClient(YouTubeClient):
    def __init__(
        self,
        api_key: str,
        region_code: str,
        order: str,
        safe_search: str,
        max_results: int,
        max_retries: int,
        session: Optional[requests.Session] = None,
    ) -> None:
        super().__init__(
            api_key=api_key,
            region_code=region_code,
            relevance_language="",
            order=order,
            max_results=max_results,
            max_retries=max_retries,
            session=session,
        )
        self.safe_search = safe_search
        self.video_detail_requests = 0
        self.channel_detail_requests = 0

    def search_spec(self, spec: SearchSpec) -> List[Dict[str, Any]]:
        fetched_at = utc_now()
        params = {
            "part": "snippet",
            "q": spec.query,
            "type": "video",
            "maxResults": self.max_results,
            "order": self.order,
            "regionCode": self.region_code,
            "safeSearch": self.safe_search,
            "publishedAfter": spec.published_after,
            "publishedBefore": spec.published_before,
            "videoDuration": spec.duration_filter,
        }
        payload = self._get("search", params, operation=f"search:{spec.search_id}")
        matches: List[Dict[str, Any]] = []
        for rank, item in enumerate(payload.get("items", []), 1):
            video_id = item.get("id", {}).get("videoId")
            if not video_id:
                continue
            snippet = item.get("snippet", {})
            matches.append(
                {
                    **spec.as_dict(),
                    "rank_within_search": rank,
                    "video_id": video_id,
                    "result_title": snippet.get("title", ""),
                    "result_channel_id": snippet.get("channelId", ""),
                    "result_channel_title": snippet.get("channelTitle", ""),
                    "result_published_at": snippet.get("publishedAt", ""),
                    "fetch_timestamp": fetched_at,
                }
            )
        self.searches_executed += 1
        self.raw_records += len(matches)
        return matches

    def execute_searches(self, specs: Sequence[SearchSpec]) -> List[Dict[str, Any]]:
        matches: List[Dict[str, Any]] = []
        for spec in specs:
            matches.extend(self.search_spec(spec))
        return matches

    def fetch_video_details(self, video_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        details: Dict[str, Dict[str, Any]] = {}
        unique_ids = list(dict.fromkeys(video_ids))
        for offset in range(0, len(unique_ids), 50):
            batch = unique_ids[offset : offset + 50]
            self.video_detail_requests += 1
            payload = self._get(
                "videos",
                {
                    "part": "snippet,contentDetails,statistics",
                    "id": ",".join(batch),
                    "maxResults": 50,
                },
                operation=f"experiment2_video_details:{self.video_detail_requests}",
            )
            fetched_at = utc_now()
            for item in payload.get("items", []):
                snippet = item.get("snippet", {})
                content = item.get("contentDetails", {})
                statistics = item.get("statistics", {})
                details[item["id"]] = {
                    "video_id": item["id"],
                    "title": snippet.get("title", ""),
                    "description": snippet.get("description", ""),
                    "channel_id": snippet.get("channelId", ""),
                    "channel_title": snippet.get("channelTitle", ""),
                    "published_at": snippet.get("publishedAt", ""),
                    "tags": snippet.get("tags", []),
                    "default_language": snippet.get("defaultLanguage", ""),
                    "default_audio_language": snippet.get("defaultAudioLanguage", ""),
                    "duration_iso8601": content.get("duration", ""),
                    "view_count": _optional_int(statistics.get("viewCount")),
                    "comment_count": _optional_int(statistics.get("commentCount")),
                    "metadata_fetch_timestamp": fetched_at,
                }
        return details

    def fetch_channel_details(self, channel_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        details: Dict[str, Dict[str, Any]] = {}
        unique_ids = list(dict.fromkeys(channel_id for channel_id in channel_ids if channel_id))
        for offset in range(0, len(unique_ids), 50):
            batch = unique_ids[offset : offset + 50]
            self.channel_detail_requests += 1
            payload = self._get(
                "channels",
                {
                    "part": "snippet,contentDetails,statistics",
                    "id": ",".join(batch),
                    "maxResults": 50,
                },
                operation=f"experiment2_channel_details:{self.channel_detail_requests}",
            )
            fetched_at = utc_now()
            for item in payload.get("items", []):
                snippet = item.get("snippet", {})
                content = item.get("contentDetails", {})
                statistics = item.get("statistics", {})
                details[item["id"]] = {
                    "channel_id": item["id"],
                    "channel_title": snippet.get("title", ""),
                    "channel_description": snippet.get("description", ""),
                    "channel_country": snippet.get("country", ""),
                    "subscriber_count": _optional_int(statistics.get("subscriberCount")),
                    "hidden_subscriber_count": bool(
                        statistics.get("hiddenSubscriberCount", False)
                    ),
                    "channel_view_count": _optional_int(statistics.get("viewCount")),
                    "channel_video_count": _optional_int(statistics.get("videoCount")),
                    "uploads_playlist_id": content.get("relatedPlaylists", {}).get(
                        "uploads", ""
                    ),
                    "metadata_fetch_timestamp": fetched_at,
                }
        return details
