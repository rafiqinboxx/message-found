"""Focused offline regressions for the V1 progress/terminal-state contract.

Covers the routing contract, the deterministic demonstration path at all three
selectable depths, findings excerpt clamping, and retry safety. Every test uses an
isolated temporary SQLite database and makes zero network or provider calls.

Contract: docs/MESSAGE_FOUND_PROGRESS_AND_TERMINAL_STATES_V1_2026-09-07.md
"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import socket
import tempfile
import unittest

from audience_intelligence.app.service import ResearchService
from audience_intelligence.app.web import _project_page, _progress_payload
from audience_intelligence.app.workspace_views import (
    TRUSTWORTHY_TERMINAL_STATES, _display_date, _display_evidence_id, _display_excerpt,
    _findings, _progress_state, _reached_trustworthy_outcome, _state_notice,
)

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "walking_skeleton_stage1.json"
DEMO_COMPANY = "Demo Financial Services Company"
APPROVED = json.loads(
    (ROOT / "config" / "message_found_approved_demo.json").read_text(encoding="utf-8")
)


class NoNetworkGuard:
    """Fail loudly if any test opens a socket."""

    def __enter__(self):
        self._real = socket.socket.connect

        def blocked(*_args, **_kwargs):
            raise AssertionError("network access attempted during offline test")

        socket.socket.connect = blocked
        return self

    def __exit__(self, *_exc):
        socket.socket.connect = self._real
        return False


class DeterministicDemoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.service = ResearchService.from_config(
            CONFIG, Path(self.temp.name) / "qa.sqlite3"
        )
        self.service.initialize_admin(
            "qa@example.test", "QA", "correct horse battery staple", "QA Workspace"
        )
        self.user = self.service.repository.user_by_email("qa@example.test")
        assert self.user
        # Collapse the 36-second schedule; ordering and checkpoints are unchanged.
        self.service.coordinator.approved_demo_stage_seconds = 0

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _run(self, depth: int) -> dict:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=depth, approved_demo=True,
        )
        self.service.coordinator.wait(project_id, timeout=60)
        return dict(self.service.project_detail(project_id, self.user))

    def test_all_three_demo_depths_complete_successfully(self) -> None:
        for depth in (1000, 2000, 3000):
            with self.subTest(depth=depth), NoNetworkGuard():
                detail = self._run(depth)
                self.assertEqual(detail["status"], "COMPLETED")
                self.assertEqual(detail["conversations_analyzed"], depth)
                self.assertEqual(detail["requested_depth"], depth)
                # Never a partial/exhausted/failed standard demo.
                self.assertNotIn(detail["status"], {"COMPLETED_PARTIAL", "FAILED", "CANCELLED"})
                self.assertEqual(_state_notice(detail), "")

    def test_approved_ten_findings_at_every_demo_depth(self) -> None:
        for depth in (1000, 2000, 3000):
            with self.subTest(depth=depth):
                detail = self._run(depth)
                self.assertEqual(len(detail["findings"]), 10)
                titles = [row["title"] for row in detail["findings"]]
                self.assertEqual(titles, [item["t"] for item in APPROVED["findings"]])
                page = _project_page(detail, "csrf")
                self.assertIn("10 audience insights", page)   # heading copy since 2026-09-15

    def test_stage_one_to_six_appear_in_order_and_counts_are_monotonic(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, approved_demo=True,
        )
        self.service.coordinator.wait(project_id, timeout=60)
        detail = self.service.project_detail(project_id, self.user)
        events = [
            json.loads(row["payload_json"])
            for row in detail["ledger"] if row["event_type"] == "DEMO_STAGE_PROGRESS"
        ]
        self.assertTrue(events, "expected persisted demo checkpoints")
        stages = [int(item["stage"]) for item in events]
        self.assertEqual(sorted(set(stages)), [1, 2, 3, 4, 5, 6], "all six stages must appear")
        self.assertEqual(stages, sorted(stages), "stages must never move backwards")
        counts = [int(item["analyzed"]) for item in events]
        self.assertEqual(counts, sorted(counts), "confirmed count must be monotonic")
        self.assertLessEqual(max(counts), 1000, "count must never exceed selected depth")
        # Stages 1 and 2 are visibly present and may legitimately show zero.
        self.assertEqual(
            [c for s, c in zip(stages, counts) if s in (1, 2)], [0, 0],
        )
        self.assertEqual(int(detail["conversations_analyzed"]), 1000)

    def test_refresh_during_progress_recovers_persisted_stage_and_count(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=2000, approved_demo=True, start=False,
        )
        self.service.repository.update_approved_demo_progress(
            project_id, stage=3, analyzed=480, now_message="Reading audience conversations",
            eta_seconds=20,
        )
        reopened = ResearchService.from_config(
            CONFIG, Path(self.service.database.path)
        )
        detail = reopened.project_detail(project_id, self.user)
        self.assertEqual(int(detail["current_stage"]), 3)
        self.assertEqual(int(detail["conversations_analyzed"]), 480)
        payload = _progress_payload(detail)
        self.assertEqual(payload["stage"], 3)
        self.assertEqual(payload["analyzed"], 480)
        self.assertEqual(payload["depth"], 2000)
        self.assertEqual(payload["percent"], 24.0)
        self.assertFalse(payload["terminal"])
        self.assertIn("now_message", payload)
        self.assertIn("eta_seconds", payload)

    def test_progress_count_is_clamped_and_never_exceeds_depth(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, approved_demo=True, start=False,
        )
        self.service.repository.update_approved_demo_progress(
            project_id, stage=4, analyzed=99999, now_message="x", eta_seconds=1,
        )
        detail = self.service.project_detail(project_id, self.user)
        self.assertEqual(int(detail["conversations_analyzed"]), 1000)
        self.service.repository.update_approved_demo_progress(
            project_id, stage=4, analyzed=-50, now_message="x", eta_seconds=1,
        )
        detail = self.service.project_detail(project_id, self.user)
        self.assertEqual(int(detail["conversations_analyzed"]), 0)

    def test_demo_fixture_requires_demo_provenance(self) -> None:
        """A deterministic fixture can never complete a non-DEMO project."""
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, approved_demo=False, start=False,
        )
        detail = self.service.project_detail(project_id, self.user)
        self.assertEqual(detail["execution_mode"], "FROZEN")
        with self.assertRaises(ValueError):
            self.service.repository.complete_approved_demo_project(
                project_id, self.service.approved_demo_fixture,
            )


class RoutingContractTests(unittest.TestCase):
    """Only a trustworthy terminal outcome may reach Findings."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.service = ResearchService.from_config(
            CONFIG, Path(self.temp.name) / "qa.sqlite3"
        )
        self.service.initialize_admin(
            "qa@example.test", "QA", "correct horse battery staple", "QA Workspace"
        )
        self.user = self.service.repository.user_by_email("qa@example.test")
        self.service.coordinator.approved_demo_stage_seconds = 0
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, approved_demo=True,
        )
        self.service.coordinator.wait(project_id, timeout=60)
        self.completed = dict(self.service.project_detail(project_id, self.user))

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_completed_routes_to_findings_without_warning(self) -> None:
        page = _project_page(self.completed, "csrf")
        self.assertIn('<div class="card f-list"', page)
        self.assertNotIn("notice-warn", page)
        self.assertTrue(_reached_trustworthy_outcome(self.completed))

    def test_genuine_successful_partial_routes_to_findings_with_warning(self) -> None:
        partial = deepcopy(self.completed)
        partial.update({"status": "COMPLETED_PARTIAL", "conversations_analyzed": 1156})
        for job in partial["jobs"]:
            job["status"] = "EXHAUSTED_PARTIAL"
            job["exhaustion_reason"] = "all reasonable saved discovery routes exhausted"
        page = _project_page(partial, "csrf")
        self.assertIn('<div class="card f-list"', page)
        self.assertIn("notice-warn", page)
        self.assertIn("Partial research available", page)
        self.assertIn("1,156", page)
        self.assertIn("target of 1,000", page)
        self.assertLess(page.index("notice-warn"), page.index('<div class="card f-list"'))

    def test_operational_states_never_read_as_finished_research(self) -> None:
        """The regression this contract exists to prevent.

        Since the owner product (c3e22d7) a stopped run keeps its saved findings instead of hiding them, so the
        contract is no longer "stay on progress": it is that the page never presents a stopped run as finished
        research. A run still working stays on progress; a stopped run that shows findings must carry the notice
        that says it stopped and how much was screened.
        """
        still_working = {"RUNNING": "This takes a little while", "SYNTHESIZING": "This takes a little while"}
        for status, expected in still_working.items():
            with self.subTest(status=status):
                project = deepcopy(self.completed)
                project["status"] = status
                project["synthesis"] = None
                self.assertTrue(project["findings"], "fixture must retain findings rows")
                self.assertFalse(_reached_trustworthy_outcome(project))
                page = _project_page(project, "csrf")
                self.assertNotIn('<div class="card f-list"', page)
                self.assertIn(expected, page)
        for status in ("FAILED", "RESUMABLE"):
            with self.subTest(status=status):
                project = deepcopy(self.completed)
                project["status"] = status
                project["synthesis"] = None
                self.assertFalse(_reached_trustworthy_outcome(project))
                page = _project_page(project, "csrf")
                self.assertIn("notice-warn", page)
                self.assertIn("Research stopped before it finished", page)
                self.assertLess(page.index("notice-warn"), page.index('<div class="card f-list"'))

    def test_cancelled_preserves_findings_and_evidence_but_not_outputs(self) -> None:
        project = deepcopy(self.completed)
        project["status"] = "CANCELLED"
        project["synthesis"] = None
        self.assertFalse(_reached_trustworthy_outcome(project))
        cancelled_page = _project_page(project, "csrf")
        self.assertIn('<div class="card f-list"', cancelled_page)
        self.assertIn("Research stopped before it finished", cancelled_page)
        self.assertIn(
            "<h2>Evidence</h2>",
            _project_page(project, "csrf", section="evidence"),
        )
        hooks = _project_page(project, "csrf", section="hooks")
        self.assertIn("Research cancelled", hooks)
        self.assertNotIn("hooks from your research", hooks)

    def test_analysis_failure_offers_retry_analysis_on_progress(self) -> None:
        project = deepcopy(self.completed)
        project["status"] = "RESUMABLE"
        project["synthesis"] = {"status": "RESUMABLE"}
        page = _project_page(project, "csrf")
        self.assertIn("Research stopped before it finished", page)   # saved findings stay visible, honestly labelled
        progress = _project_page(project, "csrf", section="progress")
        self.assertIn("Conversation collection is complete, but analysis could not finish.", progress)
        self.assertIn("Retry analysis", progress)

    def test_slow_state_stays_on_progress_and_promises_no_automatic_retry(self) -> None:
        project = deepcopy(self.completed)
        project["status"] = "RUNNING"
        project["jobs"][0]["terminal_error"] = "HTTP 503 overload"
        kind, message = _progress_state(project)
        self.assertEqual(kind, "slowdown")
        self.assertEqual(
            message, "A source is taking longer than expected. Research is still running."
        )
        self.assertNotIn("retry", message.casefold())
        page = _project_page(project, "csrf")
        self.assertIn("status-slowdown", page)
        self.assertNotIn("<h2>Findings</h2>", page)

    def test_trustworthy_terminal_set_is_exactly_the_successful_outcomes(self) -> None:
        self.assertEqual(
            TRUSTWORTHY_TERMINAL_STATES,
            frozenset({"COMPLETED", "COMPLETED_LIMITED", "COMPLETED_PARTIAL"}),
        )
        for unsafe in ("FAILED", "CANCELLED", "RESUMABLE", "RUNNING", "QUEUED",
                       "SYNTHESIZING", "CANCEL_REQUESTED"):
            self.assertNotIn(unsafe, TRUSTWORTHY_TERMINAL_STATES)


