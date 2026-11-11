"""Focused checks for the 2026-09-14 fixes: byte/item packing, oversized records,
owner-product new-run scope and the approved New Research form changes. No network."""
import json, unittest
from pathlib import Path
from types import SimpleNamespace

from audience_intelligence.app.live_integration import (
    GuardedSol, SafetyError, _pack_by_measured_request, pack_x_sol_batches)
from audience_intelligence.app import private_product
from audience_intelligence.app.workspace_views import _new_research_page

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / 'artifacts/live_validation/founder_company_market_20260913/journey.active.approved.json'


class Estimator:
    """Measured size = fixed overhead + text bytes, like the real byte estimator."""
    def __init__(self, overhead): self.overhead = overhead
    def estimate_input_tokens(self, batch): return self.overhead + sum(len(x.encode()) for x in batch)


def config(**limits):
    base = {'max_input_tokens': 20000, 'stage_input_ceilings': {}, 'stage_item_ceilings': {}}
    base.update(limits)
    return {'limits': base}


class PackingTests(unittest.TestCase):
    def test_legacy_guard_reproduces_failed_youtube_request(self):
        # prj_eb12c42651b14e7884ab: 18,368-byte empty request + 1,315-byte comment + JSON framing.
        texts = ['a' * 1821, 'b' * 100]
        with self.assertRaisesRegex(SafetyError, 'one comment exceeds'):
            _pack_by_measured_request(texts, lambda t: t, lambda b: b, Estimator(18368),
                                      maximum_input_tokens=20000, label='comment')

    def test_item_ceiling_splits_batches_and_preserves_every_record_once(self):
        texts = [f'comment {i}' for i in range(19)]
        batches = _pack_by_measured_request(texts, lambda t: t, lambda b: b, Estimator(15000),
                                            maximum_input_tokens=64000, label='comment', maximum_items=8)
        self.assertEqual([len(b) for b in batches], [8, 8, 3])
        self.assertEqual([t for b in batches for t in b], texts)

    def test_byte_ceiling_still_closes_a_batch_before_the_item_ceiling(self):
        texts = ['x' * 20000, 'y' * 20000, 'z' * 20000]
        batches = _pack_by_measured_request(texts, lambda t: t, lambda b: b, Estimator(15000),
                                            maximum_input_tokens=64000, label='comment', maximum_items=8)
        self.assertEqual([len(b) for b in batches], [2, 1])

    def test_one_oversized_x_record_is_recorded_not_fatal(self):
        Item = lambda i, text: SimpleNamespace(evidence_id=i, text=text)
        items = [Item('a', 'short'), Item('big', 'q' * 70000), Item('c', 'short too')]
        classifier = SimpleNamespace(build_request=lambda batch, **_: [i.text for i in batch])
        seen = []
        batches = pack_x_sol_batches(items, classifier, Estimator(15000), topic='t', market='m', company_name='c',
            sector_context='s', maximum_input_tokens=64000, maximum_requests=10, maximum_total_input_tokens=10**9,
            maximum_items=8, oversized=lambda item, measured: seen.append((item.evidence_id, measured)))
        self.assertEqual([[i.evidence_id for i in b] for b, _ in batches], [['a'], ['c']])
        self.assertEqual(seen, [('big', 85000)])
        with self.assertRaisesRegex(SafetyError, 'exceeds Sol input maximum'):
            pack_x_sol_batches(items, classifier, Estimator(15000), topic='t', market='m', company_name='c',
                sector_context='s', maximum_input_tokens=64000, maximum_requests=10, maximum_total_input_tokens=10**9)

    def test_classification_ceiling_requires_an_item_ceiling(self):
        raised = config(stage_input_ceilings={'comment_analysis': 64000})
        with self.assertRaisesRegex(SafetyError, 'may not exceed the legacy guard'):
            GuardedSol._input_ceiling(raised, 'comment_analysis')
        raised['limits']['stage_item_ceilings'] = {'comment_analysis': 8}
        self.assertEqual(GuardedSol._input_ceiling(raised, 'comment_analysis'), 64000)
        self.assertEqual(GuardedSol._input_ceiling(config(), 'comment_analysis'), 20000)
        for bad in (0, 26, '8'):
            with self.assertRaises(SafetyError):
                GuardedSol._item_ceiling(config(stage_item_ceilings={'comment_analysis': bad}), 'comment_analysis')
        with self.assertRaises(SafetyError):
            GuardedSol._item_ceiling(config(stage_item_ceilings={'live_findings': 8}), 'live_findings')

    def test_collector_leaves_oversized_comment_unclassified(self):
        from audience_intelligence.production.collector import AdaptiveRetainedCollector
        from audience_intelligence.production.models import CommentRecord
        comments = [CommentRecord(f'c{i}', 'huge' if i == 1 else 'fine', 'v1', 'ch', 'name', 'title', 'url') for i in range(3)]
        analysed = []
        class Provider:
            def classification_oversized(self, request, interpretation, comment):
                return 99999 if comment.comment_text == 'huge' else 0
            def analyze_comments(self, request, interpretation, batch):
                analysed.extend(c.comment_id for c in batch)
                from audience_intelligence.production.models import CommentAnalysis
                return [CommentAnalysis(c.comment_id, 'NOT_RELEVANT', 'NONE', 'LOW', 'en', 'x') for c in batch]
        collector = AdaptiveRetainedCollector.__new__(AdaptiveRetainedCollector)
        collector.provider = Provider(); collector.config = SimpleNamespace(comment_analysis_batch_size=25)
        saved = []
        collector.checkpoints = SimpleNamespace(save_pending_round=saved.append, save_round=lambda *a: None,
                                                mark_pending_committed=lambda *a: None)
        collector._provider_spend = lambda: 0
        collector._validate_analysis_batch = lambda batch, returned: None
        state = {'analysis_ids': set(), 'analyzed_rows': [], 'junk_rejections': [], 'rounds': [], 'source_states': []}
        pending = {'round_index': 1, 'comments': [c.__dict__ for c in comments], 'source_states': [],
                   'seen_comment_ids': [], 'seen_texts': [], 'raw_comment_count': 3}
        try:
            collector._commit_pending(None, None, state, pending)
        except Exception:
            pass  # remaining bookkeeping needs real source states; the classification boundary is what is tested
        self.assertEqual(analysed, ['c0', 'c2'])
        self.assertEqual([r['reason'] for r in saved[-1]['junk_rejections']], ['OVERSIZED_FOR_CLASSIFICATION_REQUEST'])


