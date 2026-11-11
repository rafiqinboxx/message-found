"""Focused terminal COUNT regression; no HTTP or live state."""
import json
import sqlite3
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from audience_intelligence.app.flexible_allocation import ForecastMixin
from audience_intelligence.app.prospective_execution import CountedExecution
from audience_intelligence.app.accounting_shadow import Refused
from audience_intelligence.app.workspace_views import _project_page

class ResumeRejectedCountTests(unittest.TestCase):
    def setUp(self):
        self.c=sqlite3.connect(':memory:');self.c.row_factory=sqlite3.Row
        self.addCleanup(self.c.close)
        self.c.executescript("""
            CREATE TABLE counted_counts (
                key TEXT PRIMARY KEY, state TEXT, stage TEXT, error TEXT, receipt TEXT, started TEXT
            );
            CREATE TABLE shadow_attempts (key TEXT PRIMARY KEY);
        """)
        receipt = dict(outcome="FAILED", http_status=400, provider_request_id="offline-request",
                       response_json={"error": {"code": "unknown_parameter", "param": "include"}})
        self.c.execute("INSERT INTO counted_counts VALUES (?, ?, ?, ?, ?, ?)",
                       ("offline-count", "REJECTED", "company_understanding",
                        "DEFINITIVE_HTTP_400_UNKNOWN_PARAMETER_INCLUDE",
                        json.dumps(receipt), "2026-01-01"))
    def engine(self):
        @contextmanager
        def tx():
            with self.c:yield self.c
        return SimpleNamespace(ledger=SimpleNamespace(tx=tx))
    def test_exact_rejection_reconciliation_is_idempotent_consumed_and_not_stale_failure(self):
        before=dict(self.c.execute('SELECT * FROM counted_counts').fetchone())
        for _ in range(2):self.assertTrue(CountedExecution.reconcile_definitive_count_rejection(self.engine())['attempt_consumed'])
        self.assertEqual(before,dict(self.c.execute('SELECT * FROM counted_counts').fetchone()))
        self.assertIsNone(CountedExecution.failure_detail(self.engine()))
        self.assertEqual(self.c.execute('SELECT count(*) FROM counted_counts').fetchone()[0],1)
    def test_guard_allows_rejected_but_preserves_ambiguous_and_restart_holds(self):
        checked=[]
        guard=SimpleNamespace(active_counts=set(),check_capacity=lambda *a:checked.append(True))
        ForecastMixin.reserve_guard(guard,self.c,'new','company_understanding',{})
        self.assertEqual(checked,[True])
        for state in ('AMBIGUOUS','DISPATCHED'):
            self.c.execute('UPDATE counted_counts SET state=?',(state,))
            with self.assertRaisesRegex(Refused,'unresolved count'):ForecastMixin.reserve_guard(guard,self.c,'new','company_understanding',{})
        self.assertEqual(checked,[True])
    def test_different_error_or_active_attempt_cannot_be_reconciled(self):
        self.c.execute("UPDATE counted_counts SET error='different'")
        with self.assertRaises(Refused):CountedExecution.reconcile_definitive_count_rejection(self.engine())
        self.c.execute("UPDATE counted_counts SET state='DISPATCHED'")
        with self.assertRaises(Refused):CountedExecution.reconcile_definitive_count_rejection(self.engine())
    def test_zero_records_copy(self):
        p=dict(id='P',topic='Topic',company_name='Company',target_market='India',conversations_analyzed=0,requested_depth=150,status='FAILED',findings=[],jobs=[],synthesis=None,depth_contract={},qualification_measures={},ledger=[])
        html=_project_page(p,'csrf')
        self.assertIn('No conversations have been analysed.',html)
        self.assertNotIn('Saved conversations remain',html)
        p['screened_evidence']=[{'text':'Saved rejected record'}]
        self.assertIn('Saved conversations remain',_project_page(p,'csrf'))