class FindingsPresentationTests(unittest.TestCase):
    """Clamping and formatting are presentation-only; stored evidence is untouched."""

    def _project(self, verbatim: str, **evidence) -> dict:
        row = {
            "verbatim_text": verbatim, "evidence_id": evidence.get("evidence_id", "X-abc123"),
            "source_url": evidence.get("source_url", "https://example.invalid/x"),
            "platform": "X", "source_timestamp": evidence.get("timestamp", "2026-08-25T15:29:29.000Z"),
        }
        return {
            "id": "prj_deadbeef", "status": "COMPLETED", "topic": "Financial freedom",
            "company_name": "Demo", "target_market": "India", "conversations_analyzed": 1000,
            "requested_depth": 1000, "execution_mode": "FROZEN", "interpretation_json": "{}",
            "jobs": [], "findings": [{
                "title": "T", "summary": "S", "tension": "I", "evidence": [row],
            }],
        }

    def test_long_excerpt_is_clamped_with_accessible_toggle(self) -> None:
        long_text = "I bought a house during COVID and " + ("the interest kept climbing " * 30)
        project = self._project(long_text)
        html = _findings(project, project["findings"])
        self.assertIn('data-clamp', html)
        self.assertIn('data-clamp-toggle', html)
        self.assertIn('aria-expanded="false"', html)
        self.assertIn("Read more", html)
        # Full text is still present in the DOM: nothing is truncated away.
        self.assertIn("the interest kept climbing", html)

    def test_share_urls_are_not_shown_inside_the_excerpt(self) -> None:
        text = ("My account was closed in 2023 but still shows active. (1) "
                "https://t.co/bvmIsiK7vG https://t.co/jxcnNHG6p0")
        project = self._project(text)
        html = _findings(project, project["findings"])
        self.assertNotIn("t.co", html.split('class="quote-meta"')[0])
        self.assertIn("still shows active", html)
        # Traceability is preserved through the evidence link.
        self.assertIn("Original source", html)

    def test_display_helpers_do_not_mutate_stored_values(self) -> None:
        self.assertEqual(_display_date("2026-08-25T15:29:29.000Z"), "25 Aug 2026")
        self.assertEqual(_display_date("14 June 2026"), "14 June 2026")
        self.assertEqual(_display_date(""), "")
        self.assertEqual(
            _display_evidence_id("X-5257c2ff67d3e1f586ef"), "X-5257c2ff",
        )
        self.assertEqual(_display_evidence_id("X-5257c2ff"), "X-5257c2ff")
        original = "Hello  world https://t.co/abc"
        self.assertEqual(_display_excerpt(original), "Hello world")
        self.assertEqual(original, "Hello  world https://t.co/abc", "input must be unchanged")

    def test_excerpt_never_returns_empty_for_url_only_content(self) -> None:
        self.assertTrue(_display_excerpt("https://t.co/onlyalink").strip())

    def test_stored_evidence_is_not_rewritten_by_rendering(self) -> None:
        text = "Original verbatim https://t.co/keepme"
        project = self._project(text)
        stored = project["findings"][0]["evidence"][0]["verbatim_text"]
        _findings(project, project["findings"])
        self.assertEqual(project["findings"][0]["evidence"][0]["verbatim_text"], stored)
        self.assertEqual(stored, text)


