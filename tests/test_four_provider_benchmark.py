from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import tempfile
import time
import unittest
from unittest.mock import patch

from audience_intelligence.benchmark import cli as benchmark_cli
from audience_intelligence.benchmark.config import BenchmarkConfig
from audience_intelligence.benchmark.orchestrator import BenchmarkOrchestrator
from audience_intelligence.benchmark.providers import ProviderIntegrationError, provider_inventory
from audience_intelligence.production.telemetry import summarize_model_telemetry


ROOT = Path(__file__).resolve().parents[1]


class FourProviderBenchmarkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.temporary.name)
        self.connect_patch = patch.object(
            socket.socket, "connect",
            side_effect=AssertionError("external network access is forbidden in benchmark tests"),
        )
        self.create_connection_patch = patch.object(
            socket, "create_connection",
            side_effect=AssertionError("external network access is forbidden in benchmark tests"),
        )
        self.connect_patch.start()
        self.create_connection_patch.start()

    def tearDown(self) -> None:
        self.create_connection_patch.stop()
        self.connect_patch.stop()
        self.temporary.cleanup()

    def test_four_successful_arms_are_concurrent_isolated_timed_and_blinded(self) -> None:
        config = benchmark_config(self.tmp_path / "success")
        # Make simulated work long enough that interpreter startup does not
        # dominate the existing concurrent-versus-sequential timing assertion.
        benchmark_fixture = json.loads(
            (ROOT / "tests/fixtures/four_provider_benchmark.json").read_text()
        )
        for profile_name, profile in benchmark_fixture["profiles"].items():
            if profile_name.endswith("_success"):
                profile["model_latency_seconds"] *= 6
        timing_fixture = self.tmp_path / "timing-fixture.json"
        timing_fixture.write_text(json.dumps(benchmark_fixture))
        orchestrator = BenchmarkOrchestrator(
            config,
            ROOT,
            mode="fixture",
            production_fixture_path="tests/fixtures/production_funnel.json",
            benchmark_fixture_path=str(timing_fixture),
        )
        self.assertEqual(orchestrator.process_start_method, "spawn")
        result = orchestrator.run()
        self.assertEqual({arm["status"] for arm in result["arms"]}, {"COMPLETED"})
        self.assertEqual(len(result["arms"]), 4)
        fingerprints = {arm["production_fingerprint"] for arm in result["arms"]}
        self.assertEqual(fingerprints, {result["production_fingerprint"]})
        self.assertTrue(result["all_arms_same_frozen_funnel"])

        by_provider = {arm["provider"]: arm for arm in result["arms"]}
        speed_order = [
            by_provider[name]["speed"]["total_wall_clock_seconds"]
            for name in ("xai", "openai", "google_gemini", "anthropic")
        ]
        self.assertEqual(speed_order, sorted(speed_order))
        model_order = [
            by_provider[name]["speed"]["model_wait"]["total_seconds"]
            for name in ("xai", "openai", "google_gemini", "anthropic")
        ]
        self.assertEqual(model_order, sorted(model_order))
        self.assertTrue(all(arm["speed"]["youtube_wait"]["total_seconds"] > 0
                            for arm in result["arms"]))
        self.assertEqual(
            {arm["quality_corpus"]["primary_count"] for arm in result["arms"]},
            {8, 9, 10},
        )
        for arm in result["arms"]:
            wall_minutes = arm["speed"]["total_wall_clock_seconds"] / 60
            expected = arm["quality_corpus"]["actual_substantive_analyzed"] / wall_minutes
            self.assertAlmostEqual(
                arm["speed"]["substantive_comments_per_minute"], expected, places=5
            )
        sum_arm_wall = sum(arm["speed"]["total_wall_clock_seconds"] for arm in result["arms"])
        # Spawn has a real interpreter-startup cost per child; the session must
        # still be materially below sequential arm wall time.
        self.assertLess(result["benchmark_session_elapsed_seconds"], sum_arm_wall * 0.9)
        offsets = [float(arm["launch_offset_seconds"]) for arm in result["arms"]]
        self.assertLess(max(offsets) - min(offsets), 0.1)

        output = Path(config.benchmark_output_dir)
        arm_dirs = [output / f"arm_{arm.arm_id}" for arm in config.enabled_arms()]
        self.assertEqual(len({str(path) for path in arm_dirs}), 4)
        for path in arm_dirs:
            for required in (
                "benchmark_arm_manifest.json", "benchmark_arm_status.json",
                "benchmark_provider_telemetry.json", "benchmark_timing.json",
                "evidence_corpus.csv", "telemetry.json", "run_state.json",
            ):
                self.assertTrue((path / required).is_file(), f"missing {path / required}")
            self.assertTrue((path / "checkpoints").is_dir())
        blind_dir = output / "blinded_corpora"
        self.assertEqual(len(list(blind_dir.glob("Corpus_*.csv"))), 4)
        blinded_text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in [*blind_dir.glob("Corpus_*.csv"), blind_dir / "blind_review_manifest.json"]
        ).casefold()
        for identity in ("openai", "gemini", "anthropic", "xai", "gpt-5.6-terra"):
            self.assertNotIn(identity, blinded_text)
        admin = json.loads((output / "benchmark_admin_mapping.json").read_text(encoding="utf-8"))
        self.assertEqual(len(admin["mapping"]), 4)
        self.assertEqual(
            {row["provider"] for row in admin["mapping"].values()},
            {"openai", "google_gemini", "anthropic", "xai"},
        )

    def test_one_provider_failure_does_not_stop_siblings(self) -> None:
        config = benchmark_config(
            self.tmp_path / "failure", profiles={"google_gemini": "gemini_failure"}
        )
        result = self.run_benchmark(config)
        statuses = {arm["provider"]: arm["status"] for arm in result["arms"]}
        self.assertEqual(statuses["google_gemini"], "DNF_PROVIDER_FAILURE")
        self.assertEqual(
            {statuses[key] for key in ("openai", "anthropic", "xai")}, {"COMPLETED"}
        )
        gemini_dir = Path(config.benchmark_output_dir) / "arm_gemini_fixture"
        self.assertTrue((gemini_dir / "checkpoints" / "prepared.json").is_file())
        self.assertTrue((gemini_dir / "benchmark_provider_telemetry.json").is_file())

    def test_stalled_provider_is_terminated_with_partial_state_preserved(self) -> None:
        config = benchmark_config(
            self.tmp_path / "stall",
            profiles={"anthropic": "anthropic_stall"},
            stall_overrides={"anthropic": 0.12},
        )
        started = time.monotonic()
        result = self.run_benchmark(config)
        self.assertLess(time.monotonic() - started, 1.5)
        by_provider = {arm["provider"]: arm for arm in result["arms"]}
        stalled = by_provider["anthropic"]
        self.assertEqual(stalled["status"], "DNF_TIMEOUT_OR_STALL")
        self.assertGreater(stalled["cost"]["cumulative_model_spend_usd"], 0)
        self.assertGreater(stalled["speed"]["total_wall_clock_seconds"], 0)
        self.assertEqual(
            {by_provider[key]["status"] for key in ("openai", "google_gemini", "xai")},
            {"COMPLETED"},
        )
        arm_dir = Path(config.benchmark_output_dir) / "arm_anthropic_fixture"
        self.assertTrue((arm_dir / "fixture_stall_started.json").is_file())
        self.assertTrue((arm_dir / "checkpoints" / "prepared.json").is_file())
        self.assertTrue((arm_dir / "benchmark_timing.json").is_file())

    def test_retry_attempts_are_summed_in_detailed_and_summary_telemetry(self) -> None:
        config = benchmark_config(
            self.tmp_path / "retry", profiles={"xai": "xai_retry"}
        )
        result = self.run_benchmark(config)
        xai = next(arm for arm in result["arms"] if arm["provider"] == "xai")
        telemetry = json.loads(
            (Path(config.benchmark_output_dir) / "arm_xai_fixture" /
             "benchmark_provider_telemetry.json").read_text(encoding="utf-8")
        )["calls"]
        comment_rows = [row for row in telemetry if row["stage"] == "comment_analysis"]
        self.assertTrue(comment_rows)
        self.assertTrue(all(row["api_call_count"] == 3 for row in comment_rows))
        expected_calls = sum(row["api_call_count"] for row in telemetry)
        self.assertEqual(
            xai["reliability"]["actual_api_calls_including_retries"], expected_calls
        )
        self.assertEqual(xai["reliability"]["retries"], len(comment_rows) * 2)
        self.assertGreater(xai["speed"]["retry_backoff_seconds"], 0)

        generic = summarize_model_telemetry(
            [{"api_call_count": 3, "retries": 2, "estimated_cost_usd": 0.01}], 1, 1, 0
        )
        self.assertEqual(generic["logical_operation_count"], 1)
        self.assertEqual(generic["api_call_count"], 3)

    def test_cost_limit_only_stops_assigned_arm_and_partial_cost_is_summed(self) -> None:
        config = benchmark_config(
            self.tmp_path / "cost",
            profiles={"openai": "openai_cost_limit"},
            budget_overrides={"openai": 0.35},
        )
        result = self.run_benchmark(config)
        by_provider = {arm["provider"]: arm for arm in result["arms"]}
        stopped = by_provider["openai"]
        self.assertEqual(stopped["status"], "DNF_COST_LIMIT")
        # Measured-spend enforcement allows the final in-flight call to cross
        # the nominal ceiling, then prevents the next call.
        self.assertAlmostEqual(stopped["cost"]["cumulative_model_spend_usd"], 0.4)
        self.assertEqual(
            {by_provider[key]["status"] for key in ("google_gemini", "anthropic", "xai")},
            {"COMPLETED"},
        )
        summed = sum(arm["cost"]["cumulative_model_spend_usd"] for arm in result["arms"])
        self.assertAlmostEqual(result["overall_benchmark_model_spend_usd"], summed)
        arm_dir = Path(config.benchmark_output_dir) / "arm_openai_fixture"
        self.assertTrue((arm_dir / "checkpoints" / "prepared.json").is_file())

    def test_provider_identity_mismatch_fails_without_fallback(self) -> None:
        config = benchmark_config(
            self.tmp_path / "identity", profiles={"openai": "openai_identity_mismatch"}
        )
        result = self.run_benchmark(config)
        openai = next(arm for arm in result["arms"] if arm["provider"] == "openai")
        self.assertEqual(openai["status"], "DNF_PROVIDER_FAILURE")
        self.assertIn("identity mismatch", openai["dnf_reason"])
        manifest = json.loads(
            (Path(config.benchmark_output_dir) / "benchmark_manifest.json").read_text(encoding="utf-8")
        )
        self.assertFalse(manifest["cross_provider_fallback"])

    def test_live_gate_and_unapproved_configuration_block_before_credentials_or_clients(self) -> None:
        fixture = benchmark_config(self.tmp_path / "live")
        mapping = fixture.as_dict()
        mapping["benchmark_id"] = "fresh_four_provider_test_configuration"
        mapping["topic"] = "Fresh fictional benchmark topic"
        mapping["market"] = "India approved test market"
        mapping["benchmark_output_dir"] = "outputs/fresh_live_gate_test"
        mapping["blind_seed"] = "test-administrator-seed"
        repository_models = {
            "openai": "gpt-5.6-terra",
            "google_gemini": "gemini-3.6-flash",
            "anthropic": "claude-sonnet-5",
            "xai": "grok-4.6",
        }
        for arm in mapping["arms"]:
            arm["model_id"] = repository_models[arm["provider_id"]]
            arm["operating_profile"]["profile_id"] = f"approved_{arm['provider_id']}_profile"
            arm["pricing_basis"] = "approved benchmark pricing snapshot"
        live = BenchmarkConfig.from_mapping(mapping)
        with self.assertRaisesRegex(ValueError, "explicit benchmark confirmation"):
            BenchmarkOrchestrator(live, ROOT, mode="live", live_confirmed=False)
        ready = BenchmarkOrchestrator(live, ROOT, mode="live", live_confirmed=True)
        self.assertEqual(ready.process_start_method, "spawn")

        config_path = self.tmp_path / "fixture_config.json"
        config_path.write_text(json.dumps(live.as_dict()), encoding="utf-8")
        with patch("sys.argv", [
            "audience-benchmark", "--mode", "fixture", "--config", str(config_path),
        ]), patch.object(
            benchmark_cli, "load_env_file", side_effect=AssertionError("fixture must not load env")
        ), patch.object(
            benchmark_cli, "require_credentials", side_effect=AssertionError("fixture must not inspect credentials")
        ), patch.object(BenchmarkOrchestrator, "run", return_value={
            "benchmark_id": live.benchmark_id, "status": "BENCHMARK_SESSION_FINISHED",
            "arms": [], "winner_declared": False,
        }), patch("builtins.print"):
            self.assertEqual(benchmark_cli.main(), 0)

    def test_repository_provider_inventory_reports_all_four_integrations(self) -> None:
        inventory = provider_inventory()
        self.assertEqual(inventory["openai"]["repository_model_id"], "gpt-5.6-terra")
        self.assertEqual(inventory["google_gemini"]["repository_model_id"], "gemini-3.6-flash")
        self.assertEqual(inventory["anthropic"]["repository_model_id"], "claude-sonnet-5")
        self.assertEqual(inventory["xai"]["repository_model_id"], "grok-4.6")
        self.assertTrue(all(row["production_ready"] for row in inventory.values()))

    def test_timeout_policy_cannot_make_stall_watchdog_shorter_than_request(self) -> None:
        mapping = benchmark_config(self.tmp_path / "timeout_policy").as_dict()
        mapping["arms"][0]["request_timeout_seconds"] = 180.0
        mapping["arms"][0]["stall_timeout_seconds"] = 60.0
        with self.assertRaisesRegex(ValueError, "stall_timeout_seconds must exceed"):
            BenchmarkConfig.from_mapping(mapping).validate(mode="fixture")

    def test_live_configuration_requires_explicit_anthropic_effort(self) -> None:
        mapping = benchmark_config(self.tmp_path / "anthropic_effort").as_dict()
        mapping.update({
            "benchmark_id": "approved_anthropic_effort_validation",
            "topic": "Fresh approved research topic",
            "market": "India",
            "benchmark_output_dir": "outputs/approved_anthropic_effort_validation",
            "blind_seed": "approved-administrator-seed",
        })
        for arm in mapping["arms"]:
            arm["operating_profile"]["profile_id"] = f"approved_{arm['provider_id']}_profile"
            arm["pricing_basis"] = "approved benchmark pricing snapshot"
            if arm["provider_id"] == "anthropic":
                arm["operating_profile"]["parameters"].pop("effort")
        with self.assertRaisesRegex(ValueError, "Anthropic operating_profile requires explicit effort"):
            BenchmarkConfig.from_mapping(mapping).validate(mode="live")

    def run_benchmark(self, config: BenchmarkConfig):
        return BenchmarkOrchestrator(
            config,
            ROOT,
            mode="fixture",
            production_fixture_path="tests/fixtures/production_funnel.json",
            benchmark_fixture_path="tests/fixtures/four_provider_benchmark.json",
            process_start_method="fork",
        ).run()


