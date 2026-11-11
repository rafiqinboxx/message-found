from __future__ import annotations

import argparse
import json
from pathlib import Path

from audience_intelligence.app.audits import audit_stage1_combined_corpus


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Audit the frozen Stage 1 combined synthesis boundary"
    )
    parser.add_argument(
        "--config", type=Path,
        default=Path("config/walking_skeleton_stage1.json"),
    )
    args = parser.parse_args()
    print(json.dumps(
        audit_stage1_combined_corpus(args.config.resolve()),
        ensure_ascii=False, indent=2, sort_keys=True,
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
