"""Targeted offline ETA/stop-reason regressions; no historical writes."""
import unittest
from audience_intelligence.app.workspace_views import _progress_payload, _progress_view, _state_notice

class CalibrationPresentationTests(unittest.TestCase):
    def project(self, **changes):
        return dict(dict(id='prj_test', execution_mode='LIVE_VALIDATION', status='RUNNING',
            topic='weight loss',company_name='Amura',target_market='India',current_stage=3, execution_stages=[1,2,3], conversations_analyzed=1,
            useful_experiences=1, requested_depth=150, eta_seconds=15453,
            qualification_measures={}, jobs=[]), **changes)
    def test_sparse_and_later_live_progress_never_replays_unsupported_eta(self):
        for count in (0,1,8,140):
            p=self.project(conversations_analyzed=count)
            self.assertIsNone(_progress_payload(p)['eta_seconds'])
            self.assertNotIn('258',_progress_view(p,'csrf'))
        self.assertEqual(_progress_payload(self.project(execution_mode='DEMO'))['eta_seconds'],15453)
    def test_classification_reservation_notice_uses_persisted_reason_and_style(self):
        p=self.project(status='COMPLETED_PARTIAL',conversations_analyzed=8,jobs=[dict(
            status='EXHAUSTED_PARTIAL',exhaustion_reason='calibration youtube_classification budget exhausted')])
        h=_state_notice(p)
        for text in ('notice notice-warn','role="status"','Research limit reached','Another classification batch','8 audience experiences','target of 150'):
            self.assertIn(text,h)
        self.assertNotIn('Available conversations exhausted',h)
        for status in ('FAILED','RESUMABLE','CANCELLED','RUNNING'):
            self.assertEqual(_state_notice(dict(p,status=status)),'')
    def test_unknown_stop_does_not_claim_supply_exhaustion(self):
        p=self.project(status='COMPLETED_PARTIAL',jobs=[dict(status='EXHAUSTED_PARTIAL',exhaustion_reason='other recorded boundary')])
        self.assertIn('Partial research available',_state_notice(p))
        self.assertNotIn('conversations exhausted',_state_notice(p))