class NewRunScopeTests(unittest.TestCase):
    def profile(self, depth):
        template = json.loads(TEMPLATE.read_text())
        user = {'id': 'usr_test', 'workspace_id': 'wsp_test'}
        from decimal import Decimal
        return private_product.profile(template, Path('/tmp/full_product_test/founder.sqlite3'), user, depth, Decimal('100'))

    def test_depths_are_500_1000_2000_with_even_source_targets(self):
        from audience_intelligence.app.prospective_execution import validate
        from audience_intelligence.depth import allocation
        self.assertEqual(private_product.DEPTHS, (500, 1000, 2000))
        for depth in private_product.DEPTHS:
            cfg = self.profile(depth)
            validate(cfg)
            self.assertEqual(cfg['allocation'], {'YOUTUBE': depth // 2, 'X': depth // 2})
            self.assertEqual(allocation(cfg, depth), {'YOUTUBE': depth // 2, 'X': depth // 2})
            for stage, items in private_product.CLASSIFICATION_ITEM_CEILINGS.items():
                self.assertEqual(GuardedSol._input_ceiling(cfg, stage), private_product.CLASSIFICATION_BYTE_CEILING)
                self.assertEqual(GuardedSol._item_ceiling(cfg, stage), items)
            # Unchanged completion, model and budget contracts.
            self.assertEqual(cfg['limits']['max_input_tokens'], 20000)
            self.assertEqual(cfg['limits']['microusd'], 100_000_000)
            self.assertEqual(cfg['limits']['stage_output_ceilings']['x_evidence_classification'], 6000)

    def test_new_research_form_has_no_region_and_defaults_to_500(self):
        html = _new_research_page('csrf', '', user={'role': 'ADMIN', 'id': 'u'}, founder={'version': 'private-owner-v1'})
        self.assertNotIn('target_market', html)
        self.assertNotIn('Region', html)
        self.assertIn('value="500" class="sr" data-depth-input checked', html)
        self.assertEqual(html.count('data-depth-card '), 3)
        for depth in ('500', '1,000', '2,000'):
            self.assertIn(f'<span class="depth-n">{depth}</span>', html)
        self.assertNotIn('3,000', html)
        for forbidden in ('Budget', 'budget', 'test', 'Founder', '500 credits'):
            self.assertNotIn(forbidden, html.split('<form', 1)[1].split('</form>')[0])
        # Founder-selected demo estimates (2026-09-14), not measured performance.
        for meta in ('40 credits · 45 min', '74 credits · 60 min', '148 credits · 90 min'):
            self.assertIn(f'<span class="depth-meta">{meta}</span>', html)
            self.assertIn(f'data-depth-detail="{meta} · Sources: X and YouTube"', html)
        self.assertIn('data-depth-summary>40 credits · 45 min · Sources: X and YouTube', html)

    def test_other_modes_keep_their_existing_form(self):
        html = _new_research_page('csrf', '', user={'role': 'ADMIN', 'id': 'u'}, founder=None)
        self.assertIn('name="target_market" value="India"', html)
        self.assertIn('value="1000" class="sr" data-depth-input checked', html)
        self.assertIn('<span class="depth-meta">40 credits · 20–30 min</span>', html)
        self.assertIn('data-depth-summary>40 credits · 20–30 min · Sources: X and YouTube', html)

    def test_product_submission_is_not_country_specific(self):
        seen = {}
        class Child:
            def create_research(self, user, start=False, **kwargs):
                seen.update(kwargs); return 'prj_x'
            coordinator = SimpleNamespace(start=lambda pid: None)
        service = private_product.ProductService.__new__(private_product.ProductService)
        import threading, tempfile
        service.config = {'founder_journey': {'default_budget_usd': '100'}}
        service.template = json.loads(TEMPLATE.read_text())
        service.root = Path(tempfile.mkdtemp()); service.lock = threading.RLock()
        service.database = SimpleNamespace(path=service.root / 'full_product' / 'founder.sqlite3',
                                           transaction=lambda: __import__('contextlib').nullcontext(SimpleNamespace(execute=lambda *a: None)))
        service._service = lambda path: Child()
        with self.assertRaisesRegex(ValueError, '500, 1,000 or 2,000'):
            service.create_research({'role': 'ADMIN', 'id': 'u', 'workspace_id': 'w'}, company_name='A', topic='t',
                                    target_market='', depth=3000, submission_id='a' * 32)
        service.create_research({'role': 'ADMIN', 'id': 'u', 'workspace_id': 'w'}, company_name='A', topic='t',
                                target_market='India', depth=500, submission_id='b' * 32, start=False)
        self.assertEqual(seen['target_market'], private_product.NO_COUNTRY)


if __name__ == '__main__':
    unittest.main()
