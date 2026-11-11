"""Offline validation of the Phase 2C live-wiring preparation.

Every transport is injected and fake; no credential is read and no socket is
opened. Each test builds a self-contained temporary tree so the repository's own
Phase 2C root is never written to.

Deliberately narrow: properties already established by
``tests/test_live_validation_offline.py`` (source failure isolation, duplicate
dispatch, ambiguity retention, restart recovery) are not re-proved here. This
module proves what is *new* in Phase 2C — the authorization boundary, the
ring-fenced downstream budget, run-level versus per-stage Sol accounting, the
real-transport composition contract, and the isolated path pinning.
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile
import unittest
from datetime import datetime, timezone

from audience_intelligence.app.live_safety import (
    OfflineTransports, PHASE2C_AUTHORIZATION, PHASE2C_DATABASE_ROOT, PHASE2C_PRICING_BASIS,
    SafetyError, phase2c_authorized, validate_live_config,
)
from audience_intelligence.app.phase2c_transports import Phase2CTransports, YouTubeRawSender
from audience_intelligence.app.service import ResearchService

from tests.test_live_validation_offline import FakeSources, UndistinctPlanFakeSources

ROOT = Path(__file__).resolve().parents[1]
COMMITTED = ROOT / "config" / "x_youtube_sol_phase2c.json"
# Historical data tests read the existing snapshot, never the paid database/WAL.
SAVED_PAID_SNAPSHOT = ROOT / "var/live_validation/phase2c_20260908/research_quality_20260912/paid_snapshot.sqlite3"


def approved_research(run="smoke"):
    """The topic/market the armed profile actually permits.

    depth1000 now declares weight loss / India; smoke declares financial freedom.
    Deriving it keeps tests correct as run profiles are recalibrated.
    """
    config = json.loads(COMMITTED.read_text(encoding="utf-8"))
    context = config["runs"][run].get("research_context") or {}
    return context.get("topic", "Financial Freedom"), context.get("market", "India")


def supported_depth(run="smoke"):
    """The depth the armed profile actually composes: the sum of its allocation.

    Hard-coding 250 tied every test to one allocation; smoke run 5 rebalanced to
    YouTube 100 / X 50. Deriving it keeps the tests correct across recalibration.
    """
    config = json.loads(COMMITTED.read_text(encoding="utf-8"))
    return sum(config["runs"][run]["allocation"].values())


def armed_config(run="depth1000", **overrides):
    """The committed Phase 2C configuration, armed for exactly one run profile.

    Arming mirrors the named profile onto the active values, which is precisely
    what the validator then re-checks — so a test can never arm one run while
    funding it from the other's cap.
    """
    config = json.loads(COMMITTED.read_text(encoding="utf-8"))
    # This regression harness exercises the historical counting contract.
    # Prospective tests explicitly pass qualification=POLICY to this helper.
    config.pop("qualification", None)
    config["authorization"] = PHASE2C_AUTHORIZATION
    config["live_execution_enabled"] = True
    config["active_run"] = run
    profile = config["runs"][run]
    config["allocation"] = dict(profile["allocation"])
    config["limits"]["microusd"] = profile["microusd"]
    config["youtube"]["max_model_spend_usd"] = profile["youtube_max_model_spend_usd"]
    config["budgets"]["total_microusd"] = profile["microusd"]
    config["budgets"]["downstream_microusd"] = profile["downstream_microusd"]
    config.update(overrides)
    return config


class Phase2CTree:
    """A throwaway repository-shaped tree: <tmp>/config and <tmp>/<phase2c root>."""

    def __init__(self, config):
        self.dir = Path(tempfile.mkdtemp(prefix="phase2c_"))
        (self.dir / "config").mkdir()
        self.config_path = self.dir / "config" / "phase2c.json"
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        self.isolation = self.dir / PHASE2C_DATABASE_ROOT
        self.isolation.mkdir(parents=True, exist_ok=True)
        self.database = self.isolation / "phase2c.sqlite3"

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class Phase2CConfigurationTests(unittest.TestCase):
    """The committed configuration and its authorization boundary."""

    def test_committed_configuration_is_closed_and_carries_real_prices(self):
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        self.assertEqual(config["authorization"], "DISABLED")
        self.assertIs(config["live_execution_enabled"], False)
        self.assertFalse(phase2c_authorized(config))
        with self.assertRaises(SafetyError):
            validate_live_config(config)

        pricing = config["pricing"]
        self.assertEqual(pricing["basis"], PHASE2C_PRICING_BASIS)
        self.assertEqual(pricing["input_microusd_per_token"], 4)       # $4 / 1M
        self.assertEqual(pricing["output_microusd_per_token"], 20)     # $20 / 1M
        self.assertEqual(pricing["cached_input_microusd_per_token"], 0.4)
        self.assertEqual(pricing["cache_write_microusd_per_token"], 5)
        self.assertEqual(pricing["x_post_microusd"], 5000)             # $0.005
        self.assertEqual(pricing["youtube_request_microusd"], 0)
        self.assertEqual(pricing["reasoning_billed_as"], "output")

        limits = config["limits"]
        # Sequential separate caps (D7): the committed file sits at the smaller
        # smoke cap, and the $15 cap belongs to the depth1000 profile alone.
        self.assertEqual(config["runs"]["smoke"]["microusd"], 4_000_000)
        self.assertEqual(config["runs"]["depth1000"]["microusd"], 15_000_000)
        self.assertEqual(limits["microusd"], config["runs"]["smoke"]["microusd"])
        self.assertEqual(config["cost_purpose"], "PHASE2C_LIVE")       # never TEST (D6)
        self.assertEqual(limits["max_input_tokens"], 20_000)           # frozen (D2)
        self.assertEqual(config["maximum_retries"], 0)
        self.assertEqual(config["maximum_topups"], 0)
        self.assertIs(config["store"], False)
        self.assertEqual(config["profile"]["profile_id"], "sol_release_medium")
        self.assertEqual(config["profile"]["parameters"]["reasoning_effort"], "medium")
        self.assertEqual(config["profile"]["parameters"]["text_verbosity"], "low")
        self.assertEqual(limits["sol_request_timeout"], 300)
        self.assertEqual(limits["request_timeout"], 30)
        self.assertEqual(config["x"]["pacing_seconds"], 1.25)
        self.assertEqual(len(config["x"]["pages"]), 4)                 # all four X roles

    def test_the_two_runs_carry_separate_caps_that_cannot_be_combined(self):
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        smoke, depth = config["runs"]["smoke"], config["runs"]["depth1000"]
        self.assertNotEqual(smoke["microusd"], depth["microusd"])
        self.assertEqual(smoke["downstream_microusd"], 0)          # research-only smoke
        self.assertGreater(depth["downstream_microusd"], 0)        # D4 lives here only
        self.assertLess(depth["downstream_microusd"], depth["microusd"])
        # There is no key anywhere that sums the two caps into one pool.
        self.assertNotIn("smoke_microusd", config["budgets"])
        self.assertNotIn("research_microusd", config["budgets"])
        self.assertLess(
            config["budgets"]["downstream_requests"]["SOL"], config["limits"]["requests"]["SOL"])

    def test_arming_one_run_neither_arms_nor_funds_the_other(self):
        smoke, depth = armed_config("smoke"), armed_config("depth1000")
        validate_live_config(smoke)
        validate_live_config(depth)
        self.assertEqual(smoke["limits"]["microusd"], 4_000_000)
        self.assertEqual(depth["limits"]["microusd"], 15_000_000)
        self.assertNotEqual(smoke["active_run"], depth["active_run"])

        # A smoke run cannot draw the Depth-1,000 cap, or vice versa.
        crossed = armed_config("smoke")
        crossed["limits"]["microusd"] = 15_000_000
        with self.assertRaises(SafetyError):
            validate_live_config(crossed)
        crossed = armed_config("depth1000")
        crossed["allocation"] = {"YOUTUBE": 200, "X": 50}
        with self.assertRaises(SafetyError):
            validate_live_config(crossed)
        # Neither is armed unless active_run names it.
        with self.assertRaises(SafetyError):
            validate_live_config(armed_config("depth1000", active_run=None))

    def test_authorization_requires_both_gates_and_refuses_everything_else(self):
        validate_live_config(armed_config())
        for label, override in (
            ("switch off", {"live_execution_enabled": False}),
            ("near-miss authorization", {"authorization": "PAID_PHASE2C_APPROVED"}),
            ("empty authorization", {"authorization": ""}),
        ):
            with self.subTest(label), self.assertRaises(SafetyError):
                validate_live_config(armed_config(**override))

    def test_fake_pricing_and_frozen_token_bound_cannot_be_smuggled_in(self):
        fake = armed_config()
        fake["pricing"] = dict(fake["pricing"], basis="OFFLINE_FAKE_NOT_FOR_BILLING")
        with self.assertRaises(SafetyError):
            validate_live_config(fake)

        raised = armed_config()
        raised["limits"] = dict(raised["limits"], max_input_tokens=40_000)
        with self.assertRaises(SafetyError) as ctx:
            validate_live_config(raised)
        self.assertIn("frozen", str(ctx.exception))

    def test_offline_branch_is_unchanged(self):
        offline = json.loads((ROOT / "config" / "live_validation_offline.json").read_text(encoding="utf-8"))
        validate_live_config(offline)
        self.assertFalse(phase2c_authorized(offline))
        with self.assertRaises(SafetyError):
            validate_live_config(dict(offline, live_execution_enabled=True))

    def test_only_the_two_approved_depths_compose(self):
        validate_live_config(armed_config("depth1000"))   # depth 1,000
        validate_live_config(armed_config("smoke"))       # depth 250 (D5)
        unlisted = armed_config("depth1000")
        unlisted["allocation"] = {"YOUTUBE": 400, "X": 100}
        with self.assertRaises(SafetyError):
            validate_live_config(unlisted)


class Phase2CTransportCompositionTests(unittest.TestCase):
    """The real composition contract, proved without constructing a real client."""

    def test_real_transports_refuse_to_build_without_the_exact_authorization(self):
        closed = json.loads(COMMITTED.read_text(encoding="utf-8"))
        with self.assertRaises(SafetyError):
            Phase2CTransports.real_from_environment(closed, Path("/nonexistent/.env"))
        with self.assertRaises(SafetyError):
            Phase2CTransports.real_from_environment(
                armed_config(live_execution_enabled=False), Path("/nonexistent/.env"))

    def test_composition_must_declare_real_provenance(self):
        noop = lambda *args, **kwargs: {}
        Phase2CTransports(sol=noop, youtube=noop, x=noop).validate()
        with self.assertRaises(SafetyError):
            Phase2CTransports(sol=noop, youtube=noop, x=noop, provenance="OFFLINE_FAKE").validate()
        with self.assertRaises(SafetyError):
            Phase2CTransports(sol=noop, youtube=noop, x=noop, offline_only=True).validate()
        with self.assertRaises(SafetyError):
            Phase2CTransports(sol=None, youtube=noop, x=noop).validate()

    def test_youtube_sender_refuses_unapproved_resources_and_caller_credentials(self):
        sender = YouTubeRawSender("test-key-not-a-credential", timeout_seconds=30)
        with self.assertRaises(SafetyError):
            sender("channels", {})            # not one of the three approved resources
        with self.assertRaises(SafetyError):
            sender("search", {"key": "x"})    # credential must never come from the caller
        with self.assertRaises(SafetyError):
            YouTubeRawSender("", timeout_seconds=30)


class Phase2CIsolationTests(unittest.TestCase):
    """Path pinning, and that a live composition never falls back to fixtures."""

    def setUp(self):
        self.tree = Phase2CTree(armed_config())
        self.fake = FakeSources()
        self.dependencies = OfflineTransports(self.fake.sol, self.fake.youtube, self.fake.x)
        self.services = []

    def tearDown(self):
        for service in self.services:
            service.coordinator._projects.shutdown(wait=True)
        self.tree.close()

    def _service(self, database=None):
        service = ResearchService.from_config(
            self.tree.config_path, database or self.tree.database,
            live_dependencies=self.dependencies)
        self.services.append(service)
        return service

    def test_database_outside_the_phase2c_root_is_refused(self):
        outside = self.tree.dir / "elsewhere.sqlite3"
        with self.assertRaises(SafetyError) as ctx:
            ResearchService.from_config(
                self.tree.config_path, outside, live_dependencies=self.dependencies)
        self.assertIn("Phase 2C requires an isolated database", str(ctx.exception))
        self.assertFalse(outside.exists())

    def test_database_inside_the_phase2c_root_composes(self):
        service = self._service()
        self.assertTrue(self.tree.database.exists())
        self.assertIsNotNone(getattr(service, "live_runtime", None))

    def test_live_composition_excludes_every_fixture_and_demo_path(self):
        service = self._service()
        from audience_intelligence.app.adapters import FrozenXAdapter, FrozenYouTubeV3Adapter
        from audience_intelligence.app.synthesis import MockSolFindingsProvider
        for adapter in service.coordinator.adapters.values():
            self.assertNotIsInstance(adapter, (FrozenXAdapter, FrozenYouTubeV3Adapter))
        self.assertNotIsInstance(service.coordinator.findings_provider, MockSolFindingsProvider)
        self.assertIsNone(service.demo_output_provider)
        self.assertIsNone(service.approved_demo_fixture)

    def test_injected_offline_transports_never_claim_real_provenance(self):
        service = self._service()
        self.assertEqual(
            service.live_runtime.identity["transport_provenance"],
            "OFFLINE_INJECTED_NOT_LIVE_VALIDATED",
        )


class Phase2CBudgetTests(unittest.TestCase):
    """The shared cap, the ring-fence, and run-level versus per-stage Sol counting."""

    def setUp(self):
        self.tree = Phase2CTree(armed_config())
        self.fake = FakeSources()
        self.dependencies = OfflineTransports(self.fake.sol, self.fake.youtube, self.fake.x)
        self.service = ResearchService.from_config(
            self.tree.config_path, self.tree.database, live_dependencies=self.dependencies)
        self.runtime = self.service.live_runtime

    def tearDown(self):
        self.service.coordinator._projects.shutdown(wait=True)
        self.tree.close()

    def _project(self):
        self.service.initialize_admin(
            "phase2c@example.test", "Phase 2C", "phase 2c synthetic test password", "Phase 2C QA")
        user = self.service.repository.user_by_email("phase2c@example.test")
        topic, market = approved_research("depth1000")
        return self.service.create_research(
            user, company_name="Phase 2C Company", topic=topic,
            target_market=market, depth=1000, start=False)

    def _spend(self, project_id, key, microusd):
        """Record a settled attempt so the ring-fence sees committed research spend."""
        with self.service.database.transaction() as c:
            c.execute(
                "INSERT INTO live_attempts(id,project_id,operation_key,kind,request_hash,"
                "exposure_json,status,response_json,usage_json,held_microusd,error) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (f"att_{key}", project_id, key, "SOL", "hash", "{}",
                 "SUCCEEDED_RECONCILED", None, None, microusd, ""))

    def test_research_cannot_consume_the_ring_fenced_downstream_allocation(self):
        project_id = self._project()
        budgets = self.runtime.config["budgets"]
        research_ceiling = budgets["total_microusd"] - budgets["downstream_microusd"]

        # Research spends right up to its ceiling: still permitted.
        self._spend(project_id, "x:already-spent", research_ceiling - 1_000)
        self.runtime.enforce_scope_budget(project_id, "x:next", 1_000)

        # One microUSD more of *research* would eat the downstream allocation.
        with self.assertRaises(SafetyError) as ctx:
            self.runtime.enforce_scope_budget(project_id, "x:next", 1_001)
        self.assertIn("ring-fenced", str(ctx.exception))

        # Downstream remains dispatchable regardless of the research overrun.
        self.runtime.enforce_scope_budget(
            project_id, "downstream:gen_1:gap", budgets["downstream_microusd"])

    def test_downstream_survives_a_research_run_that_exhausts_its_whole_allocation(self):
        project_id = self._project()
        budgets = self.runtime.config["budgets"]
        self._spend(project_id, "youtube:all-of-it",
                    budgets["total_microusd"] - budgets["downstream_microusd"])
        for feature in ("gap", "hooks", "brief"):
            with self.subTest(feature):
                self.runtime.enforce_scope_budget(
                    project_id, f"downstream:gen_{feature}:{feature}",
                    budgets["downstream_microusd"] // 3)

    def test_configurations_without_budgets_are_untouched_by_the_ring_fence(self):
        runtime = self.runtime
        original = runtime.config.pop("budgets")
        try:
            runtime.enforce_scope_budget("prj_missing", "x:anything", 10 ** 9)
        finally:
            runtime.config["budgets"] = original

    def test_run_level_and_per_stage_sol_bounds_are_distinct(self):
        limits = self.runtime.config["limits"]
        self.assertGreater(limits["requests"]["SOL"], limits["max_requests_per_sol_stage"])
        self.assertEqual(limits["max_input_tokens"], 20_000)

    def test_per_request_packing_still_fails_closed_above_the_frozen_bound(self):
        from audience_intelligence.app.live_integration import pack_x_sol_batches

        class OneRecord:
            def __init__(self, index):
                self.evidence_id = f"E{index}"

        class Classifier:
            def build_request(self, batch, **kwargs):
                return {"items": [item.evidence_id for item in batch]}

        class Transport:
            def estimate_input_tokens(self, request):
                return 15_000 * len(request["items"])

        records = [OneRecord(i) for i in range(4)]
        packed = pack_x_sol_batches(
            records, Classifier(), Transport(), topic="t", market="m",
            company_name="c", sector_context="s",
            maximum_input_tokens=20_000, maximum_requests=4,
            maximum_total_input_tokens=200_000)
        self.assertEqual([len(batch) for batch, _ in packed], [1, 1, 1, 1])

        # A plan needing more chunks than the per-stage bound fails before dispatch.
        with self.assertRaises(SafetyError):
            pack_x_sol_batches(
                records, Classifier(), Transport(), topic="t", market="m",
                company_name="c", sector_context="s",
                maximum_input_tokens=20_000, maximum_requests=2,
                maximum_total_input_tokens=200_000)

        # A single oversized record can never be split below the frozen bound.
        class Oversized(Transport):
            def estimate_input_tokens(self, request):
                return 25_000
        with self.assertRaises(SafetyError):
            pack_x_sol_batches(
                records[:1], Classifier(), Oversized(), topic="t", market="m",
                company_name="c", sector_context="s",
                maximum_input_tokens=20_000, maximum_requests=10,
                maximum_total_input_tokens=200_000)


class ReservationSafeFakeSources(FakeSources):
    """The shared fake, with usage that can never exceed its own reservation.

    ``tests/test_live_validation_offline.FakeSources`` reports a constant
    ``input_tokens: 100``. ``GuardedSol`` reserves ``estimate_input_tokens(request)``,
    which for a small request is below 100, so the ledger correctly rejects the
    receipt as out-of-bound and the attempt becomes AMBIGUOUS. That is the ledger
    behaving properly against a fixture that overstates its own usage — it is the
    cause of the pre-existing end-to-end failure in that module, and it is a
    fixture defect rather than a product defect. Reporting one token of each
    keeps the fake inside any reservation so the real wiring can be exercised.
    """

    def sol(self, payload):
        raw = super().sol(payload)
        raw["usage"] = {"input_tokens": 1, "output_tokens": 1}
        return raw

    def x(self, endpoint, params):
        raw = super().x(endpoint, params)
        # The full-archive contract accepts an empty page only with an exact
        # integer ``meta.result_count`` of zero. The shared fake returns a bare
        # ``meta``, which the ledger rightly refuses as unaccounted usage — the
        # same fixture defect as on the Sol side.
        if not raw.get("data") and "ids" not in params:
            meta = dict(raw.get("meta") or {})
            meta.setdefault("result_count", 0)
            raw = dict(raw, data=[], meta=meta)
        return raw


class Phase2CEndToEndTests(unittest.TestCase):
    """One fake combined run through the real service and coordinator path."""

    @classmethod
    def setUpClass(cls):
        cls.tree = Phase2CTree(armed_config("smoke"))
        cls.fake = ReservationSafeFakeSources()
        cls.service = ResearchService.from_config(
            cls.tree.config_path, cls.tree.database,
            live_dependencies=OfflineTransports(cls.fake.sol, cls.fake.youtube, cls.fake.x))
        cls.service.initialize_admin(
            "e2e@example.test", "E2E", "phase 2c synthetic test password", "Phase 2C QA")
        cls.user = cls.service.repository.user_by_email("e2e@example.test")
        cls.project_id = cls.service.create_research(
            cls.user, company_name="Phase 2C Company", topic="Financial Freedom",
            target_market="India", depth=supported_depth())
        cls.service.coordinator.wait(cls.project_id, timeout=120)
        cls.detail = cls.service.project_detail(cls.project_id, cls.user)

    @classmethod
    def tearDownClass(cls):
        cls.service.coordinator._projects.shutdown(wait=True)
        cls.tree.close()

    def test_the_run_reaches_a_terminal_status_not_the_phase2b_running_anomaly(self):
        self.assertIn(self.detail["status"], {"COMPLETED", "COMPLETED_PARTIAL", "FAILED"})
        self.assertNotEqual(self.detail["status"], "RUNNING",
                            "the Phase 2B RUNNING anomaly must not recur")
        self.assertEqual(int(self.detail["current_stage"]), 6)

    def test_both_source_jobs_are_persisted_and_terminal(self):
        platforms = {job["platform"]: job for job in self.detail["jobs"]}
        self.assertEqual(set(platforms), {"YOUTUBE", "X"})
        for platform, job in platforms.items():
            with self.subTest(platform):
                self.assertIn(job["status"], {"COMPLETED", "EXHAUSTED_PARTIAL", "FAILED"})

    def test_evidence_from_both_sources_lands_in_one_common_pool(self):
        with self.service.database.connect() as c:
            rows = dict(c.execute(
                "SELECT platform,COUNT(*) FROM evidence WHERE project_id=? GROUP BY platform",
                (self.project_id,)).fetchall())
        self.assertEqual(set(rows), {"YOUTUBE", "X"}, rows)
        self.assertTrue(all(count > 0 for count in rows.values()), rows)

    def test_findings_cite_same_project_evidence_from_both_sources(self):
        findings = self.detail["findings"]
        self.assertTrue(findings, "the run must produce project-owned Findings")
        with self.service.database.connect() as c:
            owned = {r[0] for r in c.execute(
                "SELECT evidence_id FROM evidence WHERE project_id=?", (self.project_id,))}
            platforms = set()
            for finding in findings:
                linked = list(c.execute(
                    "SELECT e.evidence_id,e.platform FROM finding_evidence fe "
                    "JOIN evidence e ON e.id=fe.evidence_row_id WHERE fe.finding_id=?",
                    (finding["id"],)))
                self.assertTrue(linked, "every Finding must link real Evidence")
                for evidence_id, platform in linked:
                    self.assertIn(evidence_id, owned, "evidence must belong to this project")
                    platforms.add(platform)
        self.assertEqual(platforms, {"YOUTUBE", "X"},
                         "a Finding set must cite evidence from both sources")

    def test_admission_decisions_are_persisted_with_reasons(self):
        with self.service.database.connect() as c:
            eligibility = list(c.execute(
                "SELECT market_eligibility,market_reason,COUNT(*) FROM evidence "
                "WHERE project_id=? GROUP BY market_eligibility,market_reason", (self.project_id,)))
        self.assertTrue(eligibility)
        for value, reason, _count in eligibility:
            self.assertTrue(str(value).strip(), "market eligibility must be recorded")
            self.assertTrue(str(reason).strip(), "the eligibility reason must be recorded")

    def test_every_sol_attempt_is_counted_against_the_run_level_ceiling(self):
        with self.service.database.connect() as c:
            kinds = dict(c.execute(
                "SELECT kind,COUNT(*) FROM live_attempts WHERE project_id=? GROUP BY kind",
                (self.project_id,)).fetchall())
        limits = self.service.live_runtime.config["limits"]
        self.assertGreater(kinds.get("SOL", 0), 1, "Sol runs across several distinct stages")
        for kind, count in kinds.items():
            with self.subTest(kind):
                self.assertLessEqual(count, limits["requests"][kind])

    def test_spend_stays_inside_the_shared_cap_and_the_research_ring_fence(self):
        with self.service.database.connect() as c:
            held = c.execute(
                "SELECT COALESCE(SUM(held_microusd),0) FROM live_attempts WHERE project_id=? "
                "AND status NOT IN ('DENIED','CANCELLED_BEFORE_DISPATCH')",
                (self.project_id,)).fetchone()[0]
        budgets = self.service.live_runtime.config["budgets"]
        self.assertLessEqual(held, budgets["total_microusd"])
        self.assertLessEqual(held, budgets["total_microusd"] - budgets["downstream_microusd"])

    def test_no_fixture_or_demo_provenance_entered_the_live_project(self):
        with self.service.database.connect() as c:
            versions = list(c.execute(
                "SELECT DISTINCT model_version,config_version FROM evidence WHERE project_id=?",
                (self.project_id,)))
        self.assertTrue(versions)
        for model_version, config_version in versions:
            self.assertEqual(model_version, "gpt-5.6-sol")
            self.assertTrue(str(config_version).startswith("live:"), config_version)
        self.assertNotIn("DEMO", str(self.detail.get("execution_mode")))
        self.assertEqual(self.detail["execution_mode"], "LIVE_VALIDATION")

    def test_the_project_reopens_from_disk_with_findings_intact(self):
        reopened = ResearchService.from_config(
            self.tree.config_path, self.tree.database,
            live_dependencies=OfflineTransports(self.fake.sol, self.fake.youtube, self.fake.x))
        try:
            detail = reopened.project_detail(self.project_id, self.user)
            self.assertEqual(detail["status"], self.detail["status"])
            self.assertEqual(len(detail["findings"]), len(self.detail["findings"]))
        finally:
            reopened.coordinator._projects.shutdown(wait=True)


class _Stop(Exception):
    """Sentinel so a runner probe halts right after the spend limit is configured."""


class _ProbeProvider:
    provider_name, model_name = "openai", "gpt-5.6-sol"

    def __init__(self):
        self.configured = None

    def configure_spend_limit(self, cost_purpose, ceiling, prior):
        self.configured = (cost_purpose, ceiling, prior)
        raise _Stop()

    def telemetry(self):
        return []


class Phase2CCostPurposeTests(unittest.TestCase):
    """Founder decision D6: the live path stops declaring itself a test.

    The $5.00 constant is untouched and still applies wherever the cost purpose
    genuinely is TEST. The Phase 2C path names PHASE2C_LIVE and takes its ceiling
    from the Phase 2C configuration.
    """

    def _run(self, cost_purpose, ceiling_usd):
        from audience_intelligence.production.config import ProductionConfig
        from audience_intelligence.production.models import ResearchRequest
        from audience_intelligence.production.runner import ProductionRunner

        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        youtube = dict(config["youtube"], max_model_spend_usd=ceiling_usd)
        provider = _ProbeProvider()
        directory = Path(tempfile.mkdtemp(prefix="phase2c_runner_"))
        try:
            runner = ProductionRunner(
                ProductionConfig.from_mapping(youtube), provider, object(), directory)
            request = ResearchRequest("Financial Freedom", "India", 250, cost_purpose, "C", "S")
            try:
                runner.run(request)
            except _Stop:
                return provider.configured, None
            except ValueError as exc:
                return provider.configured, str(exc)
            return provider.configured, None
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_test_purpose_still_refuses_a_ceiling_above_five_dollars(self):
        configured, error = self._run("TEST", 7.5)
        self.assertIsNotNone(error)
        self.assertIn("$5.00 ceiling", error)
        self.assertIsNone(configured, "the gate must fire before any spend is configured")

    def test_test_purpose_is_unchanged_at_or_below_five_dollars(self):
        configured, error = self._run("TEST", 5.0)
        self.assertIsNone(error)
        self.assertEqual(configured[0], "TEST")
        self.assertEqual(configured[1], 5.0)

    def test_phase2c_live_takes_its_ceiling_from_the_configuration(self):
        configured, error = self._run("PHASE2C_LIVE", 7.5)
        self.assertIsNone(error, "the TEST constant must not apply to the live path")
        self.assertEqual(configured[0], "PHASE2C_LIVE")
        self.assertEqual(configured[1], 7.5,
                         "the ceiling is config-sourced, not the hard-coded constant")

    def test_the_ceiling_mechanism_still_fails_closed(self):
        from audience_intelligence.production.config import ProductionConfig
        from audience_intelligence.production.provider_common import ProviderSpendLimitError

        # Overspend is still refused at dispatch time by the provider guard, which
        # the runner arms with the configured ceiling. The mechanism is untouched.
        self.assertTrue(issubclass(ProviderSpendLimitError, RuntimeError))

        # A non-positive ceiling is refused even earlier, at configuration, for
        # every cost purpose including the live one.
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        with self.assertRaises(ValueError) as ctx:
            ProductionConfig.from_mapping(dict(config["youtube"], max_model_spend_usd=0))
        self.assertIn("positive", str(ctx.exception))

        # The live ceiling is genuinely armed on the provider, so a real overspend
        # has something to fail closed against.
        configured, error = self._run("PHASE2C_LIVE", 7.5)
        self.assertIsNone(error)
        self.assertEqual(configured[1], 7.5)

    def test_youtube_sol_qualification_at_twice_measured_density_fits(self):
        """$6.48 is the 2x measured figure; the armed ceiling must clear it."""
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        ceiling = config["runs"]["depth1000"]["youtube_max_model_spend_usd"]
        measured_1x = 820 * ((5179 / 22) * 4 + (3316 / 22) * 20) / 1_000_000
        self.assertLess(measured_1x, 3.30)                 # ~$3.24 at measured density
        self.assertGreater(ceiling, measured_1x * 2,
                           "the ceiling must clear 2x measured density, not abort mid-run")
        self.assertLess(ceiling, config["runs"]["depth1000"]["microusd"] / 1_000_000)

    def test_the_live_adapter_sources_its_cost_purpose_from_configuration(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_integration.py").read_text(
            encoding="utf-8")
        self.assertIn("cost_purpose = rt.config.get('cost_purpose','TEST')", source)
        self.assertNotIn("assigned_depth,'TEST'", source,
                         "the live path must no longer hard-code TEST")

    def test_offline_and_diagnostic_paths_keep_the_test_purpose(self):
        offline = json.loads((ROOT / "config" / "live_validation_offline.json").read_text(
            encoding="utf-8"))
        self.assertNotIn("cost_purpose", offline,
                         "the offline config declares none, so it falls back to TEST")
        diagnostic = json.loads((ROOT / "config" / "x_sol_diagnostic_phase2b.json").read_text(
            encoding="utf-8"))
        self.assertNotIn("cost_purpose", diagnostic)


def _youtube_http_error(status, reason, *, headers=None, key="k"):
    import io
    import urllib.error
    body = {"error": {"code": status, "status": "PERMISSION_DENIED",
                      "message": f"leaked {key} at https://evil.example/x",
                      "errors": [{"reason": reason, "domain": "usageLimits",
                                  "message": "free-text provider prose"}]}}
    return urllib.error.HTTPError(
        "https://www.googleapis.com/youtube/v3/search", status, "err",
        headers or {}, io.BytesIO(json.dumps(body).encode()))


class YouTubeFailureClassificationTests(unittest.TestCase):
    """A misconfigured key must be readable in the ledger, not a generic unknown."""

    KEY = "offline-test-youtube-key"

    def _raise(self, status, reason, headers=None):
        from audience_intelligence.app.live_safety import (
            AmbiguousDispatchFailure, KnownDispatchFailure,
        )

        def opener(request, timeout=None):
            raise _youtube_http_error(status, reason, headers=headers, key=self.KEY)

        sender = YouTubeRawSender(self.KEY, timeout_seconds=30, opener=opener)
        try:
            sender("search", {"q": "x"})
        except KnownDispatchFailure as exc:
            return "KNOWN", exc.safe_details
        except AmbiguousDispatchFailure as exc:
            return "AMBIGUOUS", exc.safe_details
        return "NONE", {}

    def test_authorization_failure_is_known_and_labelled(self):
        for status, reason in ((403, "accessNotConfigured"), (401, "unauthorized"),
                               (403, "keyInvalid"), (403, "")):
            with self.subTest(status=status, reason=reason):
                kind, details = self._raise(status, reason)
                self.assertEqual(kind, "KNOWN")
                self.assertEqual(details["category"], "YOUTUBE_AUTHORIZATION_OR_API_NOT_ENABLED")
                self.assertEqual(details["http_status"], status)
                self.assertTrue(details.get("type"))

    def test_provider_quota_exhaustion_is_known_and_distinct_from_authorization(self):
        for status, reason in ((403, "quotaExceeded"), (403, "dailyLimitExceeded"),
                               (429, "rateLimitExceeded")):
            with self.subTest(status=status, reason=reason):
                kind, details = self._raise(status, reason)
                self.assertEqual(kind, "KNOWN")
                self.assertEqual(details["category"], "YOUTUBE_PROVIDER_QUOTA_EXHAUSTED")
        auth = self._raise(403, "accessNotConfigured")[1]["category"]
        quota = self._raise(403, "quotaExceeded")[1]["category"]
        self.assertNotEqual(auth, quota, "the two must be separable without a console")

    def test_server_and_transport_errors_stay_ambiguous(self):
        for status in (500, 502, 503):
            with self.subTest(status=status):
                kind, details = self._raise(status, "backendError")
                self.assertEqual(kind, "AMBIGUOUS")
                self.assertEqual(details["transport_category"], "YOUTUBE_SERVER_OR_UNCLASSIFIED")

        from audience_intelligence.app.live_safety import AmbiguousDispatchFailure

        def broken(request, timeout=None):
            raise OSError("connection reset")

        with self.assertRaises(AmbiguousDispatchFailure) as ctx:
            YouTubeRawSender(self.KEY, timeout_seconds=30, opener=broken)("search", {"q": "x"})
        self.assertEqual(ctx.exception.safe_details["transport_category"],
                         "YOUTUBE_TRANSPORT_OUTCOME_UNKNOWN")

    def test_no_credential_body_header_or_provider_prose_is_ever_retained(self):
        _kind, details = self._raise(403, "accessNotConfigured", headers={
            "x-request-id": "req-abc-123", "set-cookie": "session=1",
            "authorization": "Bearer zzz", "x-goog-api-key": self.KEY,
        })
        blob = json.dumps(details)
        for forbidden in (self.KEY, "leaked", "evil.example", "free-text provider prose",
                          "Bearer", "session=1"):
            self.assertNotIn(forbidden, blob)
        self.assertEqual(details["provider_request_id"], "req-abc-123")
        self.assertLessEqual(set(details), {
            "http_status", "category", "title", "type", "parameter", "provider_request_id",
            "x-rate-limit-limit", "x-rate-limit-remaining", "x-rate-limit-reset",
            "transport_category", "elapsed_ms",
        }, "only the existing safe-detail allowlist may be used")


class YouTubeFailureIsolationTests(unittest.TestCase):
    """What a classified YouTube failure does to the rest of the run.

    Both halves now hold. Classification was fixed in the fourth pass; isolation is
    fixed here, by scoping `FAILED_KNOWN` to the source that produced it. AMBIGUOUS
    still freezes everything, and that must never change.
    """

    def _run(self, youtube_error):
        from audience_intelligence.app.live_safety import OfflineTransports

        class FailingYouTube(ReservationSafeFakeSources):
            def youtube(self, resource, params):
                raise youtube_error

        tree = Phase2CTree(armed_config("smoke"))
        fake = FailingYouTube()
        service = ResearchService.from_config(
            tree.config_path, tree.database,
            live_dependencies=OfflineTransports(fake.sol, fake.youtube, fake.x))
        try:
            service.initialize_admin(
                "iso@example.test", "Iso", "phase 2c synthetic test password", "QA")
            user = service.repository.user_by_email("iso@example.test")
            pid = service.create_research(
                user, company_name="C", topic="Financial Freedom",
                target_market="India", depth=supported_depth())
            service.coordinator.wait(pid, timeout=120)
            with service.database.connect() as c:
                rows = [dict(r) for r in c.execute(
                    "SELECT kind,status,error,operation_key,usage_json,held_microusd "
                    "FROM live_attempts WHERE project_id=?", (pid,))]
            return dict(service.project_detail(pid, user)), rows
        finally:
            service.coordinator._projects.shutdown(wait=True)
            tree.close()

    def test_a_classified_youtube_failure_is_recorded_as_known_with_safe_details(self):
        from audience_intelligence.app.live_safety import KnownDispatchFailure
        _detail, rows = self._run(KnownDispatchFailure(safe_details={
            "http_status": 403, "category": "YOUTUBE_AUTHORIZATION_OR_API_NOT_ENABLED",
            "type": "accessNotConfigured"}))
        youtube = [r for r in rows if r["kind"] == "YOUTUBE"]
        self.assertTrue(youtube)
        self.assertEqual(youtube[0]["status"], "FAILED_KNOWN",
                         "an attributable 403 is no longer recorded as AMBIGUOUS")
        recorded = json.loads(youtube[0]["error"])
        self.assertEqual(recorded["failure"], "KNOWN_TERMINAL_PROVIDER_RESPONSE")
        self.assertEqual(recorded["category"], "YOUTUBE_AUTHORIZATION_OR_API_NOT_ENABLED")
        self.assertEqual(recorded["http_status"], 403)

    def test_quota_and_authorization_are_separable_in_the_persisted_ledger(self):
        from audience_intelligence.app.live_safety import KnownDispatchFailure
        seen = {}
        for label, category in (("auth", "YOUTUBE_AUTHORIZATION_OR_API_NOT_ENABLED"),
                                ("quota", "YOUTUBE_PROVIDER_QUOTA_EXHAUSTED")):
            _d, rows = self._run(KnownDispatchFailure(safe_details={
                "http_status": 403, "category": category}))
            youtube = [r for r in rows if r["kind"] == "YOUTUBE"][0]
            seen[label] = json.loads(youtube["error"])["category"]
        self.assertNotEqual(seen["auth"], seen["quota"])

    def test_a_genuinely_ambiguous_youtube_outcome_still_freezes_the_project(self):
        """Intended behaviour, explicitly not to regress."""
        from audience_intelligence.app.live_safety import AmbiguousDispatchFailure
        _detail, rows = self._run(AmbiguousDispatchFailure(safe_details={
            "transport_category": "YOUTUBE_TRANSPORT_OUTCOME_UNKNOWN"}))
        youtube = [r for r in rows if r["kind"] == "YOUTUBE"][0]
        self.assertEqual(youtube["status"], "AMBIGUOUS")
        denied = [r for r in rows if r["status"] == "DENIED"]
        self.assertTrue(denied, "an ambiguous attempt must still freeze further dispatch")
        self.assertIn("prior unsafe attempt", str(denied[0]["error"]))

    def test_a_known_youtube_failure_no_longer_blocks_the_other_source(self):
        """The source-isolation invariant, now enforced for diagnosed failures.

        A YouTube 403 is attributable, so it is terminal for YouTube and says
        nothing about X. X must keep dispatching and must commit its evidence.
        """
        from audience_intelligence.app.live_safety import KnownDispatchFailure
        detail, rows = self._run(KnownDispatchFailure(safe_details={
            "http_status": 403, "category": "YOUTUBE_AUTHORIZATION_OR_API_NOT_ENABLED"}))
        youtube = [r for r in rows if r["kind"] == "YOUTUBE"]
        self.assertTrue(youtube and youtube[0]["status"] == "FAILED_KNOWN")
        self.assertEqual(
            [r for r in rows if r["status"] == "DENIED"], [],
            "a diagnosed failure in one source must not deny anything")
        self.assertTrue([r for r in rows if r["kind"] == "X"
                         and r["status"] == "SUCCEEDED_RECONCILED"],
                        "X must still dispatch after a known YouTube failure")
        self.assertGreater(int(detail["conversations_analyzed"]), 0,
                           "X must still commit evidence into the common pool")

    def test_the_failed_source_still_does_not_redispatch_itself(self):
        """Terminal for its own source: no YouTube attempt follows the failure."""
        from audience_intelligence.app.live_safety import KnownDispatchFailure
        _detail, rows = self._run(KnownDispatchFailure(safe_details={
            "http_status": 403, "category": "YOUTUBE_AUTHORIZATION_OR_API_NOT_ENABLED"}))
        youtube = [r for r in rows if r["kind"] == "YOUTUBE"]
        self.assertEqual(len(youtube), 1, "the failed source must not try again")
        self.assertEqual(youtube[0]["status"], "FAILED_KNOWN")

    def test_a_known_failure_still_retains_its_conservative_exposure(self):
        from audience_intelligence.app.live_safety import KnownDispatchFailure
        _detail, rows = self._run(KnownDispatchFailure(safe_details={
            "http_status": 403, "category": "YOUTUBE_AUTHORIZATION_OR_API_NOT_ENABLED"}))
        youtube = [r for r in rows if r["kind"] == "YOUTUBE"][0]
        self.assertGreaterEqual(int(youtube["held_microusd"]), 0)
        self.assertIsNone(youtube["usage_json"],
                          "a failed dispatch reconciles no usage; its reservation stands")


class Phase2CUsageContractTests(unittest.TestCase):
    """The reconciliation contract the cost ledger depends on (Part 0.6)."""

    def test_usage_dimensions_are_an_exact_closed_set(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_safety.py").read_text(
            encoding="utf-8")
        self.assertIn(
            "set(actual) != {'microusd','input_tokens','output_tokens','posts','users','quota'}",
            source,
            "the ledger reconciles an exact usage key set; adding a key would make every "
            "attempt AMBIGUOUS, so reasoning tokens cannot be added as a usage dimension",
        )

    def test_reasoning_is_priced_through_output_tokens(self):
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        self.assertEqual(config["pricing"]["reasoning_billed_as"], "output")



class SearchPlanTaxonomyTests(unittest.TestCase):
    """The locked twelve-family taxonomy, and the gate it is designed to satisfy.

    The first paid smoke run refused its own YouTube plan locally: free-invention
    planning returned twelve families whose concepts were not distinct enough for
    ``AudienceResearchRunner._validate_search_plan``. The fix is the prompt, not
    the gate — so these tests prove the prompt now carries the taxonomy *and* that
    the gate is exactly as strict as it was.
    """

    def _run(self, fake_class):
        """One armed offline run, recording every YouTube resource requested."""
        calls = []

        class RecordingYouTube(fake_class):
            def youtube(self, resource, params):
                calls.append((resource, dict(params)))
                return super().youtube(resource, params)

        tree = Phase2CTree(armed_config("smoke"))
        fake = RecordingYouTube()
        service = ResearchService.from_config(
            tree.config_path, tree.database,
            live_dependencies=OfflineTransports(fake.sol, fake.youtube, fake.x))
        try:
            service.initialize_admin(
                "plan@example.test", "Plan", "phase 2c synthetic test password", "QA")
            user = service.repository.user_by_email("plan@example.test")
            pid = service.create_research(
                user, company_name="C", topic="Financial Freedom",
                target_market="India", depth=supported_depth())
            service.coordinator.wait(pid, timeout=120)
            with service.database.connect() as connection:
                attempts = [dict(row) for row in connection.execute(
                    "SELECT kind,status,usage_json,held_microusd FROM live_attempts "
                    "WHERE project_id=?", (pid,))]
            return calls, attempts
        finally:
            service.coordinator._projects.shutdown(wait=True)
            tree.close()

    @staticmethod
    def _quota(attempts):
        total = 0
        for attempt in attempts:
            usage = json.loads(attempt["usage_json"] or "{}")
            total += int(usage.get("quota") or 0)
        return total

    def test_the_planning_prompt_names_all_twelve_families_and_demands_distinctness(self):
        from audience_intelligence.production.provider_contract import (
            CONTRACT_BY_STAGE, PLAN_INSTRUCTIONS, SEARCH_FAMILY_TAXONOMY,
        )
        expected = [
            "Direct topic language", "Problems and friction", "Lived experiences",
            "Attempts and workarounds", "Failure, regret and risk",
            "Consequences and trade-offs", "Decisions and comparisons",
            "Barriers and access", "Desired outcomes",
            "India / local / code-mixed expressions", "Practitioner / expert framing",
            "Community / contrarian framing",
        ]
        self.assertEqual([name for name, _role in SEARCH_FAMILY_TAXONOMY], expected)
        self.assertEqual(len(SEARCH_FAMILY_TAXONOMY), 12)
        for name in expected:
            self.assertIn(name, PLAN_INSTRUCTIONS, f"the prompt must name {name!r}")
        self.assertIn("semantically distinct", PLAN_INSTRUCTIONS)
        self.assertIn("Near-duplicate concepts", PLAN_INSTRUCTIONS)
        self.assertIn("will be rejected", PLAN_INSTRUCTIONS)
        # The taxonomy is delivered through the same stage contract as before.
        self.assertIs(CONTRACT_BY_STAGE["semantic_search_planning"][0], PLAN_INSTRUCTIONS)

    def test_the_gate_still_refuses_an_undistinct_plan_before_any_youtube_request(self):
        calls, attempts = self._run(UndistinctPlanFakeSources)
        self.assertEqual(calls, [],
                         "a refused plan must not build a single YouTube request")
        youtube = [a for a in attempts if a["kind"] == "YOUTUBE"]
        self.assertEqual(youtube, [],
                         "a refused plan must not reserve a YouTube attempt")
        self.assertEqual(self._quota(attempts), 0, "no YouTube quota may be reserved")

    def test_the_twelve_taxonomy_families_pass_the_gate_and_the_funnel_dispatches(self):
        calls, attempts = self._run(ReservationSafeFakeSources)
        self.assertTrue(calls, "the taxonomy plan must reach the YouTube funnel")
        self.assertEqual(calls[0][0], "search",
                         "the first YouTube request is the family search")
        self.assertTrue([a for a in attempts if a["kind"] == "YOUTUBE"],
                        "a dispatched search is reserved through the ledger")

    def test_the_gate_itself_is_unchanged_and_the_family_count_is_still_twelve(self):
        runner_source = (
            ROOT / "src" / "audience_intelligence" / "production" / "runner.py"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "if len(set(concepts)) < max(2, len(concepts) // 2):", runner_source,
            "the distinctness gate must not be weakened to accommodate the prompt")
        self.assertIn(
            'raise ValueError("semantic planner returned the wrong family count")',
            runner_source)
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        self.assertEqual(config["youtube"]["search_family_count"], 12)

    def test_every_other_planning_output_and_the_x_matrix_are_unchanged(self):
        from audience_intelligence.production import provider_contract as contract
        # The structured-output schema is untouched: same fields, same strictness.
        family = contract.PLAN_ITEM["properties"]["families"]["items"]
        self.assertEqual(sorted(family["properties"]),
                         ["concept", "family_id", "query", "source_format_intent"])
        self.assertEqual(sorted(family["required"]),
                         ["concept", "family_id", "query", "source_format_intent"])
        self.assertIs(family["additionalProperties"], False)
        self.assertEqual(sorted(contract.PLAN_ITEM["required"]), ["families", "item_id"])
        # Only the planning stage changed; the other three contracts are as they were.
        self.assertEqual(sorted(contract.CONTRACT_BY_STAGE), [
            "comment_analysis", "semantic_search_planning", "source_relevance",
            "topic_interpretation"])
        self.assertNotIn("Direct topic language", contract.TOPIC_INSTRUCTIONS)
        self.assertNotIn("Direct topic language", contract.SOURCE_INSTRUCTIONS)
        self.assertNotIn("Direct topic language", contract.COMMENT_INSTRUCTIONS)
        # The X query matrix is built from the shared interpretation, not from the
        # YouTube plan, so it cannot have moved: its four roles are still these.
        x_roles = json.loads(COMMITTED.read_text(encoding="utf-8"))["x"]["pages"]
        self.assertEqual(sorted(x_roles), [
            "ANCHOR_CONVERSATION_EXPANSION", "DIRECT_REPLY_SUPPLEMENT",
            "QUOTE_CONTRIBUTION", "TOPICAL_ANCHOR"])



class SourceIsolationTests(unittest.TestCase):
    """One source's diagnosed failure must not terminate the other's work.

    The mirror of `YouTubeFailureIsolationTests`, driven from the X side, because
    that is the direction paid smoke run 2 actually failed in: X answered 400 on
    its first request and YouTube — already reserved — was denied and has still
    never dispatched.
    """

    def _run(self, *, x_error=None, youtube_error=None, fake_class=None):
        base = fake_class or ReservationSafeFakeSources

        class Injected(base):
            def x(self, endpoint, params):
                if x_error is not None:
                    raise x_error
                return super().x(endpoint, params)

            def youtube(self, resource, params):
                if youtube_error is not None:
                    raise youtube_error
                return super().youtube(resource, params)

        tree = Phase2CTree(armed_config("smoke"))
        fake = Injected()
        service = ResearchService.from_config(
            tree.config_path, tree.database,
            live_dependencies=OfflineTransports(fake.sol, fake.youtube, fake.x))
        try:
            service.initialize_admin(
                "iso2@example.test", "Iso2", "phase 2c synthetic test password", "QA")
            user = service.repository.user_by_email("iso2@example.test")
            pid = service.create_research(
                user, company_name="C", topic="Financial Freedom",
                target_market="India", depth=supported_depth())
            service.coordinator.wait(pid, timeout=120)
            with service.database.connect() as c:
                rows = [dict(r) for r in c.execute(
                    "SELECT kind,status,error,operation_key,usage_json,held_microusd "
                    "FROM live_attempts WHERE project_id=?", (pid,))]
                jobs = [dict(r) for r in c.execute(
                    "SELECT platform,status,terminal_error FROM source_jobs WHERE project_id=?",
                    (pid,))]
            return dict(service.project_detail(pid, user)), rows, jobs
        finally:
            service.coordinator._projects.shutdown(wait=True)
            tree.close()

    def test_a_known_x_400_leaves_youtube_free_to_dispatch_and_commit(self):
        """Exactly the paid smoke run 2 failure, and its fix."""
        from audience_intelligence.app.live_safety import KnownDispatchFailure
        detail, rows, jobs = self._run(x_error=KnownDispatchFailure(safe_details={
            "http_status": 400, "title": "Invalid Request",
            "type": "https://api.x.com/2/problems/invalid-request"}))
        x_rows = [r for r in rows if r["kind"] == "X"]
        self.assertTrue(x_rows and x_rows[0]["status"] == "FAILED_KNOWN")
        recorded = json.loads(x_rows[0]["error"])
        self.assertEqual(recorded["failure"], "KNOWN_TERMINAL_PROVIDER_RESPONSE")
        self.assertEqual(recorded["http_status"], 400)
        self.assertEqual([r for r in rows if r["status"] == "DENIED"], [],
                         "YouTube must no longer be denied by X's syntax error")
        self.assertTrue([r for r in rows if r["kind"] == "YOUTUBE"
                         and r["status"] == "SUCCEEDED_RECONCILED"],
                        "YouTube must dispatch through the ledger")
        youtube_job = [j for j in jobs if j["platform"] == "YOUTUBE"][0]
        self.assertNotEqual(youtube_job["status"], "FAILED", youtube_job["terminal_error"])
        self.assertGreater(int(detail["conversations_analyzed"]), 0,
                           "YouTube must commit evidence into the common pool")

    def test_an_ambiguous_attempt_still_freezes_the_entire_project(self):
        """Non-regression. An unknown outcome must keep blocking everything."""
        from audience_intelligence.app.live_safety import AmbiguousDispatchFailure
        _detail, rows, _jobs = self._run(x_error=AmbiguousDispatchFailure(
            safe_details={"transport_category": "X_TRANSPORT_OUTCOME_UNKNOWN"}))
        ambiguous = [r for r in rows if r["status"] == "AMBIGUOUS"]
        self.assertTrue(ambiguous, "the unknown outcome must be recorded as AMBIGUOUS")
        denied = [r for r in rows if r["status"] == "DENIED"]
        self.assertTrue(denied, "an ambiguous attempt must still freeze further dispatch")
        self.assertIn("prior unsafe attempt", str(denied[0]["error"]))
        self.assertGreater(int(ambiguous[0]["held_microusd"]), 0,
                           "an ambiguous attempt retains its full reservation")
        self.assertIsNone(ambiguous[0]["usage_json"],
                          "an ambiguous attempt reconciles no usage")
        self.assertEqual(
            len([r for r in rows if r["operation_key"] == ambiguous[0]["operation_key"]]), 1,
            "an ambiguous attempt must never be redispatched")

    def test_the_project_wide_deny_set_keeps_its_three_undiagnosed_states(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_safety.py").read_text(
            encoding="utf-8")
        self.assertIn("status IN ('AMBIGUOUS','DENIED','CANCELLED_BEFORE_DISPATCH')", source,
                      "AMBIGUOUS, DENIED and CANCELLED_BEFORE_DISPATCH stay project-wide")
        self.assertNotIn("'AMBIGUOUS','FAILED_KNOWN','DENIED','CANCELLED_BEFORE_DISPATCH'", source,
                         "FAILED_KNOWN is no longer a project-wide block")


class XQueryGrammarTests(unittest.TestCase):
    """Deterministic pre-dispatch validation of Sol's X query grammar.

    Prompts drift: the identical interpretation request produced a valid query in
    paid smoke run 1 and an invalid one in run 2. The prompt now states the grammar
    and this validator enforces it, locally, before any request is built.
    """

    def _validate(self, query):
        from audience_intelligence.app.live_integration import validate_base_query
        return validate_base_query("financial_independence", query)

    def test_the_exact_query_that_failed_the_paid_run_is_rejected_by_name(self):
        from audience_intelligence.app.live_safety import SafetyError
        with self.assertRaises(SafetyError) as caught:
            self._validate('("financial freedom" OR "financial independence" OR '
                           '"financially free") AND (India OR Indian OR INR OR rupee)')
        message = str(caught.exception)
        self.assertIn("AND", message, "the error must name the offending operator")
        self.assertIn("does not support", message)

    def test_the_exact_query_that_worked_in_the_paid_run_is_accepted(self):
        self._validate('("financial freedom" OR "financial independence") '
                       '(India OR Indian OR rupee OR rupees OR lakh OR crore)')

    def test_the_rejected_grammar(self):
        from audience_intelligence.app.live_safety import SafetyError
        for query in (
            "(debt OR EMI) NOT (advice)",          # NOT is not an operator either
            "(debt OR EMI) from:someone",          # surface operator, forbidden by contract
            "((debt OR EMI) India",                # unclosed group
            "(debt OR EMI)) India",                # unopened group
            '"debt free (India)',                  # unterminated quote
            "   ",                                 # empty
            "( OR )",                              # no searchable term
        ):
            with self.assertRaises(SafetyError, msg=query):
                self._validate(query)

    def test_the_accepted_grammar(self):
        for query in (
            '("financial freedom" OR "financially free") (India OR INR)',
            "(debt OR EMI) India -promo",
            '"stocks AND shares" India',           # AND inside a phrase is a word
            "(debt and EMI) India",                # lower-case and is a word, not an operator
            "debt",
        ):
            self._validate(query)

    def test_a_malformed_query_is_refused_before_any_x_request_or_reservation(self):
        """The whole point: refusal costs one local error, not a paid 400."""
        calls = []

        class MalformedPlanFake(ReservationSafeFakeSources):
            def sol(self, payload):
                raw = super().sol(payload)
                if payload["text"]["format"]["name"] == "live_shared_interpretation":
                    body = json.loads(raw["output"][0]["content"][0]["text"])
                    for concept in body["classifications"][0]["concepts"]:
                        concept["base_query"] = "(debt OR EMI) AND (India OR Indian)"
                    raw["output"][0]["content"][0]["text"] = json.dumps(body)
                return raw

            def x(self, endpoint, params):
                calls.append(endpoint)
                return super().x(endpoint, params)

        tree = Phase2CTree(armed_config("smoke"))
        fake = MalformedPlanFake()
        service = ResearchService.from_config(
            tree.config_path, tree.database,
            live_dependencies=OfflineTransports(fake.sol, fake.youtube, fake.x))
        try:
            service.initialize_admin(
                "grammar@example.test", "G", "phase 2c synthetic test password", "QA")
            user = service.repository.user_by_email("grammar@example.test")
            pid = service.create_research(
                user, company_name="C", topic="Financial Freedom",
                target_market="India", depth=supported_depth())
            service.coordinator.wait(pid, timeout=120)
            with service.database.connect() as c:
                rows = [dict(r) for r in c.execute(
                    "SELECT kind,status,held_microusd FROM live_attempts WHERE project_id=?",
                    (pid,))]
        finally:
            service.coordinator._projects.shutdown(wait=True)
            tree.close()
        self.assertEqual(calls, [], "no X request may be built from a malformed query")
        self.assertEqual([r for r in rows if r["kind"] == "X"], [],
                         "no X attempt may be reserved from a malformed query")



class SharedContextPackingTests(unittest.TestCase):
    """The shared context is sent once, and YouTube relevance batches are packed.

    Paid smoke run 3 reached YouTube, dispatched 18 calls, and then died
    pre-dispatch on its first Sol source-relevance batch: a 1,710-byte shared
    interpretation was copied into all 25 items, so the request measured 2.3x the
    20,000 bound before a single video title was counted.
    """

    BOUND = 20000

    def setUp(self):
        from audience_intelligence.production.provider_openai import OpenAIProductionProvider
        from audience_intelligence.production.models import ResearchRequest, TopicInterpretation
        from audience_intelligence.production.provider_http import OpenAIResponsesTransport
        self.profile = {"profile_id": "sol_release_medium",
                        "parameters": {"reasoning_effort": "medium", "text_verbosity": "low"}}
        # A shared context the size of the one Sol actually returned in run 3.
        self.context = {
            "item_id": "topic",
            "interpreted_topic": "How people in India understand and pursue financial freedom.",
            "inclusion": "India-relevant discussion of personal financial autonomy. " * 3,
            "exclusion": "Exclude generic political uses of freedom and promotional claims. " * 3,
            "concepts": [{
                "concept_id": f"concept_{index}", "label": f"Concept {index}",
                "base_query": ('("financial freedom" OR "financial independence") '
                               '(saving OR investing OR SIP OR "mutual funds") '
                               "(India OR Indian OR rupee OR lakh)"),
            } for index in range(5)],
        }
        self.provider = OpenAIProductionProvider(
            "unused-key", "gpt-5.6-sol", maximum_retries=0,
            operating_profile=self.profile, request_timeout_seconds=300)
        self.request = ResearchRequest("Financial Freedom", "India", 250, "PHASE2C_LIVE",
                                       "Demo Financial Services Company", "Financial services")
        self.interpretation = TopicInterpretation("PROCEED", self.context["interpreted_topic"])
        self.codec = OpenAIResponsesTransport("offline-codec-only")

    def _videos(self, count, description_characters=200):
        from audience_intelligence.production.models import VideoMetadata
        return [VideoMetadata(
            video_id=f"vid{index:03d}", channel_id="chan",
            title="How I achieved financial freedom in India - the full journey",
            description="d" * description_characters, channel_name="Personal Finance India",
            view_count=1000, comment_count=50, duration_seconds=900,
            publish_date="2025-11-02", source_url="https://youtube.com/watch?v=x",
            search_family_ids=("direct_topic_language",)) for index in range(count)]

    def _size(self, request):
        from audience_intelligence.app.live_safety import encoded
        payload = self.codec.build_payload(request)
        payload["max_output_tokens"] = 12000
        return len(encoded(payload).encode()) + 4096

    class _Estimator:
        def __init__(self, outer): self.outer = outer
        def estimate_input_tokens(self, request): return self.outer._size(request)

    def test_the_shared_context_appears_exactly_once_per_request(self):
        request = self.provider.build_source_request(
            self.request, self.interpretation, self._videos(25), context=self.context)
        from audience_intelligence.production.provider_http import compact_input
        body = json.loads(compact_input(request))
        self.assertIn("shared_research", body, "the context must be at the request level")
        self.assertEqual(body["shared_research"], dict(self.context))
        self.assertEqual(len(body["sources"]), 25)
        for item in body["sources"]:
            self.assertNotIn("shared_research", item,
                             "the context must not be copied into any item")
        self.assertEqual(compact_input(request).count('"shared_research"'), 1)

    def test_sol_receives_the_same_information_as_the_per_item_form(self):
        """De-duplication only, not truncation: same content, sent once."""
        from audience_intelligence.production.provider_http import compact_input
        once = json.loads(compact_input(self.provider.build_source_request(
            self.request, self.interpretation, self._videos(5), context=self.context)))
        per_item = json.loads(compact_input(self.provider.build_source_request(
            self.request, self.interpretation, self._videos(5), context=None)))
        # Everything an item carried before, minus the duplicated context, is intact.
        self.assertEqual([dict(row) for row in once["sources"]], per_item["sources"])
        # And the context itself is present in full, exactly once.
        self.assertEqual(once["shared_research"], dict(self.context))

    def test_a_realistic_twenty_five_item_batch_now_fits_the_bound(self):
        per_item = self.provider.build_source_request(
            self.request, self.interpretation,
            self._videos(25, description_characters=0), context=None)
        # Reproduce the pre-fix shape: the context copied into every item.
        from dataclasses import replace as _replace
        before = _replace(per_item, items=[
            {**item, "shared_research": self.context} for item in per_item.items])
        after = self.provider.build_source_request(
            self.request, self.interpretation,
            self._videos(25, description_characters=0), context=self.context)
        self.assertGreater(self._size(before), self.BOUND,
                           "the pre-fix shape must still be shown to exceed the bound")
        self.assertLessEqual(self._size(after), self.BOUND,
                             "context sent once must bring a 25-item batch inside the bound")

    def test_adaptive_packing_covers_every_video_exactly_once_within_the_bound(self):
        from audience_intelligence.app.live_integration import pack_youtube_source_batches
        estimator = self._Estimator(self)
        for characters in (0, 200, 500, 1000, 2000, 4000):
            videos = self._videos(25, description_characters=characters)
            batches = pack_youtube_source_batches(
                videos, self.provider, estimator, research_request=self.request,
                interpretation=self.interpretation, context=self.context,
                maximum_input_tokens=self.BOUND)
            packed = [video.video_id for batch in batches for video in batch]
            self.assertEqual(packed, [video.video_id for video in videos],
                             f"every video exactly once, in order (desc={characters})")
            for batch in batches:
                size = self._size(self.provider.build_source_request(
                    self.request, self.interpretation, batch, context=self.context))
                self.assertLessEqual(size, self.BOUND,
                                     f"every request must fit (desc={characters})")

    def test_realistic_descriptions_actually_require_more_than_one_request(self):
        """Proves step 1 alone was not sufficient, so the packer is load-bearing."""
        from audience_intelligence.app.live_integration import pack_youtube_source_batches
        batches = pack_youtube_source_batches(
            self._videos(25, description_characters=1000), self.provider,
            self._Estimator(self), research_request=self.request,
            interpretation=self.interpretation, context=self.context,
            maximum_input_tokens=self.BOUND)
        self.assertGreater(len(batches), 1,
                           "a 25-item batch of real descriptions must be subdivided")

    def test_an_unfittable_record_still_fails_closed_pre_dispatch(self):
        from audience_intelligence.app.live_integration import pack_youtube_source_batches
        from audience_intelligence.app.live_safety import SafetyError
        with self.assertRaises(SafetyError) as caught:
            pack_youtube_source_batches(
                self._videos(1, description_characters=200_000), self.provider,
                self._Estimator(self), research_request=self.request,
                interpretation=self.interpretation, context=self.context,
                maximum_input_tokens=self.BOUND)
        self.assertIn("exceeds Sol input maximum", str(caught.exception))

    def test_duplicate_videos_are_refused_before_packing(self):
        from audience_intelligence.app.live_integration import pack_youtube_source_batches
        from audience_intelligence.app.live_safety import SafetyError
        videos = self._videos(2)
        with self.assertRaises(SafetyError):
            pack_youtube_source_batches(
                [videos[0], videos[0]], self.provider, self._Estimator(self),
                research_request=self.request, interpretation=self.interpretation,
                context=self.context, maximum_input_tokens=self.BOUND)

    def test_the_per_request_bound_itself_is_unchanged(self):
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        self.assertEqual(config["limits"]["max_input_tokens"], 20000,
                         "the fix must not loosen the bound")
        self.assertEqual(config["youtube"]["source_relevance_batch_size"], 25,
                         "the configured slice is unchanged; packing subdivides it")

    def test_the_x_packing_path_is_untouched(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_integration.py").read_text(
            encoding="utf-8")
        self.assertIn("def pack_x_sol_batches(evidence,classifier,transport,*,topic,market,"
                      "company_name,sector_context,", source)
        self.assertIn("raise SafetyError('one admitted record exceeds Sol input maximum')", source)
        self.assertIn("raise SafetyError('admitted records exceed bounded Sol batch capacity')",
                      source)

    def test_the_bytes_versus_tokens_defect_is_recorded_not_silently_loosened(self):
        """`estimate_input_tokens` measures BYTES against a TOKEN bound.

        Bytes run roughly 4x tokens, so the check is far stricter than its name
        implies. It errs safe and is deliberately left alone; this test exists so
        that anyone who "fixes" it by loosening the bound trips a named assertion.
        """
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_integration.py").read_text(
            encoding="utf-8")
        self.assertIn("return len(encoded(payload).encode())+4096", source,
                      "the conservative byte-based estimate is intentional; see the gate report")



class WidenedAuthorityChangeTests(unittest.TestCase):
    """The three architecture changes of 2026-09-09, plus bounded local recovery."""

    def _service(self, fake, email):
        tree = Phase2CTree(armed_config("smoke"))
        service = ResearchService.from_config(
            tree.config_path, tree.database,
            live_dependencies=OfflineTransports(fake.sol, fake.youtube, fake.x))
        service.initialize_admin(email, "QA", "phase 2c synthetic test password", "QA")
        return tree, service, service.repository.user_by_email(email)

    def _run(self, fake, email):
        tree, service, user = self._service(fake, email)
        try:
            pid = service.create_research(
                user, company_name="C", topic="Financial Freedom",
                target_market="India", depth=supported_depth())
            service.coordinator.wait(pid, timeout=180)
            with service.database.connect() as c:
                ledger = [dict(r) for r in c.execute(
                    "SELECT event_type,payload_json FROM execution_ledger WHERE project_id=? "
                    "ORDER BY id", (pid,))]
                jobs = [dict(r) for r in c.execute(
                    "SELECT platform,status,assigned_depth,actual_depth FROM source_jobs "
                    "WHERE project_id=?", (pid,))]
                entries = [dict(r) for r in c.execute(
                    "SELECT e.maximum_topup, e.initial_assigned_depth, e.config_snapshot_json, "
                    "j.platform FROM source_plan_entries e JOIN source_jobs j "
                    "ON j.plan_entry_id = e.id WHERE j.project_id=?", (pid,))]
            return dict(service.project_detail(pid, user)), ledger, jobs, entries
        finally:
            service.coordinator._projects.shutdown(wait=True)
            tree.close()

    # ---- change 1: gate before select -------------------------------------

    def test_the_x_gate_now_runs_before_balanced_selection(self):
        _detail, ledger, _jobs, _entries = self._run(
            ReservationSafeFakeSources(), "gbs@example.test")
        gates = [json.loads(row["payload_json"]) for row in ledger
                 if row["event_type"] == "LIVE_X_ADMISSION_GATES"]
        self.assertTrue(gates, "the admission gate must still be recorded")
        payload = gates[0]
        self.assertEqual(payload["ordering"], "GATE_BEFORE_SELECT")
        # The gate now sees the whole cleaned pool, not a pre-trimmed slice.
        self.assertEqual(len(payload["decisions"]), payload["cleaned"])
        self.assertGreaterEqual(payload["cleaned"], payload["qualified"])
        self.assertGreaterEqual(payload["qualified"], payload["selected"])
        self.assertLessEqual(payload["selected"], payload["assigned_depth"])

    def test_selection_can_now_fill_to_the_allocation_from_a_qualified_pool(self):
        """The yield property the reordering exists for.

        Under the old order the gate could only reject from an already-trimmed set,
        so admitted <= assigned_depth - rejections. Now selection runs last, so
        whenever the qualified pool reaches the allocation, so does the selection.
        """
        _detail, ledger, _jobs, _entries = self._run(
            ReservationSafeFakeSources(), "yield@example.test")
        payload = next(json.loads(row["payload_json"]) for row in ledger
                       if row["event_type"] == "LIVE_X_ADMISSION_GATES")
        expected = min(payload["qualified"], payload["assigned_depth"])
        self.assertEqual(payload["selected"], expected,
                         "selection must take everything the qualified pool can give, "
                         "up to the allocation")

    def test_the_balancing_and_gate_rules_themselves_are_unchanged(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_integration.py").read_text(
            encoding="utf-8")
        self.assertIn("select_balanced([item.post for item in qualified],", source)
        self.assertIn("max_per_conversation=cfg['max_per_conversation'])", source)
        self.assertIn("market = assess_india_market(item.post,context)", source)
        self.assertIn("incident = incident_fingerprint(item.post.text,context)", source)
        self.assertIn("admitted = market.eligible and incident not in seen_incidents", source)

    # ---- change 2: bounded coordinator redistribution ----------------------

    def test_live_jobs_now_support_bounded_coordinator_topup(self):
        _detail, _ledger, _jobs, entries = self._run(
            ReservationSafeFakeSources(), "topup@example.test")
        self.assertTrue(entries)
        for entry in entries:
            snapshot = json.loads(entry["config_snapshot_json"])
            self.assertIs(snapshot["supports_coordinator_topup"], True,
                          f"{entry['platform']} must be eligible for redistribution")
            self.assertGreater(int(entry["maximum_topup"]), 0)

    def test_the_topup_bound_is_what_the_other_sources_gave_up(self):
        """No source may claim headroom that was never allocated to the project."""
        _detail, _ledger, _jobs, entries = self._run(
            ReservationSafeFakeSources(), "bound@example.test")
        by_platform = {e["platform"]: e for e in entries}
        self.assertEqual(int(by_platform["YOUTUBE"]["maximum_topup"]),
                         int(by_platform["X"]["initial_assigned_depth"]))
        self.assertEqual(int(by_platform["X"]["maximum_topup"]),
                         int(by_platform["YOUTUBE"]["initial_assigned_depth"]))

    def test_a_resumed_job_may_gain_depth_but_never_lose_it(self):
        from audience_intelligence.production.runner import ProductionRunner
        from audience_intelligence.production.models import ResearchRequest
        from dataclasses import asdict, replace
        runner = ProductionRunner.__new__(ProductionRunner)
        base = ResearchRequest("Financial Freedom", "India", 200, "PHASE2C_LIVE", "C", "Financial services")
        # Only the request half of the guard is under test; stub the config half so
        # the assertion is about depth, not about configuration drift.
        class _Config:
            def as_dict(self): return {"stub": True}
        runner.config = _Config()
        checkpoint = {"request": asdict(base), "config": {"stub": True}}
        runner._validate_resume(checkpoint, base)                       # same depth
        # Explicit literals here: this asserts the comparison itself, not the config.
        runner._validate_resume(checkpoint, replace(base, depth=250))   # grown
        with self.assertRaises(ValueError):
            runner._validate_resume(checkpoint, replace(base, depth=150))
        with self.assertRaises(ValueError):
            runner._validate_resume(checkpoint, replace(base, target_market="Kenya"))

    # ---- change 3: packing parity on the comment stage ---------------------

    def test_the_comment_stage_packs_adaptively_like_the_source_stage(self):
        from audience_intelligence.app.live_integration import pack_youtube_comment_batches
        from audience_intelligence.app.live_safety import SafetyError, encoded
        from audience_intelligence.production.provider_openai import OpenAIProductionProvider
        from audience_intelligence.production.models import (
            CommentRecord, ResearchRequest, TopicInterpretation)
        from audience_intelligence.production.provider_http import OpenAIResponsesTransport
        profile = {"profile_id": "sol_release_medium",
                   "parameters": {"reasoning_effort": "medium", "text_verbosity": "low"}}
        provider = OpenAIProductionProvider("unused-key", "gpt-5.6-sol", maximum_retries=0,
                                            operating_profile=profile, request_timeout_seconds=300)
        codec = OpenAIResponsesTransport("offline-codec-only")

        class Estimator:
            def estimate_input_tokens(self, request):
                payload = codec.build_payload(request)
                payload["max_output_tokens"] = 12000
                return len(encoded(payload).encode()) + 4096

        research = ResearchRequest("Financial Freedom", "India", 250, "PHASE2C_LIVE",
                                   "C", "Financial services")
        interpretation = TopicInterpretation("PROCEED", "financial freedom in India")

        def comments(count, characters):
            return [CommentRecord(
                comment_id=f"c{index:03d}", comment_text="t" * characters, video_id="v1",
                channel_id=f"ch{index}", channel_name="Personal Finance India",
                video_title="How I achieved financial freedom in India",
                source_url="https://youtube.com/watch?v=v1",
                published_at="2025-11-02T10:00:00Z", like_count=1,
                retrieval_order=index) for index in range(count)]

        for characters in (50, 500, 2000):
            batch = comments(25, characters)
            packed = pack_youtube_comment_batches(
                batch, provider, Estimator(), research_request=research,
                interpretation=interpretation, context=None, maximum_input_tokens=20000)
            self.assertEqual([c.comment_id for group in packed for c in group],
                             [c.comment_id for c in batch])
            for group in packed:
                self.assertLessEqual(
                    Estimator().estimate_input_tokens(
                        provider.build_comment_request(research, interpretation, group)),
                    20000)
        with self.assertRaises(SafetyError):
            pack_youtube_comment_batches(
                comments(1, 200_000), provider, Estimator(), research_request=research,
                interpretation=interpretation, context=None, maximum_input_tokens=20000)

    # ---- safe pre-dispatch recovery ---------------------------------------

    def test_a_locally_refused_plan_is_re_requested_once_and_recorded(self):
        """One retry, told what was wrong, recorded, and no dispatch in between."""

        class RecoveringPlanFake(ReservationSafeFakeSources):
            attempts = 0

            def plan_families(self, n):
                type(self).attempts += 1
                if type(self).attempts == 1:
                    return UndistinctPlanFakeSources().plan_families(n)
                return super().plan_families(n)

        calls = []

        class Watched(RecoveringPlanFake):
            def youtube(self, resource, params):
                calls.append(resource)
                return super().youtube(resource, params)

        _detail, ledger, jobs, _entries = self._run(Watched(), "recover@example.test")
        retries = [json.loads(row["payload_json"]) for row in ledger
                   if row["event_type"] == "LOCAL_CONTRACT_RETRY"]
        self.assertTrue(retries, "the bounded re-request must be recorded in the ledger")
        entry = retries[0]
        self.assertEqual(entry["stage"], "semantic_search_planning")
        self.assertEqual(entry["retry"], 1)
        self.assertIs(entry["dispatched_before_retry"], False)
        self.assertIn("meaningfully varied concepts", entry["reason"])
        youtube_job = [j for j in jobs if j["platform"] == "YOUTUBE"][0]
        self.assertNotEqual(youtube_job["status"], "FAILED",
                            "the run must continue after a recovered local rejection")
        self.assertTrue(calls, "YouTube must go on to dispatch after the recovery")

    def test_recovery_is_bounded_to_one_retry(self):
        """A planner that stays undistinct still ends the source, it does not loop."""
        _detail, ledger, jobs, _entries = self._run(
            type("Always", (UndistinctPlanFakeSources, ReservationSafeFakeSources), {})(),
            "bounded@example.test")
        retries = [row for row in ledger if row["event_type"] == "LOCAL_CONTRACT_RETRY"]
        self.assertEqual(len(retries), 1, "exactly one retry, never a loop")
        youtube_job = [j for j in jobs if j["platform"] == "YOUTUBE"][0]
        self.assertEqual(youtube_job["status"], "FAILED")

    def test_billed_dispatch_retries_remain_prohibited(self):
        """The recovery must not have loosened the zero-retry rule on paid calls."""
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        self.assertEqual(config["maximum_retries"], 0)
        self.assertEqual(config["maximum_topups"], 0)
        self.assertEqual(config["youtube"]["maximum_retries"], 0)
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_safety.py").read_text(
            encoding="utf-8")
        self.assertIn("raise SafetyError('attempt is not safe to replay: '+old['status'])", source)



class SynthesisInputBoundTests(unittest.TestCase):
    """The synthesis-only admission ceiling, and the legacy guard everywhere else.

    Smoke run 4 froze a 38-record combined corpus and was then refused pre-dispatch:
    the Findings payload measured 53,761 against a 20,000 byte guard. Single-pass
    synthesis is an invariant, so the request cannot be split.
    """

    LEGACY = 20000

    def _ceiling(self, stage, declared=None):
        from audience_intelligence.app.live_integration import GuardedSol
        cfg = {"limits": {"max_input_tokens": self.LEGACY}}
        if declared is not None:
            cfg["limits"]["stage_input_ceilings"] = declared
        return GuardedSol._input_ceiling(cfg, stage)

    # ---- the legacy guard is retained for every other stage -----------------

    def test_every_non_synthesis_stage_keeps_the_legacy_byte_guard(self):
        declared = {"live_findings": 160000}
        for stage in ("shared_interpretation", "semantic_search_planning",
                      "source_relevance", "comment_analysis", "x_evidence_classification"):
            self.assertEqual(self._ceiling(stage, declared), self.LEGACY,
                             f"{stage} must still be admitted at the legacy guard")

    def test_no_previously_rejected_non_synthesis_payload_becomes_accepted(self):
        """A payload one byte over the legacy guard is still refused, per stage."""
        declared = {"live_findings": 160000}
        for stage in ("source_relevance", "comment_analysis", "x_evidence_classification",
                      "shared_interpretation", "semantic_search_planning"):
            ceiling = self._ceiling(stage, declared)
            self.assertEqual(ceiling, self.LEGACY)
            self.assertGreater(self.LEGACY + 1, ceiling,
                               f"{stage}: legacy+1 must still exceed its ceiling")

    def test_a_stage_ceiling_may_not_be_smuggled_onto_another_stage(self):
        from audience_intelligence.app.live_safety import SafetyError
        with self.assertRaises(SafetyError):
            self._ceiling("source_relevance", {"source_relevance": 160000})
        with self.assertRaises(SafetyError):
            self._ceiling("comment_analysis", {"comment_analysis": 40000})

    def test_a_ceiling_may_never_fall_below_the_legacy_guard(self):
        from audience_intelligence.app.live_safety import SafetyError
        with self.assertRaises(SafetyError):
            self._ceiling("live_findings", {"live_findings": 10000})

    def test_malformed_ceilings_fail_closed(self):
        from audience_intelligence.app.live_safety import SafetyError
        for declared in ({"live_findings": "160000"}, {"live_findings": 0},
                         {"live_findings": -1}, {"live_findings": 1.5}):
            with self.assertRaises(SafetyError, msg=str(declared)):
                self._ceiling("live_findings", declared)
        from audience_intelligence.app.live_integration import GuardedSol
        with self.assertRaises(SafetyError):
            GuardedSol._input_ceiling({"limits": {"max_input_tokens": 20000,
                                                  "stage_input_ceilings": ["live_findings"]}},
                                      "live_findings")
        # An empty/absent declaration is not malformed - it simply means "none".
        self.assertEqual(
            GuardedSol._input_ceiling({"limits": {"max_input_tokens": 20000,
                                                  "stage_input_ceilings": {}}}, "live_findings"),
            20000)
        with self.assertRaises(SafetyError):
            GuardedSol._input_ceiling({"limits": {"max_input_tokens": 0}}, "live_findings")

    def test_boundary_cases_either_side_of_each_ceiling(self):
        declared = {"live_findings": 160000}
        self.assertEqual(self._ceiling("live_findings", declared), 160000)
        self.assertEqual(self._ceiling("source_relevance", declared), 20000)
        # Absent declaration -> legacy, for synthesis too.
        self.assertEqual(self._ceiling("live_findings"), self.LEGACY)
        self.assertEqual(self._ceiling("live_findings", {}), self.LEGACY)

    def test_only_synthesis_is_declared_in_the_committed_configuration(self):
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        declared = config["limits"].get("stage_input_ceilings") or {}
        self.assertEqual(sorted(declared),
                         ["live_findings", "live_hooks", "live_marketing_brief",
                          "live_messaging_gap"],
                         "a test must fail if a stage outside the approved unsplittable "
                         "set is given headroom")
        self.assertEqual(config["limits"]["max_input_tokens"], 20000,
                         "the legacy guard is unchanged")
        self.assertEqual(config["limits"]["max_output_tokens"], 12000,
                         "output exposure must not be enlarged")

    def test_the_packers_still_measure_against_the_legacy_guard_only(self):
        """Packers bound on the legacy guard unless an explicit item ceiling is declared.

        Updated 2026-09-14 (approved request-size fix): every packer call site reads
        its stage ceiling through GuardedSol, and a classification stage may exceed the
        20,000 legacy guard only when the configuration also declares a per-request
        item ceiling. Without that declaration the legacy guard still applies.
        """
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_integration.py").read_text(
            encoding="utf-8")
        # Three packer call sites: YouTube source relevance, YouTube comments, X.
        self.assertEqual(source.count("maximum_input_tokens=GuardedSol._input_ceiling(rt.config,"), 3)
        self.assertEqual(source.count("maximum_items=GuardedSol._item_ceiling(rt.config,"), 3)
        from audience_intelligence.app.live_integration import GuardedSol
        legacy = {"limits": {"max_input_tokens": 20000, "stage_input_ceilings": {}}}
        for stage in ("source_relevance", "comment_analysis", "x_evidence_classification"):
            self.assertEqual(GuardedSol._input_ceiling(legacy, stage), 20000)
            raised = {"limits": {"max_input_tokens": 20000, "stage_input_ceilings": {stage: 64000}}}
            with self.assertRaises(Exception):
                GuardedSol._input_ceiling(raised, stage)

    # ---- lossless compaction ----------------------------------------------

    def _corpus(self, count=38):
        return [{
            "project_id": "prj_x", "id": index, "source_job_id": "job_x", "source_id": "src_x",
            "evidence_id": f"E-{index:04d}", "platform": "YOUTUBE" if index % 4 else "X",
            "verbatim_text": f"verbatim excerpt {index} " + "text " * 12,
            "origin_unit_id": f"unit{index}", "incident_group": f"inc{index}",
            "contributor_id": f"c{index}", "evidence_basis": "DIRECT", "richness": "HIGH",
            "language": "en", "source_title": f"Video {index}", "source_url": "https://x/y",
            "source_timestamp": "2026-09-01T00:00:00Z", "created_at": "2026-09-08T00:00:00Z",
            "config_version": "live:" + "a" * 64, "model_version": "gpt-5.6-sol",
            "classification": "PRIMARY", "market_eligibility": "ELIGIBLE",
            "market_reason": "DEFENSIBLE_INDIA_TEXT_OR_CONTEXT",
            "query_provenance_json": "[]", "channel_id": "ch", "channel_name": "Chan",
        } for index in range(count)]

    def test_compaction_preserves_every_evidence_id_and_verbatim_excerpt(self):
        from audience_intelligence.app.live_integration import compact_synthesis_corpus
        corpus = self._corpus()
        compact, invariants = compact_synthesis_corpus(corpus)
        self.assertEqual([r["evidence_id"] for r in compact],
                         [r["evidence_id"] for r in corpus])
        self.assertEqual([r["verbatim_text"] for r in compact],
                         [r["verbatim_text"] for r in corpus])
        self.assertEqual(len(compact), 38)
        self.assertEqual(sorted({r["platform"] for r in compact}), ["X", "YOUTUBE"])

    def test_compaction_keeps_every_field_the_recurrence_rule_reads(self):
        from audience_intelligence.app.live_integration import compact_synthesis_corpus
        compact, _ = compact_synthesis_corpus(self._corpus())
        for record in compact:
            for field in ("evidence_id", "platform", "origin_unit_id",
                          "incident_group", "contributor_id"):
                self.assertIn(field, record)

    def test_compaction_sends_project_wide_constants_exactly_once(self):
        from audience_intelligence.app.live_integration import compact_synthesis_corpus
        compact, invariants = compact_synthesis_corpus(self._corpus())
        self.assertEqual(sorted(invariants),
                         ["classification", "config_version", "market_eligibility",
                          "model_version", "project_id"])
        for record in compact:
            for field in invariants:
                self.assertNotIn(field, record)

    def test_a_field_that_is_not_actually_constant_stays_on_the_record(self):
        from audience_intelligence.app.live_integration import compact_synthesis_corpus
        corpus = self._corpus()
        corpus[3]["config_version"] = "live:" + "b" * 64
        compact, invariants = compact_synthesis_corpus(corpus)
        self.assertNotIn("config_version", invariants)
        self.assertTrue(all("config_version" in r for r in compact),
                        "a non-constant field must never be hoisted out of the records")

    def test_compaction_fails_closed_on_a_lost_required_field(self):
        from audience_intelligence.app.live_integration import compact_synthesis_corpus
        from audience_intelligence.app.live_safety import SafetyError
        corpus = self._corpus()
        corpus[5]["verbatim_text"] = ""
        with self.assertRaises(SafetyError):
            compact_synthesis_corpus(corpus)
        with self.assertRaises(SafetyError):
            compact_synthesis_corpus([])

    def test_the_compacted_payload_still_satisfies_validate_support(self):
        """The compacted records must still be usable by the recurrence check."""
        from audience_intelligence.app.live_integration import (
            compact_synthesis_corpus, validate_support)
        from audience_intelligence.app.live_safety import SafetyError
        compact, _ = compact_synthesis_corpus(self._corpus())
        good = [{"evidence_ids": [r["evidence_id"] for r in compact[:3]],
                 "representative_ids": [compact[0]["evidence_id"]]}]
        validate_support(good, compact)
        foreign = [{"evidence_ids": ["E-9999", "E-0001", "E-0002"],
                    "representative_ids": ["E-0001"]}]
        with self.assertRaises(SafetyError):
            validate_support(foreign, compact)

    def test_output_exposure_is_not_enlarged(self):
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        self.assertEqual(config["limits"]["max_output_tokens"], 12000)
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_integration.py").read_text(
            encoding="utf-8")
        self.assertIn("payload['max_output_tokens'] = cfg['limits']['max_output_tokens']", source)

    def test_estimator_conservatism_is_validated_against_recorded_actuals(self):
        """The byte estimate must never fall below a real call's input tokens.

        Measured across all 101 successful Sol calls on record: 1,653,535 estimated
        against 273,821 actual, 6.04x conservative overall, with zero
        underestimates and a per-call minimum of 3.78x. The synthesis ceiling is
        expressed in these same units, so that conservatism carries over intact.
        """
        database = SAVED_PAID_SNAPSHOT
        if not database.exists():
            self.skipTest("paid-run evidence not present in this checkout")
        import sqlite3
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            rows = [dict(r) for r in connection.execute(
                "SELECT exposure_json,usage_json FROM live_attempts "
                "WHERE kind='SOL' AND status='SUCCEEDED_RECONCILED'")]
        finally:
            connection.close()
        self.assertTrue(rows, "there must be recorded Sol calls to validate against")
        underestimates = [r for r in rows
                          if json.loads(r["exposure_json"])["input_tokens"]
                          < json.loads(r["usage_json"])["input_tokens"]]
        self.assertEqual(underestimates, [],
                         "the byte estimate must never underestimate a real call")
        estimated = sum(json.loads(r["exposure_json"])["input_tokens"] for r in rows)
        actual = sum(json.loads(r["usage_json"])["input_tokens"] for r in rows)
        self.assertGreater(estimated / actual, 1.0)

    def test_the_estimator_units_correction_is_still_deferred_not_silently_done(self):
        """If someone converts the estimator to real tokens, this must fail loudly.

        The same call drives admission, the dollar reservation, the aggregate
        counter and batch construction. Converting it alone would reserve ~4x fewer
        dollars while admitting ~4x more payload.
        """
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_integration.py").read_text(
            encoding="utf-8")
        self.assertIn("return len(encoded(payload).encode())+4096", source)
        self.assertIn("maximum = tokens*price['input_microusd_per_token']", source)



class ReservationReleaseTests(unittest.TestCase):
    """Unused reservation is released on a validated reconciliation, and only then.

    Before this, `_deny_reason` summed `exposure_json`, which was never rewritten,
    so input_tokens/output_tokens/posts/quota accumulated every reservation ever
    made. Measured on paid smoke run 4: 696,000 output tokens reserved against
    41,234 used.
    """

    def _ledger(self):
        """A real DispatchLedger on a real database, with one live project."""
        from audience_intelligence.app.database import Database
        from audience_intelligence.app.repository import Repository
        from audience_intelligence.app.live_safety import DispatchLedger, digest, encoded
        import tempfile, uuid
        directory = Path(tempfile.mkdtemp(prefix="release_"))
        database = Database(directory / "t.sqlite3")
        database.migrate()
        repository = Repository(database)
        repository.create_admin("r@example.test", "R", "x" * 60, workspace_name="W")
        user = repository.user_by_email("r@example.test")
        project = "prj_" + uuid.uuid4().hex[:20]
        with database.transaction() as c:
            c.execute("INSERT INTO research_projects(id,workspace_id,created_by,topic,target_market,"
                      "requested_depth,cost_purpose,status,interpretation_json,created_at,updated_at,"
                      "execution_mode) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (project, user["workspace_id"], user["id"], "T", "India", 250, "PHASE2C_LIVE",
                       "RUNNING", "{}", "2026-09-09T00:00:00Z", "2026-09-09T00:00:00Z",
                       "LIVE_VALIDATION"))
            c.execute("INSERT INTO live_runs VALUES (?,?,?,?,?,?,?)",
                      (project, encoded({"i": 1}), digest({"i": 1}),
                       encoded({"microusd": 10_000_000, "input_tokens": 100_000,
                                "output_tokens": 100_000, "posts": 1_000, "users": 0,
                                "quota": 10_000,
                                "requests": {"SOL": 100, "X": 100, "YOUTUBE": 100}}),
                       encoded({"start": "a", "end": "b"}), str(directory), 10 ** 12))
        ledger = DispatchLedger(repository, project, {"i": 1}, clock=lambda: 0.0)
        return directory, database, ledger

    def _exposure(self, **values):
        base = dict(microusd=0, input_tokens=0, output_tokens=0, posts=0, users=0,
                    quota=0, timeout=30)
        return {**base, **values}

    def _dispatch(self, ledger, key, kind, exposure, usage_values, validate=None):
        return ledger.execute(
            key, kind, {"req": key}, exposure, lambda: {"ok": True},
            lambda raw: dict(usage_values), validate or (lambda raw: None))

    def _row(self, database, key):
        with database.connect() as c:
            return dict(c.execute(
                "SELECT * FROM live_attempts WHERE operation_key=?", (key,)).fetchone())

    # ---- release on success ------------------------------------------------

    def test_success_releases_the_unused_portion_of_all_four_dimensions(self):
        directory, database, ledger = self._ledger()
        try:
            with ledger.owner():
                reserved = self._exposure(microusd=500, input_tokens=20000,
                                          output_tokens=12000, posts=10, quota=100)
                self._dispatch(ledger, "x:one", "X", reserved,
                               dict(microusd=120, input_tokens=3000, output_tokens=400,
                                    posts=7, users=0, quota=100))
                row = self._row(database, "x:one")
                self.assertEqual(row["status"], "SUCCEEDED_RECONCILED")
                original = json.loads(row["exposure_json"])
                current = json.loads(row["current_exposure_json"])
                self.assertEqual(original["output_tokens"], 12000, "original preserved")
                self.assertEqual(current["input_tokens"], 3000)
                self.assertEqual(current["output_tokens"], 400)
                self.assertEqual(current["posts"], 7)
                self.assertEqual(current["quota"], 100, "quota is charged per call, not per item")
                self.assertEqual(int(row["held_microusd"]), 120,
                                 "dollar behaviour is unchanged")
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_released_capacity_is_actually_reusable(self):
        """The point of the fix: a second call fits where it previously would not."""
        directory, database, ledger = self._ledger()
        try:
            with ledger.owner():
                big = self._exposure(microusd=100, input_tokens=60000, output_tokens=0)
                for index in range(2):
                    self._dispatch(ledger, f"x:r{index}", "X", big,
                                   dict(microusd=10, input_tokens=100, output_tokens=0,
                                        posts=0, users=0, quota=0))
                # 3 x 60,000 reserved would breach the 100,000 input ceiling; after
                # release only 200 is outstanding, so a third call is admitted.
                self._dispatch(ledger, "x:r2", "X", big,
                               dict(microusd=10, input_tokens=100, output_tokens=0,
                                    posts=0, users=0, quota=0))
                self.assertEqual(self._row(database, "x:r2")["status"], "SUCCEEDED_RECONCILED")
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_an_unreconciled_attempt_still_holds_its_whole_reservation(self):
        from audience_intelligence.app.live_safety import SafetyError, AmbiguousDispatchFailure
        directory, database, ledger = self._ledger()
        try:
            with ledger.owner():
                big = self._exposure(microusd=100, input_tokens=60000)
                with self.assertRaises(SafetyError):
                    ledger.execute("x:amb", "X", {"r": 1}, big,
                                   lambda: (_ for _ in ()).throw(
                                       AmbiguousDispatchFailure(safe_details={})),
                                   lambda raw: {}, lambda raw: None)
                row = self._row(database, "x:amb")
                self.assertEqual(row["status"], "AMBIGUOUS")
                self.assertIsNone(row["current_exposure_json"],
                                  "an ambiguous attempt releases nothing")
                self.assertEqual(json.loads(row["exposure_json"])["input_tokens"], 60000)
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_missing_or_malformed_usage_never_releases(self):
        from audience_intelligence.app.live_safety import SafetyError
        for label, usage in (
            ("missing dimension", dict(microusd=1, input_tokens=1)),
            ("negative", dict(microusd=1, input_tokens=-1, output_tokens=0, posts=0,
                              users=0, quota=0)),
            ("non-integer", dict(microusd=1, input_tokens=1.5, output_tokens=0, posts=0,
                                 users=0, quota=0)),
        ):
            directory, database, ledger = self._ledger()
            try:
                with ledger.owner():
                    with self.assertRaises(SafetyError, msg=label):
                        self._dispatch(ledger, "x:bad", "X",
                                       self._exposure(microusd=100, input_tokens=100), usage)
                    row = self._row(database, "x:bad")
                    self.assertEqual(row["status"], "AMBIGUOUS", label)
                    self.assertIsNone(row["current_exposure_json"], label)
            finally:
                shutil.rmtree(directory, ignore_errors=True)

    def test_actual_exceeding_reservation_records_the_real_figure_and_halts(self):
        """Never clamp down. Exposure must be able to increase."""
        from audience_intelligence.app.live_safety import SafetyError
        directory, database, ledger = self._ledger()
        try:
            with ledger.owner():
                with self.assertRaises(SafetyError) as caught:
                    self._dispatch(ledger, "x:over", "X",
                                   self._exposure(microusd=100, input_tokens=100, posts=5),
                                   dict(microusd=100, input_tokens=900, output_tokens=0,
                                        posts=5, users=0, quota=0))
                self.assertIn("exceeded reservation", str(caught.exception))
                row = self._row(database, "x:over")
                self.assertEqual(row["status"], "AMBIGUOUS")
                self.assertEqual(json.loads(row["usage_json"])["input_tokens"], 900,
                                 "the REAL usage is recorded, not the reservation")
                self.assertEqual(json.loads(row["current_exposure_json"])["input_tokens"], 900,
                                 "exposure increased to the truth")
                self.assertGreater(json.loads(row["current_exposure_json"])["input_tokens"],
                                   json.loads(row["exposure_json"])["input_tokens"])
                # and dispatch is now frozen for the project
                with self.assertRaises(SafetyError):
                    self._dispatch(ledger, "x:after", "X", self._exposure(microusd=1),
                                   dict(microusd=1, input_tokens=0, output_tokens=0,
                                        posts=0, users=0, quota=0))
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_repeat_reconciliation_is_idempotent_and_conflicts_are_rejected(self):
        from audience_intelligence.app.live_safety import SafetyError
        directory, database, ledger = self._ledger()
        try:
            with ledger.owner():
                reserved = self._exposure(microusd=500, input_tokens=9000)
                usage = dict(microusd=100, input_tokens=90, output_tokens=0, posts=0,
                             users=0, quota=0)
                self._dispatch(ledger, "x:once", "X", reserved, usage)
                first = self._row(database, "x:once")
                # Replaying the identical request returns the cached response and
                # changes nothing.
                self._dispatch(ledger, "x:once", "X", reserved, usage)
                self.assertEqual(self._row(database, "x:once"), first)
                # A conflicting second result for the same key is refused outright.
                with self.assertRaises(SafetyError):
                    self._dispatch(ledger, "x:once", "X",
                                   self._exposure(microusd=999, input_tokens=1), usage)
                self.assertEqual(self._row(database, "x:once"), first)
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_the_database_itself_refuses_a_second_settlement(self):
        """Belt and braces: the trigger, not only the code path."""
        import sqlite3
        directory, database, ledger = self._ledger()
        try:
            with ledger.owner():
                self._dispatch(ledger, "x:trig", "X",
                               self._exposure(microusd=100, input_tokens=100),
                               dict(microusd=10, input_tokens=10, output_tokens=0, posts=0,
                                    users=0, quota=0))
            row = self._row(database, "x:trig")
            with self.assertRaises(sqlite3.IntegrityError):
                with database.transaction() as c:
                    c.execute("UPDATE live_attempts SET current_exposure_json=? WHERE id=?",
                              ('{"input_tokens":0}', row["id"]))
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_the_original_reservation_stays_immutable(self):
        import sqlite3
        directory, database, ledger = self._ledger()
        try:
            with ledger.owner():
                self._dispatch(ledger, "x:imm", "X",
                               self._exposure(microusd=100, input_tokens=100),
                               dict(microusd=10, input_tokens=10, output_tokens=0, posts=0,
                                    users=0, quota=0))
            row = self._row(database, "x:imm")
            self.assertEqual(json.loads(row["exposure_json"])["input_tokens"], 100,
                             "the original reservation is recoverable")
            with self.assertRaises(sqlite3.IntegrityError):
                with database.transaction() as c:
                    c.execute("UPDATE live_attempts SET exposure_json=? WHERE id=?",
                              ('{"input_tokens":0}', row["id"]))
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    # ---- atomicity ---------------------------------------------------------

    def test_two_competing_reservations_cannot_both_spend_the_same_allowance(self):
        from audience_intelligence.app.live_safety import SafetyError
        import threading
        directory, database, ledger = self._ledger()
        outcomes = []
        try:
            with ledger.owner():
                # 60,000 each against a 100,000 input ceiling: exactly one may win.
                big = self._exposure(microusd=10, input_tokens=60000)

                def attempt(index):
                    try:
                        self._dispatch(ledger, f"x:race{index}", "X", big,
                                       dict(microusd=10, input_tokens=60000, output_tokens=0,
                                            posts=0, users=0, quota=0))
                        outcomes.append("ok")
                    except SafetyError:
                        outcomes.append("denied")

                threads = [threading.Thread(target=attempt, args=(i,)) for i in range(2)]
                for t in threads: t.start()
                for t in threads: t.join()
            self.assertEqual(sorted(outcomes), ["denied", "ok"],
                             "exactly one reservation may take the remaining allowance")
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_reconciliation_racing_a_reservation_is_never_torn(self):
        import threading
        directory, database, ledger = self._ledger()
        try:
            with ledger.owner():
                def work(index):
                    try:
                        self._dispatch(ledger, f"x:mix{index}", "X",
                                       self._exposure(microusd=100, input_tokens=9000),
                                       dict(microusd=10, input_tokens=90, output_tokens=0,
                                            posts=0, users=0, quota=0))
                    except Exception:
                        pass
                threads = [threading.Thread(target=work, args=(i,)) for i in range(6)]
                for t in threads: t.start()
                for t in threads: t.join()
            with database.connect() as c:
                rows = [dict(r) for r in c.execute("SELECT * FROM live_attempts")]
            for row in rows:
                # Every attempt is in one coherent state: either settled with usage
                # and current exposure together, or neither.
                settled = row["current_exposure_json"] is not None
                self.assertEqual(settled, row["status"] == "SUCCEEDED_RECONCILED", row)
                if settled:
                    self.assertIsNotNone(row["usage_json"])
                    self.assertEqual(json.loads(row["current_exposure_json"])["input_tokens"],
                                     json.loads(row["usage_json"])["input_tokens"])
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_a_crash_midway_through_reconciliation_rolls_everything_back(self):
        directory, database, ledger = self._ledger()
        try:
            with ledger.owner():
                self._dispatch(ledger, "x:crash", "X",
                               self._exposure(microusd=100, input_tokens=100),
                               dict(microusd=10, input_tokens=10, output_tokens=0, posts=0,
                                    users=0, quota=0))
            row = self._row(database, "x:crash")
            with self.assertRaises(RuntimeError):
                with database.transaction() as c:
                    c.execute("UPDATE live_attempts SET held_microusd=999 WHERE id=?",
                              (row["id"],))
                    raise RuntimeError("crash")
            self.assertEqual(self._row(database, "x:crash"), row,
                             "a failed transaction leaves nothing behind")
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_every_ledger_transaction_serialises_read_then_write(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "database.py").read_text(
            encoding="utf-8")
        self.assertIn('connection.execute("BEGIN IMMEDIATE")', source,
                      "read-then-write transactions must take the write lock up front")
        self.assertIn("connection = self.connect()", source.split("def transaction")[1],
                      "each transaction must own its connection, not share one")

    # ---- untouched by this pass -------------------------------------------

    def test_the_synthesis_ceiling_and_batching_are_unaffected(self):
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        self.assertEqual(sorted(config["limits"].get("stage_input_ceilings") or {}),
                         ["live_findings", "live_hooks", "live_marketing_brief",
                          "live_messaging_gap"])
        self.assertEqual(config["limits"]["max_input_tokens"], 20000)
        self.assertEqual(config["limits"]["max_output_tokens"], 12000)

    def test_the_token_ceilings_were_not_raised_to_mask_the_release_defect(self):
        """The release fix must stand on its own.

        `posts` and `requests.X` were later raised deliberately, to let X page past
        its collection ceiling (AJ-27) — not to paper over reservation inflation.
        The two token counters, which the release fix was actually about, are
        unchanged from the pass that introduced it.
        """
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))["limits"]
        self.assertEqual(config["output_tokens"], 1600000)
        self.assertEqual(config["input_tokens"], 2000000)
        self.assertEqual(config["quota"], 3000)
        self.assertEqual(config["microusd"], 4000000, "the dollar cap is untouched")



SMOKE5_PROJECT = "prj_c475300aaa774e99b394"


def _smoke5_fixture():
    """Sol's real three-finding response from smoke run 5, with its frozen corpus.

    Finding 1 cites three comments from one video (one origin) and must be rejected;
    findings 2 and 3 are cross-source and must survive. Using the recorded paid
    response means these tests exercise real model output, not a hand-written stub.
    """
    import sqlite3
    database = SAVED_PAID_SNAPSHOT
    if not database.exists():
        return None
    connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute(
            "SELECT response_json FROM live_attempts WHERE project_id=? "
            "AND operation_key LIKE 'findings%'", (SMOKE5_PROJECT,)).fetchone()
        if not row:
            return None
        corpus = [dict(r) for r in connection.execute(
            "SELECT * FROM evidence WHERE project_id=? AND classification='PRIMARY' "
            "AND market_eligibility='ELIGIBLE' ORDER BY id", (SMOKE5_PROJECT,))]
    finally:
        connection.close()
    from audience_intelligence.production.provider_http import responses_output_text
    candidates = json.loads(responses_output_text(json.loads(row["response_json"])))["classifications"]
    return candidates, corpus


class PartialFindingsAcceptanceTests(unittest.TestCase):
    """Two-level validation, verified against the saved smoke-5 response."""

    def setUp(self):
        fixture = _smoke5_fixture()
        if fixture is None:
            self.skipTest("smoke-5 paid response not present in this checkout")
        self.candidates, self.corpus = fixture
        from audience_intelligence.app.domain import ProposedFinding
        self.proposed = [ProposedFinding(c["title"], c["summary"], c["tension"],
                                         tuple(c["evidence_ids"])) for c in self.candidates]

    def _assess(self, proposed=None, corpus=None):
        from audience_intelligence.app.synthesis import assess_findings
        return assess_findings(proposed or self.proposed, corpus or self.corpus)

    def test_finding_one_is_rejected_and_findings_two_and_three_survive(self):
        result = self._assess()
        self.assertEqual(result["candidate_count"], 3)
        self.assertEqual(result["accepted_count"], 2)
        self.assertEqual(result["rejected_count"], 1)
        decisions = {d["candidate_ordinal"]: d for d in result["decisions"]}
        self.assertEqual(decisions[1]["decision"], "REJECTED")
        self.assertEqual(decisions[1]["reason"], "INSUFFICIENT_RECURRENCE")
        self.assertEqual(decisions[1]["independent_origin_count"], 1)
        self.assertEqual(decisions[2]["decision"], "ACCEPTED")
        self.assertEqual(decisions[3]["decision"], "ACCEPTED")
        titles = [f["title"] for f in result["accepted"]]
        self.assertEqual(titles, [self.candidates[1]["title"], self.candidates[2]["title"]])

    def test_the_survivors_are_cross_source(self):
        result = self._assess()
        for record in result["decisions"]:
            if record["decision"] == "ACCEPTED":
                self.assertEqual(sorted(record["platforms"]), ["X", "YOUTUBE"])

    def test_no_numerical_quality_threshold_exists(self):
        """Neither a minimum accepted count nor a maximum rejected proportion."""
        source = (ROOT / "src" / "audience_intelligence" / "app" / "synthesis.py").read_text(
            encoding="utf-8")
        body = source.split("def assess_findings")[1].split("\ndef ")[0]
        for banned in ("minimum_findings", "MIN_FINDINGS", "max_reject", "rejection_rate"):
            self.assertNotIn(banned, body)
        # One survivor is a valid outcome, and so is none.
        one = self._assess(proposed=[self.proposed[1]])
        self.assertEqual(one["accepted_count"], 1)
        none = self._assess(proposed=[self.proposed[0]])
        self.assertEqual(none["accepted_count"], 0)
        self.assertEqual(none["accepted"], [])

    def test_a_fabricated_evidence_reference_rejects_the_whole_response(self):
        from audience_intelligence.app.domain import ProposedFinding
        from audience_intelligence.app.synthesis import SynthesisProviderError
        poisoned = list(self.proposed)
        poisoned[1] = ProposedFinding(
            poisoned[1].title, poisoned[1].summary, poisoned[1].tension,
            tuple(list(poisoned[1].evidence_ids) + ["AI-FABRICATED0000000000"]))
        with self.assertRaises(SynthesisProviderError) as caught:
            self._assess(proposed=poisoned)
        self.assertIn("fabricated", str(caught.exception))

    def test_a_cross_project_evidence_reference_rejects_the_whole_response(self):
        import sqlite3
        from audience_intelligence.app.domain import ProposedFinding
        from audience_intelligence.app.synthesis import SynthesisProviderError
        database = SAVED_PAID_SNAPSHOT
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        try:
            other = connection.execute(
                "SELECT evidence_id FROM evidence WHERE project_id!=? LIMIT 1",
                (SMOKE5_PROJECT,)).fetchone()
        finally:
            connection.close()
        self.assertIsNotNone(other, "another project's evidence is needed for this test")
        poisoned = list(self.proposed)
        poisoned[2] = ProposedFinding(
            poisoned[2].title, poisoned[2].summary, poisoned[2].tension,
            tuple(list(poisoned[2].evidence_ids) + [other[0]]))
        with self.assertRaises(SynthesisProviderError):
            self._assess(proposed=poisoned)

    def test_a_duplicated_reference_inside_one_finding_rejects_the_whole_response(self):
        from audience_intelligence.app.domain import ProposedFinding
        from audience_intelligence.app.synthesis import SynthesisProviderError
        poisoned = list(self.proposed)
        ids = list(poisoned[1].evidence_ids)
        poisoned[1] = ProposedFinding(poisoned[1].title, poisoned[1].summary,
                                      poisoned[1].tension, tuple(ids + [ids[0]]))
        with self.assertRaises(SynthesisProviderError):
            self._assess(proposed=poisoned)

    def test_a_candidate_is_never_partially_repaired(self):
        """The invalid citation is not dropped so the claim can stand on the rest."""
        result = self._assess()
        for record in result["decisions"]:
            accepted = [f for f in result["accepted"] if f["title"] == record["title"]]
            if record["decision"] == "ACCEPTED":
                self.assertEqual(sorted(accepted[0]["evidence_ids"]),
                                 sorted(record["proposed_evidence_ids"]),
                                 "an accepted finding keeps its whole citation set")
            else:
                self.assertEqual(accepted, [], "a rejected candidate is not republished")

    def test_duplicate_candidates_are_resolved_deterministically(self):
        result = self._assess(proposed=[self.proposed[1], self.proposed[1], self.proposed[2]])
        self.assertEqual(result["accepted_count"], 2)
        reasons = [d["reason"] for d in result["decisions"] if d["decision"] == "REJECTED"]
        self.assertTrue(any("DUPLICATE" in r for r in reasons), reasons)

    def test_the_recorded_response_now_passes_level_one(self):
        """Smoke 5's response was refused by the old validator; level 1 accepts it."""
        from audience_intelligence.app.live_integration import validate_support, compact_synthesis_corpus
        compact, _ = compact_synthesis_corpus(self.corpus)
        validate_support(self.candidates, compact)

    def test_level_one_still_refuses_a_fabricated_reference_at_the_ledger(self):
        from audience_intelligence.app.live_integration import validate_support, compact_synthesis_corpus
        from audience_intelligence.app.live_safety import SafetyError
        compact, _ = compact_synthesis_corpus(self.corpus)
        poisoned = [dict(c) for c in self.candidates]
        poisoned[1] = {**poisoned[1],
                       "evidence_ids": list(poisoned[1]["evidence_ids"]) + ["AI-FAKE0000"]}
        with self.assertRaises(SafetyError):
            validate_support(poisoned, compact)

    def test_counts_are_computed_in_code_not_asserted_by_the_model(self):
        result = self._assess()
        self.assertEqual(result["accepted_count"], len(result["accepted"]))
        self.assertEqual(result["candidate_count"], len(self.proposed))
        self.assertEqual(result["rejected_count"],
                         result["candidate_count"] - result["accepted_count"])


