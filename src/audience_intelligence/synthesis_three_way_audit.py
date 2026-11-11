from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Mapping, Sequence

from audience_intelligence.output import write_csv, write_json
from audience_intelligence.production.provider_common import StructuredTransport
from audience_intelligence.synthesis_experiment import (
    VERIFY_INSTRUCTIONS,
    VERIFY_ITEM,
    apply_verification,
    call_structured,
    load_evidence,
    relation_items,
)


EXPECTED_CORPUS_SHA = "0a6b72d1afb62f66f370c937007284f5bd99ad77df5adf44d5f33527500a0edd"
NOTEBOOKLM_VERIFIER_SPEND_CEILING_USD = 0.50


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def extract_report_b_pdf(pdf_path: Path) -> Dict[str, Any]:
    from pypdf import PdfReader

    reader = PdfReader(str(pdf_path))
    pages = [page.extract_text() or "" for page in reader.pages]
    full_text = "\n".join(pages)
    identity_checks = {
        "title": "THE PURSUIT OF FINANCIAL FREEDOM IN\n INDIA" in pages[0]
        or "THE PURSUIT OF FINANCIAL FREEDOM IN INDIA" in normalize_text(pages[0]),
        "source_material": "Source Material: NOTEBOOK_B.csv" in pages[0],
        "comments_232": "Total Comments Analyzed: 232" in pages[0],
        "channels_29": "Unique Channels: 29" in pages[0],
        "analysis_date": "August 24, 2026" in pages[0],
        "nine_themes": len(re.findall(r"(?m)^THEME\s+\d+:", full_text)) == 9,
        "theme_1": "THEME 1: The 'Humiliation on Repeat' of Urban Renting" in full_text,
        "theme_2": "THEME 2: Crushing Loan Stress, Suicide Fear, & the Prepayment Obsession" in full_text,
    }
    if len(pages) != 13 or not all(identity_checks.values()):
        raise ValueError(f"REPORT B PDF identity checks failed: {identity_checks}")

    themes: List[Dict[str, Any]] = []
    for number in range(1, 10):
        page = pages[number + 1]
        title_match = re.search(rf"THEME {number}:\s*(.+?)\n", page)
        if not title_match:
            raise ValueError(f"REPORT B PDF theme {number} was not extractable")
        title = normalize_text(title_match.group(1))
        remainder = page[title_match.end():]
        what_happens, remainder = remainder.split("Underlying Structural Tension:", 1)
        underlying, remainder = re.split(
            r"Core Human Emotional\s*\n?Tension:", remainder, maxsplit=1
        )
        human, remainder = remainder.split("Supporting Evidence IDs:", 1)
        evidence_block = remainder.split("Independent Source Breadth:", 1)[0]
        ids = re.findall(r"AI-[A-F0-9]{20}", evidence_block)
        themes.append({
            "theme_id": f"B{number:02d}",
            "title": title,
            "what_happens": normalize_text(what_happens),
            "underlying_tension": normalize_text(underlying),
            "human_tension": normalize_text(human),
            "supporting_evidence_ids": ids,
        })
    return {
        "pdf_path": str(pdf_path),
        "pdf_sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
        "page_count": len(pages),
        "identity_checks": identity_checks,
        "source_material": "NOTEBOOK_B.csv",
        "reported_comments_analyzed": 232,
        "reported_unique_channels": 29,
        "reported_analysis_date": "2026-08-24",
        "themes": themes,
    }


