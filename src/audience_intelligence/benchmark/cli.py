from __future__ import annotations

import argparse
import json
from pathlib import Path

from audience_intelligence.environment import load_env_file, require_credentials

from .config import BenchmarkConfig
from .orchestrator import BenchmarkOrchestrator
from .providers import PROVIDER_INTEGRATIONS, validate_live_integration


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run isolated concurrent production-funnel benchmark arms")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--mode", choices=["fixture", "live"], default="fixture")
    parser.add_argument("--production-fixture", default="tests/fixtures/production_funnel.json")
    parser.add_argument("--benchmark-fixture", default="tests/fixtures/four_provider_benchmark.json")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--confirm-live", action="store_true")
    parser.add_argument("--confirm-four-provider-benchmark", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    config = BenchmarkConfig.from_json(args.config)
    config.validate(mode=args.mode)
    live_confirmed = args.confirm_live and args.confirm_four_provider_benchmark
    if args.mode == "live":
        if not live_confirmed:
            raise SystemExit(
                "Live benchmark is locked. Both --confirm-live and "
                "--confirm-four-provider-benchmark are required after explicit approval."
            )
        # Integration and exact model checks occur before credentials are read or
        # any live client can be constructed.
        for arm in config.enabled_arms():
            validate_live_integration(arm)
        load_env_file(args.env_file)
        credential_names = ["YOUTUBE_API_KEY"] + [
            PROVIDER_INTEGRATIONS[arm.provider_id].credential_name
            for arm in config.enabled_arms()
        ]
        require_credentials(credential_names)
    orchestrator = BenchmarkOrchestrator(
        config,
        Path.cwd(),
        mode=args.mode,
        live_confirmed=live_confirmed,
        production_fixture_path=args.production_fixture,
        benchmark_fixture_path=args.benchmark_fixture,
    )
    result = orchestrator.run()
    print(json.dumps({
        "benchmark_id": result["benchmark_id"],
        "status": result["status"],
        "arms": {arm["arm_id"]: arm["status"] for arm in result["arms"]},
        "winner_declared": False,
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
