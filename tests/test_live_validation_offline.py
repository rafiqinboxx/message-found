from __future__ import annotations

import copy
import json
from pathlib import Path
import sqlite3
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from audience_intelligence.app.service import ResearchService
from audience_intelligence.app.live_safety import OfflineTransports, SafetyError, DispatchLedger, MODEL, PROFILE, digest, encoded, validate_live_config
from audience_intelligence.app.live_integration import GuardedSol, GuardedX, validate_support, FINDINGS_SCHEMA
from audience_intelligence.app.domain import EvidenceWrite
from audience_intelligence.app.workspace_views import _is_approved, _approved_evidence, _evidence_csv
from audience_intelligence.production.provider_common import StructuredRequest
from audience_intelligence.production.provider_contract import (
    SEARCH_FAMILY_TAXONOMY, TOPIC_INSTRUCTIONS, TOPIC_ITEM, wrapper_schema,
)

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT/'config/live_validation_offline.json'
ISOLATION = ROOT/'var/live_validation/phase2a_20260906/tests'


class FakeSources:
    def __init__(self):
        self.calls=[]
        self.lock=threading.Lock()
        self.corrupt=None
    #: Realistic Sol behaviour under the locked twelve-family taxonomy prompt: one
    #: family per approved family, each concept carrying that family's own angle.
    #: The previous fake returned ``concept0..concept11``, which is trivially
    #: distinct and therefore hid the distinctness gate from every offline test.
    def plan_families(self,n):
        families=[]
        for i in range(n):
            name,role=SEARCH_FAMILY_TAXONOMY[i%len(SEARCH_FAMILY_TAXONOMY)]
            families.append({
                'family_id':f'F{i}',
                'concept':f'{name}: {role} — India financial debt',
                'query':f'India financial debt experience {i}',
                'source_format_intent':'discussion',
            })
        return families

    def note(self,*args):
        with self.lock:self.calls.append(args)
    def sol(self,payload):
        name=payload['text']['format']['name']; self.note('SOL',name)
        self.assert_profile(payload)
        body=json.loads(payload['input'])
        # Select the item array by shape, never positionally: the request body may
        # also carry a request-level 'shared_research' context alongside it.
        items=next(v for k,v in body.items() if k!='shared_research' and isinstance(v,list))
        if name=='live_shared_interpretation':
            rows=[{'item_id':'topic','interpreted_topic':'Financial Freedom','inclusion':'India lived financial experience',
                   'exclusion':'advice and promotion','concepts':[{'concept_id':'D1','label':'debt','base_query':'(debt OR EMI) India'}]}]
        elif name=='production_search_planning':
            n=int(items[0]['family_count'])
            rows=[{'item_id':'plan','families':self.plan_families(n)}]
        elif name=='production_source_relevance':
            rows=[{'item_id':i['item_id'],'relevance':'RELEVANT','reason_short':'relevant financial experience'} for i in items]
        elif name in {'production_comment_analysis','x_diagnostic_evidence_classification'}:
            rows=[{'item_id':i['item_id'],'relevance':'PRIMARY','evidence_basis':'DIRECT','richness':'MEDIUM',
                   'language':'English','reason_short':'reports lived debt experience',
                   **({'consequence_or_outcome':'YES'} if name.startswith('x_') else {})} for i in items]
        elif name=='live_findings':
            evidence=items[0]['evidence']; ids=[r['evidence_id'] for r in evidence]
            rows=[{'title':'Repayments constrain monthly choices','summary':'People report debt restricting their monthly spending.',
                   'tension':'Income is committed before choices are made.','evidence_ids':ids,'representative_ids':ids[:2]}]
        else:
            rows=[{'item_id':'topic','status':'PROCEED','interpreted_topic':'Financial freedom','ambiguity_reason':'','clarification_question':''}]
        raw={'model':MODEL,'status':'completed','output_text':json.dumps({'classifications':rows}),
             'usage':{'input_tokens':100,'output_tokens':100}}
        if self.corrupt:self.corrupt(raw)
        return raw
    def assert_profile(self,p):
        assert p['model']==MODEL and p['reasoning']['effort']=='medium' and p['text']['verbosity']=='low'
        assert p['store'] is False
    def youtube(self,resource,params):
        self.note('YOUTUBE',resource)
        if resource=='search':return {'items':[{'id':{'videoId':v}} for v in ['video1','video2']]}
        if resource=='videos':return {'items':[{'id':v,'snippet':{'title':'India household debt experiences','description':'Lived financial freedom stories',
            'channelId':'channel'+v,'channelTitle':'Channel','publishedAt':'2026-06-01T00:00:00Z'},
            'contentDetails':{'duration':'PT20M'},'statistics':{'viewCount':'1000','commentCount':'3'}} for v in params['id'].split(',')]}
        return {'items':[{'snippet':{'topLevelComment':{'id':params['videoId']+str(i),
            'snippet':{'textOriginal':f'My India loan payments took away my savings for {params["videoId"]} expense {i}; I had to postpone buying essentials.',
                       'publishedAt':'2026-07-01T00:00:00Z','likeCount':0}}}} for i in range(3)]}
    def x(self,endpoint,params):
        self.note('X',endpoint)
        if 'ids' in params:return {'data':[]}
        # X always reports result_count, and the accounting refuses an empty page without it.
        if 'next_token' in params:return {'data':[],'meta':{'result_count':0}}
        if 'is:reply' in params['query'].replace('-is:reply','') or 'is:quote' in params['query'].replace('-is:quote',''):
            return {'data':[],'meta':{'result_count':0}}
        return {'data':[
            {'id':str(1000+i),'text':text,'created_at':'2026-07-01T00:00:00Z','conversation_id':str(1000+i),
             'author_id':str(2000+i),'lang':'en','public_metrics':{'reply_count':0}}
            for i,text in enumerate([
                'In India my loan EMI left me unable to pay rent this month.',
                'I live in Mumbai and my debt repayments forced me to postpone my savings plan.',
                'In Delhi I used my emergency fund to repay a loan and felt anxious.',
                'In Pakistan my PKR salary went entirely to rent.',
                'In India my loan EMI left me unable to pay rent this month.',
                'My loan is stressful but I have no observable market context.'
            ])], 'meta':{}}



