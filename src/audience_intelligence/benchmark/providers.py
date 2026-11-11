from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Mapping, Optional

from audience_intelligence.production.config import ProductionConfig
from audience_intelligence.production.provider_anthropic import AnthropicProductionProvider
from audience_intelligence.production.provider_gemini import GeminiProductionProvider
from audience_intelligence.production.provider_openai import OpenAIProductionProvider
from audience_intelligence.production.provider_xai import XAIProductionProvider
from audience_intelligence.production.youtube_live import ProductionYouTubeGateway

from .config import ArmConfig


class ProviderIntegrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderIntegration:
    provider_id: str
    repository_model_id: Optional[str]
    credential_name: str
    production_ready: bool
    evidence: str
    discrepancy: str = ""


# Repository-authoritative inventory. Historical scripts are evidence of a model
# boundary, but are not silently promoted to the production SemanticProvider API.
PROVIDER_INTEGRATIONS: Dict[str, ProviderIntegration] = {
    "openai": ProviderIntegration(
        "openai", "gpt-5.6-terra", "OPENAI_API_KEY", True,
        "config/production_funnel_test.json and production/provider_openai.py",
    ),
    "google_gemini": ProviderIntegration(
        "google_gemini", "gemini-3.6-flash", "GEMINI_API_KEY", True,
        "production/provider_gemini.py using the shared V3 contract",
    ),
    "anthropic": ProviderIntegration(
        "anthropic", "claude-sonnet-5", "ANTHROPIC_API_KEY", True,
        "production/provider_anthropic.py using the PM-approved exact model ID",
    ),
    "xai": ProviderIntegration(
        "xai", "grok-4.6", "XAI_API_KEY", True,
        "production/provider_xai.py using the PM-approved exact model ID",
    ),
}


def provider_inventory() -> Dict[str, Dict[str, Any]]:
    return {
        key: {
            "provider_id": value.provider_id,
            "repository_model_id": value.repository_model_id,
            "credential_name": value.credential_name,
            "production_ready": value.production_ready,
            "evidence": value.evidence,
            "discrepancy": value.discrepancy,
        }
        for key, value in PROVIDER_INTEGRATIONS.items()
    }


def validate_live_integration(arm: ArmConfig) -> None:
    integration = PROVIDER_INTEGRATIONS[arm.provider_id]
    if not integration.production_ready:
        raise ProviderIntegrationError(
            f"{arm.provider_id} is not production-integrated: {integration.discrepancy or integration.evidence}"
        )
    if arm.model_id != integration.repository_model_id:
        raise ProviderIntegrationError(
            f"{arm.provider_id} model mismatch: configured={arm.model_id}, "
            f"repository={integration.repository_model_id}"
        )


def build_live_arm(
    arm: ArmConfig,
    production_config: ProductionConfig,
    credentials: Mapping[str, str],
) -> tuple[Any, Any]:
    """Construct exactly the assigned provider and an arm-local YouTube client.

    No fallback path exists. Missing integrations fail before any client is
    constructed, keeping attribution explicit.
    """
    validate_live_integration(arm)
    integration = PROVIDER_INTEGRATIONS[arm.provider_id]
    api_key = str(credentials.get(integration.credential_name, "")).strip()
    youtube_key = str(credentials.get("YOUTUBE_API_KEY", "")).strip()
    if not api_key or not youtube_key:
        raise ProviderIntegrationError(
            f"missing environment credential for {arm.provider_id} or YouTube"
        )
    provider_classes = {
        "openai": OpenAIProductionProvider,
        "google_gemini": GeminiProductionProvider,
        "anthropic": AnthropicProductionProvider,
        "xai": XAIProductionProvider,
    }
    provider = provider_classes[arm.provider_id](
        api_key,
        arm.model_id,
        maximum_retries=production_config.maximum_retries,
        request_timeout_seconds=float(
            arm.request_timeout_seconds or production_config.request_timeout_seconds
        ),
        operating_profile=arm.operating_profile,
        pricing_per_million_tokens_usd=arm.pricing_per_million_tokens_usd,
        pricing_basis=arm.pricing_basis,
    )
    gateway = ProductionYouTubeGateway(
        youtube_key, max_retries=production_config.maximum_retries
    )
    return provider, gateway
