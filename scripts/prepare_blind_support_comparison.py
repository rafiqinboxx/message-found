#!/usr/bin/env python3
"""Prepare the zero-API blinded three-way RLE/evidence review package."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random
import re
from typing import Any, Iterable, Mapping

from pypdf import PdfReader


EXPECTED_CORPUS_SHA256 = "0a6b72d1afb62f66f370c937007284f5bd99ad77df5adf44d5f33527500a0edd"
RANDOMIZATION_SEED = 2026082601


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def normalized(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def load_evidence(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    required = {
        "evidence_id",
        "AUDIENCE_COMMENT_VERBATIM",
        "video_title",
        "channel",
        "source_url",
        "relevance_basis",
    }
    if not rows or not required.issubset(rows[0]):
        raise ValueError("frozen evidence schema is incomplete")
    if len(rows) != 232:
        raise ValueError(f"expected 232 frozen evidence rows, found {len(rows)}")
    ids = [row["evidence_id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise ValueError("frozen evidence contains duplicate Evidence IDs")
    if any(not row["AUDIENCE_COMMENT_VERBATIM"].strip() for row in rows):
        raise ValueError("frozen evidence contains blank verbatim evidence")
    return rows


def extract_report_b(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    reader = PdfReader(str(path))
    pages = [page.extract_text() or "" for page in reader.pages]
    full_text = "\n".join(pages)
    identity = {
        "title": "THE PURSUIT OF FINANCIAL FREEDOM IN INDIA" in normalized(pages[0]),
        "source_material": "Source Material: NOTEBOOK_B.csv" in pages[0],
        "comments_232": "Total Comments Analyzed: 232" in pages[0],
        "channels_29": "Unique Channels: 29" in pages[0],
        "analysis_date": "August 24, 2026" in pages[0],
        "nine_themes": len(re.findall(r"(?m)^THEME\s+\d+:", full_text)) == 9,
        "theme_1": "THEME 1: The 'Humiliation on Repeat' of Urban Renting" in full_text,
    }
    if len(pages) != 13 or not all(identity.values()):
        raise ValueError(f"root Report B PDF identity check failed: {identity}")

    themes: list[dict[str, Any]] = []
    for number in range(1, 10):
        page = pages[number + 1]
        title_match = re.search(rf"THEME {number}:\s*(.+?)\n", page)
        if not title_match:
            raise ValueError(f"could not extract Report B theme {number}")
        remainder = page[title_match.end():]
        what_happens, remainder = remainder.split("Underlying Structural Tension:", 1)
        underlying, remainder = re.split(
            r"Core Human Emotional\s*\n?Tension:", remainder, maxsplit=1
        )
        human, remainder = remainder.split("Supporting Evidence IDs:", 1)
        evidence_block = remainder.split("Independent Source Breadth:", 1)[0]
        evidence_ids = re.findall(r"AI-[A-F0-9]{20}", evidence_block)
        if not evidence_ids:
            raise ValueError(f"Report B theme {number} has no extracted supporting IDs")
        themes.append({
            "original_rle_id": f"THEME-{number:02d}",
            "title": normalized(title_match.group(1)),
            "what_happens": normalized(what_happens),
            "underlying_tension": normalized(underlying),
            "human_tension": normalized(human),
            "supporting_evidence_ids": evidence_ids,
        })
    return identity, themes


def load_raw_rles(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    rles = payload.get("rles")
    if not isinstance(rles, list) or not rles:
        raise ValueError(f"raw synthesis has no RLE list: {path}")
    required = {
        "rle_id",
        "title",
        "what_happens",
        "underlying_tension",
        "human_tension",
        "supporting_evidence_ids",
    }
    for rle in rles:
        if not required.issubset(rle):
            raise ValueError(f"raw synthesis RLE schema is incomplete: {path}")
    return [{
        "original_rle_id": str(rle["rle_id"]),
        "title": str(rle["title"]),
        "what_happens": str(rle["what_happens"]),
        "underlying_tension": str(rle["underlying_tension"]),
        "human_tension": str(rle["human_tension"]),
        "supporting_evidence_ids": [str(item) for item in rle["supporting_evidence_ids"]],
    } for rle in rles]


def claim_text(rle: Mapping[str, Any]) -> str:
    return (
        f"Lived-experience claim: {rle['what_happens']}\n"
        f"Underlying structural tension: {rle['underlying_tension']}\n"
        f"Human/emotional tension: {rle['human_tension']}"
    )


def write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def write_csv(path: Path, rows: Iterable[Mapping[str, Any]], fields: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def prepare(project_root: Path) -> dict[str, Any]:
    pdf_path = project_root / "Report B.pdf"
    corpus_path = project_root / (
        "outputs/FINAL_RESEARCH_MODEL_BENCHMARKS/"
        "03_CLEAN_OPERATIONAL_VALIDATION_FINANCIAL_FREEDOM/"
        "03_SOL_CLEAN/notebooklm_evidence.csv"
    )
    gemini_path = project_root / "outputs/direct_synthesis_experiment_01/synthesis_raw.json"
    sol_path = project_root / "outputs/direct_synthesis_experiment_02_sol/synthesis_raw.json"
    output_dir = project_root / "outputs/synthesis_blind_support_comparison"
    admin_dir = output_dir / "admin"

    for path in (pdf_path, corpus_path, gemini_path, sol_path):
        if not path.is_file():
            raise FileNotFoundError(path)
    if sha256(corpus_path) != EXPECTED_CORPUS_SHA256:
        raise ValueError("frozen corpus SHA-256 mismatch")

    evidence_rows = load_evidence(corpus_path)
    evidence = {row["evidence_id"]: row for row in evidence_rows}
    pdf_identity, notebook_rles = extract_report_b(pdf_path)
    gemini_rles = load_raw_rles(gemini_path)
    sol_rles = load_raw_rles(sol_path)

    sources = [
        ("NOTEBOOKLM", pdf_path, notebook_rles),
        ("GEMINI_DIRECT", gemini_path, gemini_rles),
        ("SOL_DIRECT", sol_path, sol_rles),
    ]
    rle_keys = [
        (provider, rle["original_rle_id"])
        for provider, _, rles in sources
        for rle in rles
    ]
    random.Random(RANDOMIZATION_SEED).shuffle(rle_keys)
    anonymous_rles = {
        key: f"RLE-{index:03d}" for index, key in enumerate(rle_keys, start=1)
    }

    internal_pairs: list[dict[str, Any]] = []
    unresolved: list[dict[str, str]] = []
    for provider, source_path, rles in sources:
        source_artifact = str(source_path.relative_to(project_root))
        for rle in rles:
            for evidence_id in rle["supporting_evidence_ids"]:
                if evidence_id not in evidence:
                    unresolved.append({
                        "provider": provider,
                        "original_rle_id": rle["original_rle_id"],
                        "evidence_id": evidence_id,
                    })
                    continue
                evidence_row = evidence[evidence_id]
                internal_pairs.append({
                    "anonymous_rle_id": anonymous_rles[(provider, rle["original_rle_id"])],
                    "claim_text": claim_text(rle),
                    "evidence_text": evidence_row["AUDIENCE_COMMENT_VERBATIM"],
                    "source_context": f"Video title: {evidence_row['video_title']}",
                    "reviewer_verdict": "",
                    "reviewer_reason": "",
                    "provider": provider,
                    "original_rle_id": rle["original_rle_id"],
                    "original_title": rle["title"],
                    "evidence_id": evidence_id,
                    "source_artifact_path": source_artifact,
                })
    if unresolved:
        raise ValueError(f"unresolved supporting Evidence IDs: {unresolved}")

    random.Random(RANDOMIZATION_SEED + 1).shuffle(internal_pairs)
    review_rows: list[dict[str, str]] = []
    hidden_rows: list[dict[str, str]] = []
    for index, pair in enumerate(internal_pairs, start=1):
        pair_id = f"PAIR-{index:03d}"
        review_rows.append({
            "anonymous_pair_id": pair_id,
            "anonymous_rle_id": pair["anonymous_rle_id"],
            "claim_text": pair["claim_text"],
            "evidence_text": pair["evidence_text"],
            "source_context": pair["source_context"],
            "reviewer_verdict": "",
            "reviewer_reason": "",
        })
        hidden_rows.append({
            "anonymous_pair_id": pair_id,
            "anonymous_rle_id": pair["anonymous_rle_id"],
            "provider": pair["provider"],
            "original_rle_id": pair["original_rle_id"],
            "original_title": pair["original_title"],
            "evidence_id": pair["evidence_id"],
            "source_artifact_path": pair["source_artifact_path"],
        })

    provider_counts = {
        provider: {
            "rle_count": len(rles),
            "supporting_relationship_count": sum(
                len(rle["supporting_evidence_ids"]) for rle in rles
            ),
        }
        for provider, _, rles in sources
    }
    expected_total = sum(
        item["supporting_relationship_count"] for item in provider_counts.values()
    )
    if len(review_rows) != expected_total or len(hidden_rows) != expected_total:
        raise AssertionError("blinded row count does not match raw relationship count")

    output_dir.mkdir(parents=True, exist_ok=False)
    admin_dir.mkdir()
    fields = [
        "anonymous_pair_id",
        "anonymous_rle_id",
        "claim_text",
        "evidence_text",
        "source_context",
        "reviewer_verdict",
        "reviewer_reason",
    ]
    write_csv(output_dir / "pairwise_semantic_evaluation.csv", review_rows, fields)
    write_json(output_dir / "pairwise_semantic_evaluation.json", review_rows)
    write_json(admin_dir / "hidden_mapping.json", {
        "confidentiality": "ADMIN ONLY — do not provide to the blinded reviewer before adjudication is complete.",
        "randomization_seed": RANDOMIZATION_SEED,
        "pairs": hidden_rows,
    })
    source_manifest = {
        "prepared_at": utc_now(),
        "mode": "ZERO_API_BLINDED_PREPARATION",
        "randomization": {
            "seed": RANDOMIZATION_SEED,
            "rle_shuffle_seed": RANDOMIZATION_SEED,
            "pair_shuffle_seed": RANDOMIZATION_SEED + 1,
            "algorithm": "Python random.Random (MT19937), separate deterministic RLE and pair shuffles",
        },
        "report_b": {
            "path": str(pdf_path),
            "sha256": sha256(pdf_path),
            "identity_checks": pdf_identity,
        },
        "frozen_corpus": {
            "path": str(corpus_path.relative_to(project_root)),
            "sha256": sha256(corpus_path),
            "rows": len(evidence_rows),
            "unique_evidence_ids": len(evidence),
            "blank_verbatim_rows": 0,
        },
        "raw_synthesis_sources": {
            "GEMINI_DIRECT": {
                "path": str(gemini_path.relative_to(project_root)),
                "sha256": sha256(gemini_path),
            },
            "SOL_DIRECT": {
                "path": str(sol_path.relative_to(project_root)),
                "sha256": sha256(sol_path),
            },
        },
        "source_counts": provider_counts,
        "total_blinded_pair_rows": len(review_rows),
        "unresolved_evidence_ids": [],
        "old_semantic_verdict_artifacts_read": False,
        "semantic_judgments_performed": 0,
        "external_api_calls": 0,
    }
    write_json(admin_dir / "source_manifest.json", source_manifest)

    (output_dir / "REVIEWER_INSTRUCTIONS.md").write_text(
        """# Blinded RLE–Evidence Support Review