def benchmark_config(
    output: Path,
    *,
    profiles: dict[str, str] | None = None,
    stall_overrides: dict[str, float] | None = None,
    budget_overrides: dict[str, float] | None = None,
) -> BenchmarkConfig:
    profiles = profiles or {}
    stall_overrides = stall_overrides or {}
    budget_overrides = budget_overrides or {}
    providers = [
        ("openai", "openai_fixture", "gpt-5.6-terra", "openai_success"),
        ("google_gemini", "gemini_fixture", "gemini-3.6-flash", "gemini_success"),
        ("anthropic", "anthropic_fixture", "claude-sonnet-5", "anthropic_success"),
        ("xai", "xai_fixture", "grok-4.6", "xai_success"),
    ]
    return BenchmarkConfig.from_mapping({
        "benchmark_id": f"fixture_{output.name}",
        "topic": "Fixture household appliance ownership",
        "market": "Fixture Market",
        "depth": 19,
        "production_config_path": "config/production_funnel_test.json",
        "benchmark_output_dir": str(output),
        "cost_purpose": "TEST",
        "poll_interval_seconds": 0.01,
        "blind_seed": "fixture-seed",
        "arms": [{
            "arm_id": arm_id,
            "enabled": True,
            "provider_id": provider,
            "model_id": model,
            "max_model_spend_usd": budget_overrides.get(provider, 1.0),
            "request_timeout_seconds": min(1.0, stall_overrides.get(provider, 2.0) / 2),
            "stall_timeout_seconds": stall_overrides.get(provider, 2.0),
            "operating_profile": {
                "profile_id": f"fixture_{provider}",
                "parameters": {
                    "openai": {"reasoning_effort": "fixture_none"},
                    "google_gemini": {"thinking_config": {"fixture": "explicit"}},
                    "anthropic": {"thinking": {"type": "adaptive"}, "effort": "fixture_medium"},
                    "xai": {"reasoning_effort": "fixture_explicit"},
                }[provider],
            },
            "pricing_per_million_tokens_usd": {"input": 1.0, "output": 1.0},
            "pricing_basis": "local fixture values only",
            "fixture_profile": profiles.get(provider, profile),
        } for provider, arm_id, model, profile in providers],
    })


if __name__ == "__main__":
    unittest.main()