def verify_baseline_fidelity(
    pdf_themes: Sequence[Mapping[str, Any]],
    baseline_themes: Sequence[Mapping[str, Any]],
) -> List[Dict[str, Any]]:
    discrepancies: List[Dict[str, Any]] = []
    if len(pdf_themes) != len(baseline_themes):
        discrepancies.append({
            "field": "theme_count", "pdf": len(pdf_themes),
            "baseline_json": len(baseline_themes),
        })
        return discrepancies
    for pdf_theme, baseline in zip(pdf_themes, baseline_themes):
        for field in (
            "theme_id", "title", "what_happens", "underlying_tension", "human_tension"
        ):
            if normalize_text(str(pdf_theme[field])) != normalize_text(str(baseline[field])):
                discrepancies.append({
                    "theme_id": pdf_theme["theme_id"], "field": field,
                    "pdf": pdf_theme[field], "baseline_json": baseline[field],
                })
        if list(pdf_theme["supporting_evidence_ids"]) != list(
            baseline["supporting_evidence_ids"]
        ):
            discrepancies.append({
                "theme_id": pdf_theme["theme_id"],
                "field": "supporting_evidence_ids",
                "pdf": pdf_theme["supporting_evidence_ids"],
                "baseline_json": baseline["supporting_evidence_ids"],
            })
    return discrepancies


def csv_equivalence(first: Path, second: Path) -> Dict[str, Any]:
    first_rows = load_evidence(first)
    second_rows = load_evidence(second)
    fields = (
        "evidence_id", "AUDIENCE_COMMENT_VERBATIM", "video_title", "channel",
        "source_url", "relevance_basis",
    )
    by_first = {row["evidence_id"]: row for row in first_rows}
    by_second = {row["evidence_id"]: row for row in second_rows}
    mismatches = {
        field: sorted(
            evidence_id for evidence_id, row in by_first.items()
            if evidence_id not in by_second or row[field] != by_second[evidence_id][field]
        ) for field in fields
    }
    return {
        "first_path": str(first), "second_path": str(second),
        "first_sha256": hashlib.sha256(first.read_bytes()).hexdigest(),
        "second_sha256": hashlib.sha256(second.read_bytes()).hexdigest(),
        "first_rows": len(first_rows), "second_rows": len(second_rows),
        "byte_identical": first.read_bytes() == second.read_bytes(),
        "ordered_evidence_ids_identical": [row["evidence_id"] for row in first_rows]
        == [row["evidence_id"] for row in second_rows],
        "field_mismatches": mismatches,
        "equivalent": len(first_rows) == len(second_rows)
        and not any(mismatches.values()),
    }


