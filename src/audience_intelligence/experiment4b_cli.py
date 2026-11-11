from __future__ import annotations

import argparse
import json
from pathlib import Path

from .experiment4b_pipeline import refresh_local_analysis, run_anchor_gate, run_full


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Experiment 4B qualification refinement without YouTube calls.")
    parser.add_argument("stage", choices=("anchors", "full", "refresh"))
    parser.add_argument("--config", type=Path, default=Path("config/experiment_04b.json"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()
    if args.stage == "anchors":
        result = run_anchor_gate(args.config, args.env_file)
    elif args.stage == "full":
        result = run_full(args.config, args.env_file)
    else:
        result = refresh_local_analysis(args.config)
    output = {
        "status": result.get("status"),
        "anchors_passed": (result.get("anchor_gate") or {}).get("passed"),
        "estimated_cost_usd": ((result.get("classifier") or {}).get("usage") or {}).get("estimated_cost_usd"),
        "youtube_api_calls": result.get("youtube_api_calls"),
    }
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
