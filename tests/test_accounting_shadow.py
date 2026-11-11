import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from audience_intelligence.app.accounting_shadow import *

ROOT=Path(__file__).resolve().parents[1]

def payload(text='hello'):
    return {'model':MODEL,'input':json.dumps({'items':[text]},ensure_ascii=False),'max_output_tokens':12000}

def bound(p,tokens=100):return TokenEvidence(digest(p),tokens,'offline_test_fixture')
def usage(i=50,o=10,c=0,w=0,r=0):return dict(input_tokens=i,output_tokens=o,input_tokens_details=dict(cached_tokens=c,cache_write_tokens=w),output_tokens_details=dict(reasoning_tokens=r))
LIMITS=dict(byte_limit=160000,token_limit=128000,output_limit=12000)

class ShadowTests(unittest.TestCase):
    def setUp(self):self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
    def ledger(self,money=1000000,pool=None):
        caps=dict(serialized_bytes=1000000,input_tokens=1000000,output_tokens=100000,microusd=money,requests=20)
        return ShadowLedger(Path(self.tmp.name)/'qa.shadow.sqlite3',caps,{'X':money if pool is None else pool,'YOUTUBE':money})
    def reserve(self,l,key='a',scope='X'):
        p=payload();return l.reserve(key,scope,measure(p,bound(p)),LIMITS)
    def test_unknown_tokenizer_refuses(self):
        with self.assertRaisesRegex(Refused,'unverified'):admission(measure(payload()),**LIMITS)
    def test_receipt_hash_and_model_binding(self):
        p=payload();e=bound(p);p['instructions']='more text'
        with self.assertRaises(Refused):measure(p,e)
        with self.assertRaises(Refused):measure(dict(p,model='other'))
    def test_independent_byte_guard(self):
        p=payload('घर '*100000)
        with self.assertRaisesRegex(Refused,'byte guard'):admission(measure(p,bound(p,10)),**LIMITS)
    def test_context_and_output_limits(self):
        p=payload()
        with self.assertRaises(Refused):admission(measure(p,bound(p,128001)),**LIMITS)
        with self.assertRaises(Refused):admission(measure(p,bound(p)),**dict(LIMITS,context_limit=100))
    def test_cache_partitions_and_reasoning_not_added(self):
        self.assertEqual(usage_price(usage(100,20,10,30,15))['microusd'],794)
        self.assertEqual(usage_price(usage(100,20,10,30,0))['microusd'],794)
        self.assertEqual(usage_price(usage(1,0,1))['microusd'],1)
    def test_context_tier_boundary(self):
        self.assertEqual(reserve_price(272000,12000),1600000)
        self.assertEqual(reserve_price(272001,12000),3080010)
        self.assertEqual(usage_price(usage(272000,1))['microusd'],1088020)
        self.assertEqual(usage_price(usage(272001,1))['microusd'],2176038)
    def test_bad_missing_unexpected_usage(self):
        for u in [None,{},usage(-1),usage(True),usage(10,1,8,8),usage(10,1,r=2),dict(usage(),extra=0)]:
            with self.assertRaises((Refused,TypeError)):usage_price(u)
    def test_total_tokens_is_checksum_not_a_charge(self):
        self.assertEqual(usage_price(dict(usage(),total_tokens=60)),usage_price(usage()))
        with self.assertRaises(Refused):usage_price(dict(usage(),total_tokens=999))
    def test_candidate_synthesis_pool(self):self.assertEqual(reserve_price(128000,12000),880000)
    def test_single_atomic_concurrent_reservation(self):
        l=self.ledger(300000);barrier=threading.Barrier(2)
        def go(pair):
            barrier.wait()
            try:self.reserve(l,*pair);return True
            except Refused:return False
        with ThreadPoolExecutor(2) as e:results=list(e.map(go,[('a','X'),('b','YOUTUBE')]))
        self.assertEqual(sum(results),1)
        with l.tx() as c:self.assertEqual(l.totals(c)['microusd'],240500)
    def test_actual_plus_outstanding_plus_new(self):
        l=self.ledger(481400);self.reserve(l,'a');l.dispatch_marker('a');self.assertEqual(l.reconcile('a',usage()),'RECONCILED')
        self.reserve(l,'b');self.reserve(l,'c')
        with self.assertRaises(Refused):self.reserve(l,'d')
        with l.tx() as c:self.assertEqual(l.totals(c)['microusd'],481400)
    def test_cancel_and_release_idempotent(self):
        l=self.ledger();self.reserve(l);self.assertEqual(l.cancel('a'),'CANCELLED');self.assertEqual(l.cancel('a'),'CANCELLED')
        with l.tx() as c:self.assertEqual(l.totals(c)['microusd'],0)
        with self.assertRaises(Refused):l.dispatch_marker('a')
    def test_postdispatch_cancel_never_releases(self):
        l=self.ledger();self.reserve(l);l.dispatch_marker('a');l.cancel('a');l.cancel('a')
        with l.tx() as c:self.assertEqual(l.totals(c)['microusd'],240500)
        with self.assertRaises(Refused):l.reconcile('a',usage())
        with self.assertRaises(Refused):self.reserve(l,'b')
    def test_overrun_actual_not_clamped(self):
        l=self.ledger();self.reserve(l);l.dispatch_marker('a');self.assertEqual(l.reconcile('a',usage(200000,20000)),'AMBIGUOUS')
        with l.tx() as c:
            r=c.execute('select * from shadow_attempts').fetchone();self.assertEqual(json.loads(r['actual'])['microusd'],1200000);self.assertEqual(l.totals(c)['microusd'],1200000)
    def test_reconcile_idempotent_and_atomic(self):
        l=self.ledger();self.reserve(l);l.dispatch_marker('a')
        with ThreadPoolExecutor(2) as e:self.assertEqual(list(e.map(lambda _:l.reconcile('a',usage()),range(2))),['RECONCILED']*2)
        with l.tx() as c:
            self.assertEqual(l.totals(c)['microusd'],400);r=c.execute('select * from shadow_attempts').fetchone();self.assertEqual(sum(json.loads(r['held']).values()),0)
        with self.assertRaises(Refused):l.reconcile('a',usage(60))
    def test_missing_usage_holds_exposure(self):
        l=self.ledger();self.reserve(l);l.dispatch_marker('a');self.assertEqual(l.reconcile('a',{}),'AMBIGUOUS')
        with l.tx() as c:self.assertEqual(l.totals(c)['microusd'],240500)
    def test_protected_pool_and_contract_immutability(self):
        l=self.ledger(pool=240500);self.reserve(l)
        with self.assertRaisesRegex(Refused,'protected'):self.reserve(l,'b')
        with self.assertRaises(Refused):ShadowLedger(l.path,dict(l.caps,microusd=999999),l.pools)
    def test_pack_uses_shared_units_and_preserves_items(self):
        items=['घरの食事 '+str(i) for i in range(20)]
        def build(rows):return dict(payload(),input=json.dumps({'items':rows},ensure_ascii=False))
        def ev(p):return bound(p,10*len(json.loads(p['input'])['items']))
        batches=pack(items,build,ev,dict(LIMITS,token_limit=50));self.assertEqual([r for b in batches for r in b],items);self.assertEqual(len(batches),4)
        for b in batches:self.assertEqual(admission(measure(build(b),ev(build(b))),**LIMITS)['input_tokens'],50)
        with self.assertRaises(Refused):pack(items,build,lambda p:None,LIMITS)
    def test_synthetic_complete_synthesis_exact(self):
        from audience_intelligence.qualification import pack_corpus
        rows = [dict(evidence_id=f"QA-{i}", verbatim_text=f"I saved each week. Example {i}.") for i in range(8)]
        p = dict(payload(), input=json.dumps({"corpus": [{"evidence_table": pack_corpus(rows)}]}))
        m,e=complete_synthesis(p,rows,TokenEvidence(digest(p),2511,'reconciled_request_receipt'),LIMITS)
        self.assertEqual(m.guarded_bytes,len(encoded(p).encode("utf-8"))+4096)
        self.assertEqual(e['input_tokens'],2511);self.assertEqual(len(rows),8)
        for modified in [rows[:-1],list(reversed(rows)),[dict(rows[0],verbatim_text='shortened'),*rows[1:]]]:
            with self.assertRaises(Refused):complete_synthesis(p,modified,bound(p),LIMITS)
        with self.assertRaises(Refused):pack(rows,lambda _:p,lambda p:bound(p),LIMITS)
    def test_real_payload_stress_refuses_unknown_counts(self):
        p=payload('English தமிழ் हिन्दी 日本語 💬 '*500)
        with self.assertRaises(Refused):admission(measure(p),**LIMITS)
    def test_no_live_wiring_or_mutation(self):
        config=json.loads((ROOT/'config/screened_depth_v1.json').read_text());self.assertFalse(config['live_execution_enabled']);self.assertEqual(config['limits']['stage_input_ceilings']['live_findings'],160000)
        from audience_intelligence.app.prospective_execution import selected
        self.assertFalse(selected(json.loads((ROOT/'config/screened_depth_v1.json').read_text())))
    def test_concurrent_reconcile_and_reserve(self):
        l=self.ledger(240900);self.reserve(l);l.dispatch_marker('a');barrier=threading.Barrier(2)
        def reconcile():barrier.wait();return l.reconcile('a',usage())
        def reserve():
            barrier.wait()
            try:return self.reserve(l,'b','YOUTUBE')
            except Refused:return 'REFUSED'
        with ThreadPoolExecutor(2) as e:
            a=e.submit(reconcile);b=e.submit(reserve);self.assertEqual(a.result(),'RECONCILED');state=b.result()
        with l.tx() as c:self.assertEqual(l.totals(c)['microusd'],240900 if state=='RESERVED' else 400)
    def test_each_aggregate_unit_and_idempotent_reserve(self):
        for dimension in DIMENSIONS:
            with self.subTest(dimension=dimension):
                p=payload();m=measure(p,bound(p));ex=admission(m,**LIMITS)
                caps=dict.fromkeys(DIMENSIONS,1000000);caps[dimension]=ex[dimension]-1
                l=ShadowLedger(Path(self.tmp.name)/(dimension+'.shadow.sqlite3'),caps,{'X':1000000})
                with self.assertRaises(Refused):self.reserve(l)
        l=self.ledger();self.reserve(l);self.reserve(l)
        with l.tx() as c:self.assertEqual(c.execute('select count(*) from shadow_attempts').fetchone()[0],1)
        with self.assertRaises(Refused):l.reserve('a','X',measure(payload('different'),bound(payload('different'))),LIMITS)
    def test_ambiguous_usage_does_not_reset_on_late_receipt(self):
        l=self.ledger();self.reserve(l);l.dispatch_marker('a');l.reconcile('a',None)
        with self.assertRaises(Refused):l.reconcile('a',usage())
    def test_stress_full_corpus_preserved_without_dispatch(self):
        from audience_intelligence.qualification import pack_corpus
        rows=[dict(evidence_id=str(i),platform='X' if i%2 else 'YOUTUBE',verbatim_text=('தமிழ் हिन्दी 日本語 💬 '*100)+str(i),origin_unit_id=str(i),incident_group=str(i)) for i in range(150)]
        p=dict(payload(),input=json.dumps({'corpus':[{'evidence_table':pack_corpus(rows)}]},ensure_ascii=False))
        with self.assertRaisesRegex(Refused,'byte guard'):complete_synthesis(p,rows,bound(p,10),LIMITS)
        self.assertEqual(len(json.loads(p['input'])['corpus'][0]['evidence_table']['rows']),150)
if __name__=='__main__':unittest.main()