class UndistinctPlanFakeSources(FakeSources):
    """A planner that returns the right shape but not enough distinct concepts.

    This is what free-invention planning actually produced on a narrow topic:
    twelve families with unique IDs and unique queries, but concepts that are
    near-duplicate restatements of the topic. Only the surface differs — case and
    whitespace — so the runner's normalised distinctness check still collapses
    them. It exists so an offline test can prove the gate refuses the plan before
    any search request is built.
    """

    #: Three restatements, cycled. Twelve families normalise to three concepts,
    #: below the gate's ``max(2, family_count // 2)`` floor of six.
    NEAR_DUPLICATES = (
        'financial debt experiences in India',
        'experiences of financial debt in India',
        'debt experiences among people in India',
    )

    def plan_families(self, n):
        families = []
        for i in range(n):
            concept = self.NEAR_DUPLICATES[i % len(self.NEAR_DUPLICATES)]
            if i % 2:
                concept = concept.upper()
            if i % 3 == 2:
                concept = concept.replace(' ', '   ')
            families.append({
                'family_id': f'F{i}',
                'concept': concept,
                'query': f'India financial debt experience {i}',
                'source_format_intent': 'discussion',
            })
        return families

class LiveOfflineTests(unittest.TestCase):
    def setUp(self):
        ISOLATION.mkdir(parents=True,exist_ok=True)
        self.db=ISOLATION/(uuid.uuid4().hex+'.sqlite3')
        self.fake=FakeSources()
        self.dependencies=OfflineTransports(self.fake.sol,self.fake.youtube,self.fake.x)
        self.service=ResearchService.from_config(CONFIG,self.db,live_dependencies=self.dependencies)
        self.service.initialize_admin('offline@example.test','Offline','phase2a synthetic test password','Offline QA')
        self.user=self.service.repository.user_by_email('offline@example.test')
        self.pid=self.service.create_research(self.user,company_name='Offline Company',topic='Financial Freedom',target_market='India',depth=1000,start=False)
        self.rt=self.service.live_runtime; self.ledger=self.rt.ledger(self.pid)
    def tearDown(self):
        self.service.coordinator._projects.shutdown(wait=True)
    def rows(self):
        with self.service.database.connect() as c:
            return [dict(r) for r in c.execute('SELECT * FROM live_attempts WHERE project_id=?',(self.pid,))]
    def request(self):
        return StructuredRequest('topic_interpretation','openai',MODEL,TOPIC_INSTRUCTIONS,
            wrapper_schema(TOPIC_ITEM,count=1),'test_topic','topics',[{'item_id':'topic'}],PROFILE,0,30)
    def test_fake_combined_application_persists_reopens_and_synthesizes_once(self):
        self.service.coordinator.run(self.pid)
        p=self.service.project_detail(self.pid,self.user)
        self.assertEqual(p['status'],'COMPLETED_PARTIAL',p['jobs'])
        self.assertEqual({r['platform'] for r in p['evidence']},{'X','YOUTUBE'})
        self.assertEqual(p['conversations_analyzed'],len(p['evidence']))
        self.assertEqual(len(p['findings']),1)
        self.assertEqual(sum(c==('SOL','live_findings') for c in self.fake.calls),1)
        before=len(self.fake.calls); export=_evidence_csv(p,'all')
        reopened=ResearchService.from_config(CONFIG,self.db,live_dependencies=self.dependencies)
        try:
            reopened.coordinator.run(self.pid)
            self.assertEqual(_evidence_csv(reopened.project_detail(self.pid,self.user),'all'),export)
            self.assertEqual(len(self.fake.calls),before)
        finally:reopened.coordinator._projects.shutdown(wait=True)
        self.assertTrue(all(r['status']=='SUCCEEDED_RECONCILED' for r in self.rows()))
    def test_mode_does_not_activate_from_credentials_or_depth(self):
        with self.assertRaises(SafetyError):ResearchService.from_config(CONFIG,self.db)
        with self.assertRaises(SafetyError):self.service.create_research(self.user,company_name='X',topic='Financial Freedom',target_market='India',depth=2000)
        with self.assertRaises(SafetyError):self.service.create_research(self.user,company_name='X',topic='Financial Freedom',target_market='India',depth=1000,approved_demo=True)
        self.assertEqual(self.fake.calls,[])
    def test_frozen_path_and_explicit_demo_work(self):
        frozen=ResearchService.from_config(ROOT/'config/walking_skeleton_stage1.json',ISOLATION/(uuid.uuid4().hex+'.sqlite3'))
        try:
            frozen.initialize_admin('fixture@example.test','Test','phase2a synthetic test password','Fixtures')
            user=frozen.repository.user_by_email('fixture@example.test')
            pid=frozen.create_research(user,company_name='Demo Financial Services Company',topic='Financial Freedom',target_market='India',depth=100,start=False)
            frozen.coordinator.run(pid)
            self.assertEqual(frozen.project_detail(pid,user)['conversations_analyzed'],100)
            self.assertEqual(frozen.repository.project(pid)['execution_mode'],'FROZEN')
            demo=frozen.create_research(user,company_name='Demo Financial Services Company',topic='Financial Freedom',target_market='India',depth=1000,start=False,approved_demo=True)
            frozen.coordinator.approved_demo_stage_seconds=0
            frozen.coordinator.start(demo);frozen.coordinator.wait(demo)
            self.assertEqual(frozen.repository.project(demo)['execution_mode'],'DEMO')
        finally:frozen.coordinator._projects.shutdown(wait=True)
    def test_fixture_evidence_is_terminally_rejected(self):
        job=self.service.repository.jobs(self.pid)[0]
        row=EvidenceWrite('fixture','X','fixture text','https://example.invalid/fixture','PRIMARY','DIRECT','HIGH','English','fixture')
        with self.assertRaises(SafetyError):self.service.repository.append_evidence_batch(self.pid,job['id'],[row])
        self.assertEqual(self.service.repository.project(self.pid)['status'],'FAILED')
        self.assertEqual(self.service.repository.all_evidence(self.pid),[])
        self.assertFalse(self.service.repository.start_job(job['id']))
        self.assertEqual(self.service.repository.project(self.pid)['status'],'FAILED')

    def test_late_source_start_preserves_cancellation(self):
        job=self.service.repository.jobs(self.pid)[0]
        self.service.repository.cancel_project(self.pid)
        self.assertFalse(self.service.repository.start_job(job['id']))
        self.assertEqual(self.service.repository.project(self.pid)['status'],'CANCEL_REQUESTED')
        self.service.coordinator.run(self.pid)
        self.assertEqual(self.service.repository.project(self.pid)['status'],'CANCELLED')
        self.assertEqual(self.fake.calls,[])
    def test_synthetic_counts_and_canned_synthesis_blocked_by_database(self):
        with self.assertRaises(sqlite3.IntegrityError):
            with self.service.database.transaction() as c:c.execute('UPDATE research_projects SET conversations_analyzed=1000 WHERE id=?',(self.pid,))
        with self.assertRaises(sqlite3.IntegrityError):self.service.repository.ensure_synthesis(self.pid,'fixture',MODEL,{},'fake',0)
    def test_output_version_cannot_select_canonical_rendering(self):
        p=self.service.project_detail(self.pid,self.user)
        p['outputs']={'HOOK':[{'fixture_version':'message-found-approved-workspace-v1'}]}
        self.assertFalse(_is_approved(p));self.assertEqual(_approved_evidence(p),[])
        self.service.coordinator.run(self.pid)
        # A live run generates its own output; a claimed fixture version never switches it to the approved rendering.
        self.service.generate_demo_output(self.pid,self.user,'HOOK',{'source':'1','count':'5'})
        after=dict(self.service.project_detail(self.pid,self.user))
        after['outputs']={'HOOK':[{'fixture_version':'message-found-approved-workspace-v1'}]}
        self.assertFalse(_is_approved(after))
        from audience_intelligence.app.workspace_views import APPROVED
        approved_ids={str(row['id']) for row in APPROVED['evidence']}
        for project in (after,{k:v for k,v in after.items() if k!='outputs'}):
            self.assertFalse(approved_ids & {str(row['id']) for row in _approved_evidence(project)},
                             'this run never renders the approved fixture evidence')
    def test_budget_denies_before_dispatch(self):
        with self.ledger.owner():
            with self.assertRaises(SafetyError):self.ledger.execute('too-expensive','SOL',{},self.rt.exposure(microusd=250001),lambda:self.fail('dispatch'),lambda r:{},lambda r:None)
        self.assertEqual(self.rows()[0]['status'],'DENIED')
        self.assertEqual(self.fake.calls,[])
    def test_concurrent_reservations_cannot_exceed_cap(self):
        barrier=threading.Barrier(2); entered=threading.Event(); release=threading.Event()
        def go(n):
            barrier.wait()
            try:
                self.ledger.execute(str(n),'SOL',{},self.rt.exposure(microusd=200000),lambda:(entered.set(),release.wait(3),{})[-1],
                    lambda r:dict(microusd=200000,input_tokens=0,output_tokens=0,posts=0,users=0,quota=0),lambda r:None)
                return 'ok'
            except SafetyError:return 'denied'
        with self.ledger.owner(),ThreadPoolExecutor(2) as pool:
            a,b=pool.submit(go,1),pool.submit(go,2)
            entered.wait(3);release.set()
            self.assertEqual(sorted([a.result(),b.result()]),['denied','ok'])
        self.assertLessEqual(sum(r['held_microusd'] for r in self.rows()),250000)
    def test_unknown_usage_keeps_reservation_and_never_retries(self):
        self.fake.corrupt=lambda raw:raw.pop('usage')
        with self.ledger.owner():
            with self.assertRaises(SafetyError):GuardedSol(self.rt,self.pid,'test').request(self.request())
        row=self.rows()[0];self.assertEqual(row['status'],'AMBIGUOUS');self.assertGreater(row['held_microusd'],0)
        before=len(self.fake.calls)
        with self.ledger.owner():
            with self.assertRaises(SafetyError):GuardedSol(self.rt,self.pid,'test').request(self.request())
        self.assertEqual(len(self.fake.calls),before)
    def test_wrong_model_and_invalid_schema_are_recorded_before_validation(self):
        self.fake.corrupt=lambda raw:raw.update(model='gpt-5.6-terra')
        with self.ledger.owner():
            with self.assertRaises(SafetyError):GuardedSol(self.rt,self.pid,'test').request(self.request())
        row=self.rows()[0];self.assertEqual(row['status'],'FAILED_KNOWN');self.assertIsNotNone(row['usage_json']);self.assertGreater(row['held_microusd'],200)
    def test_malformed_known_response_retains_full_reservation(self):
        self.fake.corrupt=lambda raw:raw.update(output_text='not JSON')
        with self.ledger.owner():
            with self.assertRaises(SafetyError):GuardedSol(self.rt,self.pid,'test').request(self.request())
        self.assertEqual(self.rows()[0]['status'],'FAILED_KNOWN')
    def test_missing_price_and_non_sol_configuration_rejected(self):
        cfg=json.loads(CONFIG.read_text())
        for key,value in [('model','gpt-5.6-terra'),('provider','google_gemini'),('maximum_retries',1),('fallback',True)]:
            bad=copy.deepcopy(cfg);bad[key]=value
            with self.assertRaises(SafetyError):validate_live_config(bad)
        bad=copy.deepcopy(cfg);bad['pricing'].pop('x_post_microusd')
        with self.assertRaises(SafetyError):validate_live_config(bad)
    def test_stable_x_resume_reuses_pages_context_and_batches(self):
        job=next(j for j in self.service.repository.jobs(self.pid) if j['platform']=='X')
        adapter=self.service.coordinator.adapters['X']
        with self.ledger.owner():
            self.rt.prepare(self.pid)
            adapter.run(project_id=self.pid,job_id=job['id'],assigned_depth=180,repository=self.service.repository,progress=lambda *a:None)
        before=len(self.fake.calls);count=len(self.rows());window=self.rt.run_info(self.pid)['window_json']
        rt2=type(self.rt)(self.service.repository,self.rt.config,self.dependencies,self.rt.root)
        with rt2.ledger(self.pid).owner():
            rt2.prepare(self.pid)
            type(adapter)(rt2).run(project_id=self.pid,job_id=job['id'],assigned_depth=180,repository=self.service.repository,progress=lambda *a:None)
        self.assertEqual(len(self.fake.calls),before);self.assertEqual(len(self.rows()),count)
        self.assertEqual(rt2.run_info(self.pid)['window_json'],window)
        rows=self.service.repository.all_evidence(self.pid)
        self.assertEqual(len(rows),3)
        self.assertEqual(len({r['incident_group'] for r in rows}),3)
        self.assertTrue(all(r['market_reason']!='QUERY_PROVENANCE_ONLY' for r in rows))
        with self.service.database.connect() as c:
            audit=json.loads(c.execute("SELECT payload_json FROM execution_ledger WHERE project_id=? AND event_type='LIVE_X_ADMISSION_GATES' LIMIT 1",(self.pid,)).fetchone()['payload_json'])
        self.assertTrue(any(r['decision']=='MARKET_EXCLUDED' for r in audit['decisions']))
        self.assertTrue(any(r['reason']=='DUPLICATE_OR_COPIED_CONTENT' for r in audit['cleaning_rejections']))
        with self.assertRaises(SafetyError):DispatchLedger(self.service.repository,self.pid,{'different':'identity'})
    def test_cancel_and_deadline_stop_new_dispatch(self):
        self.service.cancel(self.pid,self.user)
        with self.ledger.owner():
            with self.assertRaises(SafetyError):GuardedSol(self.rt,self.pid,'test').request(self.request())
        self.assertEqual(self.fake.calls,[])
    def test_deadline_is_checked_before_request(self):
        self.ledger.clock=lambda:time.time()+10000
        with self.ledger.owner():
            with self.assertRaises(SafetyError):GuardedSol(self.rt,self.pid,'test').request(self.request())
        self.assertEqual(self.fake.calls,[])
    def test_second_owner_fails_before_dispatch(self):
        other=DispatchLedger(self.service.repository,self.pid,self.rt.identity)
        with self.ledger.owner():
            with self.assertRaises(SafetyError):
                with other.owner():self.fail('second owner granted')
        self.assertEqual(self.fake.calls,[])
    def test_transport_timeout_is_ambiguous_and_full_reserved(self):
        def fail():raise TimeoutError('fake unknown outcome')
        with self.ledger.owner():
            with self.assertRaises(SafetyError):self.ledger.execute('timeout','X',{},self.rt.exposure(microusd=100,posts=10),fail,lambda r:{},lambda r:None)
        self.assertEqual(self.rows()[0]['status'],'AMBIGUOUS')
        self.assertEqual(self.rows()[0]['held_microusd'],100)
    def test_findings_strict_ids_and_representatives(self):
        corpus=[dict(evidence_id=str(i),platform='YOUTUBE',origin_unit_id=str(i),incident_group=str(i)) for i in range(3)]
        valid={'evidence_ids':['0','1','2'],'representative_ids':['0']}
        validate_support([valid],corpus)
        for bad in [dict(valid,evidence_ids=['0','1','1']),dict(valid,evidence_ids=['0','1','foreign']),dict(valid,representative_ids=['foreign'])]:
            with self.assertRaises(SafetyError):validate_support([bad],corpus)

    def test_crash_after_durable_x_page_resumes_without_repay(self):
        from unittest.mock import patch
        from audience_intelligence.x_diagnostic import runner
        class OfflineCrash(BaseException):pass
        original=runner._persist_discovery_checkpoint
        tripped=[]
        def after_page(path,checkpoint):
            original(path,checkpoint)
            if not tripped and any(s.get('pages_read',0) for s in checkpoint['queries'].values()):
                tripped.append(True);raise OfflineCrash()
        job=next(j for j in self.service.repository.jobs(self.pid) if j['platform']=='X')
        adapter=self.service.coordinator.adapters['X']
        args=dict(project_id=self.pid,job_id=job['id'],assigned_depth=180,repository=self.service.repository,progress=lambda *a:None)
        with self.ledger.owner():
            self.rt.prepare(self.pid)
            with patch.object(runner,'_persist_discovery_checkpoint',side_effect=after_page):
                with self.assertRaises(OfflineCrash):adapter.run(**args)
        first=[r for r in self.rows() if r['kind']=='X'][0]
        with self.ledger.owner():adapter.run(**args)
        self.assertEqual(sum(r['operation_key']==first['operation_key'] for r in self.rows()),1)
        self.assertEqual(sum(c[0]=='X' for c in self.fake.calls),len([r for r in self.rows() if r['kind']=='X']))

    def test_crash_after_committed_x_batch_reuses_qualification(self):
        class OfflineCrash(BaseException):pass
        job=next(j for j in self.service.repository.jobs(self.pid) if j['platform']=='X')
        adapter=self.service.coordinator.adapters['X']
        def progress(*args):raise OfflineCrash()
        with self.ledger.owner():
            self.rt.prepare(self.pid)
            with self.assertRaises(OfflineCrash):adapter.run(project_id=self.pid,job_id=job['id'],assigned_depth=180,repository=self.service.repository,progress=progress)
        count=len(self.fake.calls)
        with self.ledger.owner():adapter.run(project_id=self.pid,job_id=job['id'],assigned_depth=180,repository=self.service.repository,progress=lambda *a:None)
        self.assertEqual(len(self.fake.calls),count)
        self.assertEqual(len(self.service.repository.all_evidence(self.pid)),3)

    def test_schema_invalid_model_result_is_known_failure(self):
        self.fake.corrupt=lambda raw:raw.update(output_text=json.dumps({'classifications':[{'item_id':'topic'}]}))
        with self.ledger.owner():
            with self.assertRaises(SafetyError):GuardedSol(self.rt,self.pid,'test').request(self.request())
        self.assertEqual(self.rows()[0]['status'],'FAILED_KNOWN')
        self.assertIsNotNone(self.rows()[0]['usage_json'])

    def test_user_resources_are_ambiguous_and_fully_reserved(self):
        from audience_intelligence.x_diagnostic.transport import FULL_ARCHIVE_ENDPOINT
        object.__setattr__(self.dependencies,'x',lambda endpoint,params:{'data':[],'includes':{'users':[{'id':'fake'}]}})
        with self.ledger.owner():
            with self.assertRaises(SafetyError):GuardedX(self.rt,self.pid).search_full_archive_page('India debt',start_time='2025-01-01T00:00:00Z',end_time='2026-01-01T00:00:00Z',max_results=10)
        self.assertEqual(self.rows()[0]['status'],'AMBIGUOUS')
        self.assertEqual(self.rows()[0]['held_microusd'],10)

    def test_quota_and_token_reservations_are_enforced(self):
        with self.ledger.owner():
            with self.assertRaises(SafetyError):self.ledger.execute('quota','YOUTUBE',{},self.rt.exposure(quota=2001),lambda:self.fail('quota dispatch'),lambda r:{},lambda r:None)
        self.assertEqual(self.rows()[0]['status'],'DENIED')
        self.assertIn('quota',self.rows()[0]['error'])
        request=self.request()
        request=replace(request,items=[{'item_id':'topic','oversize':'x'*100001}])
        with self.ledger.owner():
            with self.assertRaises(SafetyError):GuardedSol(self.rt,self.pid,'size').request(request)
        self.assertEqual(self.fake.calls,[])

    def test_cancellation_between_reservation_and_dispatch_is_durable(self):
        original=self.ledger._state
        def cancel(c,attempt,state,**fields):
            original(c,attempt,state,**fields)
            if state=='RESERVED':c.execute("UPDATE research_projects SET status='CANCEL_REQUESTED' WHERE id=?",(self.pid,))
        self.ledger._state=cancel
        with self.ledger.owner():
            with self.assertRaises(SafetyError):GuardedSol(self.rt,self.pid,'test').request(self.request())
        self.assertEqual(self.rows()[0]['status'],'CANCELLED_BEFORE_DISPATCH')
        self.assertEqual(self.rows()[0]['held_microusd'],0)
        self.assertEqual(self.fake.calls,[])

    def test_ambiguous_synthesis_is_terminal_and_not_repaid(self):
        original=self.fake.sol
        def timeout(payload):
            if payload['text']['format']['name']=='live_findings':
                self.fake.note('SOL','ambiguous-findings');raise TimeoutError('fake lost response')
            return original(payload)
        object.__setattr__(self.dependencies,'sol',timeout)
        self.service.coordinator.run(self.pid)
        p=self.service.project_detail(self.pid,self.user)
        self.assertEqual(p['status'],'FAILED');self.assertGreater(len(p['evidence']),0)
        count=len(self.fake.calls)
        self.service.coordinator.run(self.pid)
        self.assertEqual(len(self.fake.calls),count)
        self.assertEqual([r['status'] for r in self.rows() if r['operation_key'].startswith('findings:')],['AMBIGUOUS'])

    def test_source_failure_keeps_other_committed_work(self):
        original=self.fake.x
        def reject(endpoint,params):raise TimeoutError('fake X unavailable')
        # Commit YouTube first, then demonstrate source-isolated failure handling.
        with self.ledger.owner():
            self.rt.prepare(self.pid)
            yt=next(j for j in self.service.repository.jobs(self.pid) if j['platform']=='YOUTUBE')
            self.service.coordinator._run_job(self.pid,yt)
            before=len(self.service.repository.all_evidence(self.pid))
            object.__setattr__(self.dependencies,'x',reject)
            x=next(j for j in self.service.repository.jobs(self.pid) if j['platform']=='X')
            self.service.coordinator._run_job(self.pid,x)
        self.assertGreater(before,0)
        self.assertEqual(len(self.service.repository.all_evidence(self.pid)),before)
        self.assertEqual(self.service.repository.job(x['id'])['status'],'FAILED')

    def test_job_counts_and_provenance_identity_are_immutable(self):
        job=self.service.repository.jobs(self.pid)[0]
        with self.assertRaises(sqlite3.IntegrityError):
            with self.service.database.transaction() as c:c.execute('UPDATE source_jobs SET actual_depth=100 WHERE id=?',(job['id'],))
        with self.assertRaises(sqlite3.IntegrityError):
            with self.service.database.transaction() as c:c.execute("UPDATE research_projects SET execution_mode='DEMO' WHERE id=?",(self.pid,))
        with self.assertRaises(sqlite3.IntegrityError):
            with self.service.database.transaction() as c:c.execute('UPDATE live_runs SET deadline=deadline+100 WHERE project_id=?',(self.pid,))
