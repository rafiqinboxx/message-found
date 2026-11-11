from __future__ import annotations

import argparse
import json
from pathlib import Path

from .experiment3_pipeline import run_experiment3


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Experiment 3 comment corpus validation.")
    parser.add_argument("--config", type=Path, default=Path("config/experiment_03.json"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()
    result = run_experiment3(args.config, args.env_file)
    print(json.dumps({key: value for key, value in result.items() if key not in {"selected_videos"}}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
