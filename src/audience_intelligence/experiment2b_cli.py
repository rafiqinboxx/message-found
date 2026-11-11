from __future__ import annotations

import argparse
import json
from pathlib import Path

from .experiment2b_pipeline import run_experiment2b


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply the local Experiment 2B deterministic relevance gate.")
    parser.add_argument("--config", type=Path, default=Path("config/experiment_02b.json"))
    args = parser.parse_args()
    print(json.dumps(run_experiment2b(args.config), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
