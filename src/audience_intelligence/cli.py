from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

from .config import load_config
from .environment import load_env_file, require_credentials
from .errors import ValidationHarnessError
from .pipeline import run_pipeline
from .planner import create_planner


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Load PM-supplied search angles and build a YouTube candidate universe."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("config/experiment_01.json"),
        help="experiment JSON file (default: config/experiment_01.json)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("outputs"),
        help="artifact directory (default: outputs)",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=Path(".env"),
        help="local credential file (default: .env)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate config and credential presence without calling external APIs",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
        load_env_file(args.env_file)
        credentials = require_credentials(("YOUTUBE_API_KEY",))
        if args.check:
            planner = create_planner(
                planner_type=str(config.planning["type"]),
                search_angles_path=config.search_angles_path,
            )
            planner_result = planner.generate(
                config.brief, int(config.planning["target_search_families"])
            )
            print(
                f"Preflight passed for {config.experiment_id}: config valid, "
                f"{len(planner_result.families)} search families loaded, and YOUTUBE_API_KEY present."
            )
            return 0
        run_log = run_pipeline(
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