class RetrySafetyTests(unittest.TestCase):
    """Retry is a new authorized attempt, never a privileged bypass."""

    def test_no_automatic_provider_retry_is_configured(self) -> None:
        config = json.loads(
            (ROOT / "config" / "x_sol_diagnostic_phase2b.json").read_text(encoding="utf-8")
        )
        self.assertEqual(config["maximum_retries"], 0)
        self.assertFalse(config["live_execution_enabled"])
        self.assertEqual(config["authorization"], "DISABLED")

    def test_retry_cannot_bypass_authorization_or_replay_protection(self) -> None:
        from audience_intelligence.app.live_safety import SafetyError, validate_live_config
        offline = json.loads(
            (ROOT / "config" / "live_validation_offline.json").read_text(encoding="utf-8")
        )
        # A retry re-enters the same fail-closed gate as a first attempt.
        validate_live_config(offline)
        for field, value in (("authorization", "RETRY"), ("maximum_retries", 1)):
            broken = dict(offline)
            broken[field] = value
            with self.subTest(field=field), self.assertRaises(SafetyError):
                validate_live_config(broken)

    def test_offline_transports_reject_non_offline_capability(self) -> None:
        from audience_intelligence.app.live_safety import OfflineTransports, SafetyError
        with self.assertRaises(SafetyError):
            OfflineTransports(
                sol=lambda *_: None, youtube=lambda *_: None, x=lambda *_: None,
                offline_only=False,
            ).validate()


if __name__ == "__main__":
    unittest.main()
