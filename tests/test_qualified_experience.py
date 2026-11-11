"""Offline contract/wiring tests, not semantic accuracy claims. Only fake transports."""
import copy
import json
import unittest
import sqlite3
from pathlib import Path
from dataclasses import replace
from audience_intelligence.qualification import enabled, qualifies, preflight, pack_corpus, unpack_corpus, VERSION
from audience_intelligence.app.live_safety import SafetyError, OfflineTransports, validate_live_config
from audience_intelligence.app.service import ResearchService
from tests.test_phase2c_live_wiring_offline import Phase2CTree, armed_config, ReservationSafeFakeSources

ROOT = Path(__file__).resolve().parents[1]
POLICY = json.loads((ROOT/'config/x_youtube_sol_phase2c.json').read_text())['qualification']

def dimensions(text, **changes):
    return dict(topic_match='MATCH', lived_experience='CONCRETE', market_basis='EXPLICIT_LOCATION',
                promotion='PERSONAL_TESTIMONY', experience_quote=text, market_quote='India', **{}) | changes

class QualifiedFake(ReservationSafeFakeSources):
    """Synthetic judgments intentionally include false/uncertain dimensions."""
    def sol(self,payload):
        body=json.loads(payload['input']);name=payload['text']['format']['name']
        if name=='live_findings':
            packed=copy.deepcopy(payload)
            for value in body.values():
                if isinstance(value,list) and value and 'evidence_table' in value[0]:
                    value[0]['evidence']=unpack_corpus(value[0].pop('evidence_table'))
            packed['input']=json.dumps(body)
            return super().sol(packed)
        raw=super().sol(payload)
        if name in {'production_comment_analysis','x_diagnostic_evidence_classification'}:
            assert 'shared_research' in body
            assert body['shared_research']['exclusion']=='advice and promotion'
            items=next(v for k,v in body.items() if k!='shared_research' and isinstance(v,list))
            rows=json.loads(raw['output_text'])['classifications']
            for row,item in zip(rows,items):
                text=item.get('comment_text',item.get('verbatim_evidence',''))
                if not isinstance(text,str): raise AssertionError(type(text))
                q=dimensions(text)
                if 'expense 0' in text or 'rent this month' in text:
                    row['relevance']='LOW';q['promotion']='SOLICITATION'
                if 'Mumbai' in text:q['market_quote']='Mumbai'
                if 'Delhi' in text:q['market_quote']='Delhi'
                if 'Pakistan' in text:q['market_basis']='OUTSIDE'
                if 'no observable market' in text:q['market_basis']='UNCERTAIN'
                row['qualification']=q
            raw['output_text']=json.dumps({'classifications':rows})
        return raw
    def youtube(self,resource,params):
        raw=super().youtube(resource,params)
        if resource=='commentThreads':
            for item in raw.get('items',[]):
                top=item['snippet']['topLevelComment']
                top['snippet']['authorChannelId']={'value':'contributor-'+top['id']}
            offset=int(params.get('pageToken') or 0); count=int(params['maxResults'])
            items=raw['items'];raw['items']=items[offset:offset+count]
            if offset+count<len(items):raw['nextPageToken']=str(offset+count)
        return raw

