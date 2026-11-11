from __future__ import annotations

from typing import Any, Mapping

from .provider_common import (
    StructuredProductionProvider, StructuredTransport, validate_operating_profile,
)
from .provider_http import AnthropicMessagesTransport


class AnthropicProductionProvider(StructuredProductionProvider):
    provider_name = "anthropic"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        operating_profile: Mapping[str, Any],
        maximum_retries: int = 2,
        request_timeout_seconds: float = 90,
        pricing_per_million_tokens_usd: Mapping[str, float] | None = None,
        pricing_basis: str | None = None,
        transport: StructuredTransport | None = None,
    ) -> None:
        validate_operating_profile(
            operating_profile,
            required={"thinking", "effort"},
            allowed={"thinking", "effort"},
        )
        effort = operating_profile["parameters"]["effort"]
        if not isinstance(effort, str) or not effort.strip():
            raise ValueError("Anthropic operating_profile effort must be a non-empty string")
        boundary = transport or AnthropicMessagesTransport(
            api_key, pricing_per_million_tokens_usd=pricing_per_million_tokens_usd,
            pricing_basis=pricing_basis,
        )
        super().__init__(
            model, boundary, operating_profile=operating_profile,
            maximum_retries=maximum_retries,
            request_timeout_seconds=request_timeout_seconds,
        )
