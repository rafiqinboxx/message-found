from __future__ import annotations

from typing import Any, Dict, List, Mapping, Sequence

from .experiment2_youtube import Experiment2YouTubeClient
from .youtube import utc_now


class Experiment6YouTubeClient(Experiment2YouTubeClient):
    def search_family(self, family: Mapping[str, str]) -> List[Dict[str, Any]]:
        fetched_at = utc_now()
        family_id = family["family_id"]
        payload = self._get("search", {
            "part": "snippet", "q": family["youtube_query"], "type": "video",
            "maxResults": self.max_results, "order": self.order,
            "regionCode": self.region_code, "safeSearch": self.safe_search,
        }, operation=f"experiment6_search:{family_id}")
        self.searches_executed += 1
        rows: List[Dict[str, Any]] = []
        for rank, item in enumerate(payload.get("items", []), 1):
            video_id = item.get("id", {}).get("videoId")
            if not video_id:
                continue
            snippet = item.get("snippet", {})
            rows.append({
                **dict(family), "rank_within_search": rank, "video_id": video_id,
                "result_title": snippet.get("title", ""),
                "result_channel_id": snippet.get("channelId", ""),
                "result_channel_title": snippet.get("channelTitle", ""),
                "result_published_at": snippet.get("publishedAt", ""),
                "fetch_timestamp": fetched_at,
            })
        self.raw_records += len(rows)
        return rows

    def execute_families(self, families: Sequence[Mapping[str, str]]) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        for family in families:
            rows.extend(self.search_family(family))
        return rows

    def quota_summary(self, comment_requests: int = 0) -> Dict[str, Any]:
        search = self.searches_executed
        videos = self.video_detail_requests
        channels = self.channel_detail_requests
        return {
            "search_list_requests": search, "videos_list_requests": videos,
            "channels_list_requests": channels, "comment_threads_list_requests": comment_requests,
            "estimated_quota_units": search * 100 + videos + channels + comment_requests,
            "quota_unit_assumptions": {"search.list": 100, "videos.list": 1, "channels.list": 1, "commentThreads.list": 1},
        }
