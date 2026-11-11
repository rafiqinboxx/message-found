"""X discovery that reaches a run capacity bound keeps the posts it already retrieved (prj_9fe97b17dd2f45f1a387, 2026-09-16).

In that run the counted ledger refused the next X search page at the 1,500-post cap, the refusal escaped discovery, and
1,337 retrieved (paid) posts were never cleaned or screened. Offline; fake gateway; real `_discover`.
"""
import json
import tempfile
import unittest
from pathlib import Path

from audience_intelligence.app.live_safety import CollectionBudgetExhausted, SafetyError
from audience_intelligence.app.prospective_execution import BoundedCapacityExhausted
from audience_intelligence.x_diagnostic.config import ResearchConcept
from audience_intelligence.x_diagnostic.models import XPost
from audience_intelligence.x_diagnostic.pagination import SearchPage
from audience_intelligence.x_diagnostic.query_plan import build_query_plan
from audience_intelligence.x_diagnostic.runner import _discover

CONCEPTS = tuple(ResearchConcept(f"C{i}", f"Concept {i}", f"topic{i} words") for i in range(1, 4))
PLAN = build_query_plan(CONCEPTS, anchor_results=10, direct_reply_results=10, quote_results=10)
PAGES = {"TOPICAL_ANCHOR": 20, "DIRECT_REPLY_SUPPLEMENT": 20, "QUOTE_CONTRIBUTION": 20, "ANCHOR_CONVERSATION_EXPANSION": 20}


class Gateway:
    """Ten unique posts per page, a token on every page; refuses once `refuse_after` pages were served."""
    def __init__(self, refuse_after, error=BoundedCapacityExhausted("flexible global/completion capacity")):
        self.refuse_after, self.error, self.calls = refuse_after, error, []

    def search_full_archive_page(self, query, **kwargs):
        if len(self.calls) >= self.refuse_after:
            raise self.error
        self.calls.append((kwargs["query_id"], kwargs.get("next_token", "")))
        n = len(self.calls)
        posts = [XPost(str(1_000_000 + n * 100 + i), f"I kept trying and stalling {kwargs['query_id']} {n} {i}", "2026-07-01T00:00:00Z",
                       str(1_000_000 + n * 100 + i)) for i in range(10)]
        return SearchPage(posts, {}, f"page-{n + 1}")

    def search_full_archive(self, query, **kwargs):
        page = self.search_full_archive_page(query, **kwargs)
        return page.posts, page.included

    def lookup_posts(self, post_ids):
        return []

    def telemetry(self):
        return []


def discover(gateway, checkpoint, **extra):
    return _discover(PLAN, gateway, start_time="2025-09-15T00:00:00Z", end_time="2026-09-15T00:00:00Z", concepts=CONCEPTS,
                     anchors_per_concept=1, conversation_results_per_query=10, query_repairs=[], pagination_pages_by_role=PAGES,
                     pagination_posts_by_role={k: v * 10 for k, v in PAGES.items()}, checkpoint_path=checkpoint,
                     continuation_target=250, continuation_attempts=100, **extra)


class CapacityStop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.checkpoint = Path(self.tmp.name) / "x_discovery.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_without_stop_on_the_refusal_still_escapes_as_before(self):
        with self.assertRaises(BoundedCapacityExhausted):
            discover(Gateway(refuse_after=150), self.checkpoint)

    def test_capacity_refusal_keeps_every_retrieved_post_and_stops_paging(self):
        gateway = Gateway(refuse_after=150)
        posts, _, raw_hits, _, pagination = discover(gateway, self.checkpoint, stop_on=(CollectionBudgetExhausted,))
        self.assertEqual(len(posts), 1500)                      # 150 pages x 10 posts, none discarded
        self.assertEqual(len(gateway.calls), 150)               # the refused page was not retried
        self.assertEqual(pagination["capacity_stop"], "flexible global/completion capacity")
        saved = json.loads(self.checkpoint.read_text())
        self.assertTrue(saved["completed"])
        self.assertEqual(saved["capacity_stop"], "flexible global/completion capacity")
        self.assertEqual(raw_hits, 1500)

        resumed = Gateway(refuse_after=0)                       # the bound still holds on a later rerun
        again, _, _, _, again_pagination = discover(resumed, self.checkpoint, stop_on=(CollectionBudgetExhausted,))
        self.assertEqual(sorted(p.post_id for p in again), sorted(p.post_id for p in posts))
        self.assertEqual(again_pagination["capacity_stop"], "flexible global/completion capacity")

    def test_other_refusals_and_cancellation_still_raise(self):
        for error in (SafetyError("cancelled before dispatch"), RuntimeError("provider failure")):
            with self.subTest(error=type(error).__name__):
                with self.assertRaises(type(error)):
                    discover(Gateway(refuse_after=5, error=error), Path(self.tmp.name) / f"{type(error).__name__}.json",
                             stop_on=(CollectionBudgetExhausted,))

    def test_no_bound_means_unchanged_discovery(self):
        gateway = Gateway(refuse_after=10_000)
        posts, _, _, _, pagination = discover(gateway, self.checkpoint, stop_on=(CollectionBudgetExhausted,))
        self.assertNotIn("capacity_stop", pagination)
        baseline = Gateway(refuse_after=10_000)
        base_posts, _, _, _, _ = discover(baseline, Path(self.tmp.name) / "baseline.json")
        self.assertEqual(len(posts), len(base_posts))
        self.assertEqual(gateway.calls, baseline.calls)


if __name__ == "__main__":
    unittest.main()
