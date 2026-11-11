from __future__ import annotations

from typing import Any, Mapping

from .provider_common import (
    StructuredProductionProvider, StructuredTransport, validate_operating_profile,
)
from .provider_contract import (
    COMMENT_INSTRUCTIONS,
    COMMENT_ITEM,
    PLAN_INSTRUCTIONS,
    PLAN_ITEM,
    SOURCE_INSTRUCTIONS,
    SOURCE_ITEM,
    TOPIC_INSTRUCTIONS,
    TOPIC_ITEM,
)
from .provider_http import OpenAIResponsesTransport


OPENAI_FROZEN_V3_PROFILE = {
    "profile_id": "openai_frozen_v3",
    "parameters": {"reasoning_effort": "none", "text_verbosity": "low"},
}


class OpenAIProductionProvider(StructuredProductionProvider):
    provider_name = "openai"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        maximum_retries: int = 2,
        request_timeout_seconds: float = 90,
        operating_profile: Mapping[str, Any] | None = None,
        pricing_per_million_tokens_usd: Mapping[str, float] | None = None,
        pricing_basis: str | None = "approved V3 OpenAI test estimate",
        transport: StructuredTransport | None = None,
    ) -> None:
        profile = dict(operating_profile or OPENAI_FROZEN_V3_PROFILE)
        validate_operating_profile(
            profile, required={"reasoning_effort"},
            allowed={"reasoning_effort", "text_verbosity"},
        )
        pricing = dict(pricing_per_million_tokens_usd or {
            "input": 2.0, "cached_input": 0.2, "output": 12.0,
        })
        boundary = transport or OpenAIResponsesTransport(
            api_key, pricing_per_million_tokens_usd=pricing,
            pricing_basis=pricing_basis,
        )
        super().__init__(
            model, boundary, operating_profile=profile,
            maximum_retries=maximum_retries,
            request_timeout_seconds=request_timeout_seconds,
        )
