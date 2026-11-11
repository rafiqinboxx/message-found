from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

from .environment import load_env_file, require_credentials
from .errors import ValidationHarnessError
from .experiment2_config import load_core_angles, load_experiment2_config
from .experiment2_pipeline import build_search_specs, run_experiment2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run isolated Experiment 2 YouTube discovery.")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/experiment_02.json"),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("outputs/experiment_02"),
    )
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--check", action="store_true")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_experiment2_config(args.config)
        core_families, _, _ = load_core_angles(config)
        primary_specs = build_search_specs(
            config, core_families, "primary_window", include_supplementary=True
        )
        backfill_specs = build_search_specs(
            config, core_families, "backfill_window", include_supplementary=False
        )
        load_env_file(args.env_file)
        credentials = require_credentials(("YOUTUBE_API_KEY",))
        if args.check:
            print(
                f"Experiment 2 preflight passed: {len(core_families)} core angles, "
                f"{len(primary_specs)} primary searches, up to {len(backfill_specs)} conditional backfill searches, "
                "and YOUTUBE_API_KEY present. No external API was called."
            )
            return 0
        run_log = run_experiment2(
            config=config,
            output_dir=args.output_dir,
            youtube_api_key=credentials["YOUTUBE_API_KEY"],
        )
        print(json.dumps(run_log, indent=2))
        return 0
    except ValidationHarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
