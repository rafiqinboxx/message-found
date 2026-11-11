from __future__ import annotations

import argparse
import json
from pathlib import Path

from .experiment4_pipeline import run_part_a, run_part_b


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Experiment 4 AI qualification and shallow probing.")
    parser.add_argument("part", choices=("part-a", "part-b"))
    parser.add_argument("--config", type=Path, default=Path("config/experiment_04.json"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()
    result = run_part_a(args.config, args.env_file) if args.part == "part-a" else run_part_b(args.config, args.env_file)
    summary = {
        "status": result.get("status"),
        "human_rows_evaluated": (result.get("human_qc") or {}).get("completed_rows_evaluated"),
        "agreement_rate": (result.get("calibration") or {}).get("agreement_rate"),
        "estimated_cost_usd": ((result.get("classifier") or {}).get("usage") or {}).get("estimated_cost_usd"),
        "videos_probed": (result.get("probe_selection") or {}).get("videos_selected"),
        "comments_probed": (result.get("probe_comments") or {}).get("total_retrieved"),
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

