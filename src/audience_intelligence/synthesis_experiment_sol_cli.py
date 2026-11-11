from __future__ import annotations

import argparse
import json
from pathlib import Path

from audience_intelligence.environment import load_env_file, require_credentials
from audience_intelligence.production.provider_http import (
    GeminiGenerateContentTransport,
    OpenAIResponsesTransport,
)
from audience_intelligence.synthesis_experiment import (
    SYNTHESIS_INSTRUCTIONS,
    load_evidence,
    run_experiment,
    synthesis_response_schema,
)


SOL_MODEL = "gpt-5.6-sol"
SOL_PROFILE = {
    "profile_id": "openai_medium",
    "parameters": {"reasoning_effort": "medium", "text_verbosity": "low"},
}
SOL_SPEND_CEILING_USD = 3.0


def projected_max_sol_synthesis_cost(corpus_path: Path) -> float:
    """Conservative byte-count token bound plus the transport's output-token maximum."""
    rows = load_evidence(corpus_path)
    input_object = {
        "items": [{
            "item_id": "SYNTHESIS", "research_topic": "Financial Freedom",
            "target_market": "India", "primary_evidence": rows,
        }]
    }
    input_bytes = len(json.dumps(input_object, ensure_ascii=False).encode("utf-8"))
    instruction_bytes = len(SYNTHESIS_INSTRUCTIONS.encode("utf-8"))
    schema_bytes = len(json.dumps(synthesis_response_schema()).encode("utf-8"))
    overhead_bytes = 4096
    conservative_input_tokens = input_bytes + instruction_bytes + schema_bytes + overhead_bytes
    return (
        conservative_input_tokens * 4.0 / 1_000_000
        + 20_000 * 20.0 / 1_000_000
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Sol direct RLE synthesis validation experiment")
    parser.add_argument("--confirm-live", action="store_true")
    args = parser.parse_args()
    if not args.confirm_live:
        raise SystemExit("Sol synthesis and Gemini verification are blocked without --confirm-live")

    load_env_file(Path(".env"))
    credentials = require_credentials(("OPENAI_API_KEY", "GEMINI_API_KEY"))
    synthesis_transport = OpenAIResponsesTransport(
        credentials["OPENAI_API_KEY"],
        pricing_per_million_tokens_usd={"input": 4.0, "cached_input": 0.4, "output": 20.0},
        pricing_basis="OpenAI official gpt-5.6-sol model page; promotional standard API pricing checked 2026-08-22",
    )
    verifier_transport = GeminiGenerateContentTransport(
        credentials["GEMINI_API_KEY"],
        pricing_per_million_tokens_usd={"input": 0.75, "cached_input": 0.075, "output": 3.75},
        pricing_basis="Existing approved Gemini 3.6 Flash verifier pricing basis",
    )
    corpus = Path("outputs/FINAL_RESEARCH_MODEL_BENCHMARKS/03_CLEAN_OPERATIONAL_VALIDATION_FINANCIAL_FREEDOM/03_SOL_CLEAN/notebooklm_evidence.csv")
    projected_cost = projected_max_sol_synthesis_cost(corpus)
    if projected_cost > SOL_SPEND_CEILING_USD:
        raise SystemExit("Projected Sol synthesis spend exceeds the approved $3.00 ceiling")
    output = Path("outputs/direct_synthesis_experiment_02_sol")
    result = run_experiment(
        corpus_path=corpus,
        report_b_path=Path("tmp/pdfs/blind_report_audit/REPORT_B.txt"),
        output_dir=output,
        synthesis_transport=synthesis_transport,
        verifier_transport=verifier_transport,
        synthesis_provider="openai",
        synthesis_model=SOL_MODEL,
        synthesis_profile=SOL_PROFILE,
        synthesis_api_schema_override=synthesis_response_schema(),
        synthesis_spend_ceiling_usd=SOL_SPEND_CEILING_USD,
        verifier_spend_ceiling_usd=1.5,
        projected_max_synthesis_cost_usd=projected_cost,
        version_labels=("VERSION_C", "VERSION_D"),
    )
    print(f"Sol direct synthesis experiment: {result['status']}; output: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
