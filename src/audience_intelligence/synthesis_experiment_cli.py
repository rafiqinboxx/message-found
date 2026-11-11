from __future__ import annotations

import argparse
from pathlib import Path

from audience_intelligence.environment import load_env_file, require_credentials
from audience_intelligence.production.provider_http import GeminiGenerateContentTransport
from audience_intelligence.synthesis_experiment import run_experiment


def main() -> int:
    parser = argparse.ArgumentParser(description="Direct RLE synthesis validation experiment")
    parser.add_argument("--confirm-live", action="store_true")
    args = parser.parse_args()
    if not args.confirm_live:
        raise SystemExit("Gemini synthesis is blocked without --confirm-live")
    load_env_file(Path(".env"))
    key = require_credentials(("GEMINI_API_KEY",))["GEMINI_API_KEY"]
    transport = GeminiGenerateContentTransport(
        key,
        pricing_per_million_tokens_usd={"input": 0.75, "cached_input": 0.075, "output": 3.75},
        pricing_basis="Existing approved repository Gemini 3.6 Flash pricing basis",
    )
    output = Path("outputs/direct_synthesis_experiment_01")
    result = run_experiment(
        corpus_path=Path("outputs/FINAL_RESEARCH_MODEL_BENCHMARKS/03_CLEAN_OPERATIONAL_VALIDATION_FINANCIAL_FREEDOM/03_SOL_CLEAN/notebooklm_evidence.csv"),
        report_b_path=Path("tmp/pdfs/blind_report_audit/REPORT_B.txt"),
        output_dir=output, transport=transport,
    )
    print(f"Direct synthesis experiment: {result['status']}; output: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
