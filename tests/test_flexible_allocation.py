"""Focused shared admission checks. All databases and transports are isolated fakes."""
import copy,json,tempfile,threading,unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from audience_intelligence.app.prospective_execution import FlexibleLedger, IntegratedLedger, validate
from audience_intelligence.app.flexible_allocation import VERSION, RESEARCH
from audience_intelligence.app.accounting_shadow import Refused, encoded
ROOT=Path(__file__).resolve().parents[1]
CFG=ROOT/'artifacts/live_validation/founder_journey_20260913/journey.proposed.disabled.json'

def candidate():
    c=json.loads(CFG.read_text())
    c['prospective_execution']['flexible_allocation']=dict(version=VERSION,enabled=True,research_microusd=6000000,
        maximum_count_attempts=sum(c['prospective_execution']['count_stage_shares'].values()),pending_input_tokens=128000)
    return c

class FlexibleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.cfg=candidate();validate(self.cfg)
        caps=self.cfg['limits'];p=self.cfg['prospective_execution']
        dims=dict(serialized_bytes=p['aggregate_serialized_bytes'],input_tokens=caps['input_tokens'],output_tokens=caps['output_tokens'],
                  microusd=caps['microusd'],requests=caps['requests']['SOL'],posts=caps['posts'],users=caps['users'],quota=caps['quota'],
                  x_requests=caps['requests']['X'],youtube_requests=caps['requests']['YOUTUBE'])
        pools=dict(caps['calibration_pools_microusd']);pools.update({s:6000000 for s in RESEARCH})
        self.l=FlexibleLedger(Path(self.tmp.name)/'qa.shadow.sqlite3',dims,pools)
        self.l.synthesis_resources=p['protected_synthesis_resources'];self.l.journey_resources=self.cfg['founder_journey']['protected_downstream_resources']
        self.l.setup_flex(self.cfg);self.l.collection_context=threading.local()
        with self.l.tx() as c:c.execute('CREATE TABLE counted_counts (key TEXT PRIMARY KEY,stage TEXT,state TEXT)')
    def exposure(self,**kw):return dict(dict.fromkeys(self.l.dimensions,0),**kw)
    def spent(self,key,scope,money):
        e=self.exposure(microusd=money)
        self.l.reserve_exposure(key,scope,e,key);self.l.dispatch_marker(key);self.l.settle(key,e)
    def test_saved_boundary_shapes_share_money_and_slots(self):
        self.spent('yt-saved','youtube_classification',782528)
        with self.l.tx() as c:
            for n in range(16):c.execute('INSERT INTO counted_counts VALUES (?,?,?)',(str(n),'x_evidence_classification','COUNTED'))
            self.l.count_capacity(c,'x_evidence_classification')
        self.l.prepare_work('gen:x_evidence_classification:17','x_evidence_classification',1,'payload17')
        self.l.reserve_exposure('gen:x_evidence_classification:17','x_classification',self.exposure(microusd=130000,requests=1),'exact17')
        self.l.prepare_work('gen:comment_analysis:23','comment_analysis',1,'payload23')
        self.l.reserve_exposure('gen:comment_analysis:23','youtube_classification',self.exposure(microusd=130000,requests=1),'exact23')
        with self.l.tx() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM flexible_work').fetchone()[0],0)
            self.assertEqual(self.l.totals(c,'youtube_classification')['microusd'],912528)
    def test_atomic_concurrent_global_stop(self):
        def run(n):
            try:self.l.reserve_exposure(str(n),'x_classification',self.exposure(microusd=3000000),str(n));return True
            except Refused:return False
        with ThreadPoolExecutor(max_workers=2) as ex:results=list(ex.map(run,range(2)))
        self.assertEqual(sum(results),1) # each individually fits, both plus synthesis do not
    def test_collection_pending_transfer_restart_and_no_double_reserve(self):
        self.l.collection_context.work=('comment_analysis',2)
        self.l.reserve_exposure('resource:page','youtube_retrieval',self.exposure(youtube_requests=1),'page')
        self.l.collection_context.work=None
        self.l.dispatch_marker('resource:page');self.l.settle('resource:page',self.exposure(youtube_requests=1))
        self.l.collection_received('resource:page',2)
        self.l.prepare_work('gen:comment_analysis:a','comment_analysis',2,'payload')
        self.l.prepare_work('gen:comment_analysis:a','comment_analysis',2,'payload')
        with self.l.tx() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM flexible_work').fetchone()[0],1)
        self.l.reserve_exposure('gen:comment_analysis:a','youtube_classification',self.exposure(microusd=10000),'actual')
        self.l.collection_received('resource:page',2) # replay cannot recreate consumed work
        with self.l.tx() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM flexible_work').fetchone()[0],0)
        self.assertEqual(self.l.reserve_exposure('gen:comment_analysis:a','youtube_classification',self.exposure(microusd=10000),'actual'),'RESERVED')
        with self.assertRaises(Refused):self.l.reserve_exposure('gen:comment_analysis:a','youtube_classification',self.exposure(microusd=10001),'different')
    def test_pending_and_final_reserves_block_more_collection_atomically(self):
        self.l.collection_context.work=('x_evidence_classification',10)
        with self.assertRaises(Refused):self.l.reserve_exposure('resource:large','x_retrieval',self.exposure(posts=10,microusd=150000),'large')
        with self.l.tx() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM flexible_work').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM shadow_attempts').fetchone()[0],0)
    def test_cancel_and_ambiguous_hold(self):
        self.l.collection_context.work=('comment_analysis',1)
        self.l.reserve_exposure('resource:cancel','youtube_retrieval',self.exposure(youtube_requests=1),'c')
        self.l.collection_context.work=None
        self.assertEqual(self.l.cancel('resource:cancel'),'CANCELLED')
        with self.l.tx() as c:self.assertFalse(self.l.work(c))
        self.l.reserve_exposure('amb','x_classification',self.exposure(microusd=100000),'a');self.l.dispatch_marker('amb')
        self.assertEqual(self.l.cancel('amb'),'AMBIGUOUS')
        with self.assertRaises(Refused):self.l.prepare_work('gen:comment_analysis:new','comment_analysis',1,'new')
        with self.l.tx() as c:self.assertEqual(self.l.totals(c)['microusd'],100000)
    def test_known_duplicate_records_and_pending_work_block_spend(self):
        for key,ids in [('page1',['a','b']),('page2',['b','c'])]:
            self.l.collection_context.work=('comment_analysis',2)
            self.l.reserve_exposure(key,'youtube_retrieval',self.exposure(youtube_requests=1),key)
            self.l.collection_context.work=None
            self.l.dispatch_marker(key);self.l.settle(key,self.exposure(youtube_requests=1))
            self.l.collection_received(key,2,ids)
        with self.l.tx() as c:
            self.assertEqual(sum(r['units'] for r in self.l.work(c)),3)
        with self.assertRaises(Refused):self.l.reserve_exposure('more','x_classification',self.exposure(microusd=3000000),'more')

    def test_global_count_bound_includes_completion(self):
        with self.l.tx() as c:
            for n in range(48):c.execute('INSERT INTO counted_counts VALUES (?,?,?)',(str(n),'comment_analysis','COUNTED'))
            with self.assertRaises(Refused):self.l.count_capacity(c,'x_evidence_classification')
    def test_disabled_contract_and_legacy_pool(self):
        self.cfg['prospective_execution']['flexible_allocation']['enabled']=False;validate(self.cfg)
        dims=dict(self.l.caps);pools=dict(self.cfg['limits']['calibration_pools_microusd'])
        old=IntegratedLedger(Path(self.tmp.name)/'legacy.shadow.sqlite3',dims,pools)
        e=self.exposure(microusd=912528)
        with self.assertRaises(Refused):old.reserve_exposure('a','youtube_classification',e,'a')
        bad=copy.deepcopy(self.cfg);bad['prospective_execution']['flexible_allocation']['maximum_count_attempts']+=1
        with self.assertRaises(Refused):validate(bad)

