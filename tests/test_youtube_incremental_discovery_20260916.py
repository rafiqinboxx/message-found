"""Incremental YouTube discovery for new runs (Rafiq, 2026-09-16). Offline; no network.

Exercises the real ProductionRunner and AdaptiveRetainedCollector with a paginating fake gateway and a fake semantic
provider: the fixed 100-candidate assessment cutoff and the one-search-page restriction no longer end collection while the
screened allocation is unmet. Proves wiring only, not live yield: whether more relevant videos exist is a live question.
"""
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from audience_intelligence.production.config import ProductionConfig
from audience_intelligence.production.models import (
    CommentAnalysis, CommentPage, CommentRecord, ResearchRequest, SearchFamily, SourceAssessment, TopicInterpretation,
    VideoMetadata,
)
from audience_intelligence.production.runner import ProductionRunner

FAMILIES = 12


def config(**overrides):
    base = dict(search_family_count=FAMILIES, search_results_per_family=50, metadata_candidate_ceiling=100, breadth_source_target=20,
                breadth_comments_per_source=15, adaptive_round_substantive_target=200, adaptive_source_chunk_size=20,
                comment_page_size=50, primary_yield_threshold=0.08, yield_observation_minimum=20, soft_single_video_concentration=0.25,
                comment_order="relevance", source_relevance_batch_size=24, comment_analysis_batch_size=24, provider="openai",
                model="gpt-5.6-sol", maximum_retries=0, request_timeout_seconds=30, max_model_spend_usd=100.0, incremental_discovery=True)
    base.update(overrides)
    return ProductionConfig.from_mapping(base)


class Gateway:
    """pages[family_id] = list of pages; each page is a list of video IDs. Tokens are 'f:<family>:<index>'."""
    platform_name = "youtube_fake"

    def __init__(self, pages, comments_per_video=30, repeat_token_for=(), comment_counts=None):
        self.pages, self.comments_per_video, self.repeat_token_for = pages, comments_per_video, set(repeat_token_for)
        self.comment_counts = comment_counts or {}
        self.search_calls, self.metadata_calls, self.comment_calls = [], [], []

    def search_page(self, family, market, results_per_family, page_token=None):
        index = int(page_token.split(":")[-1]) if page_token else 0
        self.search_calls.append((family.family_id, page_token))
        pages = self.pages.get(family.family_id, [])
        ids = pages[index] if index < len(pages) else []
        if family.family_id in self.repeat_token_for and index >= 1:
            return ids, page_token  # a broken provider repeating the same token
        return ids, (f"f:{family.family_id}:{index + 1}" if index + 1 < len(pages) else None)

    def video_metadata(self, video_ids, family_by_video):
        self.metadata_calls.append(list(video_ids))
        return [VideoMetadata(video_id=v, channel_id=f"ch-{v}", title=f"title {v}", description="", channel_name=f"ch-{v}",
                              view_count=1000, comment_count=self.comment_counts.get(v, self.comments_per_video), duration_seconds=600,
                              publish_date="2026-06-01", source_url=f"https://www.youtube.com/watch?v={v}",
                              search_family_ids=list(family_by_video.get(v, []))) for v in video_ids]

    def discover_videos(self, *args, **kwargs):
        raise AssertionError("incremental runs must not use one-page discovery")

    def fetch_comment_page(self, video, page_token, page_size, order):
        offset = int(page_token or 0)
        self.comment_calls.append((video.video_id, offset))
        total = self.comment_counts.get(video.video_id, self.comments_per_video)
        rows = [CommentRecord(comment_id=f"{video.video_id}-c{i}", comment_text=f"I lived through situation {i} with {video.video_id} and it changed my week",
                              video_id=video.video_id, channel_id=video.channel_id, channel_name=video.channel_name, video_title=video.title,
                              source_url=video.source_url, published_at="2026-07-01", like_count=0, retrieval_order=i)
                for i in range(offset, min(total, offset + page_size))]
        nxt = offset + len(rows)
        return CommentPage(video.video_id, rows, str(nxt) if nxt < total else None)

    def telemetry(self):
        return []