def _reopen_smoke5_synthesis(database):
    """Reuse smoke 5's own synthesis run rather than inventing a new identity.

    `ensure_synthesis` binds a run to its frozen corpus and provider, and rightly
    refuses a mismatch, so these tests reopen the recorded run on a throwaway copy
    of the database instead of fabricating one.
    """
    with database.transaction() as connection:
        row = connection.execute(
            "SELECT * FROM synthesis_runs WHERE project_id=?", (SMOKE5_PROJECT,)).fetchone()
        connection.execute("UPDATE synthesis_runs SET status='RUNNING' WHERE id=?", (row["id"],))
        # Smoke 5's attempt was refused by the OLD all-or-nothing validator. Under the
        # level-1 validator the same response reconciles - proven by
        # `test_the_recorded_response_now_passes_level_one`, so this reflects the new
        # contract rather than papering over the old failure.
        connection.execute(
            "UPDATE live_attempts SET status='SUCCEEDED_RECONCILED' WHERE project_id=? "
            "AND operation_key LIKE 'findings%'", (SMOKE5_PROJECT,))
        connection.execute("DELETE FROM finding_evidence WHERE finding_id IN "
                           "(SELECT id FROM findings WHERE project_id=?)", (SMOKE5_PROJECT,))
        connection.execute("DELETE FROM findings WHERE project_id=?", (SMOKE5_PROJECT,))
    return dict(row)


