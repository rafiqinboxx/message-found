"""Request-size protections measured on the REAL request builders and byte estimator (2026-09-15, no network).

Sizes are the complete serialized OpenAI payload (instructions, schema, items, context) plus the 4,096-byte guard
allowance, exactly as `GuardedSol.estimate_input_tokens` measures and the counted guard compares."""
import inspect
import json
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from audience_intelligence.app import live_integration as LI, private_product, prospective_execution as PE
from audience_intelligence.app import support_check as SC
from audience_intelligence.app.live_safety import MODEL, PROFILE, SafetyError
from audience_intelligence.production.models import CommentRecord, ResearchRequest, TopicInterpretation
from audience_intelligence.production.provider_common import StructuredProductionProvider
from audience_intelligence.qualification import VERSION_V6
from audience_intelligence.x_diagnostic.classifier import XEvidenceClassifier
from audience_intelligence.x_diagnostic.models import EvidenceUnit, XPost

ROOT = Path(__file__).resolve().parents[1]
CFG = private_product.profile(json.loads((ROOT / "artifacts/live_validation/founder_company_market_20260913/journey.active.approved.json").read_text()),
                              Path("/tmp/full_product_test/founder.sqlite3"), {"id": "u", "workspace_id": "w"}, 500, Decimal("100"))
EST = LI.GuardedSol(SimpleNamespace(config=CFG), "prj_t", "youtube")
CEILING = LI.GuardedSol._input_ceiling(CFG, "comment_analysis")
ITEMS = LI.GuardedSol._item_ceiling(CFG, "comment_analysis")
REQ = ResearchRequest("Returning to work after parental leave", "Not country-specific", 250, "PHASE2C_LIVE", "Company", "")
INTERP = TopicInterpretation("PROCEED", "Experiences of returning to paid work after parental leave")


def youtube_provider():
    provider = StructuredProductionProvider(MODEL, None, operating_profile=PROFILE, maximum_retries=0)
    provider.provider_name, provider.qualified_depth, provider.qualification_version = "openai", True, VERSION_V6
    return provider


def comments(texts):
    return [CommentRecord(f"c{i}", t, "v1", "ch1", "Channel", "Back to work after leave | week one", f"https://youtu.be/v1?c={i}")
            for i, t in enumerate(texts)]


class LimitsInRunningConfig(unittest.TestCase):
    def test_limits_used_by_new_runs(self):
        self.assertEqual((CEILING, ITEMS), (64000, 8))
        self.assertEqual((LI.GuardedSol._input_ceiling(CFG, "x_evidence_classification"), LI.GuardedSol._item_ceiling(CFG, "x_evidence_classification")), (64000, 8))
        self.assertEqual(CFG["prospective_execution"]["synthesis_guarded_bytes"], 360000)
        self.assertEqual(CFG["prospective_execution"]["input_tokens"], 128000)
        # 2026-09-15: new customer runs no longer run the support check (internal evaluation only, via a recorded amendment).
        self.assertIs(CFG["support_check"]["enabled"], False)
        self.assertEqual(CFG["support_check"]["version"], "finding-support-check-v4")

    def test_counted_guard_uses_the_same_measure_before_count_or_dispatch(self):
        source = inspect.getsource(PE.CountedExecution._execute)
        guard = source.index("if len(frozen.encode())+4096>byte_limit:raise Refused('independent byte guard')")
        self.assertLess(guard, source.index("evidence=self.count("))
        self.assertLess(guard, source.index("return self.dispatch("))
        self.assertIn("return len(encoded(payload).encode())+4096", inspect.getsource(LI.GuardedSol.estimate_input_tokens))