Evaluate every row independently. Provider identity has been withheld. Do not try to infer the originating system.

Use exactly one verdict:

**SUPPORTED:**  
The evidence clearly exhibits or directly supports the lived situation claimed by the RLE.

**AMBIGUOUS:**  
The evidence is related and may partially support the claim, but a meaningful interpretive leap is required.

**NOT_SUPPORTED:**  
The evidence does not actually exhibit/support the claimed lived experience, even if topically related.

Important:

- “Topically related” is not enough for SUPPORTED.
- Judge the claim as actually written.
- Do not weaken the claim to make evidence fit.
- Use `source_context` only to interpret shorthand in the evidence; it is not evidence that the commenter personally experienced the claim.
- Enter the verdict in `reviewer_verdict` and a concise evidence-grounded explanation in `reviewer_reason`.
- Do not access the `admin/` directory until every judgment is complete.
""",
        encoding="utf-8",
    )
    (output_dir / "PREPARATION_AUDIT.md").write_text(
        f"""# Blinded Three-Way Support Evaluation — Preparation Audit

- Preparation mode: zero API; no synthesis, retrieval, or semantic evaluation
- Report B identity checks: all passed
- Frozen evidence rows: 232
- Frozen corpus SHA-256: `{EXPECTED_CORPUS_SHA256}`
- Total blinded relationship rows: {len(review_rows)}
- Unique anonymous pair IDs: {len({row['anonymous_pair_id'] for row in review_rows})}
- Unique anonymous RLE IDs: {len({row['anonymous_rle_id'] for row in review_rows})}
- Unresolved Evidence IDs: 0
- Reviewer verdict/reason cells prefilled: 0
- Prior semantic-verdict artifacts read or reused: no
- Provider labels, original IDs/titles, Evidence IDs, and source paths exposed in reviewer files: no
- Randomization seed: `{RANDOMIZATION_SEED}`

Provider-specific source counts and the deblinding key are restricted to `admin/`.
""",
        encoding="utf-8",
    )
    (admin_dir / "hidden_mapping.json").chmod(0o600)
    (admin_dir / "source_manifest.json").chmod(0o600)
    return source_manifest


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    manifest = prepare(root)
    print(json.dumps({
        "status": "READY",
        "output_dir": "outputs/synthesis_blind_support_comparison",
        "total_blinded_pair_rows": manifest["total_blinded_pair_rows"],
        "external_api_calls": 0,
        "semantic_judgments_performed": 0,
    }, indent=2))
