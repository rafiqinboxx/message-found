"""Offline HTTP-boundary tests through the actual prospective application adapter."""
import copy
import io
import json
import sqlite3
import time
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch
from tests.test_counted_execution import CountedTests, CFG, A
from audience_intelligence.app.counted_transports import (CountedProviderTransports,
    profile_hash,require_authorization,mapped_usage,NoRedirect)
from audience_intelligence.app.accounting_shadow import Refused,digest

class Response(io.BytesIO):
    def __init__(self,body,status=200):
        super().__init__(json.dumps(body).encode());self.headers={'x-request-id':'TEST_HTTP_ID'};self.status=status
    def getcode(self):return self.status

class ProviderConnectionTests(unittest.TestCase):
    def setUp(self):
        self.helper=CountedTests();self.helper.setUp();self.addCleanup(self.helper.doCleanups)
    def config(self):
        c=json.loads(CFG.read_text())
        c['allocation']={'YOUTUBE':1,'X':0}
        c['research_context']=dict(company_name='Demo Financial Services Company',topic='QA',market='India')
        p=c['prospective_execution'];p['enabled']=True;c['live_execution_enabled']=True;c['authorization']='COUNTED_RUN_EXPLICITLY_APPROVED'
        p['usage_mapping']='openai-responses-sol-usage-v1-20260913'
        p['count_liability']=dict(kind='bounded_request_liability',run_id='TEST_ONLY',approval_id='NOT_REAL',maximum_attempts=400,diagnostic_only=False,unknown_charge_accepted=True,all_inclusive_dollar_cap_guaranteed=False)
        db=Path(self.helper.tmp.name)/str(len(list(Path(self.helper.tmp.name).iterdir())))/'app.sqlite3'
        p['run_authorization']=dict(run_id='TEST_ONLY',approval_id='NOT_REAL',database_path=str(db.resolve()),profile_sha256=profile_hash(c),model='gpt-5.6-sol',expires_at=time.time()+3600,priced_operations_cap_microusd=c['limits']['microusd'],max_count_attempts=400)
        return c
    def setup_http(self,mode=None):
        c=self.config();rt,pid,old,g,req,p=self.helper.setup_run('saved-eight',c);calls=[]
        raw=old.sol(p)
        old.generations.clear()
        def opener(request,timeout):
            calls.append((request.full_url,json.loads(request.data),timeout))
            self.assertEqual(request.get_method(),'POST')
            # Calling HTTP proves durable state is already present at the real binding.
            with rt.counted(pid).ledger.tx() as con:
                table='counted_counts' if request.full_url.endswith('input_tokens') else 'shadow_attempts'
                self.assertEqual(con.execute('SELECT state FROM '+table).fetchone()[0],'DISPATCHED')
            if mode=='timeout':raise TimeoutError()
            if mode=='redirect':raise urllib.error.HTTPError(request.full_url,302,'redirect',{},io.BytesIO(b'{}'))
            if request.full_url.endswith('input_tokens'):
                return Response({'object':'response.input_tokens','input_tokens':2511} if mode!='malformed' else {'input_tokens':None})
            return Response(raw)
        deps=CountedProviderTransports(c,dict(openai='TEST_KEY',x='TEST_X',youtube='TEST_YT'),opener=opener)
        rt.dependencies=deps
        return rt,pid,g,req,p,calls,deps
    def test_real_bindings_in_application_path(self):
        rt,pid,g,req,p,calls,deps=self.setup_http()
        with rt.ledger(pid).owner():g.request(req);g.request(req)
        self.assertEqual([x[0] for x in calls],['https://api.openai.com/v1/responses/input_tokens','https://api.openai.com/v1/responses'])
        self.assertEqual(calls[1][1],p);self.assertEqual(calls[0][2],45)
        with rt.counted(pid).ledger.tx() as c:
            self.assertEqual(c.execute('SELECT state FROM shadow_attempts').fetchone()[0],'RECONCILED')
    def test_missing_authorization_prevents_credentials_and_http(self):
        c=json.loads(CFG.read_text())
        with patch('audience_intelligence.app.counted_transports.load_env_file',side_effect=AssertionError('credential read')):
            with self.assertRaises(Refused):CountedProviderTransports.real_from_environment(c,Path('/not-read'))
    def test_expired_foreign_and_modified_authorizations(self):
        for mode in ('expired','profile','liability'):
            c=self.config()
            if mode=='expired':c['prospective_execution']['run_authorization']['expires_at']=1
            if mode=='profile':c['limits']['posts']+=1
            if mode=='liability':c['prospective_execution']['count_liability']['run_id']='OTHER'
            with self.assertRaises(Refused):require_authorization(c)
    def test_direct_sender_without_marker_refuses(self):
        rt,pid,g,req,p,calls,deps=self.setup_http()
        with self.assertRaises(Refused):deps.sol(p)
        self.assertEqual(calls,[])
    def test_failure_no_http_retry_or_generation(self):
        for mode in ('timeout','redirect','malformed'):
            rt,pid,g,req,p,calls,deps=self.setup_http(mode)
            with rt.ledger(pid).owner():
                with self.assertRaises(Exception):g.request(req)
                rt.counted_engines.clear()
                with self.assertRaises(Exception):g.request(req)
            self.assertEqual(len(calls),1)
        self.assertIsNone(NoRedirect().redirect_request(None,None,302,'',{},'https://other.invalid'))
    def test_synthetic_usage_shapes_and_missing_fields(self):
        rt,pid,deps,g,req,p=self.helper.setup_run('saved-eight')
        sample=deps.sol(p)
        rows=[copy.deepcopy(sample) for _ in range(29)]
        for index, raw in enumerate(rows):
            raw['usage']['output_tokens'] += index
        for raw in rows:
            value=mapped_usage(raw);self.assertEqual(value['output_tokens'],raw['usage']['output_tokens'])
            bad=copy.deepcopy(raw);del bad['usage']['input_tokens_details']['cache_write_tokens']
            with self.assertRaises(Refused):mapped_usage(bad)
            bad=copy.deepcopy(raw);bad['usage']['output_tokens_details']['reasoning_tokens']=bad['usage']['output_tokens']+1
            with self.assertRaises(Refused):mapped_usage(bad)
        with self.assertRaises(Refused):mapped_usage({'model':'gpt-5.6-sol'})

    def test_simultaneous_source_counts_are_not_unknown_restarts(self):
        rt,pid,deps,g,req,p=self.helper.setup_run()
        barrier=threading.Barrier(2);original=deps.count
        def wait(*a,**kw):barrier.wait(timeout=3);return original(*a,**kw)
        deps.count=wait
        with rt.ledger(pid).owner():
            engine=rt.counted(pid)
            def one(stage):
                body=copy.deepcopy(p);body['instructions']+=stage
                return engine.count(stage,body,digest(req.items)).tokens
            with ThreadPoolExecutor(2) as ex:
                values=list(ex.map(one,['comment_analysis','x_evidence_classification']))
            self.assertEqual(len(values),2);self.assertEqual(len(deps.counts),2)

    def test_proposed_profile_and_synthesis_byte_ringfence(self):
        from audience_intelligence.app.prospective_execution import validate
        from audience_intelligence.qualification import preflight
        path=CFG.parents[1]/'provider_connection_20260913/calibration-150.proposed.disabled.json'
        cfg=json.loads(path.read_text());validate(cfg);preflight(cfg,150)
        self.assertEqual(sum(cfg['prospective_execution']['count_stage_shares'].values()),49)
        self.assertEqual(cfg['prospective_execution']['aggregate_serialized_bytes'],2000000)
        rt,pid,deps,g,req,p=self.helper.setup_run(config=cfg)
        with rt.ledger(pid).owner():
            engine=rt.counted(pid);exposure=dict.fromkeys(engine.ledger.dimensions,0)
            exposure['serialized_bytes']=1644097
            with self.assertRaisesRegex(Refused,'protected synthesis'):
                engine.dispatch('resource:too-large',{},exposure,'x_retrieval',lambda _: {},lambda _:exposure,lambda _:None)

if __name__=='__main__':unittest.main()