class QualificationTests(unittest.TestCase):
    def test_concrete_questions_and_barriers_with_explicit_market(self):
        for text in ['I live in India; hostel dinner is at 9pm. How can I manage my diet?',
                     'In India I cannot afford my usual treatment this month.']:
            self.assertTrue(qualifies(dimensions(text),'PRIMARY',text))
    def test_low_ads_excluded_news_and_uncertainty_never_fill_depth(self):
        text='In India I have a difficult choice.'
        q=dimensions(text)
        self.assertFalse(qualifies(q,'LOW',text))
        for key,value in [('topic_match','EXCLUDED'),('lived_experience','NONE'),
                          ('market_basis','UNCERTAIN'),('market_basis','OUTSIDE'),
                          ('promotion','SOLICITATION'),('promotion','SUSPECTED'),('promotion','UNCERTAIN')]:
            self.assertFalse(qualifies(dict(q,**{key:value}),'PRIMARY',text),(key,value))
        self.assertFalse(qualifies(dict(q,market_quote='Mumbai'),'PRIMARY',text))
        with self.assertRaises(ValueError):qualifies({},'PRIMARY',text)
    def test_policy_versions_and_precollection_capacity(self):
        c=armed_config('smoke',qualification=POLICY)
        preflight(c,150)
        with self.assertRaisesRegex(SafetyError,'before collection'):preflight(c,1000)
        with self.assertRaises(ValueError):enabled({'qualification':{'version':'unrecognized'}})
    def test_lossless_single_corpus_including_unicode_and_long_text(self):
        rows=[{'evidence_id':'A','verbatim_text':'क्यों?\n'*500,'platform':'X'},
              {'evidence_id':'B','verbatim_text':'second','platform':'YOUTUBE','origin_unit_id':'video'}]
        self.assertEqual(unpack_corpus(pack_corpus(rows)),rows)
    def test_configurable_allocation_keeps_caps_and_is_disarmed(self):
        c=json.loads((ROOT/'config/qualified_experience_calibration.json').read_text())
        base=json.loads((ROOT/'config/x_youtube_sol_phase2c.json').read_text())
        self.assertTrue(enabled(base))
        self.assertEqual(c['allocation'],{'YOUTUBE':75,'X':75})
        self.assertEqual(c['limits']['microusd'],base['limits']['microusd'])
        self.assertEqual(c['limits']['stage_input_ceilings'],base['limits']['stage_input_ceilings'])
        self.assertLess(c['limits']['posts'],base['limits']['posts'])
        self.assertEqual((c['authorization'],c['live_execution_enabled'],c['active_run']),('DISABLED',False,None))
        active=armed_config('smoke',qualification=POLICY,source_topup_limits={'YOUTUBE':999})
        with self.assertRaisesRegex(SafetyError,'redistribution'):validate_live_config(active)