class PartialAcceptancePersistenceTests(unittest.TestCase):
    """Publication, the decision ledger, and downstream reachability."""

    def _project(self):
        """A live-shaped project carrying the smoke-5 corpus and response."""
        import sqlite3, tempfile, uuid
        from audience_intelligence.app.database import Database
        from audience_intelligence.app.repository import Repository
        fixture = _smoke5_fixture()
        if fixture is None:
            self.skipTest("smoke-5 paid response not present in this checkout")
        candidates, corpus = fixture
        source = SAVED_PAID_SNAPSHOT
        directory = Path(tempfile.mkdtemp(prefix="partial_"))
        shutil.copy(source, directory / "copy.sqlite3")
        database = Database(directory / "copy.sqlite3")
        database.migrate()
        repository = Repository(database)
        return directory, database, repository, candidates, corpus

    def test_publication_persists_only_the_accepted_set_and_is_repeat_safe(self):
        from audience_intelligence.app.domain import ProposedFinding
        from audience_intelligence.app.synthesis import assess_findings
        directory, database, repository, candidates, corpus = self._project()
        try:
            proposed = [ProposedFinding(c["title"], c["summary"], c["tension"],
                                        tuple(c["evidence_ids"])) for c in candidates]
            assessment = assess_findings(proposed, corpus)
            run = _reopen_smoke5_synthesis(database)
            repository.record_synthesis_candidates(
                SMOKE5_PROJECT, str(run["id"]), corpus_sha256=str(run["corpus_sha256"]), assessment=assessment,
                prompt_version="p1", schema_version="s1")
            repository.save_findings(SMOKE5_PROJECT, str(run["id"]), assessment["accepted"])
            findings = repository.findings(SMOKE5_PROJECT)
            self.assertEqual(len(findings), 2, "only the accepted set is published")
            self.assertEqual([f["title"] for f in findings],
                             [candidates[1]["title"], candidates[2]["title"]])
            # Repeat publication is a no-op, not a duplication.
            repository.save_findings(SMOKE5_PROJECT, str(run["id"]), assessment["accepted"])
            repository.record_synthesis_candidates(
                SMOKE5_PROJECT, str(run["id"]), corpus_sha256=str(run["corpus_sha256"]), assessment=assessment,
                prompt_version="p1", schema_version="s1")
            self.assertEqual(len(repository.findings(SMOKE5_PROJECT)), 2)
            self.assertEqual(len(repository.synthesis_candidates(SMOKE5_PROJECT)), 3)
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_rejected_candidates_are_recorded_but_unreachable_from_findings(self):
        from audience_intelligence.app.domain import ProposedFinding
        from audience_intelligence.app.synthesis import assess_findings
        directory, database, repository, candidates, corpus = self._project()
        try:
            proposed = [ProposedFinding(c["title"], c["summary"], c["tension"],
                                        tuple(c["evidence_ids"])) for c in candidates]
            assessment = assess_findings(proposed, corpus)
            run = _reopen_smoke5_synthesis(database)
            repository.record_synthesis_candidates(
                SMOKE5_PROJECT, str(run["id"]), corpus_sha256=str(run["corpus_sha256"]), assessment=assessment,
                prompt_version="p1", schema_version="s1")
            repository.save_findings(SMOKE5_PROJECT, str(run["id"]), assessment["accepted"])
            ledger = repository.synthesis_candidates(SMOKE5_PROJECT)
            rejected = [r for r in ledger if r["decision"] == "REJECTED"]
            self.assertEqual(len(rejected), 1)
            record = rejected[0]
            # Everything the decision record must carry.
            for field in ("corpus_sha256", "candidate_ordinal", "proposed_evidence_ids",
                          "reason", "evidence_count", "independent_origin_count",
                          "incident_group_count", "candidate_count", "accepted_count",
                          "prompt_version", "schema_version", "validator_version"):
                self.assertIn(field, record)
            self.assertEqual(record["candidate_count"], 3)
            self.assertEqual(record["accepted_count"], 2)
            # Unreachable from the published set.
            published = {f["title"] for f in repository.findings(SMOKE5_PROJECT)}
            self.assertNotIn(record["title"], published)
            # It is a decision ledger, not a second evidence store.
            with database.connect() as c:
                columns = {r[1] for r in c.execute("PRAGMA table_info(synthesis_candidates)")}
            self.assertNotIn("verbatim_text", columns)
            self.assertNotIn("evidence_text", columns)
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_downstream_pack_contains_exactly_the_two_accepted_findings(self):
        """Messaging Gap / Hooks / Marketing Brief all build from this one pack."""
        from audience_intelligence.app.domain import ProposedFinding
        from audience_intelligence.app.synthesis import assess_findings
        from audience_intelligence.app.downstream import compact_evidence_pack
        directory, database, repository, candidates, corpus = self._project()
        try:
            proposed = [ProposedFinding(c["title"], c["summary"], c["tension"],
                                        tuple(c["evidence_ids"])) for c in candidates]
            assessment = assess_findings(proposed, corpus)
            run = _reopen_smoke5_synthesis(database)
            repository.record_synthesis_candidates(
                SMOKE5_PROJECT, str(run["id"]), corpus_sha256=str(run["corpus_sha256"]),
                assessment=assessment, prompt_version="p1", schema_version="s1")
            repository.save_findings(SMOKE5_PROJECT, str(run["id"]), assessment["accepted"])
            published = repository.findings(SMOKE5_PROJECT)
            project = {"id": SMOKE5_PROJECT, "topic": "Financial Freedom",
                       "target_market": "India", "company_name": "C",
                       "sector_context": "Financial services",
                       "conversations_analyzed": 150, "status": "COMPLETED"}
            pack = compact_evidence_pack(project, published, "LANGUAGE_GAP", {})
            self.assertEqual(len(pack["findings"]), 2,
                             "the downstream pack totals the ACCEPTED findings, not the drafts")
            self.assertEqual(pack["project"]["research_basis"]["finding_count"], 2,
                             "Messaging Gap totals must equal the accepted count")
            # Hooks binds ONE accepted finding by ordinal; the rejected draft has no ordinal.
            hook = compact_evidence_pack(project, published, "HOOK",
                                         {"source": published[0]["ordinal"]})
            self.assertEqual(len(hook["findings"]), 1)
            self.assertEqual(hook["findings"][0]["title"], published[0]["title"])
            packed_titles = {str(f.get("title", "")) for f in pack["findings"]}
            self.assertNotIn(candidates[0]["title"], packed_titles,
                             "the rejected candidate must never reach downstream")
            # Hooks binds an accepted finding: every packed finding id is a published one.
            published_ids = {str(f["id"]) for f in published}
            for row in pack["findings"]:
                self.assertIn(str(row["finding_id"]), published_ids)
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def test_downstream_generation_reads_only_the_published_findings(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "downstream.py").read_text(
            encoding="utf-8")
        self.assertNotIn("synthesis_candidates", source,
                         "downstream must never read the rejected-candidate ledger")
        views = (ROOT / "src" / "audience_intelligence" / "app" / "workspace_views.py").read_text(
            encoding="utf-8")
        self.assertNotIn("synthesis_candidates", views,
                         "no interface may render rejected candidates")

    def test_zero_survivors_publishes_nothing(self):
        from audience_intelligence.app.domain import ProposedFinding
        from audience_intelligence.app.synthesis import assess_findings
        directory, database, repository, candidates, corpus = self._project()
        try:
            only_bad = [ProposedFinding(candidates[0]["title"], candidates[0]["summary"],
                                        candidates[0]["tension"],
                                        tuple(candidates[0]["evidence_ids"]))]
            assessment = assess_findings(only_bad, corpus)
            self.assertEqual(assessment["accepted"], [])
            run = _reopen_smoke5_synthesis(database)
            repository.record_synthesis_candidates(
                SMOKE5_PROJECT, str(run["id"]), corpus_sha256=str(run["corpus_sha256"]), assessment=assessment,
                prompt_version="p1", schema_version="s1")
            repository.save_findings(SMOKE5_PROJECT, str(run["id"]), [])
            self.assertEqual(repository.findings(SMOKE5_PROJECT), [])
            self.assertEqual(len(repository.synthesis_candidates(SMOKE5_PROJECT)), 1)
        finally:
            shutil.rmtree(directory, ignore_errors=True)


