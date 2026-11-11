"""Narrow offline gates before the one authorized calibration; no real transports."""
import json
import unittest
from tests.test_market_refinement import MetadataWiringTests
from audience_intelligence.app.live_safety import CollectionBudgetExhausted, SafetyError
from audience_intelligence.app.workspace_views import _progress_view, _progress_payload

class PaidCalibrationPreflightTests(unittest.TestCase):
    setUp=MetadataWiringTests.setUp
    tearDown=MetadataWiringTests.tearDown
    def test_budget_exhaustion_preserves_partial_path_to_single_synthesis(self):
        for platform,adapter in self.service.coordinator.adapters.items():
            original=adapter.run
            def exhausted(original=original,**kwargs):
                original(**dict(kwargs,assigned_depth=3))
                raise CollectionBudgetExhausted('calibration classification budget exhausted')
            adapter.run=exhausted
        self.service.coordinator.run(self.pid)
        self.assertEqual(self.fake.calls.count(('SOL','live_findings')),1)
        self.assertEqual(self.repo.project(self.pid)['status'],'COMPLETED_PARTIAL')
        self.assertTrue(all(j['status']=='EXHAUSTED_PARTIAL' for j in self.repo.jobs(self.pid)))
    def test_blocking_safety_failure_does_not_synthesize(self):
        def failure(**kwargs):raise SafetyError('blocking synthetic safety failure')
        self.service.coordinator.adapters['X'].run=failure
        self.service.coordinator.run(self.pid)
        self.assertNotIn(('SOL','live_findings'),self.fake.calls)
        self.assertEqual(self.repo.project(self.pid)['status'],'FAILED')
    def test_progress_uses_actual_target_polling_and_cancel_id(self):
        detail=self.service.project_detail(self.pid,self.repo.user_by_email('metadata@example.test'))
        page=_progress_view(detail,'synthetic-csrf')
        self.assertIn('data-progress-depth>150<',page)
        self.assertIn('Audience experiences',page)   # this project predates the screened-depth contract
        self.assertIn('/research/'+self.pid+'/cancel',page)
        payload=_progress_payload(detail)
        self.assertEqual(payload['depth'],150)
        self.assertEqual(payload['analyzed'],0)
        self.assertEqual(self.fake.calls,[])
        self.service.cancel(self.pid,self.repo.user_by_email('metadata@example.test'))
        self.service.coordinator.run(self.pid)
        self.assertEqual(self.fake.calls,[])
        self.assertEqual(self.repo.project(self.pid)['status'],'CANCELLED')
    def test_cancel_during_synthesis_cannot_be_overwritten_by_late_success(self):
        original=self.rt.dependencies.sol
        from dataclasses import replace
        def cancel_after_response(payload):
            raw=original(payload)
            if payload['text']['format']['name']=='live_findings':
                self.repo.cancel_project(self.pid)
                with self.service.database.transaction() as c:
                    c.execute("UPDATE research_projects SET status='CANCELLED' WHERE id=?",(self.pid,))
            return raw
        self.rt.dependencies=replace(self.rt.dependencies,sol=cancel_after_response)
        self.service.coordinator.run(self.pid)
        self.assertEqual(self.repo.project(self.pid)['status'],'CANCELLED')
        with self.service.database.connect() as c:
            row=c.execute("SELECT status FROM live_attempts WHERE operation_key LIKE 'findings:%'").fetchone()
            self.assertEqual(row[0],'SUCCEEDED_RECONCILED')
