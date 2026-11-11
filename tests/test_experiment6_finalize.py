from __future__ import annotations

from audience_intelligence.experiment6_finalize_pipeline import current_cumulative_spend


def test_current_cumulative_spend_includes_both_anchor_attempts():
    log = {"openai_stages": {"a": {"estimated_cost_usd": 1.0}}, "anchor_gate": {"usage": {"estimated_cost_usd": 0.1}}, "continuation": {"corrected_anchor_gate": {"usage": {"estimated_cost_usd": 0.01}}}}
    assert current_cumulative_spend(log) == 1.11
