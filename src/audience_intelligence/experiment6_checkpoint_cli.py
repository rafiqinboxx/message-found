from __future__ import annotations

import argparse
import json
from pathlib import Path

from .experiment6_checkpoint_pipeline import recover_experiment6


def main() -> int:
    parser = argparse.ArgumentParser(description="Resume Experiment 6 with durable classification checkpoints")
    parser.add_argument("--config", type=Path, default=Path("config/experiment_06.json"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    args = parser.parse_args()
    result = recover_experiment6(args.config, args.env_file)
    recovery = result.get("checkpointed_recovery", {})
    print(json.dumps({
        "status": recovery.get("status", result.get("status", "unknown")),
        "youtube_api_calls": recovery.get("youtube_api_calls", 0),
        "anchor_api_calls": recovery.get("anchor_api_calls", 0),
        "progress_manifest": recovery.get("progress_manifest", "outputs/experiment_06/classification_progress.json"),
    }))
    return 0 if recovery.get("status") == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
