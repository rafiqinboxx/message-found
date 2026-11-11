"""Low qualification yield on screened-depth research (2026-09-15). Offline; no transports, no provider calls.

Exercises the real repository, coordinator terminal decision and terminal-reason mapping with synthetic rows and a fake
findings provider. It verifies run control only: collection is bounded by the screened target, a small eligible corpus
or an unsupported synthesis ends in a terminal state without an unhandled error, and nothing is collected to refill
qualified records. It says nothing about model accuracy.
"""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from audience_intelligence.app.database import utc_now
from audience_intelligence.app.domain import EvidenceWrite, ProposedFinding, SourceAllocation
from audience_intelligence.app.recovery import MESSAGES, terminal_reason
from audience_intelligence.app.service import ResearchService
from audience_intelligence.app.workspace_views import _project_page

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "walking_skeleton_stage1.json"
PER_SOURCE = 5


class FakeFindings:
    provider_name, model_name, operating_profile = "fake", "fake-no-call", {"parameters": {}}

    def __init__(self, proposals):
        self.proposals, self.calls = proposals, 0

    def synthesize(self, **kwargs):
        self.calls += 1
        return self.proposals


class LowYieldTerminal(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.service = ResearchService.from_config(CONFIG, Path(self.temp.name) / "app.sqlite3")
        self.service.initialize_admin("low@example.test", "QA", "synthetic offline password", "QA")
        self.user = self.service.repository.user_by_email("low@example.test")
        self.repo = self.service.repository

    def tearDown(self):
        self.temp.cleanup()

    def project(self, qualified):
        """A screened-depth project whose two sources each screened their whole target; `qualified` records qualified."""
        pid, jobs = self.repo.create_project_with_plan(
            user=self.user, company_name="QA", sector_context="QA", topic="Synthetic topic", target_market="Not country-specific",
            depth=2 * PER_SOURCE, interpretation={}, allocator_label="synthetic low-yield fixture",
            allocations=[SourceAllocation("YOUTUBE", PER_SOURCE), SourceAllocation("X", PER_SOURCE)])
        now = utc_now()
        with self.repo.database.transaction() as c:
            c.execute("INSERT INTO research_depth_contracts VALUES (?,?,?)", (pid, "screened-depth-v1", now))
            c.execute("INSERT INTO qualification_runs VALUES (?,?,?)", (pid, json.dumps({"version": "qualified-experience-v7"}), now))
            c.execute("INSERT INTO live_runs VALUES (?,?,?,?,?,?,?)", (pid, "{}", "synthetic", "{}", "{}", f"/nonexistent/{pid}", 0))
            c.execute("INSERT INTO live_attempts(id,project_id,operation_key,kind,request_hash,exposure_json,status,response_json,held_microusd) "
                      "VALUES (?,?,?,?,?,?,?,?,?)", ("att-" + pid, pid, "synthetic", "SOL", "synthetic", "{}", "SUCCEEDED_RECONCILED", "{}", 0))
        n = 0
        for platform, job in jobs.items():
            writes = []
            with self.repo.database.transaction() as c:
                for i in range(PER_SOURCE):
                    eid, is_q = f"{platform}-{i}", n < qualified
                    c.execute("INSERT INTO screened_experiences VALUES (?,?,?,?,?,?,?,?,?)",
                              (pid, eid, job, platform, json.dumps({"verbatim_text": f"synthetic {eid}"}), "{}", int(is_q), "att-" + pid, now))
                    if is_q:
                        writes.append(EvidenceWrite(evidence_id=eid, platform=platform, verbatim_text=f"I lived synthetic situation {eid}",
                                                    source_url=f"https://example.test/{eid}", classification="PRIMARY", evidence_basis="DIRECT",
                                                    richness="MEDIUM", language="English", origin_unit_id=f"origin-{eid}",
                                                    incident_group=f"incident-{eid}", contributor_id=f"person-{eid}"))
                    n += 1
            self.repo.append_evidence_batch(pid, job, writes)
        return pid, jobs

    def finish(self, pid, jobs, provider):
        for job in jobs.values():
            self.repo.complete_job(job, status="COMPLETED")
        with self.repo.database.transaction() as c:
            c.execute("UPDATE research_projects SET status='RUNNING' WHERE id=?", (pid,))
        self.service.coordinator.findings_provider = provider
        with mock.patch.object(self.service.coordinator, "_run_job") as rerun:
            self.service.coordinator._run_sources_and_join(pid)  # must not raise
            self.assertEqual(rerun.call_count, 0, "no collection is started to refill qualified records")
        return self.service.project_detail(pid, self.user)

    def test_screened_target_is_a_hard_bound_per_source(self):
        pid, jobs = self.project(qualified=0)
        with self.assertRaisesRegex(sqlite3.DatabaseError, "screened source target reached"):
            with self.repo.database.transaction() as c:
                c.execute("INSERT INTO screened_experiences VALUES (?,?,?,?,?,?,?,?,?)",
                          (pid, "X-extra", jobs["X"], "X", "{}", "{}", 1, "att-" + pid, utc_now()))
        self.assertEqual(self.repo.depth_count(pid), 2 * PER_SOURCE)

    def test_zero_one_or_two_qualified_end_as_insufficient_evidence_without_synthesis(self):
        for qualified in (0, 1, 2):
            with self.subTest(qualified=qualified):
                pid, jobs = self.project(qualified)
                provider = FakeFindings([])
                detail = self.finish(pid, jobs, provider)
                self.assertEqual((detail["status"], provider.calls, detail["synthesis"], detail["findings"]), ("FAILED", 0, None, []))
                self.assertEqual(detail["conversations_analyzed"], 2 * PER_SOURCE)
                self.assertIn("INSUFFICIENT_EVIDENCE", [e["event_type"] for e in detail["ledger"]])
                self.assertEqual(terminal_reason(detail), "INSUFFICIENT_ELIGIBLE_EVIDENCE")
                page = _project_page(detail, "csrf")
                self.assertIn(MESSAGES["INSUFFICIENT_ELIGIBLE_EVIDENCE"], page)
                self.assertIn("Messaging Gap, Hooks and Marketing Brief require supported findings.", page)
                with self.assertRaisesRegex(ValueError, "findings must be complete"):
                    self.service.generate_demo_output(pid, self.user, "HOOK")

    def non_recurring(self):
        pid, jobs = self.project(qualified=4)
        # Cites two records only: rejected alone by the recurrence rule (>=3 records, >=2 origins, >=2 incidents).
        detail = self.finish(pid, jobs, FakeFindings([ProposedFinding("Too thin", "s", "t", ["YOUTUBE-0", "YOUTUBE-1"])]))
        return pid, detail

    def test_no_recurring_finding_is_terminal_and_blocks_outputs(self):
        pid, detail = self.non_recurring()
        self.assertEqual((detail["status"], detail["findings"]), ("FAILED", []))
        self.assertEqual(detail["synthesis"]["status"], "COMPLETED")
        self.assertEqual([c["reason"] for c in self.repo.synthesis_candidates(pid)], ["INSUFFICIENT_RECURRENCE"])
        page = _project_page(detail, "csrf")
        self.assertIn("Messaging Gap, Hooks and Marketing Brief require supported findings.", page)
        with self.assertRaisesRegex(ValueError, "findings must be complete"):
            self.service.generate_demo_output(pid, self.user, "MARKETING_BRIEF")

    def test_no_recurring_finding_is_explained_as_insufficient_evidence(self):
        """L32 (fixed 2026-09-15): a completed synthesis with zero accepted findings records INSUFFICIENT_EVIDENCE, so the
        page explains the evidence outcome instead of "Research could not finish"."""
        _, detail = self.non_recurring()
        self.assertEqual(terminal_reason(detail), "INSUFFICIENT_ELIGIBLE_EVIDENCE")
        page = _project_page(detail, "csrf")
        self.assertIn(MESSAGES["INSUFFICIENT_ELIGIBLE_EVIDENCE"], page)
        self.assertNotIn(MESSAGES["UNKNOWN_FAILURE"], page)

    def test_synthesis_provider_failure_is_not_reported_as_insufficient_evidence(self):
        from audience_intelligence.app.synthesis import SynthesisProviderError
        class Failing(FakeFindings):
            def synthesize(self, **kwargs):
                raise SynthesisProviderError("fixture provider outage", retryable=False, outcome_ambiguous=False)
        pid, jobs = self.project(qualified=4)
        detail = self.finish(pid, jobs, Failing([]))
        self.assertEqual(detail["status"], "FAILED")
        self.assertNotIn("INSUFFICIENT_EVIDENCE", [e["event_type"] for e in detail["ledger"]])
        self.assertEqual(terminal_reason(detail), "PROVIDER_OR_VALIDATION_FAILURE")
        class Invalid(FakeFindings):
            def synthesize(self, **kwargs):
                return [ProposedFinding("Invented", "s", "t", ["NOT-IN-CORPUS", "YOUTUBE-0", "YOUTUBE-1"])]
        pid, jobs = self.project(qualified=4)
        detail = self.finish(pid, jobs, Invalid([]))
        self.assertNotIn("INSUFFICIENT_EVIDENCE", [e["event_type"] for e in detail["ledger"]])
        self.assertEqual(terminal_reason(detail), "PROVIDER_OR_VALIDATION_FAILURE")
        provider = Invalid([])  # a later coordinator pass on the terminal project never re-dispatches synthesis
        self.service.coordinator.findings_provider = provider
        self.service.coordinator._run_sources_and_join(pid)
        self.assertEqual(provider.calls, 0)

    def test_recurring_finding_completes_and_outputs_need_no_review(self):
        pid, jobs = self.project(qualified=4)
        ids = ["YOUTUBE-0", "YOUTUBE-1", "YOUTUBE-2", "YOUTUBE-3"]
        detail = self.finish(pid, jobs, FakeFindings([ProposedFinding("Supported", "s", "t", ids),
                                                      ProposedFinding("Thin", "s", "t", ids[:2])]))
        self.assertEqual(detail["status"], "COMPLETED")
        self.assertEqual([f["title"] for f in detail["findings"]], ["Supported"])
        from audience_intelligence.app.downstream import compact_evidence_pack
        pack = compact_evidence_pack(detail, detail["findings"], "MARKETING_BRIEF", {})
        self.assertEqual(pack["project"]["research_basis"]["finding_count"], 1)  # no founder review or publication step


if __name__ == "__main__":
    unittest.main()
