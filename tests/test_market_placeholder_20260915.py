"""Country-free Market placeholder hidden in display only (2026-09-15); real stored markets stay visible."""
import re
import unittest

from audience_intelligence.app import workspace_views as V


def project(market, **extra):
    return {"id": "prj_m", "topic": "Should I buy a flat or rent it?", "company_name": "Casagrand", "target_market": market,
            "status": "COMPLETED", "execution_mode": "LIVE_VALIDATION", "conversations_analyzed": 500, "requested_depth": 500,
            "useful_experiences": 90, "findings": [], **extra}


class MarketPlaceholder(unittest.TestCase):
    def test_project_header(self):
        hidden = V._project_header(project("Not country-specific"), "what-we-found")
        self.assertNotIn('<span class="ctx-k">Market</span>', hidden); self.assertNotIn("Not country-specific", hidden)
        self.assertIn('class="ctx-strip ctx-no-market"', hidden)
        self.assertEqual(len(re.findall(r'class="ctx-cell"', hidden)), 3)
        shown = V._project_header(project("India"), "what-we-found")
        self.assertIn('<span class="ctx-k">Market</span><span class="ctx-v">India</span>', shown)
        self.assertIn('class="ctx-strip"', shown); self.assertEqual(len(re.findall(r'class="ctx-cell"', shown)), 4)

    def test_placeholder_match_is_exact_not_a_country_filter(self):
        self.assertEqual(V._shown_market(" not country-specific "), "")
        for real in ("India", "United Kingdom", "Not specified by user"):
            self.assertEqual(V._shown_market(real), real)

    def test_stylesheet_keeps_layout_for_three_cells(self):
        css = (V.STATIC_ROOT / "message-found" / "workspace.css").read_text()
        self.assertIn(".ctx-strip.ctx-no-market{grid-template-columns:minmax(0,1.5fr) minmax(0,1.2fr) minmax(0,1fr)}", css)
        self.assertIn(".ctx-strip.ctx-no-market{grid-template-columns:1fr 1fr}", css)
        self.assertIn("approved-v22-progress-target-reached", V._layout("t", "", nav=False))


if __name__ == "__main__":
    unittest.main()