class YouTubeClassification(unittest.TestCase):
    def pack(self, texts):
        return LI.pack_youtube_comment_batches(comments(texts), youtube_provider(), EST, research_request=REQ, interpretation=INTERP,
                                               context=None, maximum_input_tokens=CEILING, maximum_items=ITEMS)

    def measured(self, batch):
        return EST.estimate_input_tokens(youtube_provider().build_comment_request(REQ, INTERP, batch))

    def test_empty_request_overhead_includes_v6_prompt_and_schema(self):
        overhead = self.measured(comments(["x"]))
        self.assertIn("QUALIFIED-EXPERIENCE V6", youtube_provider().build_comment_request(REQ, INTERP, comments(["x"])).instructions)
        self.assertTrue(10000 < overhead < 30000, overhead)  # live runs add the shared research context on top

    def test_ordinary_batch_fits_one_request(self):
        texts = [f"Back at work {i} weeks after leave and pumping between meetings is exhausting. " * 4 for i in range(8)]
        batches = self.pack(texts)
        self.assertEqual([len(b) for b in batches], [8])
        self.assertLessEqual(self.measured(batches[0]), CEILING)

    def test_large_batch_splits_preserving_ids_and_full_text(self):
        texts = [(f"Comment {i}: " + "my first week back after leave felt impossible. " * 180) for i in range(8)]
        batches = self.pack(texts)
        self.assertGreater(len(batches), 1)
        flat = [c for b in batches for c in b]
        self.assertEqual([c.comment_id for c in flat], [f"c{i}" for i in range(8)])
        self.assertEqual([c.comment_text for c in flat], texts)
        self.assertTrue(all(self.measured(b) <= CEILING for b in batches))

    def test_one_unusually_long_comment_is_measured_as_oversized_not_truncated(self):
        long_text = "I went back to work after leave and " * 2200  # ~79 KB
        self.assertGreater(self.measured(comments([long_text])), CEILING)
        with self.assertRaisesRegex(SafetyError, "exceeds"):  # the packer fails closed; the collector pre-check skips it first
            self.pack([long_text])

    def test_oversized_record_is_kept_verbatim_in_the_ledger_and_not_screened(self):
        events = []
        class Tx:
            def __enter__(self): return SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: None))
            def __exit__(self, *a): return False
        repo = SimpleNamespace(database=SimpleNamespace(transaction=Tx), _append_ledger=lambda c, p, j, e, payload: events.append((e, payload)))
        text = "I went back to work after leave and " * 2200
        LI._record_oversized(repo, "prj_t", "job", "YOUTUBE", "comment_analysis", "c9", 90000, CEILING, {"verbatim_text": text})
        event, payload = events[0]
        self.assertEqual(event, "CLASSIFICATION_ITEM_OVERSIZED")
        self.assertFalse(payload["screened"]); self.assertEqual(payload["original"]["verbatim_text"], text)


class XClassification(unittest.TestCase):
    def units(self, texts):
        return [EvidenceUnit(f"X-{i}", XPost(str(1000 + i), t, "2026-09-01T00:00:00Z", str(1000 + i))) for i, t in enumerate(texts)]

    def classifier(self):
        return XEvidenceClassifier(EST, provider="openai", model=MODEL, operating_profile=PROFILE, batch_size=8, maximum_retries=0,
                                   qualification_context={"interpreted_topic": INTERP.interpreted_topic}, qualification_version=VERSION_V6,
                                   request_timeout_seconds=300, spend_ceiling_usd=100)

    def pack(self, texts, **kw):
        return LI.pack_x_sol_batches(self.units(texts), self.classifier(), EST, topic=REQ.keyword, market=REQ.target_market,
                                     company_name="Company", sector_context="", maximum_input_tokens=64000, maximum_items=8,
                                     maximum_requests=400, maximum_total_input_tokens=20_000_000, **kw)

    def test_ordinary_and_split_batches_preserve_posts(self):
        self.assertEqual([len(b) for b, _ in self.pack([f"Back at my desk after leave {i}, daycare called twice." for i in range(8)])], [8])
        texts = [f"Post {i}: " + "returning after leave meant renegotiating my hours. " * 150 for i in range(8)]
        batches = self.pack(texts)
        self.assertGreater(len(batches), 1)
        flat = [u for b, _ in batches for u in b]
        self.assertEqual([u.evidence_id for u in flat], [f"X-{i}" for i in range(8)])
        self.assertEqual([u.post.text for u in flat], texts)
        self.assertTrue(all(measured <= 64000 for _, measured in batches))

    def test_one_long_post_is_reported_and_the_rest_continue(self):
        seen = []
        texts = ["Short post about coming back to work.", "Long thread. " * 6000, "Another short post about nursery drop-offs."]
        batches = self.pack(texts, oversized=lambda unit, measured: seen.append((unit.evidence_id, unit.post.text, measured)))
        self.assertEqual([u.evidence_id for b, _ in batches for u in b], ["X-0", "X-2"])
        self.assertEqual((seen[0][0], seen[0][1]), ("X-1", texts[1])); self.assertGreater(seen[0][2], 64000)


