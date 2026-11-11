from __future__ import annotations

import argparse
import json
from pathlib import Path

from .experiment6_finalize_pipeline import finalize_experiment6


def main() -> int:
    parser = argparse.ArgumentParser(description="Complete Experiment 6 from its stored corrected anchor result and raw corpus")
    parser.add_argument("--config", type=Path, default=Path("config/experiment_06.json"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args(); result = finalize_experiment6(args.config, args.env_file); status = str(result.get("status", "unknown"))
    print(json.dumps({"status": status, "anchor_api_calls": result.get("final_continuation", {}).get("anchor_api_calls", 0), "youtube_api_calls": result.get("final_continuation", {}).get("youtube_api_calls", 0), "run_log": "outputs/experiment_06/run_log.json"}))
    return 0 if status == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