class Provider:
    provider_name, model_name = "fake", "fake-model"

    def __init__(self, relevant, fail_on_assess_call=None, spend_per_call=0.0):
        self.relevant, self.fail_on_assess_call, self.spend_per_call = set(relevant), fail_on_assess_call, spend_per_call
        self.assessed, self.analyzed, self.assess_calls, self.spent, self.ceiling = [], [], 0, 0.0, None

    def configure_spend_limit(self, cost_purpose, ceiling, spent=0.0):
        self.ceiling, self.spent = ceiling, spent

    def estimated_spend_usd(self):
        return self.spent

    def _charge(self):
        if self.ceiling is not None and self.spent >= self.ceiling:
            raise RuntimeError("model spend ceiling reached")
        self.spent += self.spend_per_call

    def interpret_topic(self, request):
        return TopicInterpretation("PROCEED", request.keyword)

    def plan_searches(self, request, interpretation, count, correction=None):
        return [SearchFamily(f"F{i}", f"concept {i} distinct angle {i}", f"query {i}", "discussion") for i in range(count)]

    def assess_sources(self, request, interpretation, videos):
        self.assess_calls += 1
        if self.fail_on_assess_call and self.assess_calls == self.fail_on_assess_call:
            raise RuntimeError("fixture interruption during assessment")
        self._charge()
        ids = [v.video_id for v in videos]
        assert not set(ids) & set(self.assessed), "a video was assessed twice"
        self.assessed.extend(ids)
        return [SourceAssessment(v, "RELEVANT" if v in self.relevant else "ADJACENT", "fixture") for v in ids]

    def analyze_comments(self, request, interpretation, comments):
        self._charge()
        ids = [c.comment_id for c in comments]
        assert not set(ids) & set(self.analyzed), "a comment was screened twice"
        self.analyzed.extend(ids)
        return [CommentAnalysis(c.comment_id, "PRIMARY", "DIRECT", "MEDIUM", "English", "fixture") for c in comments]

    def telemetry(self):
        return []


class LiveLikeProvider(Provider):
    """Counts screened records and returns v7 labels, as the live YouTube provider does (enables the larger-depth rerun)."""
    qualified_depth = screened_depth = True
    qualification_version = "qualified-experience-v7"

    def persisted_screened_count(self):
        return len(self.analyzed)

    def analyze_comments(self, request, interpretation, comments):
        rows = super().analyze_comments(request, interpretation, comments)
        labels = dict(topic_match="MATCH", lived_experience="CONCRETE", promotion="NONE", experience_basis="SPEAKER_EXPERIENCE",
                      relationship_quote="", experience_type="OUTCOME", experience_source="STATED_IN_TEXT")
        return [CommentAnalysis(r.comment_id, r.relevance, r.evidence_basis, r.richness, r.language, r.reason_short,
                                qualification=dict(labels, experience_quote=c.comment_text)) for r, c in zip(rows, comments)]