class QualifiedWiringTests(unittest.TestCase):
    def setUp(self):
        c=armed_config('smoke',qualification=POLICY,source_topup_limits={'YOUTUBE':25,'X':25})
        self.tree=Phase2CTree(c);self.fake=QualifiedFake()
        deps=OfflineTransports(self.fake.sol,self.fake.youtube,self.fake.x)
        self.service=ResearchService.from_config(self.tree.config_path,self.tree.database,live_dependencies=deps)
        self.repo=self.service.repository
        self.service.initialize_admin('qualified@example.test','QA','synthetic offline test password','QA')
        self.user=self.repo.user_by_email('qualified@example.test')
        self.pid=self.service.create_research(self.user,company_name='QA',topic='Financial Freedom',target_market='India',depth=150,start=False)
        self.rt=self.service.live_runtime
    def tearDown(self):
        self.service.coordinator._projects.shutdown(wait=True)
        self.tree.close()
    def run_source(self,platform,target):
        job=next(j for j in self.repo.jobs(self.pid) if j['platform']==platform)
        adapter=self.service.coordinator.adapters[platform]
        with self.rt.ledger(self.pid).owner():
            self.rt.prepare(self.pid)
            result=adapter.run(project_id=self.pid,job_id=job['id'],assigned_depth=target,repository=self.repo,progress=lambda *a:None)
        return result,job
    def test_both_sources_backfill_rejections_and_resume_without_double_counting(self):
        for platform in ('YOUTUBE','X'):
            result,job=self.run_source(platform,2)
            self.assertEqual(result.actual_depth,2,platform)
            self.repo.complete_job(job['id'],status=result.status)
        rows=self.repo.all_evidence(self.pid)
        self.assertEqual(len(rows),4)
        self.assertEqual({r['platform'] for r in rows},{'X','YOUTUBE'})
        self.assertTrue(all(r['contributor_id'] for r in rows if r['platform']=='YOUTUBE'))
        counts=self.repo.qualification_measures(self.pid)
        self.assertGreater(counts['screened_records'],counts['qualified_experiences'])
        self.assertEqual(counts['qualified_experiences'],4)
        self.assertEqual(counts['synthesis_records'],4)
        self.assertEqual(counts['cited_records'],0)
        before=len(self.fake.calls)
        for platform in ('YOUTUBE','X'):self.run_source(platform,2)
        self.assertEqual(len(self.fake.calls),before)
        self.assertEqual(self.repo.qualification_measures(self.pid),counts)
    def test_capacity_refuses_service_creation_before_any_dispatch(self):
        self.service.config['allocation']={'YOUTUBE':650,'X':350}
        self.service.config['research_context']={'topic':'Financial Freedom','market':'India'}
        with self.assertRaisesRegex(SafetyError,'before collection'):
            self.service.create_research(self.user,company_name='QA',topic='Financial Freedom',target_market='India',depth=1000,start=False)
        self.assertEqual(self.fake.calls,[])
    def test_full_common_pool_single_synthesis_and_historical_count_separation(self):
        self.service.coordinator.run(self.pid)
        detail=self.repo.project(self.pid)
        self.assertIn(detail['status'],{'COMPLETED','COMPLETED_PARTIAL'},detail)
        m=self.repo.qualification_measures(self.pid)
        self.assertGreater(m['screened_records'],m['qualified_experiences'])
        self.assertEqual(m['qualified_experiences'],detail['conversations_analyzed'])
        self.assertEqual(m['synthesis_records'],m['qualified_experiences'])
        self.assertGreater(m['cited_records'],0)
        self.assertEqual(sum(c==('SOL','live_findings') for c in self.fake.calls),1)
        self.assertIsNone(self.repo.qualification_measures('historical-not-prospective'))

    def test_youtube_completed_checkpoint_accepts_bounded_qualified_topup(self):
        first,_=self.run_source('YOUTUBE',2)
        second,_=self.run_source('YOUTUBE',3)
        self.assertEqual((first.actual_depth,second.actual_depth),(2,3))
        self.assertEqual(len(self.repo.all_evidence(self.pid)),3)

    def test_completed_legacy_checkpoint_is_not_reinterpreted_as_qualified(self):
        self.run_source('YOUTUBE',2)
        checkpoint=Path(self.rt.run_info(self.pid)['output_dir'])/'youtube/checkpoints/prepared.json'
        prepared=json.loads(checkpoint.read_text());prepared.pop('counting_contract')
        checkpoint.write_text(json.dumps(prepared))
        before=len(self.fake.calls)
        with self.assertRaisesRegex(ValueError,'counting contract changed'):
            self.run_source('YOUTUBE',2)
        self.assertEqual(len(self.fake.calls),before)
        self.assertEqual(len(self.repo.all_evidence(self.pid)),2)

    def test_x_reconciled_screening_survives_crash_before_evidence_commit(self):
        original=self.repo.append_evidence_batch
        failed=False
        def crash(project,job,rows):
            nonlocal failed
            rows=list(rows)
            if rows and not failed:
                failed=True
                raise RuntimeError('synthetic process stop before app commit')
            return original(project,job,rows)
        self.repo.append_evidence_batch=crash
        with self.assertRaisesRegex(RuntimeError,'synthetic process stop'):
            self.run_source('X',2)
        self.repo.append_evidence_batch=original
        result,_=self.run_source('X',2)
        self.assertEqual(result.actual_depth,2)
        with self.service.database.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM evidence WHERE project_id=?',(self.pid,)).fetchone()[0],2)

    def test_x_rejected_candidates_do_not_consume_qualified_origin_slots(self):
        original=self.fake.x
        def one_origin(endpoint,params):
            raw=original(endpoint,params)
            if raw.get('data'):
                example=raw['data'][0]
                texts=[f'In India my {expense} loan left me unable to pay rent this month.'
                       for expense in ('electricity','transport','food')]
                texts += [f'In India I postponed {choice} because debt consumed my salary.'
                          for choice in ('study','housing','travel','medical care')]
                raw['data']=[dict(example,id=str(9000+i),conversation_id='999',text=t)
                             for i,t in enumerate(texts)]
            return raw
        self.rt.dependencies=OfflineTransports(self.fake.sol,self.fake.youtube,one_origin)
        result,_=self.run_source('X',4)
        self.assertEqual(result.actual_depth,3)
        self.assertEqual(result.status,'EXHAUSTED_PARTIAL')
        self.assertGreaterEqual(self.repo.qualification_measures(self.pid)['screened_records'],6)

    def test_late_classification_after_cancel_cannot_admit_or_drop_accounting(self):
        original=self.fake.sol
        def cancel_on_response(payload):
            raw=original(payload)
            if payload['text']['format']['name']=='production_comment_analysis':
                self.repo.cancel_project(self.pid)
            return raw
        # The injected transport captures bound callables, so update this test seam.
        self.rt.dependencies=OfflineTransports(cancel_on_response,self.fake.youtube,self.fake.x)
        with self.assertRaises(Exception):self.run_source('YOUTUBE',2)
        self.assertEqual(self.repo.all_evidence(self.pid),[])
        self.assertEqual(self.repo.qualification_measures(self.pid)['screened_records'],0)
        with self.service.database.connect() as c:
            attempts=c.execute("SELECT held_microusd FROM live_attempts WHERE project_id=? AND operation_key LIKE 'youtube:comment_analysis:%'",(self.pid,)).fetchall()
        self.assertTrue(attempts)
        self.assertTrue(all(row[0]>0 for row in attempts))

    def test_redistribution_conserves_total_and_respects_configured_headroom(self):
        jobs=self.repo.jobs(self.pid); donor,target=jobs[0],jobs[1]
        before=sum(j['assigned_depth'] for j in jobs)
        self.repo.reallocate(self.pid,from_job_id=donor['id'],to_job_id=target['id'],units=25,reason='offline qualified deficit')
        self.assertEqual(sum(j['assigned_depth'] for j in self.repo.jobs(self.pid)),before)
        with self.assertRaises(RuntimeError):
            self.repo.reallocate(self.pid,from_job_id=donor['id'],to_job_id=target['id'],units=1,reason='over configured limit')
        with self.assertRaises(ValueError):
            self.repo.reallocate(self.pid,from_job_id=donor['id'],to_job_id=donor['id'],units=1,reason='same source forbidden')
        with self.assertRaises(ValueError):
            self.repo.reallocate('foreign-project',from_job_id=donor['id'],to_job_id=target['id'],units=1,reason='wrong owner')

    def test_screened_verdict_and_policy_are_immutable_and_cannot_cross_sources(self):
        self.run_source('YOUTUBE',2)
        with self.service.database.connect() as c:
            row=c.execute('SELECT row_json FROM screened_experiences WHERE project_id=? AND qualified=1',(self.pid,)).fetchone()
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute('UPDATE screened_experiences SET qualified=0 WHERE project_id=?',(self.pid,))
            with self.assertRaises(sqlite3.IntegrityError):
                c.execute("UPDATE qualification_runs SET policy_json='{}' WHERE project_id=?",(self.pid,))
        from audience_intelligence.app.domain import EvidenceWrite
        evidence=EvidenceWrite(**json.loads(row[0]))
        xjob=next(j for j in self.repo.jobs(self.pid) if j['platform']=='X')
        with self.assertRaises(SafetyError):
            self.repo.append_evidence_batch(self.pid,xjob['id'],[replace(evidence,platform='X')])
        self.assertEqual(len(self.repo.all_evidence(self.pid)),2)
