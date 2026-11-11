from __future__ import annotations

from dataclasses import dataclass
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Mapping, Protocol, Sequence, Tuple

from .models import Reference, XPost
from .pagination import SearchPage


FULL_ARCHIVE_ENDPOINT = "https://api.x.com/2/tweets/search/all"
LOOKUP_ENDPOINT = "https://api.x.com/2/tweets"
POST_FIELDS = "id,text,created_at,lang,conversation_id,author_id,public_metrics,referenced_tweets"


class FullArchiveEntitlementError(RuntimeError):
    pass


class XReadError(RuntimeError):
    pass


class XDiagnosticGateway(Protocol):
    def search_full_archive(
        self, query: str, *, start_time: str, end_time: str, max_results: int,
        query_id: str = "", concept_id: str = "",
    ) -> Tuple[Sequence[XPost], Mapping[str, XPost]]:
        ...

    def search_full_archive_page(
        self, query: str, *, start_time: str, end_time: str, max_results: int,
        query_id: str = "", concept_id: str = "", next_token: str = "",
    ) -> SearchPage:
        ...

    def lookup_posts(self, post_ids: Sequence[str]) -> Sequence[XPost]:
        ...

    def telemetry(self) -> Sequence[Mapping[str, Any]]:
        ...


@dataclass(frozen=True)
class _HttpResult:
    payload: Mapping[str, Any]
    elapsed_seconds: float
    attempts: int
    retries: int
    status: int


