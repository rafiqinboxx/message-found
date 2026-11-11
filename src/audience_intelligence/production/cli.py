from __future__ import annotations

import argparse
import json
from pathlib import Path

from audience_intelligence.environment import load_env_file, require_credentials

from .config import ProductionConfig
from .fixtures import FixtureConversationGateway, FixtureSemanticProvider, load_fixture
from .models import ResearchRequest
from .runner import ProductionRunner


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the simplified retained-comment production funnel")
    parser.add_argument("--config", type=Path, default=Path("config/production_funnel_test.json"))
    parser.add_argument("--keyword", required=True)
    parser.add_argument("--market", required=True)
    parser.add_argument("--depth", type=int, default=1000)
    parser.add_argument("--cost-purpose", choices=["TEST", "DEMO", "COMMERCIAL"], default="TEST")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=["fixture", "live"], default="fixture")
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--provider", choices=["openai"], default="openai")
    parser.add_argument("--model")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument(
        "--confirm-live",
        action="store_true",
        help="Required safety acknowledgement before any external service can be constructed.",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    config = ProductionConfig.from_json(args.config)
    request = ResearchRequest(args.keyword, args.market, args.depth, args.cost_purpose)

    if args.mode == "fixture":
        if args.fixture is None:
            raise SystemExit("--fixture is required in fixture mode")
        payload = load_fixture(args.fixture)
        provider = FixtureSemanticProvider(payload)
        gateway = FixtureConversationGateway(payload)
    else:
        if not args.confirm_live:
            raise SystemExit("Live mode is locked. Add --confirm-live only after explicit run approval.")
        from .provider_openai import OpenAIProductionProvider
        from .youtube_live import ProductionYouTubeGateway

        load_env_file(args.env_file)
        credentials = require_credentials(["YOUTUBE_API_KEY", "OPENAI_API_KEY"])
        model = args.model or config.model
        provider = OpenAIProductionProvider(
            credentials["OPENAI_API_KEY"],
            model,
            maximum_retries=config.maximum_retries,
            request_timeout_seconds=config.request_timeout_seconds,
        )
        gateway = ProductionYouTubeGateway(
            credentials["YOUTUBE_API_KEY"], max_retries=config.maximum_retries
        )

    result = ProductionRunner(config, provider, gateway, args.output).run(request)
    metrics = result.get("metrics", result)
    print(json.dumps({
        "status": metrics.get("status", "unknown"),
        "outcome": metrics.get("outcome", ""),
        "substantive_comments_analyzed": metrics.get("substantive_comments_analyzed", 0),
        "primary_count": metrics.get("primary_count", 0),
        "output_dir": str(args.output),
    }))
    return 0 if metrics.get("status") in {"completed", "clarification_required"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
