from __future__ import annotations

import csv
import json
import os
import socket
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from audience_intelligence.production.checkpoint import CheckpointStore
from audience_intelligence.production.cleaning import clean_comment
from audience_intelligence.production import cli as production_cli
from audience_intelligence.production.collector import AdaptiveRetainedCollector
from audience_intelligence.production.config import ProductionConfig
from audience_intelligence.production.fixtures import FixtureConversationGateway, FixtureSemanticProvider, load_fixture
from audience_intelligence.production.models import ResearchRequest, SourceAssessment, SourceState, VideoMetadata
from audience_intelligence.production.provider_openai import (
    COMMENT_INSTRUCTIONS,
    SOURCE_INSTRUCTIONS,
    OpenAIProductionProvider,
)
from audience_intelligence.production.provider_common import StructuredResponse
from audience_intelligence.production.runner import ProductionRunner
from audience_intelligence.production.youtube_live import ProductionYouTubeGateway
from audience_intelligence.errors import YouTubeAPIError
from tests.production_fixture_factory import make_landscape_fixture


FIXTURE_PATH = Path("tests/fixtures/production_funnel.json")


class ProductionFunnelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.temporary.name)
        self.connect_patch = patch.object(socket.socket, "connect", side_effect=AssertionError("external network access is forbidden in production-funnel tests"))
        self.create_connection_patch = patch.object(socket, "create_connection", side_effect=AssertionError("external network access is forbidden in production-funnel tests"))
        self.connect_patch.start()
        self.create_connection_patch.start()

    def tearDown(self) -> None:
        self.create_connection_patch.stop()
        self.connect_patch.stop()
        self.temporary.cleanup()

    def test_offline_end_to_end_cleanup_depth_language_and_traceability(self) -> None:
        result, provider, gateway, output = run_fixture(self.tmp_path, depth=19)
        metrics = result["metrics"]
        analyzed = read_csv(output / "comments_analyzed.csv")
        evidence = read_csv(output / "evidence_corpus.csv")
        junk = read_csv(output / "deterministic_junk.csv")
        self.assertEqual(metrics["substantive_comments_analyzed"], 19)
        self.assertGreater(metrics["raw_comments_retrieved"], metrics["substantive_comments_analyzed"])
        self.assertEqual(metrics["deterministic_junk_removed"], len(junk))
        analyzed_ids = [row["comment_id"] for row in analyzed]
        self.assertEqual(len(provider.analyzed_comment_ids), len(set(provider.analyzed_comment_ids)))
        self.assertEqual(sorted(provider.analyzed_comment_ids), sorted(analyzed_ids))
        by_id = {row["comment_id"]: row for row in analyzed}
        self.assertEqual(by_id["p2"]["language"], "Hinglish")
        self.assertEqual(by_id["p3"]["language"], "Tamil")
        self.assertEqual(by_id["s3"]["language"], "Hindi")
        self.assertEqual(by_id["p4"]["comment_text"], "I'm scared.")
        self.assertEqual(by_id["p6"]["comment_text"], "My family doesn't understand.")
        junk_reasons = {row["reason"] for row in junk}
        self.assertTrue({"EMOJI_OR_SYMBOL_ONLY", "URL_ONLY"} <= junk_reasons)
        self.assertNotEqual(by_id["b2"]["relevance"], "PRIMARY")
        self.assertNotEqual(by_id["p5"]["relevance"], "PRIMARY")
        self.assertEqual(by_id["p1"]["relevance"], "PRIMARY")
        self.assertEqual(by_id["s2"]["relevance"], "PRIMARY")
        self.assertEqual(len({row["evidence_id"] for row in evidence}), len(evidence))
        self.assertTrue(all(row["video_id"] and row["channel_id"] and row["comment_id"] for row in evidence))
        self.assertTrue(all(row["verbatim_comment"] for row in evidence))
        self.assertTrue(all(call.get("network") is False for call in gateway.telemetry()))

    def test_disabled_zero_comment_and_adjacent_sources_do_not_enter_analysis(self) -> None:
        _, _, gateway, output = run_fixture(self.tmp_path, depth=16)
        source_rows = {row["video_id"]: row for row in read_csv(output / "source_metadata.csv")}
        analyzed_video_ids = {row["video_id"] for row in read_csv(output / "comments_analyzed.csv")}
        self.assertEqual(source_rows["v_disabled"]["comments_accessible"], "False")
        self.assertNotIn("v_disabled", analyzed_video_ids)
        self.assertNotIn("v_zero", source_rows)
        self.assertEqual(gateway.page_calls_by_video.get("v_zero", 0), 0)
        self.assertNotIn("v_semantic", source_rows)

    def test_semantic_source_contract_is_not_exact_keyword_matching(self) -> None:
        payload = deepcopy(load_fixture(FIXTURE_PATH))
        payload["source_assessments"]["v_semantic"] = {"relevance": "RELEVANT", "reason_short": "VLSI education and training are semiconductor-education concepts."}
        provider = FixtureSemanticProvider(payload)
        request = ResearchRequest("Semiconductor education", "India", 10)
        video = next(VideoMetadata.from_mapping(row) for row in payload["videos"] if row["video_id"] == "v_semantic")
        assessment = provider.assess_sources(request, provider.interpret_topic(request), [video])[0]
        self.assertNotIn("semiconductor education", video.title.casefold())
        self.assertEqual(assessment.relevance, "RELEVANT")
        self.assertIn("not exact keyword matching", SOURCE_INSTRUCTIONS)

    def test_prospective_question_and_lived_experience_are_explicit_contracts(self) -> None:
        prompt = COMMENT_INSTRUCTIONS.casefold()
        self.assertIn("prospective question alone is never primary", prompt)
        self.assertIn("question may be primary only when it also", prompt)
        self.assertIn("hindi", prompt)
        self.assertIn("do not translate", prompt)

    def test_adaptive_selection_prefers_smaller_productive_source(self) -> None:
        payload = load_fixture(FIXTURE_PATH)
        collector = AdaptiveRetainedCollector(test_config(), FixtureSemanticProvider(payload), FixtureConversationGateway(payload), CheckpointStore(self.tmp_path / "collector"))
        large = source_state("large", 2_000_000, analyzed=20, primary=0)
        smaller = source_state("smaller", 30_000, analyzed=20, primary=4)
        self.assertIs(collector._choose_source([large, smaller], total_analyzed=40), smaller)

    def test_yield_is_inert_below_observation_minimum(self) -> None:
        payload = load_fixture(FIXTURE_PATH)
        collector = AdaptiveRetainedCollector(
            test_config(yield_observation_minimum=20), FixtureSemanticProvider(payload),
            FixtureConversationGateway(payload), CheckpointStore(self.tmp_path / "minimum_20"),
        )
        higher_reach = source_state("higher_reach", 100_000, analyzed=15, primary=1)
        lower_reach = source_state("lower_reach", 10_000, analyzed=15, primary=8)
        self.assertIs(
            collector._choose_source([higher_reach, lower_reach], total_analyzed=30),
            higher_reach,
        )
        higher_reach.primary_count = 8
        lower_reach.primary_count = 1
        self.assertIs(
            collector._choose_source([higher_reach, lower_reach], total_analyzed=30),
            higher_reach,
        )

    def test_yield_becomes_eligible_at_configured_observation_minimum(self) -> None:
        payload = load_fixture(FIXTURE_PATH)
        collector_20 = AdaptiveRetainedCollector(
            test_config(yield_observation_minimum=20), FixtureSemanticProvider(payload),
            FixtureConversationGateway(payload), CheckpointStore(self.tmp_path / "transition_20"),
        )
        low = source_state("low", 100_000, analyzed=20, primary=1)
        high = source_state("high", 10_000, analyzed=20, primary=8)
        self.assertIs(collector_20._choose_source([low, high], total_analyzed=40), high)

        collector_15 = AdaptiveRetainedCollector(
            test_config(yield_observation_minimum=15), FixtureSemanticProvider(payload),
            FixtureConversationGateway(payload), CheckpointStore(self.tmp_path / "minimum_15"),
        )
        low_15 = source_state("low_15", 100_000, analyzed=15, primary=1)
        high_15 = source_state("high_15", 10_000, analyzed=15, primary=8)
        self.assertIs(collector_15._choose_source([low_15, high_15], total_analyzed=30), high_15)

    def test_soft_concentration_relaxes_for_sparse_topics(self) -> None:
        payload = load_fixture(FIXTURE_PATH)
        collector = AdaptiveRetainedCollector(test_config(), FixtureSemanticProvider(payload), FixtureConversationGateway(payload), CheckpointStore(self.tmp_path / "collector"))
        two = [source_state("one", 1000), source_state("two", 500)]
        self.assertAlmostEqual(collector._effective_concentration_cap(two), 0.5)
        four = two + [source_state("three", 200), source_state("four", 100)]
        self.assertAlmostEqual(collector._effective_concentration_cap(four), 0.25)

    def test_completed_checkpoint_resume_does_not_repeat_work(self) -> None:
        first, first_provider, _, output = run_fixture(self.tmp_path, depth=12)
        payload = load_fixture(FIXTURE_PATH)
        resumed_provider = FixtureSemanticProvider(payload)
        resumed_gateway = FixtureConversationGateway(payload)
        resumed = ProductionRunner(test_config(), resumed_provider, resumed_gateway, output).run(ResearchRequest("Type 2 diabetes", "India", 12, "TEST"))
        self.assertTrue(resumed["resumed_from_completed_checkpoint"])
        self.assertEqual(resumed["metrics"], first["metrics"])
        self.assertEqual(resumed_provider.analyzed_comment_ids, [])
        self.assertEqual(resumed_gateway.telemetry(), [])
        self.assertEqual(len(first_provider.analyzed_comment_ids), first["metrics"]["substantive_comments_analyzed"])

    def test_pending_batch_checkpoint_resume_skips_successful_classifier_batches(self) -> None:
        payload = load_fixture(FIXTURE_PATH)

        class FailOnSecondAnalysisCall(FixtureSemanticProvider):
            def __init__(self, value):
                super().__init__(value)
                self.analysis_call_count = 0

            def analyze_comments(self, request, interpretation, comments):
                self.analysis_call_count += 1
                if self.analysis_call_count == 2:
                    raise RuntimeError("fixture transient failure")
                return super().analyze_comments(request, interpretation, comments)

        output = self.tmp_path / "recoverable"
        failing_provider = FailOnSecondAnalysisCall(payload)
        with self.assertRaisesRegex(RuntimeError, "fixture transient failure"):
            ProductionRunner(test_config(), failing_provider, FixtureConversationGateway(payload), output).run(
                ResearchRequest("Type 2 diabetes", "India", 12, "TEST")
            )
        first_successful_ids = set(failing_provider.analyzed_comment_ids)
        self.assertTrue(first_successful_ids)

        resumed_provider = FixtureSemanticProvider(payload)
        resumed = ProductionRunner(
            test_config(), resumed_provider, FixtureConversationGateway(payload), output
        ).run(ResearchRequest("Type 2 diabetes", "India", 12, "TEST"))
        self.assertEqual(first_successful_ids.intersection(resumed_provider.analyzed_comment_ids), set())
        final_ids = {row["comment_id"] for row in read_csv(output / "comments_analyzed.csv")}
        self.assertEqual(first_successful_ids.union(resumed_provider.analyzed_comment_ids), final_ids)
        self.assertEqual(resumed["metrics"]["substantive_comments_analyzed"], len(final_ids))

    def test_thin_corpus_outcome_and_quality_metrics_are_exposed(self) -> None:
        result, _, _, _ = run_fixture(self.tmp_path, depth=12, config=test_config(primary_yield_threshold=0.9))
        metrics = result["metrics"]
        self.assertEqual(metrics["outcome"], "DEPTH_REACHED_EVIDENCE_THIN_AT_PROVISIONAL_THRESHOLD")
        for field in ("substantive_comments_analyzed", "primary_count", "primary_yield_percent", "high_richness_primary_count", "contributing_video_count", "contributing_channel_count", "largest_single_video_concentration_percent"):
            self.assertIn(field, metrics)
        self.assertFalse(metrics["threshold_is_product_truth"])

    def test_ambiguous_topic_stops_before_discovery(self) -> None:
        payload = deepcopy(load_fixture(FIXTURE_PATH))
        payload["interpretation"] = {"status": "CLARIFY", "interpreted_topic": "", "ambiguity_reason": "Claims spans insurance, legal, warranty and political meanings.", "clarification_question": "Which kind of claims do you want to research?"}
        provider = FixtureSemanticProvider(payload)
        gateway = FixtureConversationGateway(payload)
        result = ProductionRunner(test_config(), provider, gateway, self.tmp_path / "ambiguous").run(ResearchRequest("claims", "India", 1000, "TEST"))
        self.assertEqual(result["status"], "clarification_required")
        self.assertEqual(gateway.telemetry(), [])
        self.assertEqual(provider.analyzed_comment_ids, [])

    def test_no_sources_and_insufficient_conversation_are_distinct_outcomes(self) -> None:
        payload = deepcopy(load_fixture(FIXTURE_PATH))
        for value in payload["source_assessments"].values():
            value["relevance"] = "IRRELEVANT"
        no_sources = ProductionRunner(
            test_config(), FixtureSemanticProvider(payload), FixtureConversationGateway(payload),
            self.tmp_path / "no_sources",
        ).run(ResearchRequest("Type 2 diabetes", "India", 12, "TEST"))
        self.assertEqual(no_sources["metrics"]["outcome"], "NO_RELEVANT_SOURCES_FOUND")

        payload["source_assessments"]["v_zero"]["relevance"] = "RELEVANT"
        no_conversation = ProductionRunner(
            test_config(), FixtureSemanticProvider(payload), FixtureConversationGateway(payload),
            self.tmp_path / "no_conversation",
        ).run(ResearchRequest("Type 2 diabetes", "India", 12, "TEST"))
        self.assertEqual(
            no_conversation["metrics"]["outcome"], "INSUFFICIENT_SUBSTANTIVE_COMMENTS"
        )

    def test_outputs_do_not_contain_api_secret_values(self) -> None:
        fake_secret = "never-log-this-secret-value"
        with patch.dict(os.environ, {"OPENAI_API_KEY": fake_secret, "YOUTUBE_API_KEY": fake_secret}, clear=False):
            _, _, _, output = run_fixture(self.tmp_path, depth=12)
        for path in output.rglob("*"):
            if path.is_file():
                self.assertNotIn(fake_secret, path.read_text(encoding="utf-8"))

    def test_balanced_candidate_ceiling_does_not_rank_by_views_before_relevance(self) -> None:
        payload = make_landscape_fixture(source_count=60)
        runner = ProductionRunner(
            test_config(metadata_candidate_ceiling=24), FixtureSemanticProvider(payload),
            FixtureConversationGateway(payload), self.tmp_path / "balanced",
        )
        videos = [VideoMetadata.from_mapping(row) for row in payload["videos"]]
        families = runner.provider.plan_searches(
            ResearchRequest("Type 2 diabetes", "India", 10),
            runner.provider.interpret_topic(ResearchRequest("Type 2 diabetes", "India", 10)), 12,
        )
        selected = runner._balanced_candidate_limit(videos, families)
        self.assertEqual(len(selected), 24)
        self.assertEqual({family.family_id for family in families},
                         {fid for video in selected for fid in video.search_family_ids})
        self.assertGreater(max(video.view_count for video in selected),
                           min(video.view_count for video in selected))

    def test_full_1000_comment_landscape_uses_breadth_then_yield_topups(self) -> None:
        payload = make_landscape_fixture()
        config = test_config(
            metadata_candidate_ceiling=300, breadth_source_target=40,
            breadth_comments_per_source=15, adaptive_round_substantive_target=200,
            adaptive_source_chunk_size=20, comment_page_size=50,
            comment_analysis_batch_size=25, yield_observation_minimum=20,
        )
        provider = FixtureSemanticProvider(payload)
        gateway = FixtureConversationGateway(payload)
        output = self.tmp_path / "landscape_1000"
        result = ProductionRunner(config, provider, gateway, output).run(
            ResearchRequest("Type 2 diabetes", "India", 1000, "TEST")
        )
        metrics = result["metrics"]
        self.assertEqual(metrics["requested_depth"], 1000)
        self.assertEqual(metrics["actual_substantive_analyzed"], 1000)
        self.assertEqual(metrics["depth_overshoot"], 0)
        self.assertGreaterEqual(metrics["breadth_sources_sampled"], 35)
        self.assertGreaterEqual(metrics["sources_with_analyzed_comments"], 35)
        self.assertLessEqual(metrics["largest_analyzed_video_concentration_percent"], 25.0)
        self.assertEqual(metrics["raw_videos_discovered"], 420)
        self.assertEqual(metrics["unique_videos_discovered"], 60)
        self.assertEqual(metrics["metadata_candidates_evaluated"], 60)
        self.assertEqual(metrics["relevant_sources"], 52)
        rows = read_csv(output / "source_metadata.csv")
        by_video = {row["video_id"]: int(row["substantive_analyzed"]) for row in rows}
        self.assertGreater(max(by_video[f"landscape_{idx:03d}"] for idx in range(10, 40)), 20)
        self.assertEqual(len(provider.analyzed_comment_ids), len(set(provider.analyzed_comment_ids)))
        self.assertEqual(len(provider.analyzed_comment_ids), 1000)
        latest = json.loads(
            sorted((output / "checkpoints").glob("round_*.json"))[-1].read_text(encoding="utf-8")
        )
        phases = {row["phase"] for row in latest["rounds"]}
        self.assertEqual(phases, {"BREADTH", "ADAPTIVE_TOP_UP"})
        adaptive_rounds = [row for row in latest["rounds"] if row["phase"] == "ADAPTIVE_TOP_UP"]
        self.assertGreaterEqual(len(adaptive_rounds), 2)
        first_adaptive = adaptive_rounds[0]["source_fetches"]
        self.assertTrue(first_adaptive)
        self.assertEqual(
            {row["selection_basis"] for row in first_adaptive},
            {"BOOTSTRAP_WITHOUT_YIELD"},
        )
        breadth_bootstraps = [
            row for row in first_adaptive
            if int(row["committed_observations_at_selection"]) == 15
        ]
        self.assertGreaterEqual(len(breadth_bootstraps), 30)
        self.assertTrue(all(int(row["bounded_chunk_target"]) == 5
                            for row in breadth_bootstraps))
        self.assertTrue(any(
            row["selection_basis"] == "OBSERVED_YIELD_ELIGIBLE"
            for adaptive in adaptive_rounds[1:]
            for row in adaptive["source_fetches"]
        ))

    def test_adaptive_remainder_is_bounded_and_reconsidered_across_sources(self) -> None:
        payload = make_landscape_fixture()
        output = self.tmp_path / "adversarial_750"
        result = ProductionRunner(
            test_config(
                metadata_candidate_ceiling=300, breadth_source_target=40,
                breadth_comments_per_source=15, adaptive_round_substantive_target=200,
                adaptive_source_chunk_size=20, comment_page_size=50,
                comment_analysis_batch_size=25, yield_observation_minimum=15,
                soft_single_video_concentration=0.25,
            ),
            FixtureSemanticProvider(payload), FixtureConversationGateway(payload), output,
        ).run(ResearchRequest("Type 2 diabetes", "India", 750, "TEST"))
        self.assertEqual(result["metrics"]["actual_substantive_analyzed"], 750)
        latest = json.loads(
            sorted((output / "checkpoints").glob("round_*.json"))[-1].read_text(encoding="utf-8")
        )
        adaptive_fetches = [
            fetch
            for round_row in latest["rounds"] if round_row["phase"] == "ADAPTIVE_TOP_UP"
            for fetch in round_row["source_fetches"]
            if int(fetch.get("substantive_retained", 0)) > 0
        ]
        retained_by_video = {}
        for fetch in adaptive_fetches:
            retained_by_video[fetch["video_id"]] = (
                retained_by_video.get(fetch["video_id"], 0)
                + int(fetch["substantive_retained"])
            )
        self.assertGreaterEqual(len(retained_by_video), 4)
        self.assertLess(max(retained_by_video.values()), sum(retained_by_video.values()))
        self.assertLessEqual(max(retained_by_video.values()), 45)
        self.assertTrue(all(int(row["bounded_chunk_target"]) <= 20 for row in adaptive_fetches))
        self.assertTrue(all("in_round_planned_before_chunk" in row for row in adaptive_fetches))
        self.assertLessEqual(
            result["metrics"]["largest_analyzed_video_concentration_percent"], 25.0
        )

        # Explicitly prove that pending comments alter the next choice even
        # before the adaptive round is committed.
        collector = AdaptiveRetainedCollector(
            test_config(yield_observation_minimum=15), FixtureSemanticProvider(payload),
            FixtureConversationGateway(payload), CheckpointStore(self.tmp_path / "planned_choice"),
        )
        alternatives = [
            source_state("favored", 1_000_000, analyzed=15, primary=3),
            source_state("alternative_1", 100_000, analyzed=15, primary=3),
            source_state("alternative_2", 50_000, analyzed=15, primary=3),
            source_state("alternative_3", 25_000, analyzed=15, primary=3),
        ]
        self.assertIs(
            collector._choose_source(alternatives, total_analyzed=60, planned_increment=5),
            alternatives[0],
        )
        self.assertIsNot(
            collector._choose_source(
                alternatives, total_analyzed=80, planned_increment=5,
                planned_by_source={"favored": 20},
                concentration_population=alternatives,
            ),
            alternatives[0],
        )

    def test_sparse_landscape_relaxes_concentration_and_reaches_depth(self) -> None:
        payload = make_landscape_fixture(source_count=3, sparse=True)
        provider = FixtureSemanticProvider(payload)
        output = self.tmp_path / "sparse_1000"
        result = ProductionRunner(
            test_config(breadth_source_target=40, breadth_comments_per_source=15,
                        adaptive_round_substantive_target=200, comment_page_size=50,
                        comment_analysis_batch_size=25, yield_observation_minimum=15),
            provider, FixtureConversationGateway(payload), output,
        ).run(ResearchRequest("Type 2 diabetes", "India", 1000, "TEST"))
        metrics = result["metrics"]
        self.assertEqual(metrics["actual_substantive_analyzed"], 1000)
        self.assertEqual(metrics["sources_with_analyzed_comments"], 3)
        self.assertGreater(metrics["largest_analyzed_video_concentration_percent"], 25.0)
        self.assertLess(metrics["largest_analyzed_video_concentration_percent"], 50.0)
        self.assertEqual(len(provider.analyzed_comment_ids), 1000)

    def test_crash_after_round_checkpoint_before_pending_commit_is_idempotent(self) -> None:
        result, _, _, output = run_fixture(self.tmp_path, depth=12)
        round_paths = sorted((output / "checkpoints").glob("round_*.json"))
        latest = json.loads(round_paths[-1].read_text(encoding="utf-8"))
        round_index = int(latest["round_index"])
        comment_id = latest["analyzed_rows"][-1]["comment_id"]
        (output / "checkpoints" / "pending_round.json").write_text(json.dumps({
            "status": "pending_classification", "round_index": round_index,
            "comments": [{"comment_id": comment_id}],
        }), encoding="utf-8")
        (output / "run_state.json").write_text(json.dumps({"status": "collecting"}), encoding="utf-8")
        provider = FixtureSemanticProvider(load_fixture(FIXTURE_PATH))
        resumed = ProductionRunner(
            test_config(), provider, FixtureConversationGateway(load_fixture(FIXTURE_PATH)), output
        ).run(ResearchRequest("Type 2 diabetes", "India", 12, "TEST"))
        self.assertEqual(provider.analyzed_comment_ids, [])
        pending = json.loads((output / "checkpoints" / "pending_round.json").read_text(encoding="utf-8"))
        self.assertEqual(pending["status"], "committed")
        self.assertEqual(resumed["metrics"]["actual_substantive_analyzed"], 12)

    def test_only_explicit_source_level_youtube_errors_are_suppressed(self) -> None:
        video = source_state("error_video", 1000).video
        gateway = ProductionYouTubeGateway("fixture-key", max_retries=0)
        with patch.object(gateway, "_get", side_effect=YouTubeAPIError("fixture")):
            gateway.failures = [{"status_code": 403, "message": '{"error":{"errors":[{"reason":"commentsDisabled"}]}}'}]
            page = gateway.fetch_comment_page(video, None, 10, "relevance")
            self.assertFalse(page.accessible)
            self.assertEqual(page.inaccessible_reason, "COMMENTS_DISABLED")
            for missing_reason in ("videoNotFound", "commentThreadNotFound"):
                gateway.failures = [{"status_code": 404, "message": json.dumps({
                    "error": {"errors": [{"reason": missing_reason}]}
                })}]
                page = gateway.fetch_comment_page(video, None, 10, "relevance")
                self.assertFalse(page.accessible)
                self.assertEqual(page.inaccessible_reason, "VIDEO_UNAVAILABLE")
            systemic = (
                (403, "quotaExceeded"), (429, "rateLimitExceeded"),
                (403, "keyInvalid"), (500, "backendError"), (404, "unexpectedFailure"),
            )
            for status, reason in systemic:
                gateway.failures = [{"status_code": status, "message": json.dumps({
                    "error": {"errors": [{"reason": reason}]}
                })}]
                with self.subTest(reason=reason), self.assertRaises(YouTubeAPIError):
                    gateway.fetch_comment_page(video, None, 10, "relevance")

    def test_richness_contract_and_test_spend_ceiling_are_enforced_locally(self) -> None:
        prompt = COMMENT_INSTRUCTIONS
        for phrase in ("specific situation", "social/family context", "vivid one-off",
                       "not automatically representative", "LOW-richness PRIMARY"):
            self.assertIn(phrase.casefold(), prompt.casefold())
        payload = deepcopy(load_fixture(FIXTURE_PATH))
        payload["mock_cost_per_call_usd"] = 1.0
        with self.assertRaisesRegex(RuntimeError, "spend ceiling"):
            ProductionRunner(
                test_config(max_model_spend_usd=2.5), FixtureSemanticProvider(payload),
                FixtureConversationGateway(payload), self.tmp_path / "cost_ceiling",
            ).run(ResearchRequest("Type 2 diabetes", "India", 12, "TEST"))

    def test_test_ceiling_is_scoped_and_real_openai_boundary_uses_remaining_budget(self) -> None:
        # DEMO/COMMERCIAL economics are intentionally not inferred from the TEST ceiling.
        self.assertEqual(test_config(max_model_spend_usd=25.0).max_model_spend_usd, 25.0)
        with self.assertRaisesRegex(ValueError, "approved \\$5.00 ceiling"):
            ProductionRunner(
                test_config(max_model_spend_usd=5.01),
                FixtureSemanticProvider(load_fixture(FIXTURE_PATH)),
                FixtureConversationGateway(load_fixture(FIXTURE_PATH)),
                self.tmp_path / "invalid_test_budget",
            ).run(ResearchRequest("Type 2 diabetes", "India", 10, "TEST"))

        class FakeTransport:
            def __init__(self):
                self.requests = []

            def request(self, request):
                self.requests.append(request)
                return StructuredResponse(rows=[{
                    "item_id": "topic", "status": "PROCEED",
                    "interpreted_topic": "fixture interpretation",
                    "ambiguity_reason": "", "clarification_question": "",
                }], returned_model="gpt-5.6-terra", api_call_count=1,
                    input_tokens=100, cached_input_tokens=10, output_tokens=20,
                    reasoning_tokens=0, estimated_cost_usd=0.4)

        checkpoint = CheckpointStore(self.tmp_path / "real_boundary_resume")
        checkpoint.save_model_spend(3.2)
        transport = FakeTransport()
        provider = OpenAIProductionProvider(
            "mock-secret-never-sent", "gpt-5.6-terra", transport=transport
        )
        provider.configure_spend_limit("TEST", 5.0, checkpoint.load_checkpointed_spend())
        self.assertAlmostEqual(provider.estimated_spend_usd(), 3.2)

        interpretation = provider.interpret_topic(
            ResearchRequest("Type 2 diabetes", "India", 1000, "TEST")
        )
        self.assertEqual(interpretation.status, "PROCEED")
        self.assertEqual(len(transport.requests), 1)
        self.assertEqual(transport.requests[0].model_id, "gpt-5.6-terra")
        self.assertAlmostEqual(provider.estimated_spend_usd(), 3.6)
        checkpoint.save_model_spend(provider.estimated_spend_usd())

        resumed_transport = FakeTransport()
        resumed = OpenAIProductionProvider(
            "mock-secret-never-sent", "gpt-5.6-terra", transport=resumed_transport
        )
        resumed.configure_spend_limit("TEST", 5.0, 5.0)
        self.assertAlmostEqual(resumed.estimated_spend_usd(), 5.0)
        before = len(resumed_transport.requests)
        with self.assertRaisesRegex(RuntimeError, "already reached before topic_interpretation"):
            resumed.interpret_topic(
                ResearchRequest("Type 2 diabetes", "India", 1000, "TEST")
            )
        self.assertEqual(len(resumed_transport.requests), before, "over-budget call reached the client boundary")
        self.assertAlmostEqual(resumed.estimated_spend_usd(), 5.0)
        telemetry = provider.telemetry()[0]
        self.assertEqual(
            (telemetry["provider"], telemetry["model"]),
            ("openai", "gpt-5.6-terra"),
        )

    def test_conservative_cleanup_removes_junk_but_keeps_short_lived_language(self) -> None:
        seen = set()
        self.assertEqual(clean_comment("🔥🔥", seen).reason, "EMOJI_OR_SYMBOL_ONLY")
        self.assertEqual(clean_comment("https://spam.example", seen).reason, "URL_ONLY")
        self.assertEqual(clean_comment("subscribe my channel", seen).reason, "OBVIOUS_PROMOTION_OR_SPAM")
        self.assertTrue(clean_comment("Diet plan please", seen).keep)
        self.assertEqual(clean_comment("Diet plan please", seen).reason, "DUPLICATE_TEXT")
        for text in ("I'm exhausted.", "मेरा परिवार नहीं समझता", "Enakku bayama irukku"):
            self.assertTrue(clean_comment(text, seen).keep)

    def test_live_mode_stays_locked_and_fixture_mode_never_loads_credentials(self) -> None:
        common = [
            "audience-production", "--keyword", "Type 2 diabetes", "--market", "India",
            "--depth", "12", "--output", str(self.tmp_path / "cli-output"),
            "--config", "config/production_funnel_test.json",
        ]
        with patch("sys.argv", [*common, "--mode", "live"]):
            with self.assertRaisesRegex(SystemExit, "Live mode is locked"):
                production_cli.main()
        with patch("sys.argv", [*common, "--mode", "fixture", "--fixture", str(FIXTURE_PATH)]), \
             patch.object(production_cli, "load_env_file", side_effect=AssertionError("must not load .env")), \
             patch.object(production_cli, "require_credentials", side_effect=AssertionError("must not inspect credentials")), \
             patch("builtins.print"):
            self.assertEqual(production_cli.main(), 0)