class ApplicationTests(unittest.TestCase):
    def test_actual_adapters_extra_batch_floor_replay_and_collection_refusal(self):
        import socket
        from unittest.mock import patch
        from tests.test_founder_journey import FounderTests
        import tests.test_founder_journey as fixture
        from audience_intelligence.app.live_integration import GuardedSol, GuardedX
        from audience_intelligence.app.live_safety import MODEL, PROFILE
        from audience_intelligence.production.provider_common import StructuredRequest
        from audience_intelligence.production.provider_contract import wrapper_schema
        from audience_intelligence.x_diagnostic.transport import FULL_ARCHIVE_ENDPOINT, LOOKUP_ENDPOINT, POST_FIELDS
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        path=Path(tmp.name)/'candidate.json';path.write_text(json.dumps(candidate()))
        helper=FounderTests();self.addCleanup(helper.doCleanups)
        with patch.object(socket.socket,'connect',side_effect=AssertionError('network forbidden')),patch.object(fixture,'CFG',path):
            service,user,fake=helper.setup_service()
            pid=service.create_research(user,company_name='Offline Finance',topic='managing household debt',target_market='India',depth=150,start=False)
            rt=service.live_runtime
            schema=wrapper_schema({'type':'object','properties':{'item_id':{'type':'string'},'ok':{'type':'boolean'}},'required':['item_id','ok'],'additionalProperties':False},count=1)
            calls=[]
            def sol(payload):
                calls.append(payload)
                item=json.loads(payload['input'])['rows'][0]
                return dict(model=MODEL,service_tier='default',status='completed',output=[dict(type='message',content=[dict(type='output_text',text=json.dumps({'classifications':[dict(item_id=item['item_id'],ok=True)]}))])],usage=dict(input_tokens=100,output_tokens=10,input_tokens_details=dict(cached_tokens=0,cache_write_tokens=0),output_tokens_details=dict(reasoning_tokens=0)))
            fake.sol=sol
            with rt.ledger(pid).owner():
                engine=rt.counted(pid)
                with engine.ledger.tx() as c:
                    for n in range(16):c.execute('INSERT INTO counted_counts VALUES (?,?,?,?,?,?,?)',(str(n),'x_evidence_classification','COUNTED','{}',0,None,None))
                for stage,source in [('x_evidence_classification','x'),('comment_analysis','youtube')]:
                    req=StructuredRequest(stage,'openai',MODEL,'offline fixture',schema,'fixture','rows',[{'item_id':stage}],PROFILE,0,30)
                    gateway=GuardedSol(rt,pid,source)
                    gateway.request(req);gateway.request(req)
                self.assertEqual(len(calls),2);self.assertEqual(len(fake.counts),2)
                rt.counted_engines.pop(pid)
                GuardedSol(rt,pid,'youtube').request(req)
                engine=rt.counted(pid)
                self.assertEqual(len(calls),2);self.assertEqual(len(fake.counts),2)
                def source(endpoint,params):
                    fake.source_payloads.append((endpoint,params))
                    return {'data':[{'id':'one','author_id':'author','text':'An offline personal account'}],'includes':{'users':[]}}
                fake.x=source
                gateway=GuardedX(rt,pid)
                params={'ids':'one','post.fields':POST_FIELDS}
                gateway._get(LOOKUP_ENDPOINT,params);gateway._get(LOOKUP_ENDPOINT,params)
                self.assertEqual(len(fake.source_payloads),1)
                # True exhaustion is refused before another fake COUNT.
                with engine.ledger.tx() as c:
                    for n in range(18,48):c.execute('INSERT INTO counted_counts VALUES (?,?,?,?,?,?,?)',(str(n),'comment_analysis','COUNTED','{}',0,None,None))
                req=StructuredRequest('comment_analysis','openai',MODEL,'offline fixture',schema,'fixture','rows',[{'item_id':'new'}],PROFILE,0,30)
                with self.assertRaises(Refused):GuardedSol(rt,pid,'youtube').request(req)
                self.assertEqual(len(fake.counts),2)
                before=len(fake.source_payloads)
                with self.assertRaises(Refused):GuardedX(rt,pid)._get(FULL_ARCHIVE_ENDPOINT,{'query':'debt','max_results':10,'post.fields':POST_FIELDS})
                self.assertEqual(len(fake.source_payloads),before)
                rt.repository.is_cancel_requested=lambda _:True
                with self.assertRaisesRegex(Refused,'cancel'):GuardedSol(rt,pid,'youtube').request(req)
                self.assertEqual(len(fake.counts),2)
