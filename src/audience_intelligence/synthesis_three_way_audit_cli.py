from __future__ import annotations

import argparse
from pathlib import Path

from audience_intelligence.environment import load_env_file, require_credentials
from audience_intelligence.production.provider_http import GeminiGenerateContentTransport
from audience_intelligence.synthesis_three_way_audit import run_audit


def main() -> int:
    parser = argparse.ArgumentParser(description="Three-way synthesis quality audit")
    parser.add_argument("--confirm-live-verifier", action="store_true")
    args = parser.parse_args()
    if not args.confirm_live_verifier:
        raise SystemExit("NotebookLM semantic verification is blocked without explicit confirmation")
    load_env_file(Path(".env"))
    key = require_credentials(("GEMINI_API_KEY",))["GEMINI_API_KEY"]
    verifier = GeminiGenerateContentTransport(
        key,
        pricing_per_million_tokens_usd={"input": 0.75, "cached_input": 0.075, "output": 3.75},
        pricing_basis="Existing approved Gemini 3.6 Flash verifier pricing basis",
    )
    output = Path("outputs/synthesis_three_way_quality_audit")
    metrics = run_audit(
        pdf_path=Path("Report B.pdf"),
        notebook_b_csv=Path("Medium NotebookLM comparison/NOTEBOOK_B.csv"),
        corpus_path=Path("outputs/FINAL_RESEARCH_MODEL_BENCHMARKS/03_CLEAN_OPERATIONAL_VALIDATION_FINANCIAL_FREEDOM/03_SOL_CLEAN/notebooklm_evidence.csv"),
        baseline_path=Path("outputs/direct_synthesis_experiment_01/baseline_themes.json"),
        gemini_dir=Path("outputs/direct_synthesis_experiment_01"),
        sol_dir=Path("outputs/direct_synthesis_experiment_02_sol"),
        output_dir=output,
        verifier_transport=verifier,
    )
    print(
        "Three-way synthesis audit completed; NotebookLM semantic support: "
        f"{metrics['arms']['notebooklm']['semantic_support_percent']:.2f}%"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
