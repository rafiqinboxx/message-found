from __future__ import annotations

import argparse
import json
from pathlib import Path

from .experiment6_resume_pipeline import resume_experiment6


def main() -> int:
    parser = argparse.ArgumentParser(description="Resume Experiment 6 from its existing 734-comment raw corpus")
    parser.add_argument("--config", type=Path, default=Path("config/experiment_06.json"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()
    result = resume_experiment6(args.config, args.env_file)
    status = str(result.get("status", "unknown"))
    print(json.dumps({"status": status, "youtube_requests": result.get("continuation", {}).get("youtube_requests", 0), "run_log": "outputs/experiment_06/run_log.json"}))
    return 0 if status == "completed_after_fixed_anchor_continuation" else 2


if __name__ == "__main__":
    raise SystemExit(main())