class XApiV2ReadGateway:
    """Minimal read-only X API v2 gateway.

    Only GET Full-Archive Search and GET Tweet Lookup are implemented. There is
    deliberately no generic request method and no write endpoint in this path.
    """

    def __init__(
        self, bearer_token: str, *, maximum_retries: int = 2,
        timeout_seconds: float = 60,
        opener: Callable[..., Any] = urllib.request.urlopen,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if not bearer_token:
            raise ValueError("X bearer token is required")
        self._token = bearer_token
        self.maximum_retries = int(maximum_retries)
        self.timeout_seconds = float(timeout_seconds)
        self._opener = opener
        self._sleeper = sleeper
        self._telemetry: List[Dict[str, Any]] = []

    def search_full_archive(
        self, query: str, *, start_time: str, end_time: str, max_results: int,
        query_id: str = "", concept_id: str = "",
    ) -> Tuple[Sequence[XPost], Mapping[str, XPost]]:
        page = self.search_full_archive_page(
            query, start_time=start_time, end_time=end_time, max_results=max_results,
            query_id=query_id, concept_id=concept_id,
        )
        return page.posts, page.included

    def search_full_archive_page(
        self, query: str, *, start_time: str, end_time: str, max_results: int,
        query_id: str = "", concept_id: str = "", next_token: str = "",
    ) -> SearchPage:
        params = {
            "query": query, "start_time": start_time, "end_time": end_time,
            "max_results": str(max_results), "post.fields": POST_FIELDS,
        }
        if next_token:
            params["next_token"] = next_token
        result = self._get(
            FULL_ARCHIVE_ENDPOINT, params, stage="full_archive_search",
            query_id=query_id, concept_id=concept_id,
        )
        data = list(result.payload.get("data", []) or [])
        includes = dict(result.payload.get("includes", {}) or {})
        included_posts = {
            post.post_id: post for post in
            (_normalize_post(item) for item in includes.get("posts", []) or [])
        }
        posts = [_normalize_post(item) for item in data]
        self._record_resources(
            search_posts=len(posts), included_posts=len(included_posts),
            users=len(includes.get("users", []) or []),
        )
        meta = dict(result.payload.get("meta", {}) or {})
        return SearchPage(
            posts=posts, included=included_posts,
            next_token=str(meta.get("next_token", "")),
        )

    def lookup_posts(self, post_ids: Sequence[str]) -> Sequence[XPost]:
        if not post_ids:
            return []
        if len(post_ids) > 100:
            raise ValueError("X lookup accepts at most 100 IDs per request")
        params = {
            "ids": ",".join(post_ids), "post.fields": POST_FIELDS,
        }
        result = self._get(LOOKUP_ENDPOINT, params, stage="context_lookup")
        posts = [_normalize_post(item) for item in result.payload.get("data", []) or []]
        includes = dict(result.payload.get("includes", {}) or {})
        self._record_resources(
            lookup_posts=len(posts),
            included_posts=len(includes.get("posts", []) or []),
            users=len(includes.get("users", []) or []),
        )
        return posts

    def _record_resources(
        self, *, search_posts: int = 0, lookup_posts: int = 0,
        included_posts: int = 0, users: int = 0,
    ) -> None:
        """Record every returned X resource observation for conservative billing."""
        self._telemetry[-1].update({
            "search_result_post_resources": int(search_posts),
            "lookup_post_resources": int(lookup_posts),
            "included_post_resources": int(included_posts),
            "user_resources": int(users),
            "total_post_resources_observed": int(search_posts + lookup_posts + included_posts),
            "total_user_resources_observed": int(users),
        })

    def telemetry(self) -> Sequence[Mapping[str, Any]]:
        return list(self._telemetry)

    def _get(
        self, endpoint: str, params: Mapping[str, str], *, stage: str,
        query_id: str = "", concept_id: str = "",
    ) -> _HttpResult:
        if endpoint not in {FULL_ARCHIVE_ENDPOINT, LOOKUP_ENDPOINT}:
            raise ValueError("endpoint is not allowed by the X diagnostic read boundary")
        url = endpoint + "?" + urllib.parse.urlencode(params)
        attempts = 0
        retries = 0
        started = time.perf_counter()
        last_error: BaseException | None = None
        last_safe_error: Dict[str, Any] | None = None
        for attempt in range(self.maximum_retries + 1):
            attempts += 1
            request = urllib.request.Request(
                url, method="GET", headers={
                    "Authorization": f"Bearer {self._token}",
                    "Accept": "application/json",
                },
            )
            try:
                with self._opener(request, timeout=self.timeout_seconds) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                    status = int(getattr(response, "status", 200) or 200)
                elapsed = time.perf_counter() - started
                self._telemetry.append({
                    "stage": stage, "method": "GET", "endpoint": endpoint,
                    "api_attempts": attempts, "retries": retries,
                    "http_status": status, "wait_seconds": elapsed,
                    "search_result_post_resources": 0,
                    "lookup_post_resources": 0,
                    "included_post_resources": 0, "user_resources": 0,
                    "total_post_resources_observed": 0,
                    "total_user_resources_observed": 0,
                })
                return _HttpResult(payload, elapsed, attempts, retries, status)
            except urllib.error.HTTPError as exc:
                last_error = exc
                status = int(exc.code)
                last_safe_error = self._safe_http_error(exc)
                # Entitlement/auth errors must not fall back to Recent Search.
                if stage == "full_archive_search" and status in {401, 402, 403}:
                    self._telemetry.append(self._failure_row(
                        stage=stage, endpoint=endpoint, params=params,
                        query_id=query_id, concept_id=concept_id,
                        attempts=attempts, retries=retries, status=status,
                        started=started, safe_error=last_safe_error,
                    ))
                    raise FullArchiveEntitlementError(
                        f"X Full-Archive Search rejected access (HTTP {status}); no recent-search fallback was attempted"
                    ) from exc
                retryable = status in {408, 429, 500, 502, 503, 504}
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                status = 0
                retryable = True
            if attempt < self.maximum_retries and retryable:
                retries += 1
                self._sleeper(float(2**attempt))
                continue
            self._telemetry.append(self._failure_row(
                stage=stage, endpoint=endpoint, params=params,
                query_id=query_id, concept_id=concept_id,
                attempts=attempts, retries=retries, status=status,
                started=started, safe_error=last_safe_error,
            ))
            raise XReadError(
                f"X {stage} failed after {attempts} attempt(s), HTTP status {status or 'unavailable'}"
            ) from last_error
        raise AssertionError("unreachable X retry loop")

    def _failure_row(
        self, *, stage: str, endpoint: str, params: Mapping[str, str],
        query_id: str, concept_id: str, attempts: int, retries: int,
        status: int, started: float, safe_error: Mapping[str, Any] | None,
    ) -> Dict[str, Any]:
        return {
            "stage": stage, "method": "GET", "endpoint": endpoint,
            "query_id": query_id, "concept_id": concept_id,
            "sanitized_request_parameters": self._safe_request_params(params),
            "api_attempts": attempts, "retries": retries,
            "http_status": status or None,
            "wait_seconds": time.perf_counter() - started,
            "search_result_post_resources": 0,
            "lookup_post_resources": 0,
            "included_post_resources": 0, "user_resources": 0,
            "total_post_resources_observed": 0,
            "total_user_resources_observed": 0, "failed": True,
            "x_error": dict(safe_error or {}),
        }

    def _safe_request_params(self, params: Mapping[str, str]) -> Dict[str, str]:
        allowed = {
            "query", "start_time", "end_time", "max_results", "sort_order",
            "tweet.fields", "post.fields", "expansions", "ids",
            "next_token",
        }
        return {
            str(key): str(value).replace(self._token, "[REDACTED]")
            for key, value in params.items() if key in allowed
        }

    def _safe_http_error(self, error: urllib.error.HTTPError) -> Dict[str, Any]:
        try:
            raw = error.read(16_384)
        except Exception:
            raw = b""
        try:
            payload = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
        except json.JSONDecodeError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        errors = payload.get("errors", [])
        if not isinstance(errors, list):
            errors = []
        safe_errors = []
        for item in errors[:20]:
            if not isinstance(item, dict):
                continue
            safe_errors.append({
                key: str(item.get(key, "")).replace(self._token, "[REDACTED]")[:2000]
                for key in ("title", "type", "detail", "message", "parameter", "value")
                if item.get(key) not in (None, "")
            })
        return {
            key: str(payload.get(key, "")).replace(self._token, "[REDACTED]")[:4000]
            for key in ("title", "type", "detail", "message")
            if payload.get(key) not in (None, "")
        } | ({"errors": safe_errors} if safe_errors else {})


def _normalize_post(item: Mapping[str, Any]) -> XPost:
    post_id = str(item["id"])
    references = tuple(
        Reference(reference_type=str(row.get("type", "")), post_id=str(row.get("id", "")))
        for row in (
            item.get("referenced_posts", item.get("referenced_tweets", [])) or []
        ) if row.get("id")
    )
    return XPost(
        post_id=post_id, text=str(item.get("text", "")),
        created_at=str(item.get("created_at", "")),
        conversation_id=str(item.get("conversation_id", post_id)),
        contributor_id=str(item.get("author_id", "")),
        language=str(item.get("lang", "")), references=references,
        public_metrics={key: int(value or 0) for key, value in dict(item.get("public_metrics", {}) or {}).items()},
    )
