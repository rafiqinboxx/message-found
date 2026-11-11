from __future__ import annotations

import json
from pathlib import Path

from audience_intelligence.experiment6_resume_pipeline import (
    AnchorLiteralMismatch, assert_fixed_anchor_literals, evaluate_corrected_gate,
)


def anchors():
    return json.loads(Path("config/experiment_06_fixed_anchors.json").read_text(encoding="utf-8"))["anchors"]


def test_configured_fixed_literals_match_canonical_exactly():
    assert assert_fixed_anchor_literals(anchors())["passed"] is True


def test_literal_assertion_rejects_one_character_difference():
    rows = anchors(); rows[2]["comment_text"] += " "
    try:
        assert_fixed_anchor_literals(rows)
    except AnchorLiteralMismatch:
        pass
    else:
        raise AssertionError("one-character anchor mismatch must be rejected")


def test_revised_gate_allows_relevant_basis_warning_and_additional_primary_type():
    rows = anchors()
    results = []
    for row in rows:
        results.append({"item_id": row["anchor_id"], "objective_relevance": row["expected_objective_relevance"], "relevance_basis": row["expected_relevance_basis"], "creative_signal_class": row["expected_creative_signal_class"], "pain_signal_types": list(row["expected_pain_signal_types"]), "reason_short": "test"})
    results[2]["pain_signal_types"].append("behavioral_barrier")
    results[3]["relevance_basis"] = "DIRECT"
    result = evaluate_corrected_gate(rows, results)
    assert result["passed"] is True
    assert result["warning_count"] == 2


def test_revised_gate_fails_missing_expected_type_and_nonrelevant_basis():
    rows = anchors()
    results = []
    for row in rows:
        results.append({"item_id": row["anchor_id"], "objective_relevance": row["expected_objective_relevance"], "relevance_basis": row["expected_relevance_basis"], "creative_signal_class": row["expected_creative_signal_class"], "pain_signal_types": list(row["expected_pain_signal_types"]), "reason_short": "test"})
    results[0]["pain_signal_types"] = []
    results[6]["relevance_basis"] = "DIRECT"
    result = evaluate_corrected_gate(rows, results)
    assert result["passed"] is False
    assert result["hard_failure_anchor_ids"] == ["A1", "A7"]
