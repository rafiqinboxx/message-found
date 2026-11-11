"""Two interface fixes after the accepted 500-conversation run prj_c45ed282dac545a4b18e (2026-09-16).

1. The Messaging Gap website field reads like New Research: `amura.ai` and `https://amura.ai` are both accepted, through
   the same `company_website` helper. Unsafe addresses are still refused, the company-site identity check is unchanged,
   and a refused submission returns the form with what was typed.
2. The animated dots continue the final word of every active notice, as the warm-up line already did: no closing full
   stop and no gap before the animation, punctuation between sentences untouched.

Offline; no provider calls, no page reads.
"""
import json
import re
import unittest
from pathlib import Path

from audience_intelligence.app import workspace_views as V
from audience_intelligence.app.company_website import ERROR as WEBSITE_ERROR, WebsiteInputError, normalize_for_comparison, same_site, with_scheme
from audience_intelligence.app.downstream import validate_inputs

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "src/audience_intelligence/app/static/message-found/workspace.js").read_text()
CSS = (ROOT / "src/audience_intelligence/app/static/message-found/workspace.css").read_text()
GAP = {"messages": [{"text": "Lose weight without giving up dinner", "where": "Homepage"}], "response": ""}


def live(status, analyzed, findings=(), **extra):
    return {"id": "prj_live", "status": status, "execution_mode": "LIVE_VALIDATION", "conversations_analyzed": analyzed,
            "requested_depth": 500, "useful_experiences": 10, "topic": "t", "company_name": "c",
            "target_market": "Not country-specific", "jobs": [], "synthesis": {}, "findings": list(findings),
            "execution_stages": [1, 2, 3], "depth_contract": {"version": "screened-depth-v1"}, **extra}


def gap_page(project, **kwargs):
    return V._live_language_gap(project, "csrf-token", None, **kwargs)


def project_with_outputs(**extra):
    return {"id": "prj_c45e", "status": "COMPLETED", "execution_mode": "LIVE_VALIDATION", "topic": "Can diet help me lose weight?",
            "company_name": "Amura Health", "company_website": "https://amura.ai", "target_market": "Not country-specific",
            "conversations_analyzed": 500, "requested_depth": 500, "useful_experiences": 118, "jobs": [], "synthesis": {},
            "findings": [{"id": "f1"}], "live_outputs": [], **extra}


class MessagingGapWebsiteInput(unittest.TestCase):
    def test_bare_domain_and_full_url_are_both_accepted(self):
        for entered, stored in (("amura.ai", "https://amura.ai"), ("https://amura.ai", "https://amura.ai"),
                                ("  amura.ai  ", "https://amura.ai"), ("http://amura.ai/pricing", "http://amura.ai/pricing"),
                                ("www.amura.ai", "https://www.amura.ai"), ("", "")):
            with self.subTest(entered):
                self.assertEqual(validate_inputs("LANGUAGE_GAP", dict(GAP, website=entered))["website"], stored)

    def test_unsafe_and_malformed_addresses_are_still_refused(self):
        for entered in ("javascript:alert(1)", "mailto:hello@amura.ai", "file:///etc/passwd", "data:text/html,x",
                        "http://amura.ai\nHost: evil", "a" * 301):
            with self.subTest(entered[:20]):
                with self.assertRaises(ValueError) as caught:
                    validate_inputs("LANGUAGE_GAP", dict(GAP, website=entered))
                self.assertEqual(str(caught.exception), WEBSITE_ERROR)
        with self.assertRaises(WebsiteInputError):
            with_scheme("javascript:alert(1)")

    def test_company_site_identity_check_is_unchanged_for_both_forms(self):
        for entered in ("amura.ai", "https://amura.ai", "https://www.amura.ai"):
            stored = validate_inputs("LANGUAGE_GAP", dict(GAP, website=entered))["website"]
            self.assertTrue(same_site(normalize_for_comparison(stored), "https://amura.ai"), entered)
        other = validate_inputs("LANGUAGE_GAP", dict(GAP, website="example.org"))["website"]
        self.assertFalse(same_site(normalize_for_comparison(other), "https://amura.ai"))

    def test_the_browser_field_allows_a_bare_domain_and_keeps_what_was_typed(self):
        page = gap_page(project_with_outputs())
        field = re.search(r'<input id="g-site"[^>]*>', page).group(0)
        self.assertNotIn('type="url"', field, "type=url blocks a bare domain in the browser")
        self.assertIn('inputmode="url"', field)
        refused = gap_page(project_with_outputs(),
                           submitted={"messages": [{"text": "Keep dinner, lose weight", "where": "Homepage"}],
                                      "website": "not a website", "response": "Book a call"},
                           error=WEBSITE_ERROR)
        self.assertIn('value="not a website"', refused)                 # the entered value is preserved
        self.assertIn("Keep dinner, lose weight", refused)
        self.assertIn('value="Book a call"', refused)
        self.assertIn(WEBSITE_ERROR, refused)
        self.assertIn('aria-invalid="true"', refused)
        self.assertIn('role="alert"', refused)

    def test_new_research_still_accepts_both_forms(self):
        self.assertEqual(with_scheme("amura.ai"), "https://amura.ai")
        self.assertEqual(with_scheme("https://amura.ai"), "https://amura.ai")