class Synthesis(unittest.TestCase):
    def request_bytes(self, n, text_len):
        rows = [{"project_id": "prj_t", "evidence_id": f"AI-{i:020d}", "platform": "YOUTUBE" if i % 2 else "X", "origin_unit_id": f"v{i % 40}",
                 "incident_group": f"yt:{i}", "contributor_id": f"u{i}", "verbatim_text": ("x" * (text_len - 8)) + f"{i:08d}",
                 "evidence_basis": "DIRECT", "richness": "MEDIUM", "language": "English", "source_title": "Back to work after leave",
                 "source_timestamp": "2026-08-01T00:00:00Z", "config_version": "live:abc", "model_version": MODEL,
                 "classification": "PRIMARY", "market_eligibility": "ELIGIBLE"} for i in range(n)]
        captured = []
        class Captured(Exception):
            pass
        def capture(self, request):
            captured.append(request); raise Captured()
        runtime = SimpleNamespace(config=CFG, repository=SimpleNamespace(company_understanding=lambda pid: None))
        with mock.patch.object(LI.GuardedSol, "request", capture):
            with self.assertRaises(Captured):
                LI.SolFindingsProvider(runtime).synthesize(evidence=rows, company_name="Company", sector_context="", topic=REQ.keyword, target_market=REQ.target_market)
        request = captured[0]
        from audience_intelligence.qualification import unpack_corpus
        sent = unpack_corpus(request.items[0]["evidence_table"])
        self.assertEqual([r["verbatim_text"] for r in sent], [r["verbatim_text"] for r in rows])  # full text, every record
        return EST.estimate_input_tokens(request)

    def test_full_corpus_is_sent_and_the_limit_is_where_it_is(self):
        guard = CFG["prospective_execution"]["synthesis_guarded_bytes"]
        # A full 500-screened run where every record qualified, at this run's observed average text length (~250 chars).
        self.assertLess(self.request_bytes(500, 250), guard)
        # Near the limit (ASCII text): 500 records averaging 500 characters fit (339,927 bytes); 600 do not.
        self.assertLess(self.request_bytes(500, 500), guard)
        self.assertGreater(self.request_bytes(500, 600), guard)
        # prj_6b0e sent 88 records averaging 250 characters; the same shape measures far below the guard.
        self.assertLess(self.request_bytes(88, 250), guard // 5)


class SupportCheck(unittest.TestCase):
    FINDINGS = [{"id": f"fnd_{i}", "title": "Title " * 6, "summary": "Summary sentence. " * 12, "tension": "Tension. " * 6, "ordinal": i} for i in range(1, 8)]

    def records(self, texts):
        return [{"id": i, "evidence_id": f"AI-{i}", "platform": "YOUTUBE", "verbatim_text": t} for i, t in enumerate(texts)]

    def test_ordinary_split_and_oversized(self):
        measure = LI.GuardedSol(SimpleNamespace(config=CFG), "prj_t", "support").estimate_input_tokens
        ordinary = SC.plan_batches(self.FINDINGS, self.records(["Back at work after leave and the commute is brutal." * 3] * 24), measure, 64000)
        self.assertEqual([len(b) for b in ordinary], [24])
        texts = [f"{i} " + "first month back after leave, " * 250 for i in range(12)]
        split = SC.plan_batches(self.FINDINGS, self.records(texts), measure, 64000)
        self.assertGreater(len(split), 1)
        self.assertEqual([r["verbatim_text"] for b in split for r in b], texts)
        self.assertTrue(all(measure(SC.build_request(self.FINDINGS, b)) <= 64000 for b in split))
        seen = []
        huge = self.records(["ok record about returning to work"] * 2 + ["back " * 20000])
        kept = SC.plan_batches(self.FINDINGS, huge, measure, 64000, oversized=lambda r, m: seen.append(r["evidence_id"]))
        self.assertEqual(([r["evidence_id"] for b in kept for r in b], seen), (["AI-0", "AI-1"], ["AI-2"]))
        self.assertIn("oversized=lambda record, measured: not_checked.append(", inspect.getsource(SC.execute))


if __name__ == "__main__":
    unittest.main()
