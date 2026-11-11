from __future__ import annotations

import argparse
import json
from pathlib import Path

from audience_intelligence.app.audits import audit_frozen_x_primary


def main() -> int:
    parser = argparse.ArgumentParser(description="Reproduce the frozen X market/incident audit")
    parser.add_argument(
        "path", nargs="?", type=Path,
        default=Path("outputs/x_financial_freedom_india_01/primary_candidates.csv"),
    )
    args = parser.parse_args()
    print(json.dumps(audit_frozen_x_primary(args.path), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