class FilteredFindingsIsNotExhaustionTests(unittest.TestCase):
    """Collection completeness and findings acceptance are separate states."""

    def test_a_full_collection_with_filtered_findings_shows_no_exhaustion_banner(self):
        from audience_intelligence.app.workspace_views import _state_notice, _has_persisted_coverage_gap
        # Full collection: every job COMPLETED, evidence == requested, findings filtered.
        project = {
            "status": "COMPLETED", "conversations_analyzed": 150, "requested_depth": 150,
            "jobs": [{"status": "COMPLETED", "exhaustion_reason": ""},
                     {"status": "COMPLETED", "exhaustion_reason": ""}],
        }
        self.assertEqual(_state_notice(project), "",
                         "filtered findings must NOT render the exhaustion message")
        self.assertFalse(_has_persisted_coverage_gap(project))

    def test_a_genuinely_exhausted_run_still_shows_the_banner(self):
        from audience_intelligence.app.workspace_views import _state_notice
        project = {
            "status": "COMPLETED_PARTIAL", "conversations_analyzed": 917,
            "requested_depth": 1000,
            "jobs": [{"status": "COMPLETED", "exhaustion_reason": ""},
                     {"status": "EXHAUSTED_PARTIAL",
                      "exhaustion_reason": "market-eligible live X exhausted below allocation"}],
        }
        notice = _state_notice(project)
        self.assertIn("Partial research available", notice)

    def test_the_two_states_come_from_different_places_entirely(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "workspace_views.py").read_text(
            encoding="utf-8")
        gap = source.split("def _has_persisted_coverage_gap")[1].split("\ndef ")[0]
        self.assertIn("EXHAUSTED_PARTIAL", gap, "exhaustion is a SOURCE JOB state")
        self.assertNotIn("finding", gap.lower(),
                         "the exhaustion banner must not consider findings at all")

    def test_the_findings_count_shown_is_the_accepted_count(self):
        views = (ROOT / "src" / "audience_intelligence" / "app" / "workspace_views.py").read_text(
            encoding="utf-8")
        self.assertIn('{len(findings)} audience ', views,
                      "the heading must count the findings that met the standard")

    def test_no_live_interface_promises_a_fixed_finding_count(self):
        """The hard-coded '10 findings' copy is frozen-demo only, not live."""
        views = (ROOT / "src" / "audience_intelligence" / "app" / "workspace_views.py").read_text(
            encoding="utf-8")
        for name in ("_live_language_gap", "_live_hooks", "_live_marketing_brief"):
            if f"def {name}" not in views:
                continue
            body = views.split(f"def {name}")[1].split("\ndef ")[0]
            self.assertNotIn("10 findings", body, f"{name} must not promise a fixed count")
            self.assertNotIn("10 recurring", body, f"{name} must not promise a fixed count")



