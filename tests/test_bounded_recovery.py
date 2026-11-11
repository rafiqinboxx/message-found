import json,tempfile,unittest
from pathlib import Path
from audience_intelligence.x_diagnostic.runner import _discover
from audience_intelligence.x_diagnostic.models import XPost
from audience_intelligence.x_diagnostic.pagination import SearchPage
from audience_intelligence.x_diagnostic.query_plan import XQuery,compile_x_query
from audience_intelligence.app.recovery import terminal_reason,MESSAGES
from audience_intelligence.app.workspace_views import _progress_state,_progress_payload,_progress_view

class Gateway:
    def __init__(self,duplicate=False):self.calls=[];self.duplicate=duplicate
    def search_full_archive_page(self,query,**kw):
        self.calls.append(kw);n=1 if self.duplicate else len(self.calls)
        return SearchPage([XPost(str(n),'I struggled to change my eating routine in India.', '2026-09-01T00:00:00Z',str(n))],{},'next'+str(n))

class RecoveryTests(unittest.TestCase):
    def discover(self,g,path,check=lambda q:True,target=10):
        return _discover([XQuery('q','c','TOPICAL_ANCHOR','diet',10)],g,
            start_time='2025-09-01',end_time='2026-09-01',concepts=[],anchors_per_concept=0,
            conversation_results_per_query=10,query_repairs=[],checkpoint_path=path,
            continuation_target=target,continuation_attempts=4,recovery_check=check)
    def test_progress_and_restart_no_duplicate_dispatch(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'checkpoint.json';g=Gateway();rows,*_=self.discover(g,p)
            self.assertEqual(len(rows),2);self.assertEqual(len(g.calls),2)
            self.discover(g,p);self.assertEqual(len(g.calls),2)
            self.assertEqual(json.loads(p.read_text())['recoveries'][0]['outcome'],'COMPLETED')
    def test_duplicate_results_and_cancellation_or_limits(self):
        with tempfile.TemporaryDirectory() as t:
            g=Gateway(True);rows,*_=self.discover(g,Path(t)/'a');self.assertEqual(len(rows),1);self.assertEqual(len(g.calls),2)
            g=Gateway();self.discover(g,Path(t)/'b',check=lambda q:False);self.assertEqual(len(g.calls),1)
            g=Gateway();self.discover(g,Path(t)/'c',target=1);self.assertEqual(len(g.calls),1)
    def test_shared_four_attempt_allowance_and_durable_pending(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'q';g=Gateway()
            plan=[XQuery('q'+str(i),'c','TOPICAL_ANCHOR','diet',10) for i in range(12)]
            args=dict(start_time='2025-09-01',end_time='2026-09-01',concepts=[],anchors_per_concept=0,
                      conversation_results_per_query=10,query_repairs=[],checkpoint_path=p,
                      continuation_target=150,continuation_attempts=4,recovery_check=lambda q:True)
            _discover(plan,g,**args);self.assertEqual(len(g.calls),16)
            state=json.loads(p.read_text());self.assertEqual(len(state['recoveries']),4)
            state['recoveries'][0]['outcome']='PENDING';p.write_text(json.dumps(state))
            _discover(plan,g,**args);self.assertEqual(len(g.calls),16)

    def test_syntax_only_repair(self):
        self.assertEqual(compile_x_query('(“diet loss” OR hunger)','-is:retweet'), '("diet loss" OR hunger) -is:retweet')
        with self.assertRaises(ValueError):compile_x_query('(diet OR','')
        with self.assertRaises(ValueError):compile_x_query('(diet OR ₹)','')
    def test_terminal_mapping_and_consumed_controls(self):
        p=dict(id='qa',status='FAILED',topic='QA',company_name='QA',target_market='India',
            current_stage=4,requested_depth=150,conversations_analyzed=135,useful_experiences=1,
            eta_seconds=None,grant_consumed=True,ledger=[{'event_type':'INSUFFICIENT_EVIDENCE'}])
        self.assertEqual(_progress_state(p)[1],MESSAGES['INSUFFICIENT_ELIGIBLE_EVIDENCE'])
        self.assertEqual(_progress_payload(p)['status_message'],_progress_state(p)[1])
        html=_progress_view(p,'fake');self.assertNotIn('>Retry<',html);self.assertIn('Back to Your Research',html)
        p['ledger']=[];self.assertEqual(terminal_reason(p),'UNKNOWN_FAILURE')
        p['jobs']=[{'status':'FAILED','terminal_error':'reservation budget limit'}];self.assertEqual(terminal_reason(p),'CAPACITY_OR_BUDGET')
        p['jobs']=[{'status':'FAILED','terminal_error':'Refused: count stage/global slots'}];self.assertEqual(terminal_reason(p),'CAPACITY_OR_BUDGET')

class GuardedRecoveryTests(unittest.TestCase):
    def test_actual_guard_limits_cancellation_and_ambiguity(self):
        from tests.test_counted_execution import CountedTests
        from audience_intelligence.app.recovery import page_permitted
        from audience_intelligence.app.accounting_shadow import Refused
        from types import MappingProxyType
        helper=CountedTests();helper.setUp();self.addCleanup(helper.doCleanups)
        rt,pid,deps,*_=helper.setup_run();q=XQuery('q','c','TOPICAL_ANCHOR','diet',10)
        with rt.ledger(pid).owner():
            engine=rt.counted(pid);ledger=engine.ledger
            self.assertTrue(page_permitted(rt,pid,q))
            caps=ledger.caps
            for dimension in ['x_requests','posts','users','microusd','serialized_bytes']:
                ledger.caps=MappingProxyType({**caps,dimension:0})
                self.assertFalse(page_permitted(rt,pid,q),dimension)
            ledger.caps=caps
            dims=dict.fromkeys(ledger.dimensions,0);dims.update(microusd=100,x_requests=1)
            ledger.reserve_exposure('ambiguous','x_retrieval',dims,'qa');ledger.dispatch_marker('ambiguous')
            with ledger.tx() as c:c.execute("UPDATE shadow_attempts SET state='AMBIGUOUS' WHERE key='ambiguous'")
            self.assertFalse(page_permitted(rt,pid,q))
            with ledger.tx() as c:self.assertEqual(ledger.totals(c)['microusd'],100)
            with rt.repository.database.transaction() as c:c.execute("UPDATE research_projects SET status='CANCELLED' WHERE id=?",(pid,))
            with self.assertRaises(Refused):page_permitted(rt,pid,q)
        self.assertEqual(deps.counts,[]);self.assertEqual(deps.generations,[])

class ApplicationRecoveryTests(unittest.TestCase):
    def test_real_x_adapter_uses_guarded_continuation_and_dedup(self):
        from tests.test_founder_journey import FounderTests
        from audience_intelligence.app.live_integration import LiveXAdapter
        helper=FounderTests();self.addCleanup(helper.doCleanups)
        service,user,fake=helper.setup_service()
        original=fake.x
        def paged(endpoint,params):
            raw=original(endpoint,params)
            if endpoint.endswith('/search/all'):raw.setdefault('meta',{})['next_token']='synthetic-next-page'
            return raw
        fake.x=paged
        pid=service.create_research(user,company_name='QA',topic='managing household debt',target_market='India',depth=150,start=False)
        rt=service.live_runtime;repo=service.repository
        with rt.ledger(pid).owner():
            rt.prepare(pid)
            job=next(j for j in repo.jobs(pid) if j['platform']=='X')
            result=LiveXAdapter(rt).run(project_id=pid,job_id=job['id'],assigned_depth=job['assigned_depth'],repository=repo,progress=lambda *a:None)
            actions=[json.loads(e['payload_json']) for e in repo.ledger(pid) if e['event_type']=='BOUNDED_RECOVERY']
            self.assertTrue(any(a['outcome']=='COMPLETED' for a in actions),actions)
            self.assertIn('COLLECTION_BOUND',result.exhaustion_reason)
            requests=[a for a in fake.source_payloads if a[0]=='X']
            self.assertLessEqual(len(requests),16)
            self.assertTrue(any('next_token' in a[2] for a in requests))
            with repo.database.connect() as c:
                count,unique=c.execute('SELECT count(*),count(distinct evidence_id) FROM screened_experiences WHERE project_id=?',(pid,)).fetchone()
            self.assertEqual(count,unique)