class ProgressDots(unittest.TestCase):
    def test_dots_follow_the_final_word_with_no_extra_full_stop(self):
        self.assertEqual(V._dotted_line("Warming up the engine", True), "Warming up the engine")
        self.assertEqual(V._dotted_line("We’ll keep working. Check back shortly.", True),
                         "We’ll keep working. Check back shortly")          # inner punctuation kept, closing stop dropped
        self.assertEqual(V._dotted_line("Check back shortly.", False), "Check back shortly.")
        self.assertEqual(V._dotted_line("Still working...", True), "Still working...")
        self.assertEqual(V._dotted_line("Ready?", True), "Ready?")

    def test_every_active_notice_renders_the_same_way(self):
        cases = [live("QUEUED", 0), live("RUNNING", 240), live("RUNNING", 500), live("SYNTHESIZING", 500),
                 live("SYNTHESIZING", 500, findings=[{"id": "f"}])]
        for project in cases:
            with self.subTest(project["status"], analyzed=project["conversations_analyzed"]):
                html = V._progress_view(project, "csrf")
                message = re.search(r"<div data-progress-message>(.*?)</div>", html, re.S).group(1)
                self.assertIn("data-progress-dots", message)
                before = message.split('<span class="dots"')[0]
                self.assertFalse(before.endswith(".") or before.endswith(" "),
                                 f"no full stop or gap before the dots: {before[-30:]!r}")
                self.assertNotIn("dots-gap", message)                        # the old spacing class is no longer applied
        settled = V._progress_view(live("RUNNING", 240), "csrf")
        self.assertIn("We’ll keep working. Check back shortly<span", settled)  # sentence punctuation preserved

    def test_terminal_and_stopping_states_keep_their_punctuation_and_stop_the_animation(self):
        for status in ("COMPLETED", "FAILED", "CANCELLED", "RESUMABLE"):
            with self.subTest(status):
                html = V._progress_view(live(status, 500), "csrf")
                self.assertNotIn("data-progress-dots", html)
        stopping = V._progress_view(live("CANCEL_REQUESTED", 500), "csrf")
        self.assertNotIn("data-progress-dots", stopping)
        self.assertIn("Stopping research", stopping)

    def test_the_browser_update_matches_the_server_and_keeps_reduced_motion(self):
        self.assertIn("if (showDots && /[^.]\\.$/.test(line)) line = line.slice(0, -1);", JS)
        self.assertNotIn("classList.toggle('dots-gap'", JS)
        self.assertIn("@media (prefers-reduced-motion: reduce)", CSS)
        self.assertIn(".dots i{animation:none;opacity:1}", CSS)
        pattern = re.compile(r"[^.]\.$")                                     # same rule as the browser
        for message, expected in ((V.WARMUP_LINE, V.WARMUP_LINE), (V.RUNNING_LINE, V.RUNNING_LINE[:-1]),
                                  (V.SYNTHESIS_LINE, V.SYNTHESIS_LINE[:-1])):
            js_result = message[:-1] if pattern.search(message) else message
            self.assertEqual(js_result, expected)
            self.assertEqual(js_result, V._dotted_line(message, True))


if __name__ == "__main__":
    unittest.main()
