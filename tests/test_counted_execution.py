import copy
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from audience_intelligence.app.database import Database
from audience_intelligence.app.repository import Repository
from audience_intelligence.app.domain import SourceAllocation
from audience_intelligence.app.live_integration import LiveRuntime, GuardedSol, findings_contract
from audience_intelligence.app.live_safety import CollectionBudgetExhausted, MODEL, PROFILE, SafetyError
from audience_intelligence.app.accounting_shadow import Refused, digest, encoded
from audience_intelligence.app.prospective_execution import validate
from audience_intelligence.production.provider_common import StructuredRequest
from audience_intelligence.qualification import pack_corpus, unpack_corpus

ROOT=Path(__file__).resolve().parents[1]
A=ROOT/'artifacts/live_validation/token_count_verification_20260912'
CFG=ROOT/'artifacts/live_validation/counted_integration_20260913/candidate.disabled.json'

class FakeBoundary:
    counting_qa=True
    offline_only=True
    def __init__(self,p,receipt):self.p,self.receipt=p,receipt;self.counts=[];self.generations=[];self.mode=None
    def validate(self):pass
    def count(self,p,identity,timeout):
        self.counts.append(copy.deepcopy(p))
        if self.mode=='timeout':raise TimeoutError()
        r=copy.deepcopy(self.receipt)
        if self.mode!='foreign':r['identity']=identity # Explicit QA re-enveloping; raw receipt never claims new live authority.
        if self.mode=='malformed':r['input_tokens']=None
        return r
    def sol(self,p):
        self.generations.append(copy.deepcopy(p))
        ids=[r['evidence_id'] for r in unpack_corpus(json.loads(p['input'])['corpus'][0]['evidence_table'])][:3]
        rows=[dict(title='QA',summary='QA',tension='QA',evidence_ids=ids,representative_ids=ids[:1])]
        return dict(model=MODEL,service_tier='default',status='completed',output=[dict(type='message',content=[dict(type='output_text',text=json.dumps({'classifications':rows}))])],
            usage=dict(input_tokens=self.receipt['input_tokens'],output_tokens=10,input_tokens_details=dict(cached_tokens=0,cache_write_tokens=0),output_tokens_details=dict(reasoning_tokens=0)))
    def x(self,*a):raise AssertionError('not used')
    def youtube(self,*a):raise AssertionError('not used')

class CountedTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.net=patch.object(socket,'socket',side_effect=AssertionError('network forbidden'));self.net.start();self.addCleanup(self.net.stop)
    def setup_run(self,name='amura-235',config=None):
        count = {"saved-eight": 8, "amura-235": 235, "mixed-language-150": 150}[name]
        rows = [dict(evidence_id=f"QA-{i}", platform="YOUTUBE", origin_unit_id=f"source-{i}", incident_group=f"incident-{i}", verbatim_text=(
            "I saved a little each week. " if count != 150 else "हिन्दी 日本語 café " * 47
        ) + str(i)) for i in range(count)]
        receipt = dict(input_tokens=2511, http_status=200, outcome="ACCEPTED",
                       provider_request_id="offline-count", response_json={
                           "object": "response.input_tokens", "input_tokens": 2511})
        d=Path(self.tmp.name)/str(len(list(Path(self.tmp.name).iterdir())));d.mkdir()
        db=Database(d/'app.sqlite3');db.migrate();repo=Repository(db)
        uid=repo.create_admin('qa@example.invalid','QA','unused',workspace_name='QA')
        with db.connect() as c:user=dict(c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone())
        pid,_=repo.create_project_with_plan(user=user,topic='QA',target_market='India',depth=1,
            interpretation={},allocations=[SourceAllocation('YOUTUBE',1)],allocator_label='QA',execution_mode='LIVE_VALIDATION')
        cfg=copy.deepcopy(config or json.loads(CFG.read_text()))
        deps=FakeBoundary(None,receipt);rt=LiveRuntime(repo,cfg,deps,d/'runs');rt.register(pid)
        repo.primary_corpus=lambda _: rows
        prompt, schema = findings_contract(cfg)
        req=StructuredRequest('live_findings','openai',MODEL,prompt,schema,'live_findings','corpus',
                              [{'item_id':'corpus','evidence_table':pack_corpus(rows)}],PROFILE,0,30,
                              context={'topic':'QA'})
        g=GuardedSol(rt,pid,'findings')
        p=g.codec.build_payload(req);p['max_output_tokens']=12000
        deps.p=p
        return rt,pid,deps,g,req,p
    def test_three_synthetic_payloads_through_adapter(self):
        for name in ('saved-eight','amura-235','mixed-language-150'):
            with self.subTest(name=name):
                rt,pid,deps,g,req,p=self.setup_run(name)
                with rt.ledger(pid).owner():
                    g.request(req);g.request(req)
                self.assertEqual(deps.generations,[p]);self.assertEqual(len(deps.counts),1)
                with rt.counted(pid).ledger.tx() as c:
                    self.assertEqual(c.execute('SELECT state FROM shadow_attempts').fetchone()[0],'RECONCILED')
    def test_default_off_and_invalid_shares(self):
        cfg=json.loads(CFG.read_text());self.assertFalse(cfg['live_execution_enabled']);self.assertFalse(cfg['prospective_execution']['enabled'])
        for field,val in [('enabled',True),('count_liability',{'diagnostic':'old'}),('count_stage_shares',{'live_findings':400})]:
            x=copy.deepcopy(cfg);x['prospective_execution'][field]=val
            with self.assertRaises(Refused):validate(x)

    def test_count_billing_activation_contracts(self):
        from audience_intelligence.app.prospective_execution import validate_count_liability
        with self.assertRaises(Refused):validate_count_liability(None,'new-run',400)
        base=dict(run_id='new-run',approval_id='TEST_ONLY',maximum_attempts=400,diagnostic_only=False)
        bounded=dict(base,kind='bounded_request_liability',all_inclusive_dollar_cap_guaranteed=False,unknown_charge_accepted=True)
        validate_count_liability(bounded,'new-run',400)
        with self.assertRaises(Refused):validate_count_liability(dict(bounded,all_inclusive_dollar_cap_guaranteed=True),'new-run',400)
        verified=dict(base,kind='verified_pricing',terms_reference='TEST_ONLY',pricing_version='TEST',maximum_microusd_per_request=10)
        validate_count_liability(verified,'new-run',400)
        with self.assertRaises(Refused):validate_count_liability(dict(verified,diagnostic_only=True),'new-run',400)
    def test_failed_count_never_resends(self):
        for mode in ('timeout','malformed','foreign'):
            rt,pid,deps,g,req,p=self.setup_run();deps.mode=mode
            with rt.ledger(pid).owner():
                with self.assertRaises(Exception):g.request(req)
                rt.counted_engines.clear()
                with self.assertRaises(Exception):g.request(req)
            self.assertEqual(len(deps.counts),1);self.assertEqual(deps.generations,[])
    def test_bytes_and_tokens_independent(self):
        rt,pid,deps,g,req,p=self.setup_run('mixed-language-150')
        with rt.ledger(pid).owner():
            # Legacy guard still sees337083>160000 without making a count.
            self.assertGreater(g.estimate_input_tokens(req),g._input_ceiling(rt.config,'live_findings'))
            bad=copy.deepcopy(p);bad['instructions']+='x'*400000
            with self.assertRaisesRegex(Refused,'byte'):rt.counted(pid).execute(req,bad,'findings',lambda raw:None)
            deps.receipt['input_tokens']=128001;deps.receipt['response_json']['input_tokens']=128001
            with self.assertRaisesRegex(Refused,'token'):g.request(req)
            self.assertEqual(deps.generations,[])
    def test_changed_payload_refuses_and_cancel_stops(self):
        rt,pid,deps,g,req,p=self.setup_run()
        with rt.ledger(pid).owner():
            engine=rt.counted(pid)
            changed=copy.deepcopy(p);changed['input']=p['input'].replace('corpus','wrong',1)
            with self.assertRaises(Exception):engine.execute(req,changed,'findings',lambda raw:None)
            rt.repository.is_cancel_requested=lambda _:True
            with self.assertRaisesRegex(Refused,'cancel'):g.request(req)
        self.assertEqual(deps.counts,[])
    def test_concurrent_count_stage_and_synthesis_slot(self):
        cfg=json.loads(CFG.read_text())
        cfg['prospective_execution']['count_stage_shares']['shared_interpretation']=1
        rt,pid,deps,g,req,p=self.setup_run(config=cfg)
        with rt.ledger(pid).owner():
            engine=rt.counted(pid)
            def work(i):
                x=copy.deepcopy(p);x['instructions']+=str(i)
                try:engine.count('shared_interpretation',x,digest(req.items));return True
                except Refused:return False
            # Matching fake response still must bind its supplied identity; counts are test values.
            with ThreadPoolExecutor(2) as ex:result=list(ex.map(work,[1,2]))
            self.assertEqual(sum(result),1)
            g.request(req)
            self.assertEqual(len(deps.generations),1)

    def test_count_share_exhaustion_is_an_expected_source_capacity_stop(self):
        cfg=json.loads(CFG.read_text())
        cfg['prospective_execution']['count_stage_shares']['shared_interpretation']=1
        rt,pid,deps,g,req,p=self.setup_run(config=cfg)
        with rt.ledger(pid).owner():
            engine=rt.counted(pid)
            first=copy.deepcopy(p);first['instructions']+=' first'
            second=copy.deepcopy(p);second['instructions']+=' second'
            engine.count('shared_interpretation',first,digest(req.items))
            with self.assertRaisesRegex(CollectionBudgetExhausted,'stage/global slots'):
                engine.count('shared_interpretation',second,digest(req.items))
        self.assertEqual(len(deps.counts),1)

    def test_output_floor_blocks_count_before_an_unusable_generation(self):
        cfg=json.loads(CFG.read_text())
        cfg['limits']['calibration_pools_microusd']['synthesis']=239999
        rt,pid,deps,g,req,p=self.setup_run(config=cfg)
        with rt.ledger(pid).owner():
            with self.assertRaisesRegex(CollectionBudgetExhausted,'protected pool'):
                g.request(req)
        self.assertEqual(deps.counts,[])
        self.assertEqual(deps.generations,[])

    def test_exact_post_count_pool_refusal_is_also_expected_capacity(self):
        cfg=json.loads(CFG.read_text())
        # The output-only floor fits; the exact counted input does not.
        cfg['limits']['calibration_pools_microusd']['synthesis']=240001
        rt,pid,deps,g,req,p=self.setup_run(config=cfg)
        with rt.ledger(pid).owner():
            with self.assertRaisesRegex(CollectionBudgetExhausted,'protected pool'):
                g.request(req)
        self.assertEqual(len(deps.counts),1)
        self.assertEqual(deps.generations,[])
    def test_source_and_generation_share_money(self):
        rt,pid,deps,g,req,p=self.setup_run()
        with rt.ledger(pid).owner():
            engine=rt.counted(pid)
            dims=dict.fromkeys(engine.ledger.dimensions,0);dims.update(microusd=3900000,x_requests=1,posts=1)
            # Protected X retrieval cap refuses even when global money is available.
            with self.assertRaisesRegex(Refused,'pool'):
                engine.dispatch('resource:qa',{},dims,'x_retrieval',lambda _: {},lambda _:dims,lambda _:None)
            self.assertEqual(deps.generations,[])

    def test_service_composition_default_disabled(self):
        from audience_intelligence.app.service import ResearchService
        root=Path(self.tmp.name)/'service';(root/'config').mkdir(parents=True)
        path=root/'config/candidate.json';path.write_text(CFG.read_text())
        db=root/'var/live_validation/phase2a_20260906/qa.sqlite3'
        with self.assertRaises(SafetyError):ResearchService.from_config(path,db)
        deps=FakeBoundary({}, {})
        service=ResearchService.from_config(path,db,live_dependencies=deps)
        self.assertIs(service.coordinator.live_runtime,service.live_runtime)
        self.assertEqual(deps.counts,[]);self.assertEqual(deps.generations,[])

    def test_resource_adapter_atomic_concurrency(self):
        rt,pid,deps,g,req,p=self.setup_run()
        with rt.ledger(pid).owner():
            rt.counted(pid) # Initialize once before worker threads.
            sent=[]
            exposure=dict(microusd=900000,input_tokens=0,output_tokens=0,posts=1,users=1,quota=0,timeout=30)
            def work(i):
                try:
                    rt.ledger(pid).execute('x:qa'+str(i),'X',{'id':i},exposure,
                        lambda:(sent.append(i) or {'id':i}),lambda raw:{k:v for k,v in exposure.items() if k!='timeout'},lambda raw:None)
                    return True
                except Refused:return False
            with ThreadPoolExecutor(2) as ex:result=list(ex.map(work,[1,2]))
            self.assertEqual(sum(result),1);self.assertEqual(len(sent),1)
            with rt.counted(pid).ledger.tx() as c:
                totals=rt.counted(pid).ledger.totals(c)
                self.assertEqual(totals['microusd'],900000);self.assertEqual(totals['x_requests'],1)
            g.request(req)

    def test_count_cancellation_preserves_late_receipt(self):
        rt,pid,deps,g,req,p=self.setup_run();original=deps.count
        def late(*args,**kwargs):
            result=original(*args,**kwargs)
            with rt.repository.database.transaction() as c:c.execute("UPDATE research_projects SET status='CANCEL_REQUESTED' WHERE id=?",(pid,))
            return result
        deps.count=late
        with rt.ledger(pid).owner():
            with self.assertRaises(Refused):g.request(req)
            self.assertEqual(deps.generations,[])
            with rt.counted(pid).ledger.tx() as c:
                row=c.execute('SELECT * FROM counted_counts').fetchone()
                self.assertEqual(row['state'],'AMBIGUOUS');self.assertIsNotNone(row['receipt'])

    def test_generation_failure_restart_and_usage_overrun(self):
        for mode in ('timeout','overrun'):
            rt,pid,deps,g,req,p=self.setup_run();original=deps.sol
            def bad(body):
                if mode=='timeout':deps.generations.append(copy.deepcopy(body));raise TimeoutError()
                result=original(body);result['usage']['output_tokens']=12001;return result
            deps.sol=bad
            with rt.ledger(pid).owner():
                with self.assertRaises(Exception):g.request(req)
                rt.counted_engines.clear()
                with self.assertRaises(Exception):g.request(req)
                with rt.counted(pid).ledger.tx() as c:
                    row=c.execute('SELECT * FROM shadow_attempts').fetchone()
                    self.assertEqual(row['state'],'AMBIGUOUS')
                    if mode=='overrun':self.assertEqual(json.loads(row['actual'])['output_tokens'],12001)
            self.assertEqual(len(deps.generations),1)

    def test_classification_packing_does_not_count_candidates(self):
        from audience_intelligence.app.live_integration import _pack_by_measured_request
        from dataclasses import replace
        rt,pid,deps,g,req,p=self.setup_run()
        _pack_by_measured_request([1,2],lambda i:str(i),lambda items:replace(req,items=[{'item_id':str(i),'text':'x'} for i in items]),g,maximum_input_tokens=20000,label='QA')
        self.assertEqual(deps.counts,[])

if __name__=='__main__':unittest.main()
