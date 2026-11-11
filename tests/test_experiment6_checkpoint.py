from __future__ import annotations

from audience_intelligence.experiment6_checkpoint_pipeline import normalize_classification


def row(**overrides):
    base = {
        "item_id": "E1", "objective_relevance": "RELEVANT", "relevance_basis": "DIRECT",
        "creative_signal_class": "PRIMARY_PAIN_SIGNAL", "pain_signal_types": ["failed_attempt"],
        "reason_short": "Evidence-grounded reason.",
    }
    base.update(overrides)
    return base


def test_rule_a_forces_nonrelevant_dependencies_and_preserves_raw_values():
    actual = normalize_classification(row(
        objective_relevance="INSUFFICIENT_EVIDENCE", relevance_basis="DIRECT",
        creative_signal_class="PRIMARY_PAIN_SIGNAL", pain_signal_types=["failed_attempt"],
    ), "batch_001")
    assert actual["raw_relevance_basis"] == "DIRECT"
    assert actual["raw_creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"
    assert actual["relevance_basis"] == "NOT_APPLICABLE"
    assert actual["creative_signal_class"] == "LOW_VALUE"
    assert actual["pain_signal_types"] == []
    assert actual["normalization_applied"] is True
    assert "RULE_A_NON_RELEVANT" in actual["normalization_reason"]


def test_rule_b_removes_nonprimary_pain_types():
    actual = normalize_classification(row(
        creative_signal_class="SECONDARY_JOURNEY_OUTCOME", pain_signal_types=["regain"],
    ), "batch_001")
    assert actual["pain_signal_types"] == []
    assert actual["normalization_applied"] is True
    assert actual["classification_status"] == "CLASSIFIED"


def test_rule_c_keeps_primary_without_inventing_subtype():
    actual = normalize_classification(row(pain_signal_types=[]), "batch_001")
    assert actual["creative_signal_class"] == "PRIMARY_PAIN_SIGNAL"
    assert actual["pain_signal_types"] == []
    assert actual["normalization_applied"] is False
    assert actual["normalization_reason"] == "PRIMARY_WITHOUT_SUBTYPE"


def test_relevant_not_applicable_requires_targeted_repair():
    actual = normalize_classification(row(relevance_basis="NOT_APPLICABLE"), "batch_001")
    assert actual["classification_status"] == "REPAIR_REQUIRED"
    assert "RELEVANT_WITH_NOT_APPLICABLE_BASIS" in actual["normalization_reason"]
