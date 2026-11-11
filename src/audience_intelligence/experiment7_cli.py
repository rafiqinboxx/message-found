from __future__ import annotations

import argparse
import json
from pathlib import Path

from .experiment7_pipeline import run_experiment7


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Experiment 7 selective deep collection and final validation")
    parser.add_argument("--config", type=Path, default=Path("config/experiment_07.json"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()
    result = run_experiment7(args.config, args.env_file)
    print(json.dumps({
        "status": result.get("status", "unknown"),
        "youtube_search_calls": result.get("scope", {}).get("youtube_search_calls", 0),
        "anchor_calls": result.get("scope", {}).get("anchor_calls", 0),
        "run_log": "outputs/experiment_07/run_log.json",
    }))
    return 0 if result.get("status") == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