def as_rles(themes: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return [{
        "rle_id": theme["theme_id"], "title": theme["title"],
        "what_happens": theme["what_happens"],
        "underlying_tension": theme["underlying_tension"],
        "human_tension": theme["human_tension"],
        "supporting_evidence_ids": list(theme["supporting_evidence_ids"]),
        "representative_evidence_ids": list(theme["supporting_evidence_ids"])[:2],
        "contrasting_evidence_ids": [],
    } for theme in themes]


def supported_only_metrics(
    rle_ids: Sequence[str], relationships: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    per_rle = []
    for rle_id in rle_ids:
        rows = [row for row in relationships if row["rle_id"] == rle_id]
        counts = {
            verdict: sum(row["verdict"] == verdict for row in rows)
            for verdict in ("SUPPORTED", "AMBIGUOUS", "NOT_SUPPORTED")
        }
        per_rle.append({
            "rle_id": rle_id, "relationships": len(rows), **counts,
            "support_percent": round(100 * counts["SUPPORTED"] / len(rows), 2)
            if rows else 0.0,
        })
    supported = sum(row["SUPPORTED"] for row in per_rle)
    ambiguous = sum(row["AMBIGUOUS"] for row in per_rle)
    not_supported = sum(row["NOT_SUPPORTED"] for row in per_rle)
    total = supported + ambiguous + not_supported
    return {
        "original_rles": len(rle_ids),
        "rles_retaining_at_least_2_supported": sum(row["SUPPORTED"] >= 2 for row in per_rle),
        "rles_retaining_at_least_3_supported": sum(row["SUPPORTED"] >= 3 for row in per_rle),
        "rles_with_fewer_than_2_supported": sum(row["SUPPORTED"] < 2 for row in per_rle),
        "rles_with_fewer_than_3_supported": sum(row["SUPPORTED"] < 3 for row in per_rle),
        "supported_relationships_remaining": supported,
        "ambiguous_relationships_removed": ambiguous,
        "not_supported_relationships_removed": not_supported,
        "relationships_evaluated": total,
        "semantic_support_percent": round(100 * supported / total, 2) if total else 0.0,
        "per_rle": per_rle,
    }


def load_existing_arm(root: Path, arm_name: str) -> Dict[str, Any]:
    metrics = json.loads((root / "metrics.json").read_text(encoding="utf-8"))
    config = json.loads((root / "config_snapshot.json").read_text(encoding="utf-8"))
    with (root / "relationship_verification.csv").open(encoding="utf-8", newline="") as handle:
        relationships = list(csv.DictReader(handle))
    rles = json.loads((root / "verified_rles.json").read_text(encoding="utf-8"))["rles"]
    supported_view = supported_only_metrics(
        [str(row["rle_id"]) for row in rles], relationships
    )
    synthesis_model = config.get("synthesis_model", config.get("model"))
    return {
        "arm": arm_name,
        "source_dir": str(root),
        "corpus_path": config["corpus_path"],
        "corpus_sha256": config["corpus_sha256"],
        "synthesis_model": synthesis_model,
        "rle_count": metrics["rles_proposed"],
        "evidence_id_validity_percent": metrics["evidence_id_validity_percent"],
        "fabricated_evidence_ids": metrics["fabricated_evidence_ids"],
        "relationships_evaluated": metrics["semantic_relationships_evaluated"],
        "semantic_verdicts": metrics["semantic_verdicts"],
        "semantic_support_percent": metrics["semantic_support_percent"],
        "collapsed_rles": metrics["collapsed_rles"],
        "synthesis_cost_usd": metrics["synthesis_cost_usd"],
        "synthesis_runtime_seconds": metrics["synthesis_runtime_seconds"],
        "supported_only": supported_view,
    }


def three_way_theme_map() -> Dict[str, Any]:
    return {
        "method": "Manual semantic alignment of existing RLE claims; no model call and no forced matches.",
        "found_by_all_three": [
            {"territory": "Rental insecurity driving homeownership", "notebooklm": ["B01"], "gemini": ["rle_2"], "sol": ["RLE-05"], "explanation": "All describe landlord/rental friction turning ownership into dignity and stability, though Sol and Gemini frame the EMI trade-off more compactly."},
            {"territory": "Debt anxiety and accelerated repayment", "notebooklm": ["B02"], "gemini": ["rle_3"], "sol": ["RLE-04"], "explanation": "All identify debt as a loss of peace/freedom and prepayment as emotional relief."},
            {"territory": "Basic costs defeat standard saving advice", "notebooklm": ["B03"], "gemini": ["rle_5"], "sol": ["RLE-01", "RLE-03"], "explanation": "All capture income being exhausted by necessities; Sol separates low-surplus reality from template mismatch, while Gemini merges several obligations."},
            {"territory": "Women's financial agency under family pressure", "notebooklm": ["B05"], "gemini": ["rle_6"], "sol": ["RLE-12"], "explanation": "All describe earning/ownership as protection while family expectations constrain control."},
            {"territory": "Side-hustle entry barriers and exhaustion", "notebooklm": ["B06"], "gemini": ["rle_4"], "sol": ["RLE-08"], "explanation": "All identify client acquisition, saturation, underpayment and post-work exhaustion."},
            {"territory": "Gold and land as trusted tangible safety", "notebooklm": ["B09"], "gemini": ["rle_1"], "sol": ["RLE-09"], "explanation": "All contrast familiar physical assets with confusing or volatile financial markets."},
        ],
        "notebooklm_and_sol": [
            {"territory": "Family obligations redirect personal income", "notebooklm": ["B04"], "gemini": [], "sol": ["RLE-02"], "explanation": "NotebookLM and Sol preserve this as a distinct family-security pattern; Gemini mentions remittances inside a broader cash-flow RLE but does not recover the full territory."},
        ],
        "notebooklm_and_gemini": [],
        "sol_and_gemini": [
            {"territory": "Present enjoyment versus future saving", "notebooklm": [], "gemini": ["rle_9"], "sol": ["RLE-11"], "explanation": "Both direct systems identify the same intertemporal emotional conflict; NotebookLM does not retain it as one of nine core themes."},
            {"territory": "Rural/ancestral property as an affordability buffer", "notebooklm": [], "gemini": ["rle_7"], "sol": ["RLE-06"], "explanation": "Both distinguish metro housing pressure from village land or ancestral fallback; Gemini's version has much weaker evidence precision."},
        ],
        "only_notebooklm": [
            {"territory": "Double taxation and inflation squeeze", "notebooklm": ["B07"], "explanation": "Neither direct arm recovers this as a standalone RLE."},
            {"territory": "Options trading/gambling losses compounding debt", "notebooklm": ["B08"], "explanation": "Neither direct arm preserves this specialized high-risk-loss pattern."},
        ],
        "only_gemini": [
            {"territory": "Structured multi-account and micro-investment systems", "gemini": ["rle_8"], "explanation": "A method-adoption pattern not represented as a distinct theme elsewhere; partially adjacent to Sol's financial-learning RLE but not equivalent."},
        ],
        "only_sol": [
            {"territory": "Late financial learning and regret", "sol": ["RLE-07"], "explanation": "Sol isolates learning timing and regret rather than only the resulting money-management method."},
            {"territory": "Long wealth journeys versus early-retirement pressure", "sol": ["RLE-10"], "explanation": "Sol uniquely frames the psychological cost and realism of FIRE-style targets."},
        ],
        "overbreadth_or_merging": [
            {"arm": "NotebookLM", "rle_ids": ["B02"], "explanation": "The dramatic title and claim combine ordinary debt stress, prepayment behavior, relationship strain and suicidal ideation; verifier results determine whether every cited item supports that full framing."},
            {"arm": "Gemini", "rle_ids": ["rle_5"], "explanation": "Combines necessities, taxes and family remittances into one cash-flow depletion claim, producing substantial ambiguous/unsupported attachment."},
            {"arm": "Gemini", "rle_ids": ["rle_7"], "explanation": "Broadly combines urban migration, village living and ancestral property; only two claimed relationships were clearly supported."},
            {"arm": "Sol", "rle_ids": ["RLE-05"], "explanation": "Combines diverse rental grievances with the causal move toward ownership; half the claimed relationships were ambiguous under the fixed verifier."},
            {"arm": "Sol", "rle_ids": ["RLE-11"], "explanation": "Combines restraint regret and carefree-spending regret into one bidirectional tension, leaving fewer than half the attachments clearly supported."},
        ],
    }


def comparison_markdown(metrics: Mapping[str, Any], theme_map: Mapping[str, Any]) -> str:
    arms = metrics["arms"]
    n, g, s = arms["notebooklm"], arms["gemini_direct"], arms["sol_direct"]
    lines = [
        "# Three-Way Synthesis Quality Audit", "",
        "This is a PM audit, not an independent blind review and not a product-architecture decision.", "",
        "## Primary comparison", "",
        "| Measure | NotebookLM REPORT B | Gemini direct | Sol direct |",
        "|---|---:|---:|---:|",
        f"| RLEs | {n['rle_count']} | {g['rle_count']} | {s['rle_count']} |",
        f"| Relationships | {n['relationships_evaluated']} | {g['relationships_evaluated']} | {s['relationships_evaluated']} |",
        f"| SUPPORTED | {n['semantic_verdicts']['SUPPORTED']} | {g['semantic_verdicts']['SUPPORTED']} | {s['semantic_verdicts']['SUPPORTED']} |",
        f"| AMBIGUOUS | {n['semantic_verdicts']['AMBIGUOUS']} | {g['semantic_verdicts']['AMBIGUOUS']} | {s['semantic_verdicts']['AMBIGUOUS']} |",
        f"| NOT_SUPPORTED | {n['semantic_verdicts']['NOT_SUPPORTED']} | {g['semantic_verdicts']['NOT_SUPPORTED']} | {s['semantic_verdicts']['NOT_SUPPORTED']} |",
        f"| Semantic support | {n['semantic_support_percent']:.2f}% | {g['semantic_support_percent']:.2f}% | {s['semantic_support_percent']:.2f}% |",
        f"| RLEs >=2 supported | {n['supported_only']['rles_retaining_at_least_2_supported']} | {g['supported_only']['rles_retaining_at_least_2_supported']} | {s['supported_only']['rles_retaining_at_least_2_supported']} |",
        f"| RLEs >=3 supported | {n['supported_only']['rles_retaining_at_least_3_supported']} | {g['supported_only']['rles_retaining_at_least_3_supported']} | {s['supported_only']['rles_retaining_at_least_3_supported']} |",
        f"| Synthesis cost | Unavailable | ${g['synthesis_cost_usd']:.6f} | ${s['synthesis_cost_usd']:.6f} |",
        f"| Synthesis runtime | Unavailable | {g['synthesis_runtime_seconds']:.2f}s | {s['synthesis_runtime_seconds']:.2f}s |",
        "", "## Supported-only view", "",
        "AMBIGUOUS and NOT_SUPPORTED relationships are removed; historical pass/fail results are unchanged.", "",
        f"- NotebookLM retains {n['supported_only']['supported_relationships_remaining']} relationships across {n['supported_only']['rles_retaining_at_least_2_supported']} RLEs with at least two clear supports.",
        f"- Gemini retains {g['supported_only']['supported_relationships_remaining']} relationships across {g['supported_only']['rles_retaining_at_least_2_supported']} RLEs with at least two clear supports.",
        f"- Sol retains {s['supported_only']['supported_relationships_remaining']} relationships across {s['supported_only']['rles_retaining_at_least_2_supported']} RLEs with at least two clear supports.",
        "", "## Theme map", "",
    ]
    for entry in theme_map["found_by_all_three"]:
        lines.append(f"- All three: **{entry['territory']}** — {entry['explanation']}")
    for category, label in (
        ("notebooklm_and_sol", "NotebookLM + Sol"),
        ("sol_and_gemini", "Sol + Gemini"),
        ("only_notebooklm", "NotebookLM only"),
        ("only_gemini", "Gemini only"),
        ("only_sol", "Sol only"),
    ):
        for entry in theme_map[category]:
            lines.append(f"- {label}: **{entry['territory']}** — {entry['explanation']}")
    lines.extend([
        "", "## Defect separation", "",
        "Semantic grounding measures whether cited evidence supports an RLE. NotebookLM's previously observed source/channel counting, evidence reuse, merged-channel presentation and model-generated numeric claims are separate provenance/numeric-integrity defects and are not included in its semantic-support percentage.",
        "", "## Qualitative interpretation boundary", "",
        "Narrative force is not evidence precision. NotebookLM is the most editorially polished and rhetorically rich output, but that advantage must be read alongside its measured grounding and provenance controls. Direct synthesis is operationally simpler and gives the application deterministic ownership of counts and provenance. Independent review is still required for marketer usefulness and final architecture.",
        "", "THREE-WAY SYNTHESIS QUALITY AUDIT COMPLETE — PM/INDEPENDENT REVIEW REQUIRED.", "",
    ])
    return "\n".join(lines)


def run_audit(
    *, pdf_path: Path, notebook_b_csv: Path, corpus_path: Path,
    baseline_path: Path, gemini_dir: Path, sol_dir: Path,
    output_dir: Path, verifier_transport: StructuredTransport,
) -> Mapping[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    audit_log: Dict[str, Any] = {
        "status": "RUNNING", "started_at": utc_now(), "errors": [],
        "new_synthesis_calls": 0, "research_data_retrieval_calls": 0,
    }
    write_json(output_dir / "audit_log.json", audit_log)
    telemetry: List[Mapping[str, Any]] = []
    try:
        extraction = extract_report_b_pdf(pdf_path)
        equivalence = csv_equivalence(notebook_b_csv, corpus_path)
        if not equivalence["equivalent"] or not equivalence["byte_identical"]:
            raise ValueError("NOTEBOOK_B.csv and frozen evidence corpus are not equivalent")
        if equivalence["second_sha256"] != EXPECTED_CORPUS_SHA:
            raise ValueError("frozen corpus SHA-256 changed")
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))["themes"]
        discrepancies = verify_baseline_fidelity(extraction["themes"], baseline)
        extraction["baseline_themes_path"] = str(baseline_path)
        extraction["baseline_themes_faithful"] = not discrepancies
        extraction["baseline_discrepancies"] = discrepancies
        extraction["corpus_equivalence"] = equivalence
        evidence_rows = load_evidence(corpus_path)
        evidence = {row["evidence_id"]: row for row in evidence_rows}
        missing = sorted({
            evidence_id for theme in extraction["themes"]
            for evidence_id in theme["supporting_evidence_ids"]
        } - set(evidence))
        extraction["unresolved_supporting_evidence_ids"] = missing
        extraction["all_supporting_evidence_ids_resolved"] = not missing
        if discrepancies or missing:
            raise ValueError("PDF baseline extraction is not faithful/resolvable")
        write_json(output_dir / "notebooklm_pdf_extraction.json", extraction)

        rles = as_rles(extraction["themes"])
        relations = relation_items(rles, evidence)
        verdicts: List[Dict[str, Any]] = []
        for offset in range(0, len(relations), 30):
            batch = relations[offset:offset + 30]
            rows, row_telemetry = call_structured(
                verifier_transport, stage="notebooklm_rle_evidence_verification",
                instructions=VERIFY_INSTRUCTIONS, item_schema=VERIFY_ITEM, items=batch,
            )
            telemetry.append({**row_telemetry, "provider": "google_gemini"})
            verdicts.extend(rows)
            spend = sum(float(row.get("estimated_cost_usd") or 0) for row in telemetry)
            if spend > NOTEBOOKLM_VERIFIER_SPEND_CEILING_USD:
                raise RuntimeError("NotebookLM verifier audit spend exceeded $0.50 ceiling")

        verdict_by_id = {row["item_id"]: row for row in verdicts}
        relationship_rows = [
            {**relation, **verdict_by_id[relation["item_id"]]} for relation in relations
        ]
        write_csv(
            output_dir / "notebooklm_relationship_verification.csv", relationship_rows,
            ("item_id", "rle_id", "rle_title", "evidence_id", "verdict", "reason_short", "rle_claim", "underlying_tension", "verbatim_evidence", "video_title"),
        )
        verified = apply_verification(rles, relations, verdicts, evidence)
        write_json(output_dir / "notebooklm_verified_rles.json", {"rles": verified})
        notebook_supported = supported_only_metrics(
            [row["rle_id"] for row in rles], relationship_rows
        )
        notebook_arm = {
            "arm": "NotebookLM REPORT B", "source_pdf": str(pdf_path),
            "corpus_path": str(corpus_path), "corpus_sha256": EXPECTED_CORPUS_SHA,
            "synthesis_model": "NotebookLM / Gemini Notebook report workflow",
            "rle_count": len(rles),
            "relationships_evaluated": notebook_supported["relationships_evaluated"],
            "semantic_verdicts": {
                "SUPPORTED": notebook_supported["supported_relationships_remaining"],
                "AMBIGUOUS": notebook_supported["ambiguous_relationships_removed"],
                "NOT_SUPPORTED": notebook_supported["not_supported_relationships_removed"],
            },
            "semantic_support_percent": notebook_supported["semantic_support_percent"],
            "fabricated_evidence_ids": [], "evidence_id_validity_percent": 100.0,
            "synthesis_cost_usd": None, "synthesis_runtime_seconds": None,
            "supported_only": notebook_supported,
            "manual_workflow_dependency": True,
            "numeric_provenance_defect_exposure": "Known: model-generated counts/independence claims and presentation-level channel/source defects are not application-controlled.",
        }
        gemini_arm = load_existing_arm(gemini_dir, "Gemini 3.6 Flash direct")
        sol_arm = load_existing_arm(sol_dir, "GPT-5.6 Sol direct")
        if any(arm["corpus_sha256"] != EXPECTED_CORPUS_SHA for arm in (gemini_arm, sol_arm)):
            raise ValueError("a direct-synthesis arm used a different corpus")
        theme_map = three_way_theme_map()
        metrics = {
            "corpus_equivalence": equivalence,
            "baseline_themes_faithful_to_pdf": not discrepancies,
            "baseline_discrepancies": discrepancies,
            "verifier_comparability": {
                "materially_identical": True,
                "model": "gemini-3.6-flash",
                "operating_profile": "direct_synthesis_gemini_medium / thinkingLevel=medium",
                "prompt_meaning_identical": True,
                "verdict_definitions_identical": True,
                "relationship_construction_identical": True,
                "batch_size": 30,
                "harmonized_reverification_required": False,
            },
            "arms": {
                "notebooklm": notebook_arm,
                "gemini_direct": gemini_arm,
                "sol_direct": sol_arm,
            },
            "semantic_support_differences_percentage_points": {
                "notebooklm_minus_sol": round(notebook_arm["semantic_support_percent"] - sol_arm["semantic_support_percent"], 2),
                "notebooklm_minus_gemini": round(notebook_arm["semantic_support_percent"] - gemini_arm["semantic_support_percent"], 2),
                "sol_minus_gemini": round(sol_arm["semantic_support_percent"] - gemini_arm["semantic_support_percent"], 2),
            },
            "notebooklm_verifier_audit": {
                "logical_operations": len(telemetry),
                "api_attempts": sum(int(row.get("api_calls") or 0) for row in telemetry),
                "retries": sum(int(row.get("retries") or 0) for row in telemetry),
                "estimated_cost_usd": sum(float(row.get("estimated_cost_usd") or 0) for row in telemetry),
            },
            "audit_runtime_seconds": time.perf_counter() - started,
        }
        write_json(output_dir / "three_way_metrics.json", metrics)
        write_json(output_dir / "three_way_theme_map.json", theme_map)
        (output_dir / "THREE_WAY_COMPARISON.md").write_text(
            comparison_markdown(metrics, theme_map), encoding="utf-8"
        )
        write_json(output_dir / "telemetry.json", {"operations": telemetry})
        audit_log.update({
            "status": "COMPLETED", "completed_at": utc_now(),
            "runtime_seconds": time.perf_counter() - started,
            "gemini_verifier_logical_operations": len(telemetry),
            "gemini_verifier_api_attempts": sum(int(row.get("api_calls") or 0) for row in telemetry),
            "gemini_verifier_retries": sum(int(row.get("retries") or 0) for row in telemetry),
            "gemini_verifier_estimated_cost_usd": sum(float(row.get("estimated_cost_usd") or 0) for row in telemetry),
            "direct_arm_reverification_performed": False,
            "new_synthesis_calls": 0, "research_data_retrieval_calls": 0,
        })
        write_json(output_dir / "audit_log.json", audit_log)
        return metrics
    except Exception as exc:
        write_json(output_dir / "telemetry.json", {"operations": telemetry})
        audit_log.update({
            "status": "STOPPED", "completed_at": utc_now(),
            "errors": [{"type": type(exc).__name__, "message": str(exc)[:1000]}],
        })
        write_json(output_dir / "audit_log.json", audit_log)
        raise