def run_fixture(tmp_path: Path, *, depth: int, config: ProductionConfig | None = None):
    payload = load_fixture(FIXTURE_PATH)
    provider = FixtureSemanticProvider(payload)
    gateway = FixtureConversationGateway(payload)
    output = tmp_path / "production_run"
    result = ProductionRunner(config or test_config(), provider, gateway, output).run(ResearchRequest("Type 2 diabetes", "India", depth, "TEST"))
    return result, provider, gateway, output


def test_config(**overrides) -> ProductionConfig:
    base = {"search_family_count": 12, "search_results_per_family": 50, "metadata_candidate_ceiling": 60, "breadth_source_target": 5, "breadth_comments_per_source": 3, "adaptive_round_substantive_target": 4, "adaptive_source_chunk_size": 2, "comment_page_size": 10, "primary_yield_threshold": 0.08, "yield_observation_minimum": 3, "soft_single_video_concentration": 0.25, "comment_order": "relevance", "source_relevance_batch_size": 25, "comment_analysis_batch_size": 3, "provider": "openai", "model": "gpt-5.6-terra", "maximum_retries": 2, "request_timeout_seconds": 90, "max_model_spend_usd": 5.0}
    base.update(overrides)
    return ProductionConfig.from_mapping(base)


def source_state(video_id: str, views: int, *, analyzed: int = 0, primary: int = 0) -> SourceState:
    return SourceState(video=VideoMetadata(video_id=video_id, channel_id=f"ch_{video_id}", title=video_id, description="", channel_name=video_id, view_count=views, comment_count=100, duration_seconds=600, publish_date="2026-01-01", source_url=f"https://www.youtube.com/watch?v={video_id}"), assessment=SourceAssessment(video_id, "RELEVANT", "fixture"), substantive_analyzed=analyzed, primary_count=primary)


def read_csv(path: Path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


if __name__ == "__main__":
    unittest.main()
