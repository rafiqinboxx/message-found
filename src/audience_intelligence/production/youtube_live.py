from __future__ import annotations

from collections import defaultdict
import re
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence

from audience_intelligence.errors import YouTubeAPIError
from audience_intelligence.experiment2_ranking import parse_iso8601_duration
from audience_intelligence.youtube import YouTubeClient, utc_now

from .models import CommentPage, CommentRecord, SearchFamily, VideoMetadata


class ProductionYouTubeGateway(YouTubeClient):
    """Minimal official YouTube Data API gateway for the production funnel.

    Construction is inert. Requests occur only when runner methods are invoked.
    The first comment page doubles as an accessibility check and retained data;
    it is never discarded as a probe.
    """

    platform_name = "youtube_data_api_v3"

    def __init__(self, api_key: str, *, max_retries: int = 2) -> None:
        super().__init__(
            api_key=api_key,
            region_code="IN",
            relevance_language="",
            order="relevance",
            max_results=50,
            max_retries=max_retries,
        )
        self._telemetry: List[Dict[str, Any]] = []

    def discover_videos(
        self,
        families: Sequence[SearchFamily],
        market: str,
        results_per_family: int,
    ) -> List[VideoMetadata]:
        matches: List[Dict[str, str]] = []
        family_by_video: Dict[str, List[str]] = defaultdict(list)
        for family in families:
            video_ids, _ = self.search_page(family, market, results_per_family)
            for video_id in video_ids:
                matches.append({"video_id": video_id})
                family_by_video[video_id].append(family.family_id)
        videos = self._metadata(matches, family_by_video)
        if getattr(self, 'recency_reference', None):
            from .recency import allowed, decision
            videos.sort(key=lambda v: decision(v.publish_date,self.recency_reference) != 'RECENT')
        return videos

    def search_page(
        self,
        family: SearchFamily,
        market: str,
        results_per_family: int,
        page_token: Optional[str] = None,
    ) -> tuple[List[str], Optional[str]]:
        """One search page for one family: (video IDs in result order, next-page token or None).

        The first page sends exactly the parameters `discover_videos` always sent; a later page adds only `pageToken`."""
        region = "IN" if market.strip().casefold() in {"india", "in"} else ""
        started = time.monotonic()
        retries_before = self.retry_count
        backoff_before = self.retry_backoff_seconds
        payload = self._get(
            "search",
            {
                "part": "snippet",
                "q": family.query,
                "type": "video",
                "maxResults": min(results_per_family, 50),
                "order": "relevance",
                **({"regionCode": region} if region else {}),
                **self._recency_search_params(),
                **({"pageToken": page_token} if page_token else {}),
            },
            operation=f"production_search:{family.family_id}",
        )
        retries = self.retry_count - retries_before
        self._telemetry.append({
            "stage": "youtube_discovery", "family_id": family.family_id,
            "network": True, "wall_clock_seconds": time.monotonic() - started,
            "api_call_count": retries + 1, "retries": retries,
            "retry_backoff_seconds": self.retry_backoff_seconds - backoff_before,
            **({"page_token_followed": True} if page_token else {}),
        })
        video_ids = [item.get("id", {}).get("videoId") for item in payload.get("items", [])]
        return [video_id for video_id in video_ids if video_id], payload.get("nextPageToken") or None

    def video_metadata(
        self, video_ids: Sequence[str], family_by_video: Mapping[str, Sequence[str]]
    ) -> List[VideoMetadata]:
        """Metadata for later-discovered videos (incremental discovery), in the order given."""
        videos = self._metadata([{"video_id": video_id} for video_id in video_ids], family_by_video)
        order = {video_id: index for index, video_id in enumerate(video_ids)}
        return sorted(videos, key=lambda video: order.get(video.video_id, len(order)))

    def _metadata(
        self, matches: Sequence[Mapping[str, str]], family_by_video: Mapping[str, Sequence[str]]
    ) -> List[VideoMetadata]:
        metadata_started = time.monotonic()
        retries_before = self.retry_count
        backoff_before = self.retry_backoff_seconds
        details = self.fetch_video_details([row["video_id"] for row in matches])
        metadata_retries = self.retry_count - retries_before
        metadata_batches = (len(set(row["video_id"] for row in matches)) + 49) // 50
        self._telemetry.append({
            "stage": "discovery_summary",
            "raw_videos_discovered": len(matches),
            "unique_videos_discovered": len(details),
            "network": True,
        })
        self._telemetry.append({
            "stage": "metadata_retrieval", "video_count": len(details), "network": True,
            "wall_clock_seconds": time.monotonic() - metadata_started,
            "api_call_count": metadata_batches + metadata_retries,
            "retries": metadata_retries,
            "retry_backoff_seconds": self.retry_backoff_seconds - backoff_before,
        })
        videos: List[VideoMetadata] = []
        for video_id, row in details.items():
            videos.append(
                VideoMetadata(
                    video_id=video_id,
                    channel_id=str(row.get("channel_id", "")),
                    title=str(row.get("title", "")),
                    description=str(row.get("description", "")),
                    channel_name=str(row.get("channel_title", "")),
                    view_count=row.get("view_count"),
                    comment_count=row.get("comment_count"),
                    duration_seconds=parse_iso8601_duration(str(row.get("duration_iso8601", ""))),
                    publish_date=str(row.get("published_at", "")),
                    source_url=f"https://www.youtube.com/watch?v={video_id}",
                    search_family_ids=list(dict.fromkeys(family_by_video.get(video_id, []))),
                )
            )
        return videos

    def _recency_search_params(self):
        reference = getattr(self,'recency_reference',None)
        if not reference: return {}
        from .recency import parse, years_before
        return {'publishedAfter':years_before(parse(reference),2).isoformat(), 'publishedBefore':reference}

    def fetch_comment_page(
        self,
        video: VideoMetadata,
        page_token: Optional[str],
        page_size: int,
        order: str,
    ) -> CommentPage:
        params: Dict[str, Any] = {
            "part": "snippet",
            "videoId": video.video_id,
            "maxResults": min(page_size, 100),
            "order": order,
            "textFormat": "plainText",
        }
        if page_token:
            params["pageToken"] = page_token
        started = time.monotonic()
        retries_before = self.retry_count
        backoff_before = self.retry_backoff_seconds
        try:
            payload = self._get(
                "commentThreads", params, operation=f"production_comments:{video.video_id}"
            )
        except YouTubeAPIError:
            last = self.failures[-1] if self.failures else {}
            message = str(last.get("message", ""))
            reasons = set(re.findall(r'"reason"\s*:\s*"([^"]+)"', message))
            if "commentsDisabled" in reasons:
                return CommentPage(video.video_id, [], None, False, "COMMENTS_DISABLED")
            if reasons.intersection({"videoNotFound", "commentThreadNotFound"}):
                return CommentPage(video.video_id, [], None, False, "VIDEO_UNAVAILABLE")
            # Quota, auth, rate-limit, provider and unknown failures are run-level
            # errors. A 403/404 status alone is not evidence that comments are off.
            raise
        fetched_at = utc_now()
        rows: List[CommentRecord] = []
        for order_index, item in enumerate(payload.get("items", []), 1):
            top = item.get("snippet", {}).get("topLevelComment", {})
            snippet = top.get("snippet", {})
            comment_id = str(top.get("id", ""))
            if not comment_id:
                continue
            rows.append(
                CommentRecord(
                    comment_id=comment_id,
                    comment_text=str(snippet.get("textOriginal", snippet.get("textDisplay", ""))),
                    video_id=video.video_id,
                    channel_id=video.channel_id,
                    channel_name=video.channel_name,
                    video_title=video.title,
                    source_url=video.source_url,
                    published_at=str(snippet.get("publishedAt", "")),
                    like_count=int(snippet.get("likeCount", 0) or 0),
                    retrieval_order=order_index,
                    contributor_id=str((snippet.get("authorChannelId") or {}).get("value", "")),
                )
            )
        retries = self.retry_count - retries_before
        self._telemetry.append(
            {
                "stage": "comment_page",
                "video_id": video.video_id,
                "comments_returned": len(rows),
                "retrieved_at": fetched_at,
                "network": True,
                "wall_clock_seconds": time.monotonic() - started,
                "api_call_count": retries + 1,
                "retries": retries,
                "retry_backoff_seconds": self.retry_backoff_seconds - backoff_before,
            }
        )
        return CommentPage(video.video_id, rows, payload.get("nextPageToken"))

    def telemetry(self) -> List[Dict[str, Any]]:
        return list(self._telemetry)
