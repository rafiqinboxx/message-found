from __future__ import annotations

from collections import Counter
from copy import deepcopy
from contextlib import redirect_stdout
import csv
from dataclasses import replace
from datetime import datetime, timezone
import http.client
import json
import io
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.parse import urlencode

from audience_intelligence.app.adapters import (
    FrozenXAdapter, FrozenXConfig, FrozenYouTubeConfig, FrozenYouTubeV3Adapter,
    RetryableSourceError,
)
from audience_intelligence.app.audits import (
    RecordingAuditFindingsProvider, audit_frozen_x_primary,
    audit_stage1_combined_corpus,
)
from audience_intelligence.app.coordinator import ResearchCoordinator
from audience_intelligence.app.database import Database
from audience_intelligence.app.domain import EvidenceWrite, SourceAllocation, SourceRunResult
from audience_intelligence.app.repository import Repository
from audience_intelligence.app.service import ClarificationRequired, ResearchService
from audience_intelligence.app.synthesis import (
    MockSolFindingsProvider, SynthesisProviderError, validate_findings,
)
from audience_intelligence.app.web import (
    WebConfig, _account_page, _evidence_csv, _hooks, _internal_fixture_page,
    _language_gap, _library_page, _login_page, _marketing_brief,
    _new_research_page, _progress_payload, _project_page, _public_page, make_handler,
)
from audience_intelligence.app.workspace_views import _progress_state, _progress_view, _state_notice
from audience_intelligence.app import cli as app_cli
from audience_intelligence.x_diagnostic.cleaning import select_balanced
from audience_intelligence.x_diagnostic.incidents import incident_fingerprint
from audience_intelligence.x_diagnostic.market import assess_india_market
from audience_intelligence.x_diagnostic.models import Reference, XPost
from audience_intelligence.x_diagnostic.pagination import SearchPage, collect_controlled_pages


ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "walking_skeleton_stage1.json"
YT_ROOT = X_ROOT = ROOT / "tests" / "fixtures" / "stage1"
DEMO_COMPANY = "Demo Financial Services Company"


class StaticEvidenceAdapter:
    def __init__(
        self, platform: str, capacity: int, *, primary: bool = True,
        fail_nonretryable: bool = False, cancel_after_batch: bool = False,
        batch_size: int = 10,
    ) -> None:
        self.platform = platform
        self.capacity = capacity
        self.primary = primary
        self.fail_nonretryable = fail_nonretryable
        self.cancel_after_batch = cancel_after_batch
        self.batch_size = batch_size

    def run(self, *, project_id, job_id, assigned_depth, repository, progress):
        if self.fail_nonretryable:
            raise RuntimeError(f"fixture {self.platform} non-retryable failure")
        target = min(assigned_depth, self.capacity)
        existing = {
            row["evidence_id"] for row in repository.all_evidence(project_id)
            if row["source_job_id"] == job_id
        }
        pending = [index for index in range(target) if f"{self.platform}-{index}" not in existing]
        for offset in range(0, len(pending), self.batch_size):
            indices = pending[offset: offset + self.batch_size]
            repository.append_evidence_batch(project_id, job_id, [
                EvidenceWrite(
                    evidence_id=f"{self.platform}-{index}", platform=self.platform,
                    verbatim_text=f"{self.platform} lived experience {index}",
                    source_url=f"https://example.test/{self.platform}/{index}",
                    classification="PRIMARY" if self.primary else "LOW",
                    evidence_basis="DIRECT", richness="MEDIUM", language="English",
                    origin_unit_id=f"{self.platform}-source-{index // 3}",
                    incident_group=f"{self.platform}-incident-{index}",
                    market_eligibility="ELIGIBLE", market_reason="FIXTURE",
                ) for index in indices
            ])
            progress(4, {"cursor": len(existing) + offset + len(indices)}, 1.0)
            if self.cancel_after_batch:
                repository.cancel_project(project_id)
                return SourceRunResult("CANCELLED", len(existing) + len(indices), 0)
        actual = len([
            row for row in repository.all_evidence(project_id)
            if row["source_job_id"] == job_id
        ])
        primary_count = actual if self.primary else 0
        if target < assigned_depth:
            return SourceRunResult(
                "EXHAUSTED_PARTIAL", actual, primary_count, exhausted=True,
                exhaustion_reason="fixture capacity reached",
            )
        return SourceRunResult("COMPLETED", actual, primary_count)


class FailOnceFindingsProvider(MockSolFindingsProvider):
    def __init__(self) -> None:
        self.calls = 0

    def synthesize(self, **kwargs):
        self.calls += 1
        if self.calls == 1:
            raise SynthesisProviderError(
                "deterministic pre-response fixture failure",
                retryable=True, outcome_ambiguous=False,
            )
        return super().synthesize(**kwargs)


class AmbiguousFindingsProvider(MockSolFindingsProvider):
    def __init__(self) -> None:
        self.calls = 0

    def synthesize(self, **kwargs):
        self.calls += 1
        raise SynthesisProviderError(
            "fixture connection ended after request dispatch",
            retryable=True, outcome_ambiguous=True,
        )


class WalkingSkeletonTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "app.sqlite3"
        self.service = ResearchService.from_config(CONFIG, self.db_path)
        self.service.initialize_admin(
            "admin@example.test", "Admin", "correct horse battery staple", "Workspace A"
        )
        self.user = self.service.repository.user_by_email("admin@example.test")
        assert self.user

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_migrations_auth_sessions_and_workspace_isolation_are_persistent(self) -> None:
        self.assertEqual(self.service.database.migrate(), [])
        tokens = self.service.authenticate("admin@example.test", "correct horse battery staple")
        self.assertIsNotNone(tokens)
        session_token, csrf_token = tokens or ("", "")
        restarted = ResearchService.from_config(CONFIG, self.db_path)
        session_user = restarted.repository.session_user(session_token)
        self.assertIsNotNone(session_user)
        self.assertTrue(restarted.repository.csrf_valid(str(session_user["session_id"]), csrf_token))
        self.assertIsNone(restarted.authenticate("admin@example.test", "wrong password"))

        restarted.initialize_admin(
            "other@example.test", "Other", "another correct horse battery", "Workspace B"
        )
        other = restarted.repository.user_by_email("other@example.test")
        project_id = restarted.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100, start=False,
        )
        self.assertIsNone(restarted.project_detail(project_id, other))

    def test_company_contract_persists_in_project_plan_restart_ledger_and_ui(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100, start=False,
        )
        detail = self.service.project_detail(project_id, self.user)
        self.assertEqual(detail["company_name"], DEMO_COMPANY)
        self.assertEqual(detail["sector_context"], "Financial services")
        interpretation = json.loads(detail["interpretation_json"])
        self.assertEqual(interpretation["company_name"], DEMO_COMPANY)
        self.assertEqual(interpretation["sector_context"], "Financial services")
        self.assertEqual(interpretation["region"], "India")
        self.assertIn("neither required nor sufficient", interpretation["company_semantic_rule"])
        plan = self.service.repository.source_plan(project_id)
        self.assertIsNotNone(plan)
        self.assertEqual(plan["company_name"], DEMO_COMPANY)
        self.assertEqual(plan["sector_context"], "Financial services")
        plan_interpretation = json.loads(plan["interpretation_json"])
        self.assertEqual(plan_interpretation["company_name"], DEMO_COMPANY)
        with self.service.database.connect() as connection:
            entries = list(connection.execute(
                "SELECT config_snapshot_json, model_snapshot_json FROM source_plan_entries "
                "WHERE source_plan_id = ?", (plan["id"],)
            ))
        self.assertEqual(len(entries), 2)
        for entry in entries:
            for snapshot_column in ("config_snapshot_json", "model_snapshot_json"):
                context = json.loads(entry[snapshot_column])["research_context"]
                self.assertEqual(context["company_name"], DEMO_COMPANY)
                self.assertEqual(context["sector_context"], "Financial services")
                self.assertEqual(context["region"], "India")
        creation = next(
            row for row in detail["ledger"] if row["event_type"] == "SOURCE_PLAN_CREATED"
        )
        self.assertEqual(
            json.loads(creation["payload_json"])["research_context"]["company_name"],
            DEMO_COMPANY,
        )

        restarted = ResearchService.from_config(CONFIG, self.db_path)
        reopened = restarted.project_detail(project_id, self.user)
        self.assertEqual(reopened["company_name"], DEMO_COMPANY)
        new_page = _new_research_page("fixture-csrf")
        self.assertIn(">Company or brand</label>", new_page)
        self.assertIn(">Topic</label>", new_page)
        self.assertIn(">Region</label>", new_page)
        self.assertIn("<legend>Research Depth</legend>", new_page)
        self.assertNotIn("<label>Target market", new_page)
        library = _library_page(
            restarted.repository.projects(str(self.user["workspace_id"])),
            self.user, "fixture-csrf",
        )
        self.assertIn(DEMO_COMPANY, library)
        self.assertIn(DEMO_COMPANY, _project_page(reopened, "fixture-csrf"))

        restarted.initialize_admin(
            "company-isolation@example.test", "Other", "another correct horse battery",
            "Workspace B",
        )
        other = restarted.repository.user_by_email("company-isolation@example.test")
        self.assertIsNone(restarted.project_detail(project_id, other))
        self.assertNotIn(
            DEMO_COMPANY,
            _library_page(restarted.repository.projects(str(other["workspace_id"])), other, "x"),
        )

    def test_company_required_and_fixture_identity_rejects_before_persistence(self) -> None:
        before = self.service.repository.projects(str(self.user["workspace_id"]))
        for company in ("", "Unrelated Brand"):
            with self.assertRaisesRegex(ValueError, "company is required|saved evidence only"):
                self.service.create_research(
                    self.user, company_name=company, topic="Financial Freedom",
                    target_market="India", depth=100, start=False,
                )
        self.assertEqual(self.service.repository.projects(str(self.user["workspace_id"])), before)
        with self.service.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM source_jobs").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 0)

    def test_company_context_does_not_create_brand_monitoring_bias(self) -> None:
        allocation = SourceAllocation("X", 1)
        project_id, jobs = self.service.repository.create_project_with_plan(
            user=self.user, company_name=DEMO_COMPANY, sector_context="Financial services",
            topic="Financial Freedom", target_market="India", depth=1,
            interpretation={
                "company_name": DEMO_COMPANY, "sector_context": "Financial services",
                "semantic_rule": "brand mention is neither required nor sufficient",
            },
            allocations=[allocation], allocator_label="brand-bias guard",
        )
        self.service.repository.append_evidence_batch(project_id, jobs["X"], [
            EvidenceWrite(
                evidence_id="brand-only-low", platform="X",
                verbatim_text=f"{DEMO_COMPANY} official announcement",
                source_url="https://example.test/brand-only", classification="LOW",
                evidence_basis="DIRECT", richness="LOW", language="English",
                origin_unit_id="brand-only", incident_group="brand-only",
            ),
            EvidenceWrite(
                evidence_id="experience-no-brand", platform="X",
                verbatim_text="My EMIs consume most of my salary every month",
                source_url="https://example.test/experience", classification="PRIMARY",
                evidence_basis="DIRECT", richness="MEDIUM", language="English",
                origin_unit_id="experience", incident_group="experience",
            ),
        ])
        corpus = self.service.repository.primary_corpus(project_id)
        self.assertEqual([row["evidence_id"] for row in corpus], ["experience-no-brand"])
        self.assertNotIn(DEMO_COMPANY, corpus[0]["verbatim_text"])

    def test_admin_password_reset_is_secure_and_revokes_sessions(self) -> None:
        initial = self.service.authenticate(
            "admin@example.test", "correct horse battery staple"
        )
        self.assertIsNotNone(initial)
        old_session = initial[0]
        new_password = "new correct horse battery staple"
        stream = io.StringIO()
        argv = [
            "audience-intelligence-app", "--config", str(CONFIG),
            "--database", str(self.db_path), "reset-admin-password",
            "--email", "admin@example.test",
        ]
        with mock.patch.object(sys, "argv", argv), mock.patch(
            "audience_intelligence.app.cli.getpass.getpass",
            side_effect=[new_password, new_password],
        ), redirect_stdout(stream):
            self.assertEqual(app_cli.main(), 0)
        output = stream.getvalue()
        self.assertIn("reset succeeded", output)
        self.assertNotIn(new_password, output)
        self.assertNotIn("pbkdf2", output.casefold())
        self.assertIsNone(self.service.repository.session_user(old_session))
        self.assertIsNone(self.service.authenticate(
            "admin@example.test", "correct horse battery staple"
        ))
        self.assertIsNotNone(self.service.authenticate("admin@example.test", new_password))

    def test_migration_003_preserves_prior_project_and_evidence(self) -> None:
        legacy_path = Path(self.temp.name) / "legacy-002.sqlite3"
        migration_dir = ROOT / "src" / "audience_intelligence" / "app" / "migrations"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.executescript((migration_dir / "001_initial.sql").read_text())
            connection.executescript((migration_dir / "002_stage1_corrections.sql").read_text())
            connection.execute("INSERT INTO schema_migrations VALUES ('001_initial', 'now')")
            connection.execute("INSERT INTO schema_migrations VALUES ('002_stage1_corrections', 'now')")
            connection.execute("INSERT INTO workspaces VALUES ('ws', 'Workspace', 'now')")
            connection.execute(
                "INSERT INTO users(id,workspace_id,email,display_name,role,password_hash,created_at) "
                "VALUES ('usr','ws','legacy@example.test','Legacy','ADMIN','hash','now')"
            )
            connection.execute(
                "INSERT INTO research_projects(id,workspace_id,created_by,topic,target_market,"
                "requested_depth,cost_purpose,status,interpretation_json,created_at,updated_at) "
                "VALUES ('prj','ws','usr','Financial Freedom','India',1,'TEST','QUEUED','{}','now','now')"
            )
            connection.execute(
                "INSERT INTO source_plans(id,project_id,global_depth,status,interpretation_json,"
                "allocator_label,created_at) VALUES ('plan','prj',1,'ACTIVE','{}','legacy','now')"
            )
            connection.execute(
                "INSERT INTO source_plan_entries(id,source_plan_id,platform,eligible,active,reason,"
                "assigned_depth,initial_assigned_depth,config_snapshot_json,model_snapshot_json,"
                "spend_snapshot_json,created_at) VALUES "
                "('entry','plan','X',1,1,'legacy',1,1,'{}','{}','{}','now')"
            )
            connection.execute(
                "INSERT INTO source_jobs(id,project_id,plan_entry_id,platform,status,assigned_depth,updated_at) "
                "VALUES ('job','prj','entry','X','QUEUED',1,'now')"
            )
            connection.execute(
                "INSERT INTO sources(id,project_id,platform,origin_unit_id,source_url,created_at) "
                "VALUES ('src','prj','X','post','https://example.test/post','now')"
            )
            connection.execute(
                "INSERT INTO evidence(project_id,source_job_id,source_id,platform,evidence_id,"
                "verbatim_text,source_url,classification,evidence_basis,richness,origin_unit_id,"
                "incident_group,market_eligibility,market_reason,config_version,model_version,created_at) "
                "VALUES ('prj','job','src','X','evidence','experience','https://example.test/post',"
                "'PRIMARY','DIRECT','MEDIUM','post','incident','ELIGIBLE','legacy','v','m','now')"
            )
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(
            Database(legacy_path).migrate(),
            [
                "003_company_research_context", "004_demo_product_outputs",
                "005_project_soft_delete", "006_live_validation_safety",
                "007_live_downstream_outputs", "008_reservation_release",
                "009_synthesis_candidates", "010_qualified_experience",
                "011_market_metadata", "012_screened_depth",
                "013_company_understanding", "014_company_website",
                "015_interest_submissions",
            ],
        )
        with Database(legacy_path).connect() as migrated:
            project = migrated.execute("SELECT * FROM research_projects WHERE id='prj'").fetchone()
            self.assertEqual(project["company_name"], DEMO_COMPANY)
            self.assertEqual(project["sector_context"], "Financial services")
            plan = migrated.execute("SELECT * FROM source_plans WHERE id='plan'").fetchone()
            self.assertEqual(plan["company_name"], DEMO_COMPANY)
            self.assertEqual(plan["sector_context"], "Financial services")
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 1)
            self.assertIsNone(project["deleted_at"])

    def test_source_plan_budgets_are_explicit_persisted_and_sum_to_global_depth(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, start=False,
        )
        with self.service.database.connect() as connection:
            project = connection.execute("SELECT * FROM research_projects WHERE id = ?", (project_id,)).fetchone()
            entries = list(connection.execute(
                "SELECT e.* FROM source_plan_entries e JOIN source_plans p ON p.id=e.source_plan_id "
                "WHERE p.project_id = ?", (project_id,),
            ))
        self.assertEqual(sum(row["assigned_depth"] for row in entries if row["active"]), 1000)
        self.assertEqual({row["platform"] for row in entries}, {"YOUTUBE", "X"})
        self.assertIn("not a product allocation policy", str(project_id and self.service.config["allocator_label"]))
        self.assertTrue(all(json.loads(row["config_snapshot_json"]) for row in entries))
        self.assertEqual(project["requested_depth"], 1000)

        job_id = self.service.repository.jobs(project_id)[0]["id"]
        self.service.repository.start_job(job_id)
        self.service.repository.update_job_progress(
            job_id, stage_seq=3, checkpoint={"cursor": 0}, elapsed_seconds=1,
        )
        with self.assertRaisesRegex(Exception, "cannot move backwards"):
            with self.service.database.transaction() as connection:
                connection.execute("UPDATE source_jobs SET stage_seq = 2 WHERE id = ?", (job_id,))
        ledger_id = self.service.repository.ledger(project_id)[0]["id"]
        with self.assertRaisesRegex(Exception, "append-only"):
            with self.service.database.transaction() as connection:
                connection.execute("DELETE FROM execution_ledger WHERE id = ?", (ledger_id,))

    def test_full_frozen_branch_join_reallocates_and_creates_grounded_findings(self) -> None:
        provider = RecordingAuditFindingsProvider()
        self.service.coordinator.findings_provider = provider
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        detail = self.service.project_detail(project_id, self.user)
        self.assertEqual(detail["status"], "COMPLETED")
        self.assertEqual(detail["conversations_analyzed"], 1000)
        self.assertEqual(sum(job["assigned_depth"] for job in detail["jobs"]), 1000)
        by_platform = {job["platform"]: job for job in detail["jobs"]}
        self.assertEqual(by_platform["X"]["status"], "EXHAUSTED_PARTIAL")
        self.assertGreater(by_platform["YOUTUBE"]["assigned_depth"], 820)
        reallocations = [row for row in detail["ledger"] if row["event_type"] == "DEPTH_REALLOCATED"]
        self.assertEqual(len(reallocations), 1)
        self.assertTrue(detail["corpus_frozen_at"])
        self.assertTrue(detail["findings"])
        corpus = self.service.repository.primary_corpus(project_id)
        stored_ids = {row["evidence_id"] for row in corpus}
        self.assertEqual(Counter(row["platform"] for row in corpus), {"YOUTUBE": 190, "X": 13})
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(provider.calls[0]["platforms"], ["X", "YOUTUBE"])
        self.assertEqual(provider.calls[0]["company_name"], DEMO_COMPANY)
        self.assertEqual(provider.calls[0]["sector_context"], "Financial services")
        self.assertEqual(set(provider.calls[0]["evidence_ids"]), stored_ids)
        all_rows = self.service.repository.all_evidence(project_id)
        x_primary = [
            row for row in all_rows
            if row["platform"] == "X" and row["classification"] == "PRIMARY"
        ]
        self.assertEqual(len(x_primary), 15)
        self.assertTrue(all(row["market_eligibility"] == "ELIGIBLE" for row in x_primary))
        self.assertTrue(all(row["market_reason"] for row in x_primary))
        for finding in detail["findings"]:
            self.assertGreaterEqual(finding["conversation_count"], 3)
            self.assertGreaterEqual(finding["source_count"], 2)
            self.assertTrue({row["evidence_id"] for row in finding["evidence"]} <= stored_ids)
            self.assertEqual(
                finding["source_count"],
                len({(row["platform"], row["origin_unit_id"]) for row in finding["evidence"]}),
            )
        ledger_before = len(detail["ledger"])
        self.assertIn(DEMO_COMPANY, _project_page(detail, "fixture-csrf"))
        self.service.coordinator.run(project_id)
        self.assertEqual(len(self.service.repository.ledger(project_id)), ledger_before)

    def test_application_restart_resumes_queued_project_without_duplicate_evidence(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100, start=False,
        )
        restarted = ResearchService.from_config(CONFIG, self.db_path)
        self.assertEqual(restarted.coordinator.resume_incomplete(), [project_id])
        restarted.coordinator.wait(project_id, timeout=30)
        detail = restarted.project_detail(project_id, self.user)
        self.assertEqual(detail["status"], "COMPLETED")
        evidence = restarted.repository.all_evidence(project_id)
        self.assertEqual(len(evidence), 100)
        self.assertEqual(len({row["evidence_id"] for row in evidence}), 100)
        restarted.coordinator.run(project_id)
        self.assertEqual(len(restarted.repository.all_evidence(project_id)), 100)

    def test_retryable_x_failure_preserves_youtube_and_resumes_idempotently(self) -> None:
        base = self.service.config["x"]
        self.service.coordinator.adapters["X"] = FrozenXAdapter(FrozenXConfig(
            raw_posts_path=ROOT / base["raw_posts_path"],
            classified_path=ROOT / base["classified_path"],
            max_per_conversation=3, batch_size=10, fail_after_committed=10,
        ))
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        stopped = self.service.project_detail(project_id, self.user)
        self.assertEqual(stopped["status"], "RESUMABLE")
        youtube_count = next(job["actual_depth"] for job in stopped["jobs"] if job["platform"] == "YOUTUBE")
        self.assertEqual(youtube_count, 70)
        durable_count = len(self.service.repository.all_evidence(project_id))
        self.assertGreaterEqual(durable_count, 80)

        restarted = ResearchService.from_config(CONFIG, self.db_path)
        restarted.resume(project_id, self.user)
        restarted.coordinator.wait(project_id, timeout=30)
        completed = restarted.project_detail(project_id, self.user)
        self.assertEqual(completed["status"], "COMPLETED")
        evidence = restarted.repository.all_evidence(project_id)
        self.assertEqual(len(evidence), 100)
        self.assertEqual(len({row["evidence_id"] for row in evidence}), 100)

    def test_youtube_mid_batch_interruption_resumes_without_duplicate_evidence(self) -> None:
        base = self.service.config["youtube"]
        self.service.coordinator.adapters["YOUTUBE"] = FrozenYouTubeV3Adapter(FrozenYouTubeConfig(
            comments_path=ROOT / base["comments_path"],
            source_metadata_path=ROOT / base["source_metadata_path"],
            phase_a_cap=70, batch_size=10, fail_after_committed=20,
        ))
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        stopped = self.service.project_detail(project_id, self.user)
        self.assertEqual(stopped["status"], "RESUMABLE")
        self.assertGreaterEqual(len(self.service.repository.all_evidence(project_id)), 50)

        restarted = ResearchService.from_config(CONFIG, self.db_path)
        restarted.resume(project_id, self.user)
        restarted.coordinator.wait(project_id, timeout=30)
        evidence = restarted.repository.all_evidence(project_id)
        self.assertEqual(restarted.project_detail(project_id, self.user)["status"], "COMPLETED")
        self.assertEqual(len(evidence), 100)
        self.assertEqual(len({row["evidence_id"] for row in evidence}), 100)

    def test_source_neutral_reallocation_can_top_up_x_with_all_invariants(self) -> None:
        allocations = [
            SourceAllocation(
                "YOUTUBE", 60, maximum_topup=0,
                config_snapshot={"supports_coordinator_topup": False},
            ),
            SourceAllocation(
                "X", 40, maximum_topup=20,
                config_snapshot={"supports_coordinator_topup": True},
            ),
        ]
        project_id, _ = self.service.repository.create_project_with_plan(
            user=self.user, topic="Financial Freedom", target_market="India", depth=100,
            interpretation={"status": "PROCEED"}, allocations=allocations,
            allocator_label="synthetic source-neutral top-up",
        )
        coordinator = ResearchCoordinator(
            self.service.repository,
            {"YOUTUBE": StaticEvidenceAdapter("YOUTUBE", 10), "X": StaticEvidenceAdapter("X", 100)},
            MockSolFindingsProvider(),
        )
        coordinator.run(project_id)
        detail = self.service.project_detail(project_id, self.user)
        by_platform = {job["platform"]: job for job in detail["jobs"]}
        self.assertEqual(detail["status"], "COMPLETED_PARTIAL")
        self.assertEqual(by_platform["X"]["assigned_depth"], 60)
        self.assertEqual(by_platform["X"]["actual_depth"], 60)
        self.assertGreaterEqual(by_platform["YOUTUBE"]["assigned_depth"], by_platform["YOUTUBE"]["actual_depth"])
        self.assertEqual(sum(job["assigned_depth"] for job in detail["jobs"]), 100)
        changes = [row for row in detail["ledger"] if row["event_type"] == "DEPTH_REALLOCATED"]
        self.assertEqual(len(changes), 1)
        with self.assertRaisesRegex(RuntimeError, "top-up limit"):
            self.service.repository.reallocate(
                project_id, from_job_id=by_platform["YOUTUBE"]["id"],
                to_job_id=by_platform["X"]["id"], units=1, reason="must fail",
            )
        evidence_before = len(self.service.repository.all_evidence(project_id))
        coordinator.run(project_id)
        self.assertEqual(len(self.service.repository.all_evidence(project_id)), evidence_before)

    def test_nonretryable_x_failure_can_still_complete_when_topup_reaches_target(self) -> None:
        self.service.coordinator.adapters["X"] = StaticEvidenceAdapter(
            "X", 0, fail_nonretryable=True,
        )
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        detail = self.service.project_detail(project_id, self.user)
        by_platform = {job["platform"]: job for job in detail["jobs"]}
        self.assertEqual(by_platform["X"]["status"], "FAILED")
        self.assertEqual(by_platform["YOUTUBE"]["actual_depth"], 100)
        self.assertEqual(detail["status"], "COMPLETED")
        self.assertTrue(detail["findings"])
        self.assertNotIn("notice-warn", _project_page(detail, "fixture-csrf"))

    def test_new_run_persists_nonzero_progress_through_coordinator(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100, start=False,
        )
        queued = self.service.project_detail(project_id, self.user)
        queued_page = _project_page(queued, "fixture-csrf")
        self.assertIn('data-progress-active="true"', queued_page)
        self.assertIn(f'data-progress-endpoint="/api/research/{project_id}/progress"', queued_page)
        self.assertIn("pollProgress", queued_page)
        # Start through the same coordinator used by the web submission path;
        # the fixture adapter writes each batch before the worker completes.
        self.service.coordinator.start(project_id)
        self.service.coordinator.wait(project_id, timeout=30)
        detail = self.service.project_detail(project_id, self.user)
        self.assertGreater(detail["conversations_analyzed"], 0)
        self.assertGreaterEqual(detail["current_stage"], 4)
        self.assertEqual(detail["status"], "COMPLETED")

    def test_source_failure_alone_does_not_create_a_partial_coverage_warning(self) -> None:
        ordinary_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100,
        )
        self.service.coordinator.wait(ordinary_id, timeout=30)
        ordinary = self.service.project_detail(ordinary_id, self.user)
        self.assertNotIn("Coverage is limited", _project_page(ordinary, "fixture-csrf"))

        self.service.coordinator.adapters["X"] = StaticEvidenceAdapter(
            "X", 0, fail_nonretryable=True,
        )
        limited_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100,
        )
        self.service.coordinator.wait(limited_id, timeout=30)
        limited = self.service.project_detail(limited_id, self.user)
        limited_page = _project_page(limited, "fixture-csrf")
        self.assertEqual(limited["status"], "COMPLETED")
        self.assertNotIn("notice-warn", limited_page)
        self.assertNotIn("notice-warn", _project_page(ordinary, "fixture-csrf"))

    def test_cancellation_stops_after_committed_batch_and_preserves_it(self) -> None:
        allocation = SourceAllocation(
            "YOUTUBE", 50, config_snapshot={"supports_coordinator_topup": False},
        )
        project_id, _ = self.service.repository.create_project_with_plan(
            user=self.user, topic="Financial Freedom", target_market="India", depth=50,
            interpretation={"status": "PROCEED"}, allocations=[allocation],
            allocator_label="cancellation fixture",
        )
        coordinator = ResearchCoordinator(
            self.service.repository,
            {"YOUTUBE": StaticEvidenceAdapter("YOUTUBE", 50, cancel_after_batch=True)},
            MockSolFindingsProvider(),
        )
        coordinator.run(project_id)
        detail = self.service.project_detail(project_id, self.user)
        self.assertEqual(detail["status"], "CANCELLED")
        self.assertEqual(detail["jobs"][0]["status"], "CANCELLED")
        self.assertEqual(len(self.service.repository.all_evidence(project_id)), 10)
        # A cancelled run keeps its saved findings (owner product, c3e22d7), labelled as stopped; the progress view
        # still carries the cancelled state and its actions.
        page = _project_page(detail, "fixture-csrf")
        self.assertIn("Saved research available", page)          # no findings: saved conversations, stated plainly
        self.assertIn("Open Evidence", page)
        progress = _progress_view(detail, "fixture-csrf")
        self.assertIn("Research cancelled", progress)
        self.assertIn("Start again", progress)
        self.assertIn("Back to Your Research", progress)

    def test_synthesis_retry_is_persisted_safe_and_completed_run_is_noop(self) -> None:
        provider = FailOnceFindingsProvider()
        self.service.coordinator.findings_provider = provider
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        stopped = self.service.project_detail(project_id, self.user)
        synthesis = self.service.repository.latest_synthesis(project_id)
        self.assertEqual(stopped["status"], "RESUMABLE")
        self.assertEqual(synthesis["status"], "RESUMABLE")
        self.assertEqual(synthesis["attempt_count"], 1)
        self.assertFalse(synthesis["outcome_ambiguous"])

        self.service.resume(project_id, self.user)
        self.service.coordinator.wait(project_id, timeout=30)
        completed = self.service.project_detail(project_id, self.user)
        synthesis = self.service.repository.latest_synthesis(project_id)
        self.assertEqual(completed["status"], "COMPLETED")
        self.assertEqual(synthesis["status"], "COMPLETED")
        self.assertEqual(synthesis["attempt_count"], 2)
        self.assertEqual(provider.calls, 2)
        event_counts = Counter(row["event_type"] for row in completed["ledger"])
        self.assertEqual(event_counts["COMBINED_CORPUS_FROZEN"], 1)
        self.assertEqual(event_counts["FINDINGS_SAVED"], 1)
        before = (len(completed["ledger"]), len(completed["findings"]))
        self.service.coordinator.run(project_id)
        after = self.service.project_detail(project_id, self.user)
        self.assertEqual((len(after["ledger"]), len(after["findings"])), before)
        self.assertEqual(provider.calls, 2)

    def test_ambiguous_synthesis_outcome_is_not_automatically_repaid(self) -> None:
        provider = AmbiguousFindingsProvider()
        self.service.coordinator.findings_provider = provider
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        detail = self.service.project_detail(project_id, self.user)
        synthesis = self.service.repository.latest_synthesis(project_id)
        self.assertEqual(detail["status"], "FAILED")
        self.assertEqual(synthesis["status"], "FAILED")
        self.assertTrue(synthesis["outcome_ambiguous"])
        self.service.coordinator.resume_incomplete()
        self.service.coordinator.run(project_id)
        self.assertEqual(provider.calls, 1)

    def test_failed_and_completed_partial_project_states_are_distinct(self) -> None:
        def run_case(primary: bool):
            allocation = SourceAllocation(
                "X", 20, config_snapshot={"supports_coordinator_topup": False},
            )
            project_id, _ = self.service.repository.create_project_with_plan(
                user=self.user, topic="Financial Freedom", target_market="India", depth=20,
                interpretation={"status": "PROCEED"}, allocations=[allocation],
                allocator_label=f"state fixture {primary}",
            )
            ResearchCoordinator(
                self.service.repository, {"X": StaticEvidenceAdapter("X", 10, primary=primary)},
                MockSolFindingsProvider(),
            ).run(project_id)
            return self.service.project_detail(project_id, self.user)["status"]
        self.assertEqual(run_case(False), "FAILED")
        self.assertEqual(run_case(True), "COMPLETED_PARTIAL")

    def test_youtube_v3_frozen_coordinator_regression_is_exact(self) -> None:
        repository = self.service.repository
        allocation = SourceAllocation(
            "YOUTUBE", 1000, maximum_topup=0,
            config_snapshot={"phase_a_cap": 600},
            model_snapshot={"model": "gpt-5.6-sol", "mode": "frozen"},
            spend_snapshot={"actual_usd": 0},
        )
        project_id, jobs = repository.create_project_with_plan(
            user=self.user, topic="Financial Freedom", target_market="India", depth=1000,
            interpretation={"status": "PROCEED"}, allocations=[allocation], allocator_label="single-source regression",
        )
        adapter = FrozenYouTubeV3Adapter(FrozenYouTubeConfig(
            YT_ROOT / "comments.csv", YT_ROOT / "videos.csv",
            phase_a_cap=600, batch_size=25,
        ))
        job_id = jobs["YOUTUBE"]
        repository.start_job(job_id)
        result = adapter.run(
            project_id=project_id, job_id=job_id, assigned_depth=1000,
            repository=repository,
            progress=lambda stage, checkpoint, elapsed: repository.update_job_progress(
                job_id, stage_seq=stage, checkpoint=checkpoint, elapsed_seconds=elapsed,
            ),
        )
        self.assertEqual(result.actual_depth, 1000)
        actual = repository.all_evidence(project_id)
        with (YT_ROOT / "comments.csv").open(encoding="utf-8-sig", newline="") as handle:
            expected = list(csv.DictReader(handle))
        self.assertEqual(len(actual), len(expected))
        self.assertEqual(sum(row["classification"] == "PRIMARY" for row in actual), 232)
        self.assertEqual({row["evidence_id"] for row in actual}, {row["evidence_id"] for row in expected})
        self.assertEqual(
            {(row["origin_unit_id"], row["channel_id"]) for row in actual},
            {(row["video_id"], row["channel_id"]) for row in expected},
        )
        actual_counts = Counter(row["origin_unit_id"] for row in actual)
        expected_counts = Counter(row["video_id"] for row in expected)
        self.assertEqual(actual_counts, expected_counts)
        self.assertEqual(max(actual_counts.values()) / 1000, max(expected_counts.values()) / 1000)
        # A replay after a simulated restart inserts and classifies nothing twice.
        adapter.run(
            project_id=project_id, job_id=job_id, assigned_depth=1000,
            repository=repository, progress=lambda *_: None,
        )
        self.assertEqual(len(repository.all_evidence(project_id)), 1000)

    def test_x_balancing_pagination_market_and_incident_guards(self) -> None:
        posts = []
        for month in ("01", "06"):
            for concept in ("C1", "C2"):
                for surface in ("ORIGINAL", "REPLY", "QUOTE"):
                    post_id = f"{month}{concept[-1]}{surface[0]}"
                    references = ()
                    query_id = f"{concept}_{surface.casefold()}"
                    if surface == "REPLY":
                        references = (Reference("replied_to", f"root-{post_id}"),)
                    elif surface == "QUOTE":
                        references = (Reference("quoted", f"root-{post_id}"),)
                    posts.append(XPost(
                        post_id, f"India {concept} {surface} lived experience", f"2026-{month}-01T00:00:00Z",
                        post_id, contributor_id=f"author-{post_id}", references=references,
                        query_ids=(query_id,), concept_ids=(concept,),
                    ))
        selected = select_balanced(posts, target=len(posts), max_per_conversation=1)
        self.assertEqual({post.post_id for post in selected}, {post.post_id for post in posts})
        self.assertEqual({post.object_type for post in selected}, {"ORIGINAL", "REPLY", "QUOTE"})
        self.assertEqual({concept for post in selected for concept in post.concept_ids}, {"C1", "C2"})
        self.assertEqual({post.created_at[5:7] for post in selected}, {"01", "06"})

        pages = {
            "": SearchPage(posts[:2], {}, "next-1"),
            "next-1": SearchPage(posts[2:4], {}, "next-2"),
            "next-2": SearchPage(posts[4:6], {}, ""),
        }
        paged = collect_controlled_pages(lambda token: pages[token], maximum_pages=3, maximum_posts=6)
        self.assertEqual((len(paged.posts), paged.pages_read, paged.exhausted), (6, 3, True))

        india = XPost("i", "My CIBIL report still shows the paid loan", "", "i")
        weak = XPost("w", "I lost 2 lakh in a deal", "", "w")
        adjacent = XPost("p", "My family lives in Lahore Pakistan and uses rupees", "", "p")
        self.assertTrue(assess_india_market(india).eligible)
        self.assertFalse(assess_india_market(weak).eligible)
        self.assertFalse(assess_india_market(adjacent).eligible)
        first = incident_fingerprint("Acer return case", ["Job Sheet NDOA/2026/005629"])
        second = incident_fingerprint("EMI damage", ["Ticket 9412 and Job Sheet: NDOA/2026/005629"])
        self.assertEqual(first, second)

    def test_frozen_x_primary_audit_rejects_wrong_market_and_collapses_duplicates(self) -> None:
        result = audit_frozen_x_primary(X_ROOT / "primary_candidates.csv")
        self.assertEqual(result["model_primary_records"], 24)
        self.assertEqual(result["market_eligible_records"], 15)
        self.assertEqual(result["defensible_unique_india_incidents"], 13)
        self.assertIn("not a validated X yield", result["interpretation"])

    def test_combined_corpus_audit_reaches_one_provider_boundary(self) -> None:
        result = audit_stage1_combined_corpus(CONFIG)
        self.assertEqual(result["analyzed_evidence_by_platform"], {"YOUTUBE": 844, "X": 156})
        self.assertEqual(result["stored_primary_by_platform"], {"YOUTUBE": 190, "X": 15})
        self.assertEqual(result["canonical_synthesis_corpus_by_platform"], {"YOUTUBE": 190, "X": 13})
        self.assertEqual(result["x_incident_records_before_collapse"], 15)
        self.assertEqual(result["x_incident_groups_after_collapse"], 13)
        self.assertEqual(result["findings_provider_calls"], 1)
        self.assertEqual(result["platforms_received_by_findings_provider"], ["X", "YOUTUBE"])
        self.assertEqual(result["company_received_by_findings_provider"], DEMO_COMPANY)
        self.assertEqual(result["sector_received_by_findings_provider"], "Financial services")
        self.assertTrue(result["provider_visible_ids_exist_in_database"])
        self.assertEqual(result["external_provider_calls"], 0)
        self.assertEqual(result["provider_spend_usd"], 0.0)

    def test_x_only_recurrence_requires_contributors_but_mixed_source_does_not(self) -> None:
        def row(item: str, platform: str, origin: str, contributor: str, incident: str):
            return {
                "evidence_id": item, "verbatim_text": "experience", "platform": platform,
                "origin_unit_id": origin, "contributor_id": contributor, "incident_group": incident,
            }
        proposed = MockSolFindingsProvider().synthesize
        x_rows = [row("x1", "X", "c1", "", "i1"), row("x2", "X", "c2", "", "i2"), row("x3", "X", "c3", "", "i3")]
        candidate = [{"title": "t", "summary": "s", "tension": "", "evidence_ids": ["x1", "x2", "x3"]}]
        from audience_intelligence.app.domain import ProposedFinding
        self.assertEqual(validate_findings([ProposedFinding(**candidate[0])], x_rows), [])
        x_rows[0]["contributor_id"], x_rows[1]["contributor_id"] = "a1", "a2"
        self.assertEqual(len(validate_findings([ProposedFinding(**candidate[0])], x_rows)), 1)
        mixed = [x_rows[0], row("y1", "YOUTUBE", "v1", "", "i2"), row("y2", "YOUTUBE", "v2", "", "i3")]
        mixed_candidate = ProposedFinding("t", "s", "", ["x1", "y1", "y2"])
        self.assertEqual(len(validate_findings([mixed_candidate], mixed)), 1)

    def test_real_local_http_flow_signs_in_creates_and_reopens_project(self) -> None:
        from http.server import ThreadingHTTPServer
        try:
            server = ThreadingHTTPServer(
                ("127.0.0.1", 0),
                make_handler(self.service, WebConfig(secure_cookies=False, fixture_routes=True)),
            )
        except PermissionError:
            self.skipTest("sandbox blocks loopback socket binding; run this test outside the filesystem sandbox")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        try:
            connection.request("GET", "/internal/fixture-replay")
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 303)
            # Signed out, the page asked for rides along so sign-in returns to it (2026-09-16).
            self.assertEqual(response.getheader("Location"), "/login?next=/internal/fixture-replay")
            connection.request(
                "POST", "/login", urlencode({
                    "email": "admin@example.test", "password": "correct horse battery staple",
                }), {"Content-Type": "application/x-www-form-urlencoded"},
            )
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 303)
            # Sign-in lands on the library so an active run is visible at the top.
            self.assertEqual(response.getheader("Location"), "/research")
            cookie_headers = [value.split(";", 1)[0] for key, value in response.getheaders() if key.casefold() == "set-cookie"]
            cookie = "; ".join(cookie_headers)
            csrf = next(value.split("=", 1)[1] for value in cookie_headers if value.startswith("ai_csrf="))

            connection.request("GET", "/internal/fixture-replay", headers={"Cookie": cookie})
            response = connection.getresponse()
            internal_page = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn("Fixture replay", internal_page)

            body = urlencode({
                "csrf_token": csrf, "company_name": DEMO_COMPANY,
                "topic": "Financial Freedom", "target_market": "India", "depth": "100",
            })
            connection.request("POST", "/research/new", body, {
                "Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie,
            })
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 303)
            location = response.getheader("Location")
            project_id = location.rsplit("/", 1)[-1]
            self.service.coordinator.wait(project_id, timeout=30)
            connection.request("GET", location, headers={"Cookie": cookie})
            response = connection.getresponse()
            page = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn('<div class="card f-list"', page)
            self.assertIn(DEMO_COMPANY, page)
            self.assertIn("Original source", page)
            self.assertNotIn("correct horse battery staple", page)

            connection.request(
                "GET", f"/research/{project_id}/messaging-gap", headers={"Cookie": cookie},
            )
            response = connection.getresponse()
            empty_output = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn("Generate Messaging Gap", empty_output)
            self.assertNotIn("Your messaging gaps", empty_output)
            connection.request(
                "POST", f"/research/{project_id}/generate-messaging-gap",
                urlencode({
                    "csrf_token": csrf,
                    "message": "Build wealth and accelerate your journey to financial freedom.",
                    "where": "Homepage headline",
                    "website": "demofinancial.example",
                    "response": "Start a monthly plan",
                }),
                {"Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie},
            )
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 303)
            self.assertEqual(
                response.getheader("Location"), f"/research/{project_id}/messaging-gap",
            )
            connection.request(
                "GET", f"/research/{project_id}/messaging-gap", headers={"Cookie": cookie},
            )
            response = connection.getresponse()
            generated_output = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn("Your messaging gaps", generated_output)

            self.service.initialize_admin(
                "other-http@example.test", "Other", "another local test password", "Workspace B",
            )
            with self.service.database.transaction() as database_connection:
                database_connection.execute(
                    "UPDATE users SET role = 'MEMBER' WHERE email = ?",
                    ("other-http@example.test",),
                )
            other = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            other.request(
                "POST", "/login", urlencode({
                    "email": "other-http@example.test", "password": "another local test password",
                }), {"Content-Type": "application/x-www-form-urlencoded"},
            )
            other_response = other.getresponse()
            other_response.read()
            other_cookie = "; ".join(
                value.split(";", 1)[0] for key, value in other_response.getheaders()
                if key.casefold() == "set-cookie"
            )
            for isolated_path in (location, f"/api/research/{project_id}/progress"):
                other.request("GET", isolated_path, headers={"Cookie": other_cookie})
                isolated = other.getresponse()
                isolated.read()
                self.assertEqual(isolated.status, 404)
            other.request("GET", "/internal/fixture-replay", headers={"Cookie": other_cookie})
            forbidden = other.getresponse()
            forbidden.read()
            self.assertEqual(forbidden.status, 403)
            other.close()

            connection.request(
                "POST", "/logout", urlencode({"csrf_token": csrf}),
                {"Content-Type": "application/x-www-form-urlencoded", "Cookie": cookie},
            )
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 303)
            self.assertEqual(response.getheader("Location"), "/")
            connection.request("GET", "/", headers={"Cookie": cookie})
            response = connection.getresponse()
            signed_out_home = response.read().decode("utf-8")
            self.assertEqual(response.status, 200)
            self.assertIn('href="/login">Sign In</a>', signed_out_home)
            connection.request("GET", "/research", headers={"Cookie": cookie})
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 303)
            self.assertEqual(response.getheader("Location"), "/login?next=/research")
            connection.request(
                "POST", "/login", urlencode({
                    "email": "admin@example.test", "password": "correct horse battery staple",
                }), {"Content-Type": "application/x-www-form-urlencoded"},
            )
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 303)
            # Sign-in lands on the library so an active run is visible at the top.
            self.assertEqual(response.getheader("Location"), "/research")
        finally:
            connection.close()
            server.shutdown()
            server.server_close()

    def test_customer_form_contract_is_editable_and_contains_only_product_depths(self) -> None:
        page = _new_research_page("csrf")
        primary_names = re.findall(r'<(?:input|select)[^>]+name="([^"]+)"', page)
        self.assertEqual(
            list(dict.fromkeys(name for name in primary_names if name != "csrf_token")),
            ["company_name", "topic", "target_market", "depth"],
        )
        for name in ("company_name", "topic", "target_market"):
            element = re.search(rf'<input[^>]+name="{name}"[^>]*>', page).group(0)
            self.assertNotIn("readonly", element)
        self.assertEqual(
            re.findall(r'<input type="radio" name="depth" value="(\d+)"', page),
            ["1000", "2000", "3000"],
        )
        self.assertNotIn('value="100"', page)
        self.assertIn("<legend>Research Depth</legend>", page)
        self.assertIn(">Start Audience Research</button>", page)
        self.assertGreaterEqual(page.count('href="/research/new"'), 2)
        for prohibited in (
            "Frozen Stage 1 Demonstration", "Replay the validated product spine",
            "Start Frozen Replay", "Frozen demonstration sources", "fixture allocation",
            "source allocation", "validated product spine",
        ):
            self.assertNotIn(prohibited.casefold(), page.casefold())
        self.assertNotIn("/internal/fixture-replay", page)

    def test_library_has_manage_projects_action_and_required_project_metadata(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100, start=False,
        )
        page = _library_page(
            self.service.repository.projects(str(self.user["workspace_id"])),
            self.user, "csrf",
        )
        self.assertEqual(page.count("Manage projects"), 1)
        self.assertIn("data-project-manager", page)
        self.assertIn("data-manage-bar hidden", page)
        self.assertIn("data-delete-selected disabled", page)
        self.assertIn("data-cancel-manage", page)
        self.assertIn("data-select-all", page)
        self.assertEqual(page.count('href="/research/new"'), 3)  # brand + desktop/mobile nav
        self.assertIn(DEMO_COMPANY, page)
        self.assertIn("Region", page)
        self.assertIn("Requested", page)
        self.assertIn("Analyzed", page)
        self.assertIn(f'/research/{project_id}', page)
        empty = _library_page([], self.user, "csrf")
        self.assertGreaterEqual(empty.count('href="/research/new"'), 3)

    def test_internal_fixture_replay_is_test_only_and_absent_from_normal_mode(self) -> None:
        internal = _internal_fixture_page("csrf")
        self.assertIn("Fixture replay", internal)
        self.assertIn('value="100"', internal)
        self.assertNotIn("/internal/fixture-replay", _new_research_page("csrf"))
        self.assertNotIn("/internal/fixture-replay", _library_page([], self.user, "csrf"))
        from http.server import ThreadingHTTPServer
        try:
            server = ThreadingHTTPServer(
                ("127.0.0.1", 0), make_handler(self.service, WebConfig(False))
            )
        except PermissionError:
            self.skipTest("sandbox blocks loopback socket binding")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        try:
            connection.request("GET", "/internal/fixture-replay")
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 404)
        finally:
            connection.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_depth_2000_and_3000_exhaust_saved_data_without_duplication(self) -> None:
        for requested in (2000, 3000):
            project_id = self.service.create_research(
                self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
                target_market="India", depth=requested,
            )
            self.service.coordinator.wait(project_id, timeout=40)
            detail = self.service.project_detail(project_id, self.user)
            rows = self.service.repository.all_evidence(project_id)
            self.assertEqual(detail["requested_depth"], requested)
            self.assertEqual(detail["conversations_analyzed"], len(rows))
            self.assertLess(len(rows), requested)
            self.assertEqual(len(rows), len({row["evidence_id"] for row in rows}))
            self.assertEqual(detail["status"], "COMPLETED_PARTIAL")
            page = _project_page(detail, "csrf")
            self.assertIn("Partial research available", page)
            self.assertIn(f"target of {requested:,}", page)

    def test_demo_outputs_persist_reopen_and_remain_grounded_and_isolated(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        detail = self.service.project_detail(project_id, self.user)
        self.assertEqual(
            {key: len(value) for key, value in detail["outputs"].items()},
            {"LANGUAGE_GAP": 0, "HOOK": 0, "MARKETING_BRIEF": 0},
        )
        self.assertIn("Generate Messaging Gap", _language_gap(detail))
        self.assertIn("Generate Hooks", _hooks(detail))
        self.assertIn("Generate Marketing Brief", _marketing_brief(detail))

        self.service.generate_demo_output(project_id, self.user, "LANGUAGE_GAP")
        first = self.service.project_detail(project_id, self.user)
        self.assertEqual(
            {key: len(value) for key, value in first["outputs"].items()},
            {"LANGUAGE_GAP": 3, "HOOK": 0, "MARKETING_BRIEF": 0},
        )
        self.service.generate_demo_output(project_id, self.user, "HOOK")
        self.service.generate_demo_output(project_id, self.user, "MARKETING_BRIEF")
        detail = self.service.project_detail(project_id, self.user)
        outputs = detail["outputs"]
        self.assertEqual(
            {key: len(value) for key, value in outputs.items()},
            {"LANGUAGE_GAP": 3, "HOOK": 4, "MARKETING_BRIEF": 8},
        )
        for items in outputs.values():
            for item in items:
                self.assertEqual(item["provider"], "fixture")
                self.assertTrue(item["fixture_version"])
                self.assertTrue(item["findings"])
                self.assertTrue(item["evidence"])

        with self.service.database.connect() as connection:
            output_count = connection.execute(
                "SELECT COUNT(*) FROM demo_outputs WHERE project_id = ?", (project_id,),
            ).fetchone()[0]
            finding_links = connection.execute(
                "SELECT COUNT(*) FROM demo_output_findings dof JOIN demo_outputs o ON o.id=dof.output_id "
                "WHERE o.project_id = ?", (project_id,),
            ).fetchone()[0]
            evidence_links = connection.execute(
                "SELECT COUNT(*) FROM demo_output_evidence doe JOIN demo_outputs o ON o.id=doe.output_id "
                "WHERE o.project_id = ?", (project_id,),
            ).fetchone()[0]
        self.assertEqual(output_count, 15)
        self.assertGreater(finding_links, 0)
        self.assertGreater(evidence_links, 0)

        restarted = ResearchService.from_config(CONFIG, self.db_path)
        reopened = restarted.project_detail(project_id, self.user)
        self.assertEqual(
            [item["id"] for item in reopened["outputs"]["HOOK"]],
            [item["id"] for item in outputs["HOOK"]],
        )
        self.assertIn("What companies often say", _language_gap(reopened))
        self.assertIn("Copy", _hooks(reopened))
        self.assertIn("Suggested next actions", _marketing_brief(reopened))
        self.assertIn("Original source", _project_page(reopened, "csrf", section="evidence"))

        ledger_before = len(reopened["ledger"])
        restarted.generate_demo_output(project_id, self.user, "HOOK")
        self.assertEqual(len(restarted.project_detail(project_id, self.user)["ledger"]), ledger_before)

        restarted.initialize_admin(
            "output-isolation@example.test", "Other", "another correct horse battery",
            "Workspace B",
        )
        other = restarted.repository.user_by_email("output-isolation@example.test")
        self.assertIsNone(restarted.project_detail(project_id, other))
        self.assertEqual(
            restarted.repository.demo_outputs(project_id, str(other["workspace_id"])),
            {"LANGUAGE_GAP": [], "HOOK": [], "MARKETING_BRIEF": []},
        )

    def test_hooks_quantity_controls_render_both_values_and_dynamic_contract(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        detail = self.service.project_detail(project_id, self.user)
        page = _hooks(detail, "csrf", query={"state": ["input"]})
        self.assertIn('data-hook-count-option="5"', page)
        self.assertIn('data-hook-count-option="10"', page)
        self.assertIn('aria-checked="false"', page)
        self.assertIn('aria-checked="true"', page)
        self.assertIn('value="5"', page)
        self.assertIn('value="10"', page)
        self.assertIn('data-hook-estimate', page)
        self.assertIn('data-hook-submit', page)
        script = (ROOT / "src" / "audience_intelligence" / "app" / "static" /
                  "message-found" / "workspace.js").read_text(encoding="utf-8")
        self.assertIn("syncHookCount", script)
        self.assertIn("Generate ' + count + ' Hooks", script)

    def test_hooks_selected_finding_count_grounding_and_regeneration_persist(self) -> None:
        self.service.coordinator.approved_demo_stage_seconds = 0
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, approved_demo=True,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        original_project_id = project_id
        fixture = json.loads(
            (ROOT / "config" / "message_found_approved_demo.json").read_text(encoding="utf-8")
        )
        for source, count in ((1, 5), (7, 5), (7, 10), (10, 10)):
            self.service.generate_demo_output(
                project_id, self.user, "HOOK",
                submission={
                    "source": f"{source:02d}", "count": str(count),
                    "include": "", "avoid": "",
                },
            )
            restarted = ResearchService.from_config(CONFIG, self.db_path)
            reopened = restarted.project_detail(project_id, self.user)
            self.assertEqual(reopened["id"], original_project_id)
            custom = [
                row for row in reopened["outputs"]["HOOK"]
                if row.get("content", {}).get("hooks")
            ][-1]
            content = custom["content"]
            finding = reopened["findings"][source - 1]
            credits = 6 if count == 5 else 12
            self.assertEqual(content["source_finding_id"], finding["id"])
            self.assertEqual(content["source_finding_ordinal"], source)
            self.assertEqual(content["source_finding_title"], finding["title"].rstrip("."))
            self.assertEqual(content["count"], count)
            self.assertEqual(content["credits"], credits)
            self.assertEqual(len(content["hooks"]), count)
            self.assertEqual(
                [row["t"] for row in content["hooks"]],
                [row["t"] for row in fixture["hook_sets"][f"{source:02d}"][:count]],
            )
            self.assertTrue(all(row["src"] == f"Finding {source:02d}" for row in content["hooks"]))
            self.assertEqual([row["ordinal"] for row in custom["findings"]], [source])
            self.assertTrue(custom["evidence"])

            page = _hooks(reopened, "csrf")
            self.assertIn(f"Source: Finding {source:02d}", page)
            self.assertIn(f"{count} hooks", page)
            self.assertIn(f"{credits} credits used", page)
            self.assertIn(f"Generate new version · {credits} credits", page)
            self.assertIn(f"evidence?finding=Finding+{source:02d}", page)
            self.assertEqual(page.count(f'data-source-finding="{source:02d}"'), count)

            regenerate = _hooks(reopened, "csrf", query={"state": ["input"]})
            self.assertIn(f'<option value="{source:02d}" selected>', regenerate)
            self.assertIn(f'name="count" value="{count}"', regenerate)
            self.assertIn(f"Generate {count} Hooks · {credits} credits", regenerate)
            self.service = restarted

    def test_approved_demo_worker_persists_all_six_stages_and_completes_cleanly(self) -> None:
        self.service.coordinator.approved_demo_stage_seconds = 0
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, approved_demo=True,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        detail = self.service.project_detail(project_id, self.user)
        self.assertEqual(detail["status"], "COMPLETED")
        self.assertEqual(detail["conversations_analyzed"], 1000)
        self.assertEqual(len(detail["findings"]), 10)
        self.assertEqual(len(detail["evidence"]), 67)
        self.assertTrue(all(job["status"] == "COMPLETED" for job in detail["jobs"]))
        self.assertTrue(all(not job["exhaustion_reason"] for job in detail["jobs"]))
        self.assertTrue(all(not job["terminal_error"] for job in detail["jobs"]))
        milestones = [
            json.loads(row["payload_json"])
            for row in detail["ledger"] if row["event_type"] == "DEMO_STAGE_PROGRESS"
        ]
        self.assertEqual(len(milestones), 17)
        self.assertEqual(sorted(set(row["stage"] for row in milestones)), [1, 2, 3, 4, 5, 6])
        counts = [row["analyzed"] for row in milestones]
        self.assertEqual(counts, sorted(counts))
        self.assertEqual(counts[-1], 1000)
        self.assertGreater(len(set(counts)), 10)
        page = _project_page(detail, "csrf")
        self.assertIn("10 audience insights", page)   # heading copy since 2026-09-15
        self.assertNotIn("Coverage is limited", page)
        self.assertIn("My Amazon Pay Later account", page)
        self.assertNotIn("https://t.co/", page)

    def test_approved_demo_timing_schedule_is_36_seconds_and_is_fixture_only(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, start=False, approved_demo=True,
        )
        with mock.patch("audience_intelligence.app.coordinator.time.sleep") as sleeper:
            self.service.coordinator._run_approved_demo(project_id)
        delays = [float(call.args[0]) for call in sleeper.call_args_list]
        self.assertAlmostEqual(sum(delays), 36.0, places=6)
        detail = self.service.project_detail(project_id, self.user)
        stages = [
            json.loads(row["payload_json"])["stage"]
            for row in detail["ledger"] if row["event_type"] == "DEMO_STAGE_PROGRESS"
        ]
        self.assertEqual(stages, sorted(stages))
        self.assertEqual(sorted(set(stages)), [1, 2, 3, 4, 5, 6])
        self.assertEqual(detail["status"], "COMPLETED")

        standard_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100, start=False,
        )
        standard = self.service.repository.project(standard_id)
        self.assertFalse(self.service.coordinator._is_approved_demo(standard))

    def test_progress_polling_updates_header_and_large_count_from_one_payload(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, start=False, approved_demo=True,
        )
        detail = self.service.project_detail(project_id, self.user)
        page = _project_page(detail, "csrf")
        payload = _progress_payload(detail)
        self.assertIn("data-progress-header-analyzed", page)
        self.assertIn("data-progress-analyzed", page)
        self.assertEqual(payload["analyzed"], 0)
        self.assertEqual(payload["now_message"], "Reading your topic and planning where to look")
        script = (ROOT / "src" / "audience_intelligence" / "app" / "static" /
                  "message-found" / "workspace.js").read_text(encoding="utf-8")
        self.assertIn("cache: 'no-store'", script)
        self.assertIn("headerAnalyzed.textContent = formatted", script)
        self.assertIn("analyzedNode.textContent = formatted", script)
        self.assertIn("requestAnimationFrame", script)
        self.assertIn("prefers-reduced-motion", script)

    def test_approved_demo_resume_continues_after_persisted_stage_without_duplication(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, start=False, approved_demo=True,
        )
        self.service.repository.update_approved_demo_progress(
            project_id, stage=3, analyzed=180,
            now_message="Reading audience conversations in detail",
        )
        restarted = ResearchService.from_config(CONFIG, self.db_path)
        restarted.coordinator.approved_demo_stage_seconds = 0
        self.assertEqual(restarted.coordinator.resume_incomplete(), [project_id])
        restarted.coordinator.wait(project_id, timeout=30)
        detail = restarted.project_detail(project_id, self.user)
        milestones = [
            json.loads(row["payload_json"])["stage"]
            for row in detail["ledger"] if row["event_type"] == "DEMO_STAGE_PROGRESS"
        ]
        self.assertEqual(milestones[0], 3)
        self.assertEqual(sorted(set(milestones)), [3, 4, 5, 6])
        self.assertEqual(detail["status"], "COMPLETED")
        self.assertEqual(detail["conversations_analyzed"], 1000)
        self.assertEqual(len(detail["findings"]), 10)

    def test_messaging_gap_dynamic_contract_and_exact_submitted_output_persist(self) -> None:
        self.service.coordinator.approved_demo_stage_seconds = 0
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, approved_demo=True,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        detail = self.service.project_detail(project_id, self.user)
        page = _language_gap(detail, "csrf", query={"state": ["input"]})
        for marker in ("data-gap-form", "data-gap-add", "data-gap-remove", "data-gap-count"):
            self.assertIn(marker, page)
        first = "Monthly repayments consume the salary before I can choose."
        second = "Build a calmer future without pretending surplus is easy."
        self.service.generate_demo_output(
            project_id, self.user, "LANGUAGE_GAP",
            submission={
                "messages": [
                    {"text": first, "where": "Homepage"},
                    {"text": second, "where": "Paid social"},
                ],
                "website": "demofinancial.example", "response": "Start a monthly plan",
            },
        )
        restarted = ResearchService.from_config(CONFIG, self.db_path)
        reopened = restarted.project_detail(project_id, self.user)
        outputs = reopened["outputs"]["LANGUAGE_GAP"]
        self.assertEqual(len(outputs), 1)
        self.assertEqual(outputs[0]["content"]["version"], 1)
        self.assertEqual(
            [item["text"] for item in outputs[0]["content"]["messages"]],
            [first, second],
        )
        output_page = _language_gap(reopened, "csrf")
        self.assertIn(first, output_page)
        self.assertIn(second, output_page)
        self.assertIn("2 messages compared against 10 findings", output_page)
        self.assertIn("16 credits used", output_page)

    def test_all_customer_demo_depths_complete_exactly_without_limited_warning(self) -> None:
        self.service.coordinator.approved_demo_stage_seconds = 0
        for requested in (1000, 2000, 3000):
            project_id = self.service.create_research(
                self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
                target_market="India", depth=requested, approved_demo=True,
            )
            self.service.coordinator.wait(project_id, timeout=30)
            detail = self.service.project_detail(project_id, self.user)
            self.assertEqual(detail["status"], "COMPLETED")
            self.assertEqual(detail["requested_depth"], requested)
            self.assertEqual(detail["conversations_analyzed"], requested)
            self.assertEqual(len(detail["findings"]), 10)
            page = _project_page(detail, "csrf")
            self.assertNotIn("notice-warn", page)
            self.assertNotIn("Available conversations exhausted", page)
            self.assertNotIn("https://t.co/", page)

    def test_depth_control_and_scoped_layout_contracts_are_wired_to_native_values(self) -> None:
        page = _new_research_page("csrf")
        markup = page.split("<script>", 1)[0]
        self.assertEqual(markup.count("data-depth-card"), 3)
        self.assertEqual(markup.count('aria-checked="true"'), 1)
        self.assertEqual(markup.count("data-depth-input"), 3)
        self.assertIn("data-depth-summary", page)
        script = (ROOT / "src" / "audience_intelligence" / "app" / "static" /
                  "message-found" / "workspace.js").read_text(encoding="utf-8")
        for key in ("ArrowRight", "ArrowDown", "ArrowLeft", "ArrowUp", "Enter"):
            self.assertIn(key, script)
        self.assertIn("input.checked = selected", script)
        self.assertIn("item.setAttribute('aria-checked'", script)
        self.assertIn("depthDetails[selectedInput.value]", script)
        css = (ROOT / "src" / "audience_intelligence" / "app" / "static" /
               "message-found" / "workspace.css").read_text(encoding="utf-8")
        self.assertIn(".request-shell", css)
        self.assertIn(".progress-card", css)
        self.assertIn(".brief-input-shell", css)
        self.assertNotIn("transform:scale", css.replace(" ", "").casefold())
        self.assertNotIn("zoom:", css.casefold())

    def test_progress_state_rendering_uses_the_stable_in_card_status_panel(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, start=False, approved_demo=True,
        )
        base = self.service.project_detail(project_id, self.user)

        running = deepcopy(base)
        running["status"] = "RUNNING"
        kind, message = _progress_state(running)
        self.assertEqual(kind, "running")
        # Before the first confirmed admission the box warms up; the approved
        # "grab a coffee" copy takes over from the first admission onwards.
        self.assertIn("Warming up the engine", message)
        admitted = deepcopy(running)
        admitted["conversations_analyzed"] = 1
        self.assertIn("This takes a little while", _progress_state(admitted)[1])
        running_page = _project_page(running, "csrf")
        self.assertIn("status-running", running_page)
        self.assertIn("Cancel research", running_page)

        slowdown = deepcopy(running)
        slowdown["jobs"][0]["terminal_error"] = "HTTP 503 overload; retry scheduled"
        kind, message = _progress_state(slowdown)
        self.assertEqual(kind, "slowdown")
        # V1 never retries a paid provider automatically, so the copy must not promise it.
        self.assertEqual(
            message, "A source is taking longer than expected. Research is still running.",
        )
        self.assertNotIn("retrying automatically", message)
        slowdown_page = _project_page(slowdown, "csrf")
        self.assertIn("status-slowdown", slowdown_page)
        self.assertLess(slowdown_page.index("data-progress-status"), slowdown_page.index("Cancel research"))

        interrupted = deepcopy(base)
        interrupted.update({"status": "RESUMABLE", "current_stage": 4,
                            "conversations_analyzed": 360, "eta_seconds": None})
        interrupted["synthesis"] = None
        interrupted_page = _progress_view(interrupted, "csrf")   # the project page routes by saved records now
        self.assertIn("Saved research available", _project_page(interrupted, "csrf"))
        self.assertIn("Research was interrupted", interrupted_page)
        self.assertIn("Resume/Retry", interrupted_page)
        self.assertIn("Back to Your Research", interrupted_page)
        self.assertIn('data-progress-analyzed>360<', interrupted_page)
        self.assertIn('data-progress-stage="4"', interrupted_page)

        analysis = deepcopy(interrupted)
        analysis["synthesis"] = {"status": "RESUMABLE"}
        analysis_page = _progress_view(analysis, "csrf")
        self.assertIn("Conversation collection is complete, but analysis could not finish.", analysis_page)
        self.assertIn("Retry analysis", analysis_page)

        cancelled = deepcopy(interrupted)
        cancelled["status"] = "CANCELLED"
        cancelled_page = _progress_view(cancelled, "csrf")
        self.assertIn("Research cancelled", cancelled_page)
        self.assertIn("Start again", cancelled_page)
        self.assertNotIn("Cancel research", cancelled_page)

        failed = deepcopy(interrupted)
        failed["status"] = "FAILED"
        failed_page = _progress_view(failed, "csrf")
        # Terminal copy comes from the recovery reasons now; the panel still explains and offers the retry action.
        self.assertIn("Research could not finish", failed_page)
        self.assertIn(">Retry<", failed_page)
        self.assertNotIn('<div class="card f-list"', failed_page)

        script = (ROOT / "src" / "audience_intelligence" / "app" / "static" /
                  "message-found" / "workspace.js").read_text(encoding="utf-8")
        self.assertIn(
            "Connection lost. Research may still be running. We’ll reconnect automatically.", script,
        )
        self.assertIn("window.addEventListener('online'", script)
        self.assertIn("window.addEventListener('offline'", script)
        self.assertIn("Cancel this research? Your confirmed progress will remain saved.", script)

    def test_limited_warning_is_exclusive_to_quality_passed_exhausted_partial(self) -> None:
        self.service.coordinator.approved_demo_stage_seconds = 0
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, approved_demo=True,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        completed = self.service.project_detail(project_id, self.user)
        self.assertEqual(_state_notice(completed), "")

        limited = deepcopy(completed)
        limited.update({"status": "COMPLETED_PARTIAL", "conversations_analyzed": 720})
        for job in limited["jobs"]:
            job["status"] = "EXHAUSTED_PARTIAL"
            job["exhaustion_reason"] = "all reasonable saved discovery routes exhausted"
        notice = _state_notice(limited)
        self.assertIn("notice-warn", notice)
        self.assertIn("720", notice)
        self.assertIn("target of 1,000", notice)
        self.assertLess(_project_page(limited, "csrf").index("notice-warn"),
                        _project_page(limited, "csrf").index('<div class="card f-list"'))

        not_exhausted = deepcopy(limited)
        for job in not_exhausted["jobs"]:
            job["status"] = "COMPLETED"
            job["exhaustion_reason"] = ""
        self.assertEqual(_state_notice(not_exhausted), "")
        completed_limited = deepcopy(completed)
        completed_limited["status"] = "COMPLETED_LIMITED"
        self.assertEqual(_state_notice(completed_limited), "")

    def test_soft_delete_is_workspace_scoped_recoverable_and_preserves_children(self) -> None:
        self.service.coordinator.approved_demo_stage_seconds = 0
        first = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, approved_demo=True,
        )
        self.service.coordinator.wait(first, timeout=30)
        second = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=2000, approved_demo=True,
        )
        self.service.coordinator.wait(second, timeout=30)
        tables = ("source_jobs", "sources", "evidence", "findings", "demo_outputs")
        with self.service.database.connect() as connection:
            child_counts = {
                table: connection.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE project_id = ?", (first,),
                ).fetchone()[0] for table in tables
            }
        self.assertEqual(self.service.delete_projects([first, first], self.user), 1)
        visible = {row["id"] for row in self.service.repository.projects(str(self.user["workspace_id"]))}
        self.assertNotIn(first, visible)
        self.assertIn(second, visible)
        self.assertIsNone(self.service.project_detail(first, self.user))
        with self.service.database.connect() as connection:
            deleted = connection.execute(
                "SELECT deleted_at FROM research_projects WHERE id = ?", (first,),
            ).fetchone()
            self.assertTrue(deleted["deleted_at"])
            for table, before in child_counts.items():
                after = connection.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE project_id = ?", (first,),
                ).fetchone()[0]
                self.assertEqual(after, before)
        self.assertEqual(self.service.repository.soft_delete_projects("wrong-workspace", [second]), 0)
        self.assertIsNotNone(self.service.project_detail(second, self.user))

    def test_messaging_gap_and_marketing_brief_scoped_layout_contracts(self) -> None:
        self.service.coordinator.approved_demo_stage_seconds = 0
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=1000, approved_demo=True,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        detail = self.service.project_detail(project_id, self.user)
        gap = _language_gap(detail, "csrf", query={"state": ["input"]})
        self.assertIn("gap-input-grid", gap)
        self.assertLess(gap.index("data-gap-messages"), gap.index("gap-input-side"))
        self.assertLess(gap.index("data-gap-add"), gap.index("gap-input-side"))
        self.assertIn("data-gap-add>Add another brand message</button></div></div>"
                      '<div class="form-side gap-input-side">', gap)
        # 2026-09-17: brand messages allow 250 characters; no maxlength, so a longer paste is refused, never cut.
        self.assertIn('data-gap-max="250"', gap)
        self.assertNotIn('name="message" maxlength', gap)
        brief = _marketing_brief(detail, "csrf", query={"state": ["input"]})
        self.assertIn("brief-input-shell", brief)
        self.assertIn("brief-input-grid", brief)
        css = (ROOT / "src" / "audience_intelligence" / "app" / "static" /
               "message-found" / "workspace.css").read_text(encoding="utf-8")
        self.assertIn(".gap-input-grid{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}", css)
        self.assertIn("@container app (max-width:900px)", css)
        self.assertIn(".gap-input-side{position:static", css)

    def test_normal_library_contains_no_visible_or_addressable_failure_controls(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100, start=False,
        )
        page = _library_page(
            self.service.repository.projects(str(self.user["workspace_id"])), self.user, "csrf",
        )
        for prohibited in ("Trigger failure", "Simulate offline", "Test slowdown", "failure_state="):
            self.assertNotIn(prohibited, page)
        self.assertIn(project_id, page)

    def test_usage_range_control_has_all_series_and_session_persistence(self) -> None:
        summary = self.service.repository.workspace_summary(str(self.user["workspace_id"]))
        page = _account_page(self.user, summary or {}, "csrf", section="usage")
        for value in ("daily", "weekly", "monthly"):
            self.assertIn(f'data-range="{value}"', page)
        script = (ROOT / "src" / "audience_intelligence" / "app" / "static" /
                  "message-found" / "workspace.js").read_text(encoding="utf-8")
        self.assertIn("message-found-usage-range", script)
        self.assertIn("renderUsage", script)
        self.assertIn("usageSeries[range]", script)

    def test_message_found_pages_self_host_instrument_sans_without_google_runtime(self) -> None:
        home = _public_page(False)
        login = _login_page("Fixture error")
        for page in (home, login):
            self.assertIn('/static/fonts/instrument-sans.css', page)
            self.assertNotIn('fonts.googleapis.com', page)
            self.assertNotIn('fonts.gstatic.com', page)
        self.assertIn('href="/login">Sign In</a>', home)
        self.assertIn('role="alert"', login)
        font_root = ROOT / "src" / "audience_intelligence" / "app" / "static" / "fonts"
        for name in (
            "instrument-sans-latin-ext-wght-400-700.woff2",
            "instrument-sans-latin-wght-400-700.woff2",
        ):
            self.assertEqual((font_root / name).read_bytes()[:4], b"wOF2")
        css = (font_root / "instrument-sans.css").read_text(encoding="utf-8")
        self.assertIn("font-weight: 400 700", css)
        self.assertEqual(css.count("unicode-range:"), 2)

    def test_approved_workspace_shell_account_usage_and_exports_use_persisted_data(self) -> None:
        project_id = self.service.create_research(
            self.user, company_name=DEMO_COMPANY, topic="Financial Freedom",
            target_market="India", depth=100,
        )
        self.service.coordinator.wait(project_id, timeout=30)
        detail = self.service.project_detail(project_id, self.user)
        summary = self.service.repository.workspace_summary(str(self.user["workspace_id"]))
        self.assertIsNotNone(summary)
        shell = _project_page(detail, "csrf", section="evidence")
        self.assertIn('/static/message-found/workspace.css', shell)
        self.assertIn('Account / Settings', shell)
        self.assertIn('All analysed conversations · 100', shell)
        profile = _account_page(self.user, summary or {}, "csrf")
        usage = _account_page(self.user, summary or {}, "csrf", section="usage")
        self.assertIn("Workspace A", profile)
        self.assertIn("admin@example.test", profile)
        self.assertIn("Conversations analysed", usage)
        self.assertIn("No payment provider is connected", usage)
        all_csv = list(csv.DictReader(io.StringIO(_evidence_csv(detail, "all"))))
        used_csv = list(csv.DictReader(io.StringIO(_evidence_csv(detail, "used"))))
        self.assertEqual(len(all_csv), 100)
        self.assertGreater(len(used_csv), 0)
        self.assertLessEqual(len(used_csv), len(all_csv))
        self.assertEqual(
            len({row["evidence_id"] for row in all_csv}), len(all_csv),
        )

    def test_copy_contract_and_final_early_access_modal_are_locally_wired(self) -> None:
        home = _public_page(False)
        script = (
            ROOT / "src" / "audience_intelligence" / "app" / "static" /
            "message-found" / "workspace.js"
        ).read_text(encoding="utf-8")
        self.assertIn('data-mf-form', home)
        self.assertIn("fetch('/leads'", home)
        self.assertIn("data-copy-target", _marketing_brief({
            "id": "prj_abc", "topic": "Topic", "company_name": "Company",
            "target_market": "India", "requested_depth": 1,
            "conversations_analyzed": 1, "status": "COMPLETED",
            "outputs": {"MARKETING_BRIEF": [{
                "content": {"section": "Direction", "body": "Body"},
                "findings": [], "evidence": [],
            }]},
        }))
        self.assertIn("1800", script)
        self.assertIn("Copy failed", script)
        self.assertNotIn("fonts.googleapis.com", home)

    def test_ambiguous_topic_stops_before_job_creation(self) -> None:
        with self.assertRaises(ClarificationRequired):
            self.service.create_research(
                self.user, company_name=DEMO_COMPANY, topic="claims",
                target_market="India", depth=100, start=False,
            )
        self.assertEqual(self.service.repository.projects(str(self.user["workspace_id"])), [])

    def test_incompatible_frozen_fixture_identity_is_rejected_before_persistence(self) -> None:
        before = self.service.repository.projects(str(self.user["workspace_id"]))
        with self.assertRaisesRegex(ValueError, "preview currently contains saved evidence only"):
            self.service.create_research(
                self.user, company_name=DEMO_COMPANY,
                topic="Weight Loss", target_market="United Kingdom",
                depth=100, start=False,
            )
        self.assertEqual(self.service.repository.projects(str(self.user["workspace_id"])), before)
        with self.service.database.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM source_jobs").fetchone()[0], 0)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM evidence").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
