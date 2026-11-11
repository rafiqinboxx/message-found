from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, Tuple


COMMENT_THREADS_URL = "https://www.googleapis.com/youtube/v3/commentThreads"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Experiment3YouTubeClient:
    def __init__(
        self,
        api_key: str,
        order: str,
        text_format: str,
        page_size: int,
        maximum_per_video: int,
        timeout_seconds: int,
        maximum_retries: int,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        self._api_key = api_key
        self.order = order
        self.text_format = text_format
        self.page_size = page_size
        self.maximum_per_video = maximum_per_video
        self.timeout_seconds = timeout_seconds
        self.maximum_retries = maximum_retries
        self._opener = opener or urllib.request.urlopen
        self.request_count = 0
        self.retry_count = 0
        self.failures: List[Dict[str, Any]] = []
        self.quota_issues: List[Dict[str, Any]] = []

    def _safe_message(self, value: Any) -> str:
        return str(value or "").replace(self._api_key, "[REDACTED]")[:500]

    def _request_page(self, video_id: str, page_token: str | None, page_number: int) -> Dict[str, Any] | None:
        params = {
            "part": "snippet",
            "videoId": video_id,
            "maxResults": self.page_size,
            "order": self.order,
            "textFormat": self.text_format,
            "key": self._api_key,
        }
        if page_token:
            params["pageToken"] = page_token
        url = COMMENT_THREADS_URL + "?" + urllib.parse.urlencode(params)
        retryable_statuses = {429, 500, 502, 503, 504}
        for attempt in range(self.maximum_retries + 1):
            self.request_count += 1
            try:
                request = urllib.request.Request(url, headers={"Accept": "application/json"})
                with self._opener(request, timeout=self.timeout_seconds) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                reason = "http_error"
                message = self._safe_message(exc.reason)
                try:
                    payload = json.loads(exc.read().decode("utf-8"))
                    error = payload.get("error", {})
                    message = self._safe_message(error.get("message", message))
                    errors = error.get("errors", [])
                    if errors:
                        reason = self._safe_message(errors[0].get("reason", reason))
                except Exception:
                    pass
                if reason in {"quotaExceeded", "dailyLimitExceeded"}:
                    self.quota_issues.append({"video_id": video_id, "status": status, "reason": reason, "page_number": page_number})
                if status in retryable_statuses and attempt < self.maximum_retries:
                    self.retry_count += 1
                    time.sleep(2**attempt)
                    continue
                self.failures.append({"video_id": video_id, "status": status, "reason": reason, "message": message, "page_number": page_number})
                return None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < self.maximum_retries:
                    self.retry_count += 1
                    time.sleep(2**attempt)
                    continue
                self.failures.append({"video_id": video_id, "status": None, "reason": "network_error", "message": self._safe_message(getattr(exc, "reason", exc)), "page_number": page_number})
                return None
        return None

    def collect_video_comments(self, video: Mapping[str, Any]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        video_id = str(video["video_id"])
        comments: List[Dict[str, Any]] = []
        page_token: str | None = None
        page_number = 0
        ended_by = "api_exhausted"
        while len(comments) < self.maximum_per_video:
            page_number += 1
            payload = self._request_page(video_id, page_token, page_number)
            if payload is None:
                ended_by = "api_error"
                break
            retrieval_timestamp = utc_now()
            items = payload.get("items", [])
            for position, item in enumerate(items, 1):
                thread_snippet = item.get("snippet", {})
                top_level = thread_snippet.get("topLevelComment", {})
                snippet = top_level.get("snippet", {})
                comment_id = str(top_level.get("id", ""))
                if not comment_id:
                    continue
                text_original = snippet.get("textOriginal")
                text_display = snippet.get("textDisplay")
                comment_text = text_original if text_original is not None else text_display
                comments.append(
                    {
                        "comment_id": comment_id,
                        "thread_id": str(item.get("id", "")),
                        "comment_text": "" if comment_text is None else str(comment_text),
                        "comment_text_source_field": "textOriginal" if text_original is not None else "textDisplay",
                        "video_id": video_id,
                        "video_url": video["video_url"],
                        "video_title": video["title"],
                        "video_channel": video["channel_title"],
                        "comment_published_at": snippet.get("publishedAt", ""),
                        "comment_updated_at": snippet.get("updatedAt", ""),
                        "like_count": snippet.get("likeCount"),
                        "is_top_level": True,
                        "parent_comment_id": "",
                        "thread_total_reply_count": thread_snippet.get("totalReplyCount", 0),
                        "api_order": self.order,
                        "retrieval_page": page_number,
                        "position_in_page": position,
                        "retrieval_order_within_video": len(comments) + 1,
                        "retrieval_timestamp": retrieval_timestamp,
                    }
                )
                if len(comments) >= self.maximum_per_video:
                    ended_by = "per_video_cap"
                    break
            if len(comments) >= self.maximum_per_video:
                break
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return comments, {
            "video_id": video_id,
            "comments_retrieved": len(comments),
            "pages_requested": page_number,
            "ended_by": ended_by,
        }
