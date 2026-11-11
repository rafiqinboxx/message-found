from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import requests

from .errors import YouTubeAPIError
from .models import SearchFamily


YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class DiscoveryResult:
    matches: List[Dict[str, Any]]
    video_details: Dict[str, Dict[str, Any]]
    searches_executed: int
    raw_records: int
    api_failures: List[Dict[str, Any]]
    retry_count: int


class YouTubeClient:
    def __init__(
        self,
        api_key: str,
        region_code: str,
        relevance_language: str,
        order: str = "relevance",
        max_results: int = 50,
        max_retries: int = 3,
        session: Optional[requests.Session] = None,
    ) -> None:
        self.api_key = api_key
        self.region_code = region_code
        self.relevance_language = relevance_language
        self.order = order
        self.max_results = max_results
        self.max_retries = max_retries
        self.session = session or requests.Session()
        self.failures: List[Dict[str, Any]] = []
        self.retry_count = 0
        self.retry_backoff_seconds = 0.0
        self.searches_executed = 0
        self.raw_records = 0

    def _safe_error_message(self, value: Any) -> str:
        """Remove credentials that HTTP clients may include in exception URLs."""
        message = str(value)
        if self.api_key:
            message = message.replace(self.api_key, "[REDACTED]")
        return message[:500]

    def _get(self, resource: str, params: Mapping[str, Any], operation: str) -> Dict[str, Any]:
        request_params = dict(params)
        request_params["key"] = self.api_key
        for attempt in range(self.max_retries + 1):
            try:
                response = self.session.get(
                    f"{YOUTUBE_API_BASE}/{resource}", params=request_params, timeout=30
                )
                if response.status_code < 400:
                    return response.json()
                retryable = response.status_code in {429, 500, 502, 503, 504}
                message = self._safe_error_message(response.text)
                failure = {
                    "operation": operation,
                    "attempt": attempt + 1,
                    "status_code": response.status_code,
                    "retryable": retryable,
                    "message": message,
                    "timestamp": utc_now(),
                }
            except (requests.RequestException, ValueError) as exc:
                retryable = True
                failure = {
                    "operation": operation,
                    "attempt": attempt + 1,
                    "status_code": None,
                    "retryable": True,
                    "message": self._safe_error_message(exc),
                    "timestamp": utc_now(),
                }
            self.failures.append(failure)
            if not retryable or attempt >= self.max_retries:
                raise YouTubeAPIError(
                    f"YouTube API request failed during {operation}: {failure['message']}"
                )
            self.retry_count += 1
            backoff = min(2**attempt, 8)
            self.retry_backoff_seconds += backoff
            time.sleep(backoff)
        raise AssertionError("unreachable")

    def search_family(self, family: SearchFamily) -> List[Dict[str, Any]]:
        fetched_at = utc_now()
        payload = self._get(
            "search",
            {
                "part": "snippet",
                "q": family.query,
                "type": "video",
                "maxResults": self.max_results,
                "order": self.order,
                "regionCode": self.region_code,
                "relevanceLanguage": self.relevance_language,
            },
            operation=f"search:{family.family_id}",
        )
        matches: List[Dict[str, Any]] = []
        for rank, item in enumerate(payload.get("items", []), 1):
            video_id = item.get("id", {}).get("videoId")
            if not video_id:
                continue
            snippet = item.get("snippet", {})
            matches.append(
                {
                    "family_id": family.family_id,
                    "family_name": family.name,
                    "family_category": family.category,
                    "query": family.query,
                    "rank": rank,
                    "video_id": video_id,
                    "result_title": snippet.get("title", ""),
                    "result_channel_id": snippet.get("channelId", ""),
                    "result_channel_title": snippet.get("channelTitle", ""),
                    "result_published_at": snippet.get("publishedAt", ""),
                    "fetch_timestamp": fetched_at,
                }
            )
        return matches

    def fetch_video_details(self, video_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        details: Dict[str, Dict[str, Any]] = {}
        unique_ids = list(dict.fromkeys(video_ids))
        for offset in range(0, len(unique_ids), 50):
            batch = unique_ids[offset : offset + 50]
            payload = self._get(
                "videos",
                {
                    "part": "snippet,contentDetails,statistics",
                    "id": ",".join(batch),
                    "maxResults": 50,
                },
                operation=f"video_details:{offset // 50 + 1}",
            )
            fetched_at = utc_now()
            for item in payload.get("items", []):
                snippet = item.get("snippet", {})
                statistics = item.get("statistics", {})
                content = item.get("contentDetails", {})
                details[item["id"]] = {
                    "video_id": item["id"],
                    "title": snippet.get("title", ""),
                    "description": snippet.get("description", ""),
                    "channel_id": snippet.get("channelId", ""),
                    "channel_title": snippet.get("channelTitle", ""),
                    "published_at": snippet.get("publishedAt", ""),
                    "duration_iso8601": content.get("duration", ""),
                    "view_count": _optional_int(statistics.get("viewCount")),
                    "comment_count": _optional_int(statistics.get("commentCount")),
                    "metadata_fetch_timestamp": fetched_at,
                }
        return details

    def discover(self, families: Sequence[SearchFamily]) -> DiscoveryResult:
        matches: List[Dict[str, Any]] = []
        for family in families:
            self.searches_executed += 1
            family_matches = self.search_family(family)
            matches.extend(family_matches)
            self.raw_records += len(family_matches)
        details = self.fetch_video_details([match["video_id"] for match in matches])
        return DiscoveryResult(
            matches=matches,
            video_details=details,
            searches_executed=self.searches_executed,
            raw_records=self.raw_records,
            api_failures=list(self.failures),
            retry_count=self.retry_count,
        )


def _optional_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
