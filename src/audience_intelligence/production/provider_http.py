from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Mapping

from .provider_common import (
    ProviderBoundaryError,
    StructuredRequest,
    StructuredResponse,
)


RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504}
MAX_ERROR_BODY_CHARS = 4000
MAX_ERROR_MESSAGE_CHARS = 1000
REQUEST_ID_HEADERS = (
    "request-id", "x-request-id", "openai-request-id", "anthropic-request-id",
    "x-goog-request-id",
)


class HttpStructuredTransport:
    provider_id = ""
    endpoint = ""

    def __init__(
        self,
        api_key: str,
        *,
        pricing_per_million_tokens_usd: Mapping[str, float] | None = None,
        pricing_basis: str | None = None,
        opener: Callable[..., Any] = urllib.request.urlopen,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise ValueError(f"{self.provider_id} API key is required")
        self._api_key = api_key
        self.pricing = dict(pricing_per_million_tokens_usd or {})
        self.pricing_basis = pricing_basis
        self._opener = opener
        self._sleeper = sleeper

    def request(self, request: StructuredRequest) -> StructuredResponse:
        payload = self.build_payload(request)
        url = self.request_url(request)
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        attempts = 0
        retries = 0
        backoff = 0.0
        timeouts = 0
        rate_limits = 0
        provider_errors = 0
        attempt_timings: list[Dict[str, Any]] = []
        last_error: BaseException | None = None
        last_error_details: Dict[str, Any] = {}
        for attempt in range(request.maximum_retries + 1):
            attempts += 1
            attempt_started = time.perf_counter()
            http_request = urllib.request.Request(
                url, data=body, method="POST", headers=self.headers(request)
            )
            try:
                with self._opener(http_request, timeout=request.request_timeout_seconds) as response:
                    raw = json.loads(response.read().decode("utf-8"))
                attempt_timings.append({
                    "attempt": attempts,
                    "outcome": "success",
                    "http_status_code": int(getattr(response, "status", 200) or 200),
                    "elapsed_seconds": time.perf_counter() - attempt_started,
                })
                try:
                    return self.parse_response(
                        request, raw, api_call_count=attempts, retries=retries,
                        retry_backoff_seconds=backoff, timeouts=timeouts,
                        rate_limits=rate_limits, provider_errors=provider_errors,
                        attempt_timings=tuple(attempt_timings),
                        successful_attempt_wait_seconds=sum(
                            row["elapsed_seconds"] for row in attempt_timings
                            if row["outcome"] == "success"
                        ),
                        failed_attempt_wait_seconds=sum(
                            row["elapsed_seconds"] for row in attempt_timings
                            if row["outcome"] == "failure"
                        ),
                    )
                except Exception as exc:
                    if isinstance(exc, ProviderBoundaryError):
                        raise
                    raise ProviderBoundaryError(
                        f"{self.provider_id} malformed structured response: {type(exc).__name__}",
                        api_call_count=attempts, retries=retries,
                        retry_backoff_seconds=backoff, timeouts=timeouts,
                        malformed_responses=1, rate_limits=rate_limits,
                        provider_errors=provider_errors,
                        attempt_timings=tuple(attempt_timings),
                        successful_attempt_wait_seconds=sum(
                            row["elapsed_seconds"] for row in attempt_timings
                            if row["outcome"] == "success"
                        ),
                        failed_attempt_wait_seconds=sum(
                            row["elapsed_seconds"] for row in attempt_timings
                            if row["outcome"] == "failure"
                        ),
                    ) from exc
            except urllib.error.HTTPError as exc:
                status = int(exc.code)
                attempt_timings.append({
                    "attempt": attempts, "outcome": "failure",
                    "http_status_code": status,
                    "elapsed_seconds": time.perf_counter() - attempt_started,
                })
                provider_errors += 1
                rate_limits += int(status == 429)
                last_error = exc
                retryable = status in RETRYABLE_STATUS
                last_error_details = self._http_error_details(
                    request, exc, attempts=attempts, retries=retries,
                    retryable=retryable,
                )
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                attempt_timings.append({
                    "attempt": attempts, "outcome": "failure",
                    "http_status_code": None,
                    "elapsed_seconds": time.perf_counter() - attempt_started,
                })
                timeouts += int(isinstance(exc, TimeoutError) or "timed out" in str(exc).casefold())
                provider_errors += 1
                last_error = exc
                retryable = True
                last_error_details = {
                    "provider": self.provider_id,
                    "model": request.model_id,
                    "stage": request.stage,
                    "attempts": attempts,
                    "http_status_code": None,
                    "http_retryable": True,
                    "provider_request_id": None,
                    "sanitized_error_type": type(exc).__name__,
                    "sanitized_error_message": self._sanitize(str(exc))[:MAX_ERROR_MESSAGE_CHARS],
                    "sanitized_error_body": "",
                }
            if attempt < request.maximum_retries and retryable:
                delay = float(2**attempt)
                retries += 1
                backoff += delay
                self._sleeper(delay)
                continue
            diagnostic = self._terminal_error_message(last_error_details, attempts)
            raise ProviderBoundaryError(
                diagnostic,
                api_call_count=attempts, retries=retries,
                retry_backoff_seconds=backoff, timeouts=timeouts,
                malformed_responses=0, rate_limits=rate_limits,
                provider_errors=provider_errors,
                attempt_timings=tuple(attempt_timings),
                successful_attempt_wait_seconds=sum(
                    row["elapsed_seconds"] for row in attempt_timings
                    if row["outcome"] == "success"
                ),
                failed_attempt_wait_seconds=sum(
                    row["elapsed_seconds"] for row in attempt_timings
                    if row["outcome"] == "failure"
                ),
                **last_error_details,
            ) from last_error
        raise AssertionError("unreachable provider retry loop")

    def request_url(self, request: StructuredRequest) -> str:
        return self.endpoint

    def headers(self, request: StructuredRequest) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def build_payload(self, request: StructuredRequest) -> Dict[str, Any]:
        raise NotImplementedError

    def parse_response(self, request: StructuredRequest, raw: Mapping[str, Any], **reliability: Any) -> StructuredResponse:
        raise NotImplementedError

    def _http_error_details(
        self,
        request: StructuredRequest,
        error: urllib.error.HTTPError,
        *,
        attempts: int,
        retries: int,
        retryable: bool,
    ) -> Dict[str, Any]:
        try:
            raw_body = error.read(MAX_ERROR_BODY_CHARS * 4)
        except Exception:
            raw_body = b""
        body = raw_body.decode("utf-8", errors="replace")
        headers = error.headers or {}
        request_id = next(
            (headers.get(name) for name in REQUEST_ID_HEADERS if headers.get(name)),
            None,
        )
        return {
            "provider": self.provider_id,
            "model": request.model_id,
            "stage": request.stage,
            "attempts": attempts,
            "http_status_code": int(error.code),
            "http_retryable": bool(retryable),
            "provider_request_id": self._sanitize(str(request_id))[:256] if request_id else None,
            "sanitized_error_type": type(error).__name__,
            "sanitized_error_message": self._sanitize(str(error.reason or error))[:MAX_ERROR_MESSAGE_CHARS],
            "sanitized_error_body": self._sanitize(body)[:MAX_ERROR_BODY_CHARS],
            "retries_before_terminal_attempt": retries,
        }

    def _terminal_error_message(
        self, details: Mapping[str, Any], attempts: int
    ) -> str:
        status = details.get("http_status_code")
        error_type = details.get("sanitized_error_type") or "unknown error"
        message = details.get("sanitized_error_message") or ""
        body = details.get("sanitized_error_body") or ""
        request_id = details.get("provider_request_id")
        parts = [
            f"{self.provider_id} {details.get('stage') or 'request'} failed for "
            f"{details.get('model') or '[unknown model]'} after {attempts} attempt(s)",
            f"status={status if status is not None else 'unavailable'}",
            f"error_type={error_type}",
        ]
        if message:
            parts.append(f"message={message}")
        if body:
            parts.append(f"body={body}")
        if request_id:
            parts.append(f"request_id={request_id}")
        return "; ".join(parts)

    def _sanitize(self, text: str) -> str:
        sanitized = str(text).replace(self._api_key, "[REDACTED]")
        patterns = (
            (r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;\"']+", r"\1[REDACTED]"),
            (r"(?i)(x-api-key\s*[:=]\s*)[^\s,;\"']+", r"\1[REDACTED]"),
            (r"(?i)([?&]key=)[^&\s\"']+", r"\1[REDACTED]"),
            (r'(?i)("(?:api[_-]?key|access[_-]?token|bearer[_-]?token)"\s*:\s*")[^"]+', r'\1[REDACTED]'),
            (r"\bsk-[A-Za-z0-9_-]{12,}\b", "[REDACTED]"),
            (r"\bAIza[A-Za-z0-9_-]{12,}\b", "[REDACTED]"),
        )
        for pattern, replacement in patterns:
            sanitized = re.sub(pattern, replacement, sanitized)
        return sanitized

    def _estimated_cost(self, usage: Mapping[str, int | None]) -> float | None:
        if not self.pricing:
            return None
        total = 0.0
        input_tokens = int(usage.get("input_tokens") or 0)
        cached_tokens = min(input_tokens, int(usage.get("cached_input_tokens") or 0))
        if "cached_input" in self.pricing:
            total += (input_tokens - cached_tokens) * float(self.pricing.get("input", 0.0))
            total += cached_tokens * float(self.pricing["cached_input"])
        else:
            total += input_tokens * float(self.pricing.get("input", 0.0))
        output_tokens = int(usage.get("output_tokens") or 0)
        reasoning_tokens = min(output_tokens, int(usage.get("reasoning_tokens") or 0))
        if "reasoning" in self.pricing:
            total += (output_tokens - reasoning_tokens) * float(self.pricing.get("output", 0.0))
            total += reasoning_tokens * float(self.pricing["reasoning"])
        else:
            total += output_tokens * float(self.pricing.get("output", 0.0))
        total /= 1_000_000
        return total


def compact_input(request: StructuredRequest) -> str:
    """Serialise the request body, with any shared context sent exactly once.

    ``request.context`` carries what every item has in common. Emitting it beside
    the item array rather than inside each item is a pure de-duplication: the model
    receives the same information, once instead of ``len(items)`` times.
    """
    # The item array stays the FIRST key so any consumer that reads the body
    # positionally still sees the items, not the context.
    body: Dict[str, Any] = {request.input_key: [dict(item) for item in request.items]}
    if request.context is not None:
        body["shared_research"] = dict(request.context)
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def classifications_from_text(text: str) -> list[Mapping[str, Any]]:
    payload = json.loads(text)
    if not isinstance(payload, dict) or not isinstance(payload.get("classifications"), list):
        raise ValueError("structured response lacked classifications array")
    return list(payload["classifications"])


def responses_output_text(raw: Mapping[str, Any]) -> str:
    if isinstance(raw.get("output_text"), str):
        return str(raw["output_text"])
    for item in raw.get("output", []) or []:
        for content in item.get("content", []) or []:
            if content.get("type") == "output_text":
                return str(content.get("text", ""))
    raise ValueError("response lacked output_text")


def token_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    return int(value)


class OpenAIResponsesTransport(HttpStructuredTransport):
    provider_id = "openai"
    endpoint = "https://api.openai.com/v1/responses"

    def build_payload(self, request: StructuredRequest) -> Dict[str, Any]:
        parameters = dict(request.operating_profile.get("parameters", {}))
        payload: Dict[str, Any] = {
            "model": request.model_id,
            "instructions": request.instructions,
            "input": compact_input(request),
            "text": {
                "verbosity": parameters.get("text_verbosity", "low"),
                "format": {
                    "type": "json_schema", "name": request.schema_name,
                    "strict": True, "schema": dict(request.schema),
                },
            },
            "max_output_tokens": 20000,
            "store": False,
        }
        if "reasoning_effort" in parameters:
            payload["reasoning"] = {"effort": parameters["reasoning_effort"]}
        if request.tools:
            payload["tools"] = [dict(tool) for tool in request.tools]
        if request.include:
            payload["include"] = list(request.include)
        return payload

    def parse_response(self, request: StructuredRequest, raw: Mapping[str, Any], **reliability: Any) -> StructuredResponse:
        usage_raw = dict(raw.get("usage", {}) or {})
        input_details = dict(usage_raw.get("input_tokens_details", {}) or {})
        output_details = dict(usage_raw.get("output_tokens_details", {}) or {})
        usage = {
            "input_tokens": token_int(usage_raw.get("input_tokens")),
            "cached_input_tokens": token_int(input_details.get("cached_tokens")),
            "output_tokens": token_int(usage_raw.get("output_tokens")),
            "reasoning_tokens": token_int(output_details.get("reasoning_tokens")),
        }
        return StructuredResponse(
            rows=classifications_from_text(responses_output_text(raw)),
            returned_model=str(raw.get("model", "")),
            estimated_cost_usd=self._estimated_cost({
                "input_tokens": usage["input_tokens"],
                "cached_input_tokens": usage["cached_input_tokens"],
                "output_tokens": usage["output_tokens"],
                "reasoning_tokens": usage["reasoning_tokens"],
            }),
            pricing_basis=self.pricing_basis,
            **usage, **reliability,
        )


class XAIResponsesTransport(OpenAIResponsesTransport):
    provider_id = "xai"
    endpoint = "https://api.x.ai/v1/responses"

    def parse_response(self, request: StructuredRequest, raw: Mapping[str, Any], **reliability: Any) -> StructuredResponse:
        parsed = super().parse_response(request, raw, **reliability)
        usage_raw = dict(raw.get("usage", {}) or {})
        ticks = usage_raw.get("cost_in_usd_ticks")
        reported = float(ticks) / 10_000_000_000 if ticks is not None else None
        return StructuredResponse(
            **{**parsed.__dict__, "provider_reported_cost_usd": reported}
        )


class GeminiGenerateContentTransport(HttpStructuredTransport):
    provider_id = "google_gemini"

    def request_url(self, request: StructuredRequest) -> str:
        model = urllib.parse.quote(request.model_id, safe="-._")
        key = urllib.parse.quote(self._api_key, safe="")
        return f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"

    def headers(self, request: StructuredRequest) -> Dict[str, str]:
        return {"Content-Type": "application/json", "Accept": "application/json"}

    def build_payload(self, request: StructuredRequest) -> Dict[str, Any]:
        parameters = dict(request.operating_profile.get("parameters", {}))
        generation: Dict[str, Any] = {
            "responseMimeType": "application/json",
            "responseJsonSchema": dict(request.schema),
            "maxOutputTokens": 20000,
        }
        if "thinking_config" in parameters:
            generation["thinkingConfig"] = parameters["thinking_config"]
        return {
            "systemInstruction": {"parts": [{"text": request.instructions}]},
            "contents": [{"role": "user", "parts": [{"text": compact_input(request)}]}],
            "generationConfig": generation,
        }

    def parse_response(self, request: StructuredRequest, raw: Mapping[str, Any], **reliability: Any) -> StructuredResponse:
        candidates = list(raw.get("candidates", []) or [])
        parts = list((candidates[0].get("content", {}) or {}).get("parts", []) or [])
        text = next(str(part["text"]) for part in parts if isinstance(part.get("text"), str))
        usage_raw = dict(raw.get("usageMetadata", {}) or {})
        usage = {
            "input_tokens": token_int(usage_raw.get("promptTokenCount")),
            "cached_input_tokens": token_int(usage_raw.get("cachedContentTokenCount")),
            "output_tokens": token_int(usage_raw.get("candidatesTokenCount")),
            "reasoning_tokens": token_int(usage_raw.get("thoughtsTokenCount")),
        }
        billable_output_tokens = int(usage["output_tokens"] or 0) + int(
            usage["reasoning_tokens"] or 0
        )
        cost_usage = {
            **usage,
            "output_tokens": billable_output_tokens,
            "reasoning_tokens": 0,
        }
        returned = str(raw.get("modelVersion", "")) or request.model_id
        return StructuredResponse(
            rows=classifications_from_text(text), returned_model=returned,
            estimated_cost_usd=self._estimated_cost(cost_usage),
            pricing_basis=self.pricing_basis,
            billable_output_tokens=billable_output_tokens,
            metadata={
                "model_identity_source": "response" if raw.get("modelVersion") else "request_endpoint",
                "billable_output_tokens": billable_output_tokens,
            },
            **usage, **reliability,
        )


class AnthropicMessagesTransport(HttpStructuredTransport):
    provider_id = "anthropic"
    endpoint = "https://api.anthropic.com/v1/messages"

    def headers(self, request: StructuredRequest) -> Dict[str, str]:
        return {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def build_payload(self, request: StructuredRequest) -> Dict[str, Any]:
        parameters = dict(request.operating_profile.get("parameters", {}))
        transformed_schema, transformations = _anthropic_schema_transform(request.schema)
        instructions = _anthropic_instructions(request.instructions, transformations)
        payload: Dict[str, Any] = {
            "model": request.model_id,
            "max_tokens": 20000,
            "system": instructions,
            "messages": [{"role": "user", "content": compact_input(request)}],
            "output_config": {
                "format": {
                    "type": "json_schema",
                    "schema": transformed_schema,
                },
                "effort": parameters["effort"],
            },
        }
        if "thinking" in parameters:
            payload["thinking"] = parameters["thinking"]
        return payload

    def parse_response(self, request: StructuredRequest, raw: Mapping[str, Any], **reliability: Any) -> StructuredResponse:
        content = list(raw.get("content", []) or [])
        text = next(str(block["text"]) for block in content if block.get("type") == "text")
        usage_raw = dict(raw.get("usage", {}) or {})
        cache_read = usage_raw.get("cache_read_input_tokens")
        if cache_read is None:
            cache_read = usage_raw.get("cache_read_input_token_count")
        usage = {
            "input_tokens": token_int(usage_raw.get("input_tokens")),
            "cached_input_tokens": token_int(cache_read),
            "output_tokens": token_int(usage_raw.get("output_tokens")),
            "reasoning_tokens": token_int(usage_raw.get("thinking_tokens")),
        }
        _, transformations = _anthropic_schema_transform(request.schema)
        return StructuredResponse(
            rows=classifications_from_text(text), returned_model=str(raw.get("model", "")),
            estimated_cost_usd=self._estimated_cost(usage),
            pricing_basis=self.pricing_basis,
            metadata={
                "transport_transformations": transformations,
                "verbal_constraint_preserved": bool(transformations),
                "canonical_post_validation": True,
            },
            **usage, **reliability,
        )

    def _http_error_details(
        self,
        request: StructuredRequest,
        error: urllib.error.HTTPError,
        *,
        attempts: int,
        retries: int,
        retryable: bool,
    ) -> Dict[str, Any]:
        details = super()._http_error_details(
            request, error, attempts=attempts, retries=retries, retryable=retryable
        )
        _, transformations = _anthropic_schema_transform(request.schema)
        details.update({
            "transport_transformations": transformations,
            "verbal_constraint_preserved": bool(transformations),
            "canonical_post_validation": True,
        })
        return details


def _anthropic_schema_transform(
    value: Any, path: str = "$"
) -> tuple[Any, list[Dict[str, Any]]]:
    """Return an Anthropic-compatible copy plus an audit of removed constraints."""
    transformations: list[Dict[str, Any]] = []
    if isinstance(value, Mapping):
        transformed: Dict[str, Any] = {}
        for key, child in value.items():
            child_path = f"{path}.{key}"
            remove = key == "maxItems" or (
                key == "minItems"
                and isinstance(child, int)
                and not isinstance(child, bool)
                and child > 1
            )
            if remove:
                transformations.append({
                    "action": "removed",
                    "keyword": key,
                    "value": child,
                    "path": child_path,
                })
                continue
            transformed_child, child_changes = _anthropic_schema_transform(
                child, child_path
            )
            transformed[key] = transformed_child
            transformations.extend(child_changes)
        return transformed, transformations
    if isinstance(value, list):
        transformed_list = []
        for index, child in enumerate(value):
            transformed_child, child_changes = _anthropic_schema_transform(
                child, f"{path}[{index}]"
            )
            transformed_list.append(transformed_child)
            transformations.extend(child_changes)
        return transformed_list, transformations
    return value, transformations


def _anthropic_instructions(
    canonical_instructions: str,
    transformations: list[Mapping[str, Any]],
) -> str:
    if not transformations:
        return canonical_instructions
    lines = [
        canonical_instructions.rstrip(),
        "",
        "ANTHROPIC TRANSPORT-SCHEMA CONSTRAINT RESTATEMENT:",
        "The following canonical array-size requirements remain mandatory even though "
        "the Anthropic transport schema cannot encode them. The response will be strictly "
        "validated against the original canonical schema:",
    ]
    for change in transformations:
        requirement = "at least" if change["keyword"] == "minItems" else "at most"
        lines.append(
            f"- {change['path']}: return {requirement} {change['value']} array item(s)."
        )
    return "\n".join(lines)
