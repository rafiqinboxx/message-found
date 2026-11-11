"""Live progress notice activity (2026-09-15, authorised): dots through the whole active run, darker notice once the
screened target is reached while work continues, nothing animated on terminal states. Demo behaviour unchanged."""
import unittest
from pathlib import Path

from audience_intelligence.app import workspace_views as V

ROOT = Path(__file__).resolve().parents[1]


def live(status, analyzed, findings=(), **extra):
    return {"id": "prj_live", "status": status, "execution_mode": "LIVE_VALIDATION", "conversations_analyzed": analyzed,
            "requested_depth": 500, "useful_experiences": 10, "topic": "t", "company_name": "c",
            "target_market": "Not country-specific", "jobs": [], "synthesis": {}, "findings": list(findings),
            "execution_stages": [1, 2, 3], "depth_contract": {"version": "screened-depth-v1"}, **extra}


class ProgressActivity(unittest.TestCase):
    def check(self, project, dots, reached, line=None):
        html, payload = V._progress_view(project, "csrf"), V._progress_payload(project)
        self.assertEqual("data-progress-dots" in html, dots, project["status"])
        self.assertEqual("data-target-reached" in html, reached, project["status"])
        self.assertEqual((payload["dots"], payload["target_reached"]), (dots, reached))
        if line:
            self.assertIn(line, html)
        return html

    def test_transitions_through_a_live_run(self):
        warm = self.check(live("QUEUED", 0), True, False, V.WARMUP_LINE)
        self.assertIn("data-warmup", warm)
        screening = self.check(live("RUNNING", 240), True, False, "Grab a coffee")
        self.assertNotIn("data-warmup", screening)
        self.check(live("RUNNING", 500), True, True)                       # target reached, sources still closing
        self.check(live("SYNTHESIZING", 500), True, True, "bringing the findings together")
        self.check(live("SYNTHESIZING", 500, findings=[{"id": "f"}]), True, True, "checking which conversations support each finding")
        self.check(live("SYNTHESIZING", 470), True, True)                  # partial corpus still synthesising

    def test_terminal_and_operational_states_stop_the_animation(self):
        for status in ("COMPLETED", "COMPLETED_PARTIAL", "FAILED", "CANCELLED", "RESUMABLE"):
            with self.subTest(status):
                self.check(live(status, 500), False, False)
        self.check(live("CANCEL_REQUESTED", 500), False, False, "Stopping research")
        slow = live("SYNTHESIZING", 500); slow["jobs"] = [{"retryable": True}]
        self.check(slow, False, False, "taking longer than expected")
        self.assertTrue(V._progress_payload(live("COMPLETED", 500))["terminal"])

    def test_demo_keeps_warmup_only_dots(self):
        demo = {**live("RUNNING", 0), "execution_mode": "DEMO"}
        self.check(demo, True, False)
        self.check({**demo, "conversations_analyzed": 500}, False, False)

    def test_css_and_client_follow_the_server_without_timers(self):
        css = (ROOT / "src/audience_intelligence/app/static/message-found/workspace.css").read_text()
        js = (ROOT / "src/audience_intelligence/app/static/message-found/workspace.js").read_text()
        self.assertIn(".progress-status[data-target-reached]{background:var(--ink);border-color:var(--ink);color:#fff}", css)
        self.assertRegex(css, r"@media \(prefers-reduced-motion: reduce\)\{\s*\.dots i\{animation:none;opacity:1\}")
        self.assertIn("if (payload.target_reached) statusPanel.setAttribute('data-target-reached', '');", js)
        self.assertIn("approved-v22-progress-target-reached", V._layout("t", "", nav=False))
        paint = js[js.index("function paintStatus(payload)"):js.index("function paintStages(payload)")]
        for forbidden in ("setInterval", "setTimeout", "countdown", "%"):
            self.assertNotIn(forbidden, paint)


if __name__ == "__main__":
    unittest.main()