def one_page_each(total, per_family=None):
    """`total` unique videos spread over 12 families, one page each."""
    per_family = per_family or -(-total // FAMILIES)
    ids = [f"v{i:04d}" for i in range(total)]
    return {f"F{f}": [ids[f * per_family:(f + 1) * per_family]] for f in range(FAMILIES)}


class IncrementalDiscovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.no_network = [patch.object(socket.socket, "connect", side_effect=AssertionError("network")),
                           patch.object(socket, "create_connection", side_effect=AssertionError("network"))]
        for p in self.no_network:
            p.start()

    def tearDown(self):
        for p in self.no_network:
            p.stop()
        self.tmp.cleanup()

    def run_once(self, gateway, provider, depth, cfg=None, name="run"):
        output = Path(self.tmp.name) / name
        return ProductionRunner(cfg or config(), provider, gateway, output).run(ResearchRequest("topic", "Not country-specific", depth, "PHASE2C_LIVE")), output

    def test_relevant_video_beyond_candidate_100_is_assessed_and_used_then_work_stops(self):
        gateway = Gateway(one_page_each(240, per_family=20), comments_per_video=60)
        provider = Provider(relevant={"v0230"})  # the 12th family's 11th video: beyond the first 100 balanced candidates
        result, output = self.run_once(gateway, provider, depth=40)
        metrics = result["metrics"]
        self.assertEqual(metrics["substantive_comments_analyzed"], 40)
        self.assertIn("v0230", {row.split("-c")[0] for row in provider.analyzed})
        self.assertGreater(len(provider.assessed), 100)
        self.assertLess(len(provider.assessed), 240, "assessment stops once the allocation is reachable")
        self.assertEqual(len(provider.assessed), len(set(provider.assessed)))
        self.assertTrue(all(token is None for _, token in gateway.search_calls), "no further search page was needed")
        self.assertGreater(metrics["metadata_candidates_unassessed"], 0)
        self.assertEqual(metrics["discovery_contract"], "youtube-incremental-discovery-v1")

    def test_second_search_page_supplies_candidates_when_first_pages_are_used_up(self):
        pages = {f"F{f}": [[f"a{f}-{i}" for i in range(5)]] for f in range(FAMILIES)}
        pages["F3"].append([f"b3-{i}" for i in range(5)])
        gateway = Gateway(pages, comments_per_video=50)
        provider = Provider(relevant={"b3-2"})
        result, _ = self.run_once(gateway, provider, depth=30)
        self.assertIn(("F3", "f:F3:1"), gateway.search_calls)
        self.assertEqual(result["metrics"]["substantive_comments_analyzed"], 30)
        self.assertIn("b3-2", {c.split("-c")[0] for c in provider.analyzed})
        self.assertEqual(result["metrics"]["search_pages_read"], FAMILIES + 1)

    def test_duplicate_videos_and_repeated_tokens_cannot_duplicate_screening_or_loop(self):
        pages = {f"F{f}": [["dup-0", "dup-1", f"u{f}"], ["dup-0", f"p2-{f}"], [f"p3-{f}"]] for f in range(FAMILIES)}
        gateway = Gateway(pages, comments_per_video=4, repeat_token_for={"F0", "F1"})
        provider = Provider(relevant={"dup-0", "p2-0", "p2-5", "p3-7"})
        result, _ = self.run_once(gateway, provider, depth=500)
        self.assertEqual(provider.assessed.count("dup-0"), 1)
        self.assertEqual(len(provider.analyzed), len(set(provider.analyzed)))
        for family in ("F0", "F1"):  # repeated token: page 2 read once, never again
            self.assertEqual(sum(1 for f, t in gateway.search_calls if f == family and t), 1)
        self.assertLessEqual(len(gateway.search_calls), FAMILIES * 3)
        metrics = result["metrics"]
        self.assertEqual((metrics["searches_exhausted"], metrics["metadata_candidates_unassessed"]), (FAMILIES, 0))
        self.assertLess(metrics["substantive_comments_analyzed"], 500)

    def test_exhausted_searches_finish_honestly(self):
        gateway = Gateway({f"F{f}": [[f"x{f}-{i}" for i in range(3)], [f"y{f}-{i}" for i in range(3)]] for f in range(FAMILIES)})
        provider = Provider(relevant=set())
        result, output = self.run_once(gateway, provider, depth=500)
        metrics = result["metrics"]
        self.assertEqual(metrics["outcome"], "INSUFFICIENT_SUBSTANTIVE_COMMENTS")
        self.assertEqual((metrics["substantive_comments_analyzed"], metrics["searches_exhausted"], metrics["metadata_candidates_unassessed"]), (0, FAMILIES, 0))
        self.assertEqual(len(provider.assessed), FAMILIES * 6)
        self.assertEqual(json.loads((output / "run_state.json").read_text())["status"], "completed")

    def test_spend_ceiling_still_stops_expansion(self):
        gateway = Gateway(one_page_each(600, per_family=50), comments_per_video=5)
        provider = Provider(relevant=set(), spend_per_call=1.0)
        with self.assertRaisesRegex(RuntimeError, "model spend ceiling reached"):
            self.run_once(gateway, provider, depth=500, cfg=config(max_model_spend_usd=6.0))
        self.assertLess(len(provider.assessed), 600)

    def test_selected_depths_drive_the_same_logic(self):
        for depth in (500, 1000, 2000):
            with self.subTest(depth=depth):
                # 12 families x 8 pages x 10 videos (960); every 3rd video relevant with 10 comments, so page 1 holds only 400.
                ids = iter(f"d{depth}-{i}" for i in range(10_000))
                pages = {f"F{f}": [[next(ids) for _ in range(10)] for _ in range(8)] for f in range(FAMILIES)}
                relevant = {v for page in pages.values() for p in page for v in p if int(v.split("-")[1]) % 3 == 0}
                gateway, provider = Gateway(pages, comments_per_video=10), Provider(relevant)
                result, _ = self.run_once(gateway, provider, depth=depth, cfg=config(search_results_per_family=10), name=f"d{depth}")
                metrics = result["metrics"]
                self.assertEqual(metrics["substantive_comments_analyzed"], depth)
                self.assertGreater(metrics["search_pages_read"], FAMILIES, "later search pages were needed")
                self.assertLess(metrics["metadata_candidates_evaluated"], 960, "discovery stopped once the target was reachable")
                self.assertGreater(metrics["searches_with_unfollowed_next_page"] + metrics["metadata_candidates_unassessed"], 0)

    def test_checkpoint_recovery_does_not_repeat_completed_work(self):
        pages = {f"F{f}": [[f"p{f}-{i}" for i in range(12)], [f"q{f}-{i}" for i in range(12)]] for f in range(FAMILIES)}
        relevant = {"p2-3", "q4-1", "q9-7"}
        first_gateway, first_provider = Gateway(pages, comments_per_video=20), Provider(relevant, fail_on_assess_call=9)
        with self.assertRaisesRegex(RuntimeError, "fixture interruption"):
            self.run_once(first_gateway, first_provider, depth=60, name="resume")
        resumed_gateway, resumed_provider = Gateway(pages, comments_per_video=20), Provider(relevant)
        result, output = self.run_once(resumed_gateway, resumed_provider, depth=60, name="resume")
        self.assertFalse(set(first_provider.assessed) & set(resumed_provider.assessed), "completed assessments repeated")
        self.assertFalse(set(first_provider.analyzed) & set(resumed_provider.analyzed), "completed screening repeated")
        followed_first = {c for c in first_gateway.search_calls if c[1]}
        followed_again = {c for c in resumed_gateway.search_calls if c[1]}
        self.assertFalse(followed_first & followed_again, "a followed search page was requested again")
        self.assertTrue(all(t for _, t in resumed_gateway.search_calls), "first pages were not re-requested")
        self.assertEqual(result["metrics"]["substantive_comments_analyzed"], 60)

    def test_reallocated_larger_depth_continues_discovery_without_repeating_work(self):
        pages = {f"F{f}": [[f"r{f}-{i}" for i in range(10)], [f"s{f}-{i}" for i in range(10)]] for f in range(FAMILIES)}
        relevant = {"r1-1", "r7-2", "s2-3", "s8-4"}
        gateway, provider = Gateway(pages, comments_per_video=25), LiveLikeProvider(relevant)
        first, output = self.run_once(gateway, provider, depth=30, name="realloc")
        self.assertEqual(first["metrics"]["substantive_comments_analyzed"], 30)
        calls_before, assessed_before, analyzed_before = list(gateway.search_calls), list(provider.assessed), list(provider.analyzed)
        second, _ = self.run_once(gateway, provider, depth=90, name="realloc")  # coordinator reallocation raises this job's depth
        self.assertEqual(second["metrics"]["substantive_comments_analyzed"], 90)
        self.assertEqual(provider.assessed[:len(assessed_before)], assessed_before)
        self.assertEqual(len(provider.assessed), len(set(provider.assessed)))
        self.assertEqual(len(provider.analyzed), len(set(provider.analyzed)))
        self.assertTrue(all(t for _, t in gateway.search_calls[len(calls_before):]), "first pages were not requested again")
        self.assertGreater(len(gateway.search_calls), len(calls_before), "second pages supplied the larger allocation")

    def test_historical_config_keeps_one_page_and_the_100_cutoff(self):
        legacy = config(incremental_discovery=False)
        self.assertNotIn("incremental_discovery", legacy.as_dict())
        self.assertIn("incremental_discovery", config().as_dict())

        class OnePage(Gateway):
            def discover_videos(self, families, market, results):
                return self.video_metadata([v for f in families for v in self.pages[f.family_id][0]], {})
        gateway = OnePage(one_page_each(240, per_family=20), comments_per_video=60)
        provider = Provider(relevant={"v0230"})
        result, _ = self.run_once(gateway, provider, depth=40, cfg=legacy, name="legacy")
        self.assertEqual(len(provider.assessed), 100)
        self.assertEqual(result["metrics"]["outcome"], "NO_RELEVANT_SOURCES_FOUND")
        self.assertNotIn("discovery_contract", result["metrics"])


if __name__ == "__main__":
    unittest.main()
