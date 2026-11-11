from __future__ import annotations

import argparse
import json
from pathlib import Path

from .experiment6_pipeline import run_experiment


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Experiment 6 fresh AI-assisted YouTube discovery and shallow probe")
    parser.add_argument("--config", type=Path, default=Path("config/experiment_06.json"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()
    result = run_experiment(args.config, args.env_file)
    print(json.dumps({"status": result["status"], "run_log": "outputs/experiment_06/run_log.json"}))
    return 0 if result["status"] == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