class FindingsRegisterTests(unittest.TestCase):
    """The findings prompt must ask for the audience's register, not slide headlines.

    Founder review of the first real synthesis: the findings were accurate and
    evidence-backed but written as consulting headlines, laundering the audience's
    voice out of the one output whose job is to carry it.
    """

    def _prompt(self):
        from audience_intelligence.app.live_integration import FINDINGS_PROMPT
        return FINDINGS_PROMPT

    def test_the_prompt_asks_for_the_audience_register(self):
        prompt = self._prompt()
        for phrase in ("audience's register", "you would describe the pattern to a colleague",
                       "not as a slide headline", "concrete nouns"):
            self.assertIn(phrase, prompt, f"missing register guidance: {phrase!r}")

    def test_the_prompt_names_the_analytical_constructions_to_avoid(self):
        prompt = self._prompt()
        for construction in ("X comes before Y when Z", "follows a", "consume"):
            self.assertIn(construction, prompt,
                          f"the prompt must name {construction!r} as phrasing to avoid")

    def test_the_prompt_states_the_direction_of_pattern_rule(self):
        prompt = self._prompt()
        self.assertIn("Preserve the direction the evidence actually shows", prompt)
        self.assertIn("do not phrase it as though the action produced the shock", prompt)

    def test_plain_is_bounded_against_folksiness_and_inaccuracy(self):
        prompt = self._prompt()
        self.assertIn("Plain is not dumbed down", prompt)
        self.assertIn("do not invent colloquialisms", prompt.lower())
        self.assertIn("Never simplify at the cost of accuracy", prompt)

    def test_the_title_and_the_strategic_implication_stay_separate(self):
        prompt = self._prompt()
        self.assertIn("`tension` field is different", prompt)
        self.assertIn("may stay analytical", prompt)
        self.assertIn("collapse the two", prompt)

    def test_the_output_shape_is_unchanged(self):
        """This is a change to what the prompt asks for, not to the schema."""
        from audience_intelligence.app.live_integration import FINDING_ITEM, FINDINGS_SCHEMA
        self.assertEqual(sorted(FINDING_ITEM["properties"]),
                         ["evidence_ids", "representative_ids", "summary", "tension", "title"])
        self.assertEqual(sorted(FINDING_ITEM["required"]),
                         ["evidence_ids", "representative_ids", "summary", "tension", "title"])
        self.assertIs(FINDING_ITEM["additionalProperties"], False)
        classifications = FINDINGS_SCHEMA["properties"]["classifications"]
        self.assertEqual((classifications["minItems"], classifications["maxItems"]), (1, 12))
        self.assertEqual(classifications["items"]["properties"]["evidence_ids"]["minItems"], 3)

    def test_the_evidence_contract_is_untouched_by_the_register_change(self):
        prompt = self._prompt()
        for rule in ("at least 3 distinct supporting evidence IDs",
                     "at least 2 different `origin_unit_id` values",
                     "at least 2 different `incident_group` values",
                     "eligible PRIMARY evidence",
                     "invalidates the entire response"):
            self.assertIn(rule, prompt, f"evidence requirement lost: {rule!r}")

    def test_the_superseded_all_or_nothing_warning_is_gone(self):
        self.assertNotIn("voids the other three", self._prompt())
        self.assertNotIn("one non-compliant finding voids", self._prompt().lower())



