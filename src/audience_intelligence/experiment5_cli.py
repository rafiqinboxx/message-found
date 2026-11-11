from __future__ import annotations

import argparse
import json
from pathlib import Path

from .experiment5_pipeline import run_anchor_gate, run_full


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Experiment 5 creative-signal qualification without YouTube calls.")
    parser.add_argument("stage", choices=("anchors", "full"))
    parser.add_argument("--config", type=Path, default=Path("config/experiment_05.json"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()
    result = run_anchor_gate(args.config, args.env_file) if args.stage == "anchors" else run_full(args.config, args.env_file)
    print(json.dumps({
        "status": result.get("status"),
        "anchors_passed": (result.get("anchor_gate") or {}).get("passed"),
        "projected_total_cost_usd": (result.get("full_run_cost_projection") or {}).get("projected_total_experiment5_cost_usd"),
        "estimated_cost_usd": ((result.get("classifier") or {}).get("usage") or {}).get("estimated_cost_usd"),
        "youtube_api_calls": result.get("youtube_api_calls"),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
