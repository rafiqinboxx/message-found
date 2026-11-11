"""Existing progress notice wording after screening (live runs only; demo copy unchanged)."""
import unittest
from audience_intelligence.app import workspace_views as V


def project(status, findings=(), mode="LIVE_VALIDATION"):
    return {"status": status, "jobs": [], "synthesis": {}, "findings": list(findings), "execution_mode": mode,
            "conversations_analyzed": 500, "requested_depth": 500, "useful_experiences": 88}


class SynthesisNotice(unittest.TestCase):
    def test_synthesis_underway(self):
        self.assertEqual(V._progress_state(project("SYNTHESIZING")),
                         ("running", "We’ve finished screening your conversations. Now we’re bringing the findings together."))

    def test_support_check_active(self):
        kind, line = V._progress_state(project("SYNTHESIZING", findings=[{"id": "f1"}]))
        self.assertEqual(kind, "running")
        self.assertIn("checking which conversations support each finding", line)

    def test_screening_and_demo_unchanged(self):
        self.assertIn(V._progress_state(project("RUNNING"))[1], {V.RUNNING_LINE, V.WARMUP_LINE})
        self.assertIn(V._progress_state(project("SYNTHESIZING", mode="FROZEN_STAGE1_ONLY"))[1], {V.RUNNING_LINE, V.WARMUP_LINE})

    def test_slowdown_still_takes_precedence(self):
        p = project("SYNTHESIZING"); p["jobs"] = [{"retryable": True}]
        self.assertEqual(V._progress_state(p)[0], "slowdown")


if __name__ == "__main__":
    unittest.main()