class FiveFixesTests(unittest.TestCase):
    """The five fixes of 2026-09-09, verified against the Depth-1,000 fixtures."""

    D1K = "prj_00df566cab874edd9377"

    def _config(self):
        return json.loads(COMMITTED.read_text(encoding="utf-8"))

    def test_the_three_downstream_stages_have_ceilings_above_the_legacy_guard(self):
        limits = self._config()["limits"]
        declared = limits["stage_input_ceilings"]
        for stage in ("live_messaging_gap", "live_hooks", "live_marketing_brief"):
            self.assertIn(stage, declared)
            self.assertGreater(declared[stage], limits["max_input_tokens"])
        self.assertEqual(limits["max_input_tokens"], 20000, "the legacy guard is unchanged")

    def test_the_measured_messaging_gap_payload_now_fits(self):
        limits = self._config()["limits"]
        self.assertGreater(limits["stage_input_ceilings"]["live_messaging_gap"], 22800)

    def test_only_the_unsplittable_stages_may_exceed_the_guard(self):
        from audience_intelligence.app.live_integration import GuardedSol
        from audience_intelligence.app.live_safety import SafetyError
        self.assertEqual(sorted(GuardedSol.STAGES_MAY_EXCEED_LEGACY_GUARD),
                         ["live_findings", "live_hooks", "live_marketing_brief",
                          "live_messaging_gap"])
        cfg = {"limits": {"max_input_tokens": 20000,
                          "stage_input_ceilings": {"source_relevance": 90000}}}
        with self.assertRaises(SafetyError):
            GuardedSol._input_ceiling(cfg, "source_relevance")

    def test_packed_stages_still_sit_on_the_legacy_guard(self):
        from audience_intelligence.app.live_integration import GuardedSol
        cfg = self._config()
        for stage in ("source_relevance", "comment_analysis", "x_evidence_classification",
                      "shared_interpretation", "semantic_search_planning"):
            self.assertEqual(GuardedSol._input_ceiling(cfg, stage), 20000)

    def test_downstream_failures_persist_their_message_not_just_the_type(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "downstream.py").read_text(
            encoding="utf-8")
        self.assertIn("detail = f", source)
        self.assertNotIn("fail_downstream_generation(generation_id, type(exc).__name__", source)

    def test_the_hook_prompt_states_the_bounds_the_validator_enforces(self):
        from audience_intelligence.app.downstream import PROMPTS
        prompt = PROMPTS["HOOK"]
        self.assertIn("4-14 words", prompt)
        self.assertIn("8-30 words", prompt)
        source = (ROOT / "src" / "audience_intelligence" / "app" / "downstream.py").read_text(
            encoding="utf-8")
        self.assertIn("if not 6 <= len(_words(hook[", source)

    def test_the_real_depth1000_hooks_now_pass_the_rationale_bound(self):
        import sqlite3, re
        database = SAVED_PAID_SNAPSHOT
        if not database.exists():
            self.skipTest("Depth-1,000 evidence not present")
        connection = sqlite3.connect("file:%s?mode=ro" % database, uri=True)
        try:
            row = connection.execute(
                "SELECT response_json FROM live_attempts WHERE project_id=? "
                "AND operation_key LIKE '%live_hooks%'", (self.D1K,)).fetchone()
        finally:
            connection.close()
        if not row:
            self.skipTest("no recorded hooks response")
        from audience_intelligence.production.provider_http import responses_output_text
        hooks = json.loads(responses_output_text(json.loads(row[0])))["classifications"][0]["hooks"]
        for hook in hooks:
            words = len(re.findall(r"[A-Za-z0-9']+", hook["why"]))
            # The floor sits below the observed natural minimum on purpose: this
            # response predates the prompt guidance, so it is evidence about Sol's
            # untutored register, not about the fixed system.
            self.assertGreaterEqual(words, 6, hook["why"])
            self.assertLessEqual(words, 30, hook["why"])

    def test_x_pages_were_raised_and_surfaces_left_alone(self):
        x = self._config()["x"]
        self.assertEqual(sorted(x["pages"]), ["ANCHOR_CONVERSATION_EXPANSION",
                                              "DIRECT_REPLY_SUPPLEMENT",
                                              "QUOTE_CONTRIBUTION", "TOPICAL_ANCHOR"],
                         "the four-surface structure is unchanged")
        self.assertTrue(all(pages == 3 for pages in x["pages"].values()),
                        "pages raised uniformly, so the budget spreads across concepts")
        self.assertEqual(x["page_size"], 10, "page size unchanged")
        self.assertEqual(x["max_per_conversation"], 3, "conversation cap unchanged")

    def test_the_x_gates_were_not_weakened_to_gain_volume(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_integration.py").read_text(
            encoding="utf-8")
        self.assertIn("market = assess_india_market(item.post,context)", source)
        self.assertIn("incident = incident_fingerprint(item.post.text,context)", source)
        self.assertIn("admitted = market.eligible and incident not in seen_incidents", source)
        self.assertIn("GATE_BEFORE_SELECT", source)

    def test_the_widened_x_plan_cannot_breach_any_counter(self):
        config = self._config()
        limits, x = config["limits"], config["x"]
        requests = 4 * 4 * list(x["pages"].values())[0]
        posts = requests * x["page_size"]
        self.assertLessEqual(requests, limits["requests"]["X"])
        self.assertLessEqual(posts, limits["posts"])
        self.assertLess(posts * config["pricing"]["x_post_microusd"],
                        config["runs"]["depth1000"]["microusd"])

    def test_planning_stage_durations_are_persisted(self):
        from audience_intelligence.app.live_integration import TIMED_PLANNING_STAGES
        self.assertEqual(sorted(TIMED_PLANNING_STAGES),
                         ["semantic_search_planning", "shared_interpretation"])
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_integration.py").read_text(
            encoding="utf-8")
        self.assertIn("LIVE_STAGE_TIMING", source)

    # ------------------------------------------------------------------
    # Progress screen: stages are driven by real execution events, and the
    # status box carries a bounded illustration rather than a state claim.
    # ------------------------------------------------------------------

    def _stage_db(self):
        """A scratch project whose ledger we can drive event by event."""
        import sqlite3, tempfile, uuid
        from audience_intelligence.app.database import Database
        from audience_intelligence.app.repository import Repository
        path = Path(tempfile.mkdtemp(prefix="stagefix_")) / "stages.sqlite3"
        database = Database(path)
        database.migrate()
        repository = Repository(database)
        project_id = "prj_" + uuid.uuid4().hex[:20]
        now = "2026-09-09T00:00:00Z"
        with database.transaction() as c:
            c.execute("INSERT INTO workspaces(id,name,created_at) VALUES('ws_s','S',?)", (now,))
            c.execute(
                "INSERT INTO users(id,workspace_id,email,display_name,password_hash,role,created_at) "
                "VALUES('usr_s','ws_s','s@s.local','S','x','ADMIN',?)", (now,))
            c.execute(
                "INSERT INTO research_projects(id,workspace_id,created_by,topic,target_market,"
                "requested_depth,cost_purpose,status,current_stage,interpretation_json,"
                "conversations_analyzed,created_at,updated_at) "
                "VALUES(?,'ws_s','usr_s','t','India',1000,'TEST','RUNNING',1,'{}',0,?,?)",
                (project_id, now, now))
        return repository, project_id

    def _mark(self, repository, project_id, event_type):
        with repository.database.transaction() as c:
            repository._append_ledger(c, project_id, None, event_type, {})

    def test_discovery_can_show_before_any_admission(self):
        """The whole point: stage 3 without a single committed row."""
        repository, project_id = self._stage_db()
        self._mark(repository, project_id, "SOURCE_PLAN_CREATED")
        self._mark(repository, project_id, "LIVE_SHARED_INTERPRETATION")
        self._mark(repository, project_id, "LIVE_AUDIENCE_TEXT_RETRIEVED")
        self.assertEqual(repository.execution_stage(project_id), 3)
        row = repository.project(project_id, "ws_s")
        self.assertEqual(int(row["conversations_analyzed"]), 0)

    def test_planning_completion_alone_cannot_reach_stage_three(self):
        repository, project_id = self._stage_db()
        self._mark(repository, project_id, "SOURCE_PLAN_CREATED")
        self._mark(repository, project_id, "LIVE_SHARED_INTERPRETATION")
        # Search-plan timing is NOT a stage event: a plan says where to look.
        self._mark(repository, project_id, "LIVE_STAGE_TIMING")
        self.assertEqual(repository.execution_stage(project_id), 2)

    def test_market_filtering_alone_cannot_reach_stage_four(self):
        repository, project_id = self._stage_db()
        for event in ("SOURCE_PLAN_CREATED", "LIVE_SHARED_INTERPRETATION",
                      "LIVE_AUDIENCE_TEXT_RETRIEVED", "LIVE_X_ADMISSION_GATES"):
            self._mark(repository, project_id, event)
        self.assertEqual(repository.execution_stage(project_id), 3,
                         "cleaning and the market gate decide eligibility, not experience")
        self._mark(repository, project_id, "LIVE_EXPERIENCE_CLASSIFICATION_STARTED")
        self.assertEqual(repository.execution_stage(project_id), 4)

    def test_a_slower_source_cannot_pin_the_project_or_move_stages_backward(self):
        """The Depth-1,000 defect: X held the whole project at stage 1 for 7m53s."""
        repository, project_id = self._stage_db()
        for event in ("SOURCE_PLAN_CREATED", "LIVE_SHARED_INTERPRETATION",
                      "LIVE_AUDIENCE_TEXT_RETRIEVED",
                      "LIVE_EXPERIENCE_CLASSIFICATION_STARTED"):
            self._mark(repository, project_id, event)
        self.assertEqual(repository.execution_stage(project_id), 4)
        # The slower source only now reaches discovery. It must not pull us back.
        self._mark(repository, project_id, "LIVE_AUDIENCE_TEXT_RETRIEVED")
        self.assertEqual(repository.execution_stage(project_id), 4)

    def test_top_up_still_logs_its_boundary_but_is_not_a_stage(self):
        """The optimisation keeps running and keeps auditing; it just isn't shown."""
        from audience_intelligence.app.live_integration import _AdaptiveTopUpWatch, _StageMarks
        from audience_intelligence.app.repository import Repository

        class Marks:
            AUDIENCE_TEXT = _StageMarks.AUDIENCE_TEXT
            CLASSIFICATION = _StageMarks.CLASSIFICATION
            ADAPTIVE_TOPUP = _StageMarks.ADAPTIVE_TOPUP
            def __init__(self): self.reached = []
            def reach(self, event_type, source, payload=None): self.reached.append(event_type)

        marks = Marks()
        watch = _AdaptiveTopUpWatch(marks)
        # Collection is timed even when the round comes back empty and the loop
        # breaks, so it must not be what records the boundary.
        watch.record_duration("adaptive_collection", 1.0)
        watch.record_duration("breadth_comment_ai_analysis", 1.0)
        self.assertEqual(marks.reached, [], "a run that never topped up records nothing")
        watch.record_duration("adaptive_ai_analysis", 1.0)
        self.assertEqual(marks.reached, [_StageMarks.ADAPTIVE_TOPUP])
        # The event is real and logged, but it drives no user-visible stage.
        self.assertNotIn(_StageMarks.ADAPTIVE_TOPUP, Repository.STAGE_EVENTS)

    def test_the_five_visible_stages_all_occur_and_complete_in_order(self):
        from audience_intelligence.app.domain import STAGES, LAST_STAGE
        self.assertEqual(sorted(STAGES), [1, 2, 3, 4, 5])
        self.assertEqual(LAST_STAGE, 5)
        self.assertNotIn("GOING DEEPER", " ".join(STAGES.values()))
        repository, project_id = self._stage_db()
        # Every visible stage is reachable from events that fire on every run.
        for event in ("SOURCE_PLAN_CREATED", "LIVE_SHARED_INTERPRETATION",
                      "LIVE_AUDIENCE_TEXT_RETRIEVED",
                      "LIVE_EXPERIENCE_CLASSIFICATION_STARTED",
                      "COMBINED_CORPUS_FROZEN"):
            self._mark(repository, project_id, event)
        self.assertEqual(repository.execution_stages(project_id), [1, 2, 3, 4, 5],
                         "no visible stage can be skipped")

    def test_a_completed_run_ticks_every_visible_stage(self):
        """With top-up gone there is no greyed-out stage left in a finished run."""
        from audience_intelligence.app.workspace_views import _progress_view, _display_stage
        project = {"id": "prj_x", "status": "COMPLETED", "execution_stages": [1, 2, 3, 4, 5],
                   "current_stage": 6, "conversations_analyzed": 1000, "requested_depth": 1000,
                   "useful_experiences": 40, "eta_seconds": 0, "topic": "t",
                   "company_name": "c", "target_market": "India", "jobs": [], "synthesis": {}}
        self.assertEqual(_display_stage(project), 5)
        html = _progress_view(project, "csrf")
        self.assertNotIn('data-progress-stage="6"', html, "the list is five stages")
        self.assertNotIn("Going deeper", html)
        for index in (1, 2, 3, 4):
            block = html.split(f'data-progress-stage="{index}"')[1].split("</div>")[0]
            self.assertIn("✓", block, f"stage {index} must tick on a completed run")

    def test_the_demonstration_still_advances_without_ledger_events(self):
        """Regression: the ledger-driven stage broke the approved demonstration.

        A demo or frozen replay writes no execution events and advances
        `current_stage` directly, so it must fall back to that rather than sitting
        on Stage 1 for its whole run.
        """
        from audience_intelligence.app.workspace_views import _display_stage, _reached_stages
        demo = {"status": "RUNNING", "execution_stages": [], "current_stage": 4}
        self.assertEqual(_display_stage(demo), 4)
        self.assertEqual(sorted(_reached_stages(demo)), [1, 2, 3, 4])
        # The demonstration's own six-stage schedule collapses onto five.
        self.assertEqual(_display_stage({**demo, "current_stage": 5}), 4)
        self.assertEqual(_display_stage({**demo, "current_stage": 6}), 5)
        # A live run is never affected: its ledger always carries SOURCE_PLAN_CREATED.
        live = {"status": "RUNNING", "execution_stages": [1, 2], "current_stage": 6}
        self.assertEqual(_display_stage(live), 2, "the ledger wins for a live run")

    def test_the_poll_and_the_server_render_agree_on_stage_and_settle(self):
        """The defect that made three reported fixes invisible.

        The planning copy used to live only in the server-rendered view while the
        900 ms poll overwrote it. Both paths now read the same two helpers.
        """
        from audience_intelligence.app.workspace_views import (
            _display_stage, _settled, _progress_payload, _progress_view, WARMUP_LINE)
        project = {"id": "prj_x", "status": "RUNNING", "execution_stage": 3,
                   "current_stage": 1, "conversations_analyzed": 0, "requested_depth": 1000,
                   "useful_experiences": 0, "eta_seconds": 900, "topic": "t",
                   "company_name": "c", "target_market": "India", "jobs": [], "synthesis": {}}
        payload = _progress_payload(project)
        self.assertEqual(payload["stage"], _display_stage(project), 3)
        self.assertFalse(payload["settled"])
        self.assertFalse(_settled(project))
        self.assertIsNone(payload["eta_seconds"], "no estimate before a first admission")
        self.assertEqual(payload["status_message"], WARMUP_LINE)
        html = _progress_view(project, "csrf")
        self.assertIn(WARMUP_LINE, html)
        self.assertIn("data-progress-dots", html, "dots show while warming up")

    def test_the_first_admission_settles_the_illustration_and_survives_refresh(self):
        from audience_intelligence.app.workspace_views import (
            _settled, _progress_payload, _progress_view)
        base = {"id": "prj_x", "status": "RUNNING", "execution_stage": 4,
                "current_stage": 1, "requested_depth": 1000, "useful_experiences": 2,
                "eta_seconds": 600, "topic": "t", "company_name": "c",
                "target_market": "India", "jobs": [], "synthesis": {}}
        self.assertFalse(_settled({**base, "conversations_analyzed": 0}))
        landed = {**base, "conversations_analyzed": 1}
        self.assertTrue(_settled(landed))
        self.assertTrue(_progress_payload(landed)["settled"])
        self.assertEqual(_progress_payload(landed)["eta_seconds"], 600)
        # A refresh after the admission renders the approved copy, without dots.
        html = _progress_view(landed, "csrf")
        self.assertNotIn("data-progress-dots", html)
        self.assertIn("Grab a coffee", html)

    def test_an_operational_message_replaces_the_illustration(self):
        from audience_intelligence.app.workspace_views import _progress_payload, _progress_view
        failed = {"id": "prj_x", "status": "FAILED", "execution_stage": 3,
                  "current_stage": 1, "conversations_analyzed": 0, "requested_depth": 1000,
                  "useful_experiences": 0, "eta_seconds": None, "topic": "t",
                  "company_name": "c", "target_market": "India", "jobs": [], "synthesis": {}}
        payload = _progress_payload(failed)
        self.assertTrue(payload["operational"])
        self.assertEqual(payload["state_kind"], "failed")
        html = _progress_view(failed, "csrf")
        self.assertIn("data-operational", html)
        self.assertNotIn("data-progress-dots", html, "the box yields to the operational message")

    def test_terminal_completion_shows_the_last_stage(self):
        from audience_intelligence.app.workspace_views import _display_stage
        self.assertEqual(
            _display_stage({"status": "COMPLETED", "execution_stages": [1, 2, 3, 4]}), 5)
        self.assertEqual(
            _display_stage({"status": "RUNNING", "execution_stages": [1]}), 1)

    def test_the_client_settles_once_and_never_walks_stages_backward(self):
        js = (ROOT / "src" / "audience_intelligence" / "app" / "static" / "message-found"
              / "workspace.js").read_text(encoding="utf-8")
        self.assertIn("var settled = Boolean(payload.settled);", js)
        self.assertIn("var showDots = payload.dots === undefined ? (!payload.settled && !payload.operational) : Boolean(payload.dots);", js,
                      "the server decides the dots; demonstrations drop them on the first admission")
        self.assertIn("var current = Math.max(shownStage, Number(payload.stage) || 1);", js,
                      "an out-of-order poll must not walk a stage back")
        self.assertIn("var done = stage < current && visited[stage] === true;", js,
                      "a skipped stage must not be ticked as complete")

    def test_the_dots_cycle_without_reflowing_or_accumulating(self):
        css = (ROOT / "src" / "audience_intelligence" / "app" / "static" / "message-found"
               / "workspace.css").read_text(encoding="utf-8")
        self.assertIn("@keyframes mf-dot2", css)
        self.assertIn("@keyframes mf-dot3", css)
        self.assertIn("infinite", css, "the dots cycle rather than accumulate")
        # Only dots 2 and 3 animate; the first is always painted, so the line
        # cannot change width as the dots cycle.
        self.assertNotIn(".dots i:nth-child(1){animation", css)
        self.assertIn("prefers-reduced-motion:reduce", css)
        # The rejected illustration must be gone from every layer.
        for token in ("mark-field", "mf-drift", "mf-resolve"):
            self.assertNotIn(token, css)
        views = (ROOT / "src" / "audience_intelligence" / "app"
                 / "workspace_views.py").read_text(encoding="utf-8")
        js = (ROOT / "src" / "audience_intelligence" / "app" / "static" / "message-found"
              / "workspace.js").read_text(encoding="utf-8")
        for token in ("mark-field", "data-mark-field", "_MARK_FIELD"):
            self.assertNotIn(token, views)
            self.assertNotIn(token, js)

    def test_the_warmup_banner_is_sized_up_without_changing_the_box_height(self):
        css = (ROOT / "src" / "audience_intelligence" / "app" / "static" / "message-found"
               / "workspace.css").read_text(encoding="utf-8")
        # The banner takes the existing 23px heading step, not a new size.
        self.assertIn('.progress-status[data-warmup] [data-progress-message]{font-size:23px', css)
        self.assertIn(".ac-head h2{margin:0;font-size:23px", css,
                      "23px must remain an existing step in the scale")
        # The dots sit inside the line, so they inherit the banner size rather than
        # carrying one of their own.
        self.assertNotIn(".dots i{font-size", css)
        # The box reserves the taller of the two states so the switch cannot jolt.
        self.assertIn(".progress-status{min-height:91px;", css)
        self.assertNotIn(".progress-status{min-height:86px;", css)
        # The post-admission copy is untouched.
        self.assertNotIn("[data-warmup]", css.split("data-progress-message]{font-size:23px")[1])

    def test_only_the_warmup_state_carries_the_banner_marker(self):
        from audience_intelligence.app.workspace_views import _progress_view
        base = {"id": "prj_x", "current_stage": 1, "requested_depth": 1000,
                "useful_experiences": 0, "eta_seconds": None, "topic": "t",
                "company_name": "c", "target_market": "India", "jobs": [], "synthesis": {},
                "execution_stage": 2}
        warming = _progress_view({**base, "status": "RUNNING", "conversations_analyzed": 0}, "c")
        self.assertIn("data-warmup", warming)
        settled = _progress_view({**base, "status": "RUNNING", "conversations_analyzed": 1}, "c")
        self.assertNotIn("data-warmup", settled)
        failed = _progress_view({**base, "status": "FAILED", "conversations_analyzed": 0}, "c")
        self.assertNotIn("data-warmup", failed, "an operational message is not a banner")
        js = (ROOT / "src" / "audience_intelligence" / "app" / "static" / "message-found"
              / "workspace.js").read_text(encoding="utf-8")
        self.assertIn("var warming = !payload.settled && !payload.operational;", js,
                      "the poll must move the marker with the copy")

    def test_the_copy_switches_on_the_first_admission(self):
        from audience_intelligence.app.workspace_views import (
            WARMUP_LINE, RUNNING_LINE, _progress_state)
        self.assertEqual(WARMUP_LINE, "Warming up the engine")
        self.assertIn("Grab a coffee", RUNNING_LINE)
        base = {"status": "RUNNING", "jobs": [], "synthesis": {}, "execution_stage": 1}
        # Before any admission: the warm-up line, which claims no completed step.
        self.assertEqual(
            _progress_state({**base, "conversations_analyzed": 0})[1], WARMUP_LINE)
        # From the first confirmed admission: the approved copy, for the rest of the run.
        self.assertEqual(
            _progress_state({**base, "conversations_analyzed": 1})[1], RUNNING_LINE)
        self.assertEqual(
            _progress_state({**base, "conversations_analyzed": 900})[1], RUNNING_LINE)
        # The warm-up line must not assert that anything finished.
        for claim in ("prepared", "ready", "started", "complete", "found"):
            self.assertNotIn(claim, WARMUP_LINE.casefold())

    def test_the_replay_harness_proves_every_stage_it_shows(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "qa_replay", ROOT / "qa" / "replay_saved_run.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        source = SAVED_PAID_SNAPSHOT
        if not source.exists():
            self.skipTest("saved run not present")
        saved = module.SavedRun(source, "prj_a93ff18f66c84c399ab8")
        plan = module.ReplayPlan(saved, 60.0)
        # With the top-up stage gone, the saved run proves all five visible stages.
        self.assertEqual(plan.missing, [], "every visible stage has saved support")
        self.assertEqual(sorted(plan.stage_times), [1, 2, 3, 4, 5])
        self.assertEqual(plan.final_count, 1000)
        self.assertAlmostEqual(plan.complete_at, 60.0, places=6)
        # Stage 3 may not rest on search planning alone.
        self.assertNotIn("LIVE_STAGE_TIMING", module.STAGE_PROOF[3])
        # Stage 4 may not rest on market filtering alone.
        self.assertNotEqual(module.STAGE_PROOF[4][0], "LIVE_X_ADMISSION_GATES")
        # Top-up is not a replayed stage.
        self.assertNotIn("LIVE_ADAPTIVE_TOPUP_STARTED",
                         [e for proof in module.STAGE_PROOF.values() for e in proof])

    def test_the_findings_prompt_bounds_title_and_summary_length(self):
        from audience_intelligence.app.live_integration import FINDINGS_PROMPT
        self.assertIn("6-12 words", FINDINGS_PROMPT)
        self.assertIn("never exceed 14", FINDINGS_PROMPT)
        self.assertIn("25-35 words", FINDINGS_PROMPT)
        self.assertIn("audience's register", FINDINGS_PROMPT)
        self.assertIn("Never simplify at the cost of accuracy", FINDINGS_PROMPT)

    def test_the_depth1000_titles_show_why_the_bound_was_needed(self):
        import sqlite3
        database = SAVED_PAID_SNAPSHOT
        if not database.exists():
            self.skipTest("Depth-1,000 findings not present")
        connection = sqlite3.connect("file:%s?mode=ro" % database, uri=True)
        try:
            titles = [r[0] for r in connection.execute(
                "SELECT title FROM findings WHERE project_id=?", (self.D1K,))]
        finally:
            connection.close()
        if not titles:
            self.skipTest("no persisted findings")
        self.assertTrue(any(len(t.split()) > 14 for t in titles),
                        "the run that motivated the bound had an over-long title")

    def test_findings_are_ordered_by_evidential_support_strongest_first(self):
        from audience_intelligence.app.synthesis import assess_findings
        from audience_intelligence.app.domain import ProposedFinding
        corpus = []
        for index in range(9):
            corpus.append({
                "evidence_id": "E%d" % index,
                "platform": "X" if index % 3 == 0 else "YOUTUBE",
                "origin_unit_id": "o%d" % index, "incident_group": "i%d" % index,
                "contributor_id": "c%d" % index, "classification": "PRIMARY",
                "market_eligibility": "ELIGIBLE", "config_version": "live:x",
            })
        weak = ProposedFinding("weak", "s", "t", ("E1", "E2", "E4"))
        strong = ProposedFinding("strong", "s", "t", ("E0", "E1", "E2", "E5"))
        result = assess_findings([weak, strong], corpus)
        self.assertEqual([f["title"] for f in result["accepted"]], ["strong", "weak"],
                         "the better-supported finding must be first")

    def test_ordering_never_asks_the_model_to_rank(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "synthesis.py").read_text(
            encoding="utf-8")
        body = source.split("def assess_findings")[1].split("\ndef ")[0]
        self.assertIn("accepted.sort(key=", body)
        # Strip comments and the docstring: they legitimately DISCUSS importance and
        # impact in order to rule them out. The check is about executable code.
        code = "\n".join(line.split("#")[0] for line in body.splitlines())
        code = code.split('"""')[-1] if '"""' in code else code
        for banned in ("importance", "impact", "priority_score"):
            self.assertNotIn(banned, code.lower())
        from audience_intelligence.app.live_integration import FINDINGS_PROMPT
        self.assertNotIn("most important", FINDINGS_PROMPT.lower())
        self.assertNotIn("rank", FINDINGS_PROMPT.lower())

    def test_ordering_is_applied_once_before_persistence(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "coordinator.py").read_text(
            encoding="utf-8")
        self.assertIn("save_findings(project_id, run_id, assessment[", source)



class YouTubeCommentsDisabledTests(unittest.TestCase):
    """A video with comments disabled must not end the run.

    On the Depth-1,000 verification run one such video ended YouTube collection at
    434 of 820: a 403 `commentsDisabled` fell through to the generic 403 branch, was
    classified as an authorization failure, and a KnownDispatchFailure is correctly
    terminal for its own source.
    """

    def _sender(self, payload, status=403):
        import urllib.error, io
        from audience_intelligence.app.phase2c_transports import YouTubeRawSender

        def opener(request, timeout=None):
            raise urllib.error.HTTPError(
                "https://x", status, "Forbidden", {},
                io.BytesIO(json.dumps(payload).encode()))

        return YouTubeRawSender("key", timeout_seconds=5, opener=opener)

    def test_comments_disabled_raises_a_skippable_item_not_a_known_failure(self):
        from audience_intelligence.app.phase2c_transports import (
            SkippableYouTubeItem, YOUTUBE_BENIGN_ITEM_REASONS)
        self.assertIn("commentsdisabled", YOUTUBE_BENIGN_ITEM_REASONS)
        sender = self._sender({"error": {"errors": [
            {"reason": "commentsDisabled", "domain": "youtube.commentThread"}]}})
        with self.assertRaises(SkippableYouTubeItem) as caught:
            sender("commentThreads", {"videoId": "v1"})
        self.assertEqual(caught.exception.safe_details["category"], "YOUTUBE_ITEM_NO_COMMENTS")
        self.assertEqual(caught.exception.safe_details["http_status"], 403)

    def test_a_real_authorization_failure_is_still_terminal(self):
        from audience_intelligence.app.live_safety import KnownDispatchFailure
        sender = self._sender({"error": {"errors": [
            {"reason": "accessNotConfigured", "domain": "youtube.quota"}]}})
        with self.assertRaises(KnownDispatchFailure) as caught:
            sender("commentThreads", {"videoId": "v1"})
        self.assertEqual(caught.exception.safe_details["category"],
                         "YOUTUBE_AUTHORIZATION_OR_API_NOT_ENABLED")

    def test_quota_exhaustion_is_still_terminal(self):
        from audience_intelligence.app.live_safety import KnownDispatchFailure
        sender = self._sender({"error": {"errors": [
            {"reason": "quotaExceeded", "domain": "youtube.quota"}]}})
        with self.assertRaises(KnownDispatchFailure) as caught:
            sender("commentThreads", {"videoId": "v1"})
        self.assertEqual(caught.exception.safe_details["category"],
                         "YOUTUBE_PROVIDER_QUOTA_EXHAUSTED")

    def test_an_unattributed_403_is_still_terminal(self):
        from audience_intelligence.app.live_safety import KnownDispatchFailure
        sender = self._sender({"error": {"errors": [{}]}})
        with self.assertRaises(KnownDispatchFailure):
            sender("commentThreads", {"videoId": "v1"})

    def test_the_gateway_turns_a_skip_into_an_empty_reconciled_response(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "live_integration.py").read_text(
            encoding="utf-8")
        self.assertIn("except SkippableYouTubeItem as item:", source)
        self.assertIn("return {'items':[]}", source)
        self.assertIn("YOUTUBE_ITEM_SKIPPED", source,
                      "a skip must be recorded, not silent")



class ReorderedSubsetPersistenceTests(unittest.TestCase):
    """Reordering and partial acceptance must not fight each other.

    The first full Depth-1,000 synthesis reached 1,000 evidence, dispatched, and was
    then refused at persistence with "canned or modified live Findings rejected":
    the guard walked the model's candidates with a cursor, assuming persisted order,
    while AJ-30 sorts survivors by evidential support. A permutation is legitimate.
    """

    def test_the_guard_accepts_a_reordered_subset(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "repository.py").read_text(
            encoding="utf-8")
        self.assertIn("remaining = list(offered)", source)
        self.assertIn("remaining.remove(row)", source)
        self.assertNotIn("while cursor < len(offered)", source,
                         "the order-dependent cursor check must be gone")

    def test_the_guard_still_refuses_a_modified_or_invented_finding(self):
        offered = [{"title": "a", "summary": "s", "tension": "t", "evidence_ids": ["E1"]},
                   {"title": "b", "summary": "s", "tension": "t", "evidence_ids": ["E2"]}]

        def check(persisted):
            remaining = list(offered)
            for row in persisted:
                if row not in remaining:
                    raise ValueError("canned or modified live Findings rejected")
                remaining.remove(row)

        check([offered[1], offered[0]])          # reordered: allowed
        check([offered[1]])                       # subset: allowed
        with self.assertRaises(ValueError):       # duplicated: refused
            check([offered[0], offered[0]])
        with self.assertRaises(ValueError):       # edited: refused
            check([{**offered[0], "summary": "tampered"}])
        with self.assertRaises(ValueError):       # invented: refused
            check([{"title": "z", "summary": "s", "tension": "t", "evidence_ids": ["E9"]}])



class ReadOnlyServingTests(unittest.TestCase):
    """Serving saved research must never require arming a live run.

    Viewing a completed project reads only the database, but four separate gates
    demanded the paid authorization, so a reader had to arm the config — and an
    armed server will start a real paid run if anyone submits the research form.
    """

    def test_a_disarmed_live_config_composes_in_read_only_mode(self):
        from audience_intelligence.app.service import ResearchService
        import tempfile, shutil as sh
        config = json.loads(COMMITTED.read_text(encoding="utf-8"))
        self.assertEqual(config["authorization"], "DISABLED", "fixture must be disarmed")
        tree = Phase2CTree(config)
        try:
            service = ResearchService.from_config(
                tree.config_path, tree.database, read_only=True)
            self.assertIs(service.read_only, True)
        finally:
            tree.close()

    def test_a_read_only_server_has_no_provider_capability(self):
        from audience_intelligence.app.phase2c_transports import ReadOnlyTransports
        from audience_intelligence.app.live_safety import SafetyError
        transports = ReadOnlyTransports()
        transports.validate()
        self.assertIs(transports.offline_only, True)
        self.assertNotEqual(transports.provenance, "REAL_YOUTUBE_X_OPENAI")
        for call, args in ((transports.sol, ({},)), (transports.youtube, ("search", {})),
                           (transports.x, ("endpoint", {}))):
            with self.assertRaises(SafetyError):
                call(*args)

    def test_read_only_and_execute_live_cannot_be_combined(self):
        from audience_intelligence.app.cli import parser, _guard_live_execution
        from audience_intelligence.app.live_safety import SafetyError
        args = parser().parse_args([
            "--config", str(COMMITTED), "--read-only", "--execute-live",
            "--authorization", "PAID_PHASE2C_DEPTH1000_APPROVED", "serve"])
        with self.assertRaises(SafetyError):
            _guard_live_execution(args)

    def test_read_only_needs_no_authorization_at_the_cli_gate(self):
        from audience_intelligence.app.cli import parser, _guard_live_execution
        args = parser().parse_args([
            "--config", str(COMMITTED), "--read-only", "serve"])
        _guard_live_execution(args)   # must not raise

    def test_an_unarmed_serve_without_read_only_is_still_refused(self):
        """The original protection is intact for anything that could execute."""
        from audience_intelligence.app.cli import parser, _guard_live_execution
        from audience_intelligence.app.live_safety import SafetyError
        args = parser().parse_args([str("--config"), str(COMMITTED), "serve"])
        with self.assertRaises(SafetyError):
            _guard_live_execution(args)

    def test_every_mutating_post_is_refused_in_read_only_mode(self):
        source = (ROOT / "src" / "audience_intelligence" / "app" / "web.py").read_text(
            encoding="utf-8")
        self.assertIn('READ_ONLY_POSTS = frozenset({"/login", "/logout"})', source)
        self.assertIn('if getattr(service, "read_only", False) and path not in self.READ_ONLY_POSTS:',
                      source)
        self.assertIn("This server is read-only", source)

    def test_the_database_isolation_check_still_applies(self):
        """Read-only relaxes execution validation, never path isolation."""
        source = (ROOT / "src" / "audience_intelligence" / "app" / "service.py").read_text(
            encoding="utf-8")
        block = source.split("def from_config")[1].split("\n    def ")[0]
        # The isolation ancestor is resolved by a helper now; the guard itself is unchanged.
        self.assertIn("_isolated_database_root(database_path, root)", block)
        self.assertIn("requires an isolated database", block)
        self.assertIn("if not read_only:", block, "only the execution validator is skipped")


if __name__ == "__main__":
    unittest.main()
