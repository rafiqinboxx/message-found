"""Messaging Gap brand messages accept 250 characters (was 100), 2026-09-17. Offline; no provider call.

A 250-character message is stored and reaches the downstream request unchanged; 251 is refused with a clear message and
the typed text stays on the form. Nothing is truncated.
"""
import json
import unittest
from unittest.mock import patch

from audience_intelligence.app import downstream as D
from audience_intelligence.app.workspace_views import _live_language_gap
from audience_intelligence.production.provider_http import OpenAIResponsesTransport

from tests.test_company_website_20260915 import Store

EXACT = ("Learn a language in minutes a day with short lessons that feel like a game, " * 4)[:250]
OVER = EXACT + "!"


class Limit(unittest.TestCase):
    def test_exactly_250_is_accepted_unchanged_and_251_is_refused_clearly(self):
        self.assertEqual(len(EXACT), 250)
        clean = D.validate_inputs("LANGUAGE_GAP", {"messages": [{"text": EXACT, "where": ""}], "website": "", "response": ""})
        self.assertEqual(clean["messages"][0]["text"], EXACT)
        with self.assertRaises(ValueError) as refused:
            D.validate_inputs("LANGUAGE_GAP", {"messages": [{"text": "Short one", "where": ""}, {"text": OVER, "where": ""}],
                                               "website": "", "response": ""})
        self.assertEqual(str(refused.exception), "Brand message 2 is 251 characters. Shorten it to 250 characters or fewer.")

    def test_the_form_shows_the_counter_the_error_and_keeps_the_typed_text(self):
        project = {"id": "prj_x", "execution_mode": "LIVE_VALIDATION", "topic": "t", "company_name": "c", "status": "COMPLETED",
                   "downstream_outputs": {}, "findings": [], "conversations_analyzed": 1, "requested_depth": 500}
        error = "Brand message 1 is 251 characters. Shorten it to 250 characters or fewer."
        with patch("audience_intelligence.app.workspace_views._project_header", return_value=""):
            page = _live_language_gap(project, "csrf", {}, {"messages": [{"text": OVER, "where": "Homepage"}], "website": "duolingo.com",
                                                            "response": ""}, error)
            fresh = _live_language_gap(project, "csrf", {"state": ["input"]}, None, "")
        self.assertIn(f">{OVER}</textarea>", page, "typed text preserved exactly")
        self.assertIn("251 / 250", page)
        self.assertIn(f'data-gap-length-error role="alert" style="color:var(--err)">{error}</div>', page)
        self.assertNotIn('id="g-site-error"', page, "the message error is not shown beside the website")
        self.assertIn('value="duolingo.com"', page)
        self.assertNotIn('name="message" maxlength', page, "no browser maxlength that would cut a paste")
        self.assertIn("250 characters max", fresh)
        self.assertIn("0 / 250", fresh)
        self.assertIn("data-gap-length-error", fresh); self.assertIn(" hidden>", fresh.split("data-gap-length-error", 1)[1][:80])


class ReachesTheRequest(Store, unittest.TestCase):
    def test_a_250_character_message_reaches_request_construction_without_truncation(self):
        pid = self.project("", company="Duolingo", topic="Language learning")
        project = {**self.repo.project(pid), "status": "COMPLETED", "conversations_analyzed": 1}
        finding = dict(id="F1", ordinal=1, title="T", summary="S", tension="X", evidence=[dict(
            evidence_id="E1", platform="X", verbatim_text="I kept my streak", source_url="https://x.com/a/status/1", richness="HIGH")])
        captured = {}

        def begin(project_, output_type, clean, pack, **kw):
            captured.update(clean=clean, pack=pack)
            raise RuntimeError("stop before dispatch")
        coordinator = D.DownstreamCoordinator(self.repo, lambda g, s: (_ for _ in ()).throw(AssertionError("no transport")))
        with patch.object(self.repo, "begin_downstream_generation", begin), \
                patch.object(OpenAIResponsesTransport, "request", side_effect=AssertionError("no provider call")):
            with self.assertRaises(RuntimeError):
                coordinator.start(project, [finding], "LANGUAGE_GAP", {"messages": [{"text": EXACT, "where": "App store"}],
                                  "website": "", "response": ""}, expected_version=1)
        self.assertEqual(captured["clean"]["messages"][0]["text"], EXACT)
        request = D.build_request("LANGUAGE_GAP", captured["clean"], captured["pack"])
        self.assertEqual(request.items[0]["brand_inputs"]["messages"][0]["text"], EXACT)
        payload = OpenAIResponsesTransport("offline-codec-only").build_payload(request)
        self.assertIn(json.dumps(EXACT)[1:-1], json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
