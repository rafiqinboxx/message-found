from __future__ import annotations

import argparse
from pathlib import Path

from audience_intelligence.environment import load_env_file, require_credentials
from audience_intelligence.production.provider_http import (
    GeminiGenerateContentTransport, OpenAIResponsesTransport,
)

from .classifier import XEvidenceClassifier
from .config import load_config
from .runner import finalize_notebooklm_export, run_diagnostic
from .transport import XApiV2ReadGateway


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Lean X source diagnostic")
    result.add_argument("--config", type=Path, default=Path("config/x_diagnostic_financial_freedom_india.json"))
    result.add_argument("--mode", choices=("live", "finalize-review"), required=True)
    result.add_argument("--confirm-live", action="store_true")
    result.add_argument("--review-file", type=Path)
    result.add_argument("--notebooklm-output", type=Path)
    return result


def main() -> int:
    args = parser().parse_args()
    if args.mode == "finalize-review":
        if not args.review_file or not args.notebooklm_output:
            raise SystemExit("--review-file and --notebooklm-output are required")
        count = finalize_notebooklm_export(args.review_file, args.notebooklm_output)
        print(f"NotebookLM verified-primary rows: {count}")
        return 0
    if not args.confirm_live:
        raise SystemExit("Live X/Gemini calls are blocked. Add --confirm-live only after PM approval.")
    config = load_config(args.config)
    load_env_file(Path(".env"))
    credential_name = {
        "google_gemini": "GEMINI_API_KEY", "openai": "OPENAI_API_KEY",
    }[config.provider]
    credentials = require_credentials(("X_BEARER_TOKEN", credential_name))
    gateway = XApiV2ReadGateway(
        credentials["X_BEARER_TOKEN"], maximum_retries=config.maximum_retries,
        timeout_seconds=config.request_timeout_seconds,
    )
    transport_type = (
        GeminiGenerateContentTransport
        if config.provider == "google_gemini" else OpenAIResponsesTransport
    )
    transport = transport_type(
        credentials[credential_name],
        pricing_per_million_tokens_usd=config.pricing_per_million_tokens_usd,
        pricing_basis=config.pricing_basis,
    )
    classifier = XEvidenceClassifier(
        transport, provider=config.provider, model=config.model,
        operating_profile=config.operating_profile,
        batch_size=config.classifier_batch_size,
        maximum_retries=config.maximum_retries,
        request_timeout_seconds=config.request_timeout_seconds,
        spend_ceiling_usd=config.max_model_spend_usd,
    )
    result = run_diagnostic(config, gateway, classifier)
    print(f"X diagnostic status: {result['status']}; output: {config.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
