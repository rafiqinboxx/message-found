"""Offline policy/wiring fixtures; these are not measurements of model accuracy."""
import copy
import json
import unittest
from dataclasses import replace
from pathlib import Path
from audience_intelligence.qualification import VERSION_V2, qualifies, SCHEMA_V2, instructions_for
from audience_intelligence.app.market_metadata import MarketMetadata, clear_target, pool_denial, valid_channels_params, YT_FIELDS
from audience_intelligence.app.live_safety import OfflineTransports, SafetyError, PHASE2C_AUTHORIZATION, validate_live_config
from audience_intelligence.app.live_integration import GuardedYouTube, GuardedX
from audience_intelligence.app.service import ResearchService
from audience_intelligence.production.models import CommentRecord
from audience_intelligence.x_diagnostic.transport import FULL_ARCHIVE_ENDPOINT, POST_FIELDS
from tests.test_phase2c_live_wiring_offline import Phase2CTree
from tests.test_qualified_experience import QualifiedFake

ROOT = Path(__file__).resolve().parents[1]

def config():
    c = json.loads((ROOT/'config/qualified_experience_calibration.json').read_text())
    c.update(authorization=PHASE2C_AUTHORIZATION, live_execution_enabled=True, active_run='smoke')
    return c

def dims(text, **changes):
    return dict(topic_match='MATCH', lived_experience='CONCRETE', promotion='PERSONAL_TESTIMONY',
        experience_quote=text, market_quote='', market_basis='AUTHOR_METADATA',
        experience_market='UNSPECIFIED', metadata_ids=['m1'], market_reason='Supported author-market attribution') | changes

def signal(**changes):
    return dict(signal_id='m1', source_record_id='r1', author_id='a1', scope='AUTHOR',
        field_path='includes.users[].location', observed_value='India', observed_at='2026-09-12T01:00:00Z',
        attempt_id='receipt', clear_target=True) | changes

def verdict(text, d=None, metadata=None):
    return qualifies(d or dims(text), 'PRIMARY', text, version=VERSION_V2,
        metadata=[signal()] if metadata is None else metadata, record_id='r1', author_id='a1')

class MarketPolicyTests(unittest.TestCase):
    def test_content_is_independent_and_no_keyword_bans(self):
        for text, change in [
            ('Indians are fat idiots', {'lived_experience':'NONE'}),
            ('Celebrity in India loses weight', {'lived_experience':'NONE'}),
            ('In India a politician starts a hunger strike', {'topic_match':'EXCLUDED'}),
            ('Buy our India weight-loss treatment now', {'promotion':'SOLICITATION'}),
        ]:
            self.assertFalse(verdict(text, dims(text, **change)))
        text='I stopped going to the gym after they called me a fat idiot.'
        self.assertTrue(verdict(text))
    def test_author_support_without_manufactured_quote(self):
        self.assertTrue(verdict('My hostel serves dinner too late for my diet.'))
        self.assertFalse(verdict('My diet failed.', dims('My diet failed.', market_quote='India')))
    def test_uploader_and_geotag_cannot_locate_commenter_or_past_experience(self):
        for scope in ['SOURCE','POST']:
            self.assertFalse(verdict('My diet failed.', metadata=[signal(scope=scope)]))
    def test_ambiguous_joke_missing_location_and_foreign_basis(self):
        for value in [None,'','Springfield','Earth','127.0.0.1','India / UK','Mars, India']:
            self.assertFalse(clear_target(value,'includes.users[].location','India'))
            self.assertFalse(verdict('My diet failed.', metadata=[signal(observed_value=value,clear_target=False)]))
        self.assertFalse(verdict('My diet failed.', metadata=[]))
        self.assertFalse(verdict('My diet failed.', metadata=[signal(author_id='another')]))
        self.assertFalse(verdict('My diet failed.', metadata=[signal(source_record_id='another')]))
    def test_experience_overrides_profile_both_directions(self):
        text='In Canada my weight-loss treatment was unaffordable.'
        self.assertFalse(verdict(text,dims(text,experience_market='OUTSIDE')))
        text='In India my treatment was unaffordable.'
        d=dims(text,market_basis='EXPLICIT_LOCATION',experience_market='TARGET',market_quote='In India',metadata_ids=[])
        self.assertTrue(verdict(text,d,metadata=[signal(observed_value='UK',clear_target=False)]))
        self.assertFalse(verdict(text,dict(d,experience_market='UNCERTAIN')))
    def test_brand_testimony_and_promotion_uncertainty(self):
        text='Amura helped me change my meal timing after work.'
        self.assertTrue(verdict(text))
        for p in ['SOLICITATION','SUSPECTED','UNCERTAIN']:
            self.assertFalse(verdict(text,dims(text,promotion=p)))
    def test_explicit_text_needs_no_author_lookup(self):
        text='In India I cannot afford my diet plan.'
        self.assertTrue(qualifies(dims(text,market_basis='EXPLICIT_LOCATION',experience_market='TARGET',market_quote='In India',metadata_ids=[]),
            'PRIMARY',text,version=VERSION_V2))
    def test_configuration_ringfences_and_closed_switches(self):
        c=config();validate_live_config(c)
        self.assertEqual(sum(c['limits']['calibration_pools_microusd'].values()),4000000)
        self.assertEqual(c['limits']['stage_input_ceilings']['live_findings'],160000)
        for mutate in [lambda c:c['limits']['calibration_pools_microusd'].update(synthesis=0),
                       lambda c:c['x'].update(max_context_reads=1),
                       lambda c:c['pricing'].update(x_user_microusd=0)]:
            bad=copy.deepcopy(c);mutate(bad)
            with self.assertRaises(SafetyError):validate_live_config(bad)

class MetadataFake(QualifiedFake):
    def youtube(self,resource,params):
        if resource=='channels':
            self.calls.append(('YOUTUBE','channels'))
            return {'items':[{'id':i,'snippet':{'country':'IN'}} for i in params['id'].split(',') if i!='missing']}
        return super().youtube(resource,params)
    def x(self,endpoint,params):
        raw=super().x(endpoint,params)
        if params.get('expansions'):
            raw['includes']={'users':[{'id':i,'location':'India'} for i in sorted({p['author_id'] for p in raw.get('data',[])})]}
        return raw
    def sol(self,payload):
        raw=super().sol(payload)
        name=payload['text']['format']['name']
        if name in {'production_comment_analysis','x_diagnostic_evidence_classification'}:
            body=json.loads(payload['input'])
            items=next(v for k,v in body.items() if k!='shared_research' and isinstance(v,list))
            rows=json.loads(raw['output_text'])['classifications']
            for item,row in zip(items,rows):
                q=row['qualification'];q.update(experience_market='UNSPECIFIED',metadata_ids=[],market_reason='No attributable market')
                metadata=item.get('market_metadata',[])
                if metadata:
                    q.update(market_basis='AUTHOR_METADATA',market_quote='',metadata_ids=[metadata[0]['signal_id']],market_reason='Supported author metadata')
                else:q.update(market_basis='UNCERTAIN',market_quote='')
            raw['output_text']=json.dumps({'classifications':rows})
        return raw

class MetadataWiringTests(unittest.TestCase):
    def setUp(self):
        self.tree=Phase2CTree(config());self.fake=MetadataFake()
        self.service=ResearchService.from_config(self.tree.config_path,self.tree.database,
            live_dependencies=OfflineTransports(self.fake.sol,self.fake.youtube,self.fake.x))
        self.repo=self.service.repository
        self.service.initialize_admin('metadata@example.test','QA','offline-only synthetic password','QA')
        user=self.repo.user_by_email('metadata@example.test')
        self.pid=self.service.create_research(user,company_name='Amura Health',topic='weight loss',target_market='India',depth=150,start=False)
        self.rt=self.service.live_runtime
    def tearDown(self):
        self.service.coordinator._projects.shutdown(wait=True);self.tree.close()
    def comments(self):
        return [CommentRecord('r'+str(n),'My dinner is too late.','video','uploader','Uploader','India video','https://youtube.com/watch?v=video',contributor_id=a)
                for n,a in enumerate(['a','a','missing',''])]
    def test_deduplicated_negative_cache_and_reservation(self):
        metadata=MarketMetadata(self.rt,self.pid);gateway=GuardedYouTube(self.rt,self.pid)
        with self.rt.ledger(self.pid).owner():
            metadata.youtube_authors(self.comments(),gateway)
            metadata.youtube_authors(list(reversed(self.comments())),gateway)
        self.assertEqual(self.fake.calls.count(('YOUTUBE','channels')),1)
        self.assertTrue(metadata.signals('YOUTUBE','r0','a')[0]['clear_target'])
        self.assertIsNone(metadata.signals('YOUTUBE','r2','missing')[0]['observed_value'])
        self.assertEqual(metadata.signals('YOUTUBE','r3',''),[])
        with self.service.database.connect() as c:
            a=c.execute("SELECT * FROM live_attempts WHERE kind='YOUTUBE'").fetchone()
            self.assertEqual(json.loads(a['current_exposure_json'])['quota'],1)
            self.assertEqual(json.loads(a['exposure_json'])['quota'],1)
    def test_x_expansions_account_users_and_cache_missing(self):
        self.rt.dependencies=replace(self.rt.dependencies, x=lambda endpoint,params:{'data':[{'id':'1','author_id':'a','text':'My diet failed.'}],
            'includes':{'users':[{'id':'a','location':'India'}]},'meta':{'result_count':1}})
        gateway=GuardedX(self.rt,self.pid);params={'query':'diet','max_results':10,'post.fields':POST_FIELDS}
        with self.rt.ledger(self.pid).owner():
            gateway._get(FULL_ARCHIVE_ENDPOINT,params)
            gateway._get(FULL_ARCHIVE_ENDPOINT,params)
        with self.service.database.connect() as c:
            rows=c.execute("SELECT * FROM live_attempts WHERE kind='X'").fetchall()
            self.assertEqual(len(rows),1)
            self.assertEqual(json.loads(rows[0]['exposure_json'])['microusd'],150000)
            self.assertEqual(rows[0]['held_microusd'],15000)
        self.assertTrue(MarketMetadata(self.rt,self.pid).signals('X','1','a')[0]['clear_target'])
    def test_missing_expansion_is_uncertain_not_outside(self):
        self.rt.dependencies=replace(self.rt.dependencies, x=lambda *a:{'data':[{'id':'1','author_id':'a','text':'My diet failed.'}],'meta':{'result_count':1}})
        with self.rt.ledger(self.pid).owner():
            GuardedX(self.rt,self.pid)._get(FULL_ARCHIVE_ENDPOINT,{'query':'diet','max_results':10,'post.fields':POST_FIELDS})
        signal=MarketMetadata(self.rt,self.pid).signals('X','1','a')[0]
        self.assertFalse(signal['clear_target']);self.assertEqual(signal['availability'],'MISSING_EXPANSION')
    def test_unknown_metadata_response_retains_full_money_and_users(self):
        self.rt.dependencies=replace(self.rt.dependencies, x=lambda *a:{'data':None})
        with self.rt.ledger(self.pid).owner():
            with self.assertRaises(SafetyError):
                GuardedX(self.rt,self.pid)._get(FULL_ARCHIVE_ENDPOINT,{'query':'diet','max_results':10,'post.fields':POST_FIELDS})
        with self.service.database.connect() as c:
            row=c.execute("SELECT * FROM live_attempts WHERE kind='X'").fetchone()
            self.assertEqual(row['held_microusd'],150000)
            self.assertIsNone(row['current_exposure_json'])
            self.assertEqual(json.loads(row['exposure_json'])['users'],10)
    def test_both_classifiers_persist_attribution_and_count_qualified(self):
        for platform in ['YOUTUBE','X']:
            job=next(j for j in self.repo.jobs(self.pid) if j['platform']==platform)
            with self.rt.ledger(self.pid).owner():
                self.rt.prepare(self.pid)
                result=self.service.coordinator.adapters[platform].run(project_id=self.pid,job_id=job['id'],assigned_depth=2,
                    repository=self.repo,progress=lambda *a:None)
            self.assertEqual(result.actual_depth,2,platform)
        with self.service.database.connect() as c:
            rows=c.execute('SELECT * FROM screened_experiences WHERE project_id=? AND qualified=1',(self.pid,)).fetchall()
            self.assertEqual(len(rows),4)
            for row in rows:
                q=json.loads(row['dimensions_json']);e=json.loads(row['row_json'])
                self.assertEqual(q['market_quote'],'')
                self.assertTrue(e['source_metadata']['market_metadata'][0]['attempt_id'])
    def test_pool_accounting_retains_unresolved_cost_and_protects_other_stages(self):
        pools=self.rt.config['limits']['calibration_pools_microusd']
        rows=[dict(kind='X',operation_key='x:unknown',held_microusd=1200000)]
        self.assertTrue(pool_denial(pools,rows,'X','x:new',1))
        self.assertEqual(pool_denial(pools,rows,'SOL','youtube:comment_analysis:new',320000),'')
        self.assertEqual(pool_denial(pools,rows,'SOL','findings:live_findings:new',880000),'')
    def test_interrupted_negative_cache_recovers_without_another_lookup(self):
        metadata=MarketMetadata(self.rt,self.pid);gateway=GuardedYouTube(self.rt,self.pid)
        original=metadata._save
        def interrupted(*a):
            raise RuntimeError('crash after receipt')
        metadata._save=interrupted
        with self.rt.ledger(self.pid).owner():
            with self.assertRaisesRegex(RuntimeError,'crash after receipt'):
                metadata.youtube_authors(self.comments(),gateway)
            metadata._save=original
            metadata.youtube_authors(self.comments()[2:],gateway)
        self.assertEqual(self.fake.calls.count(('YOUTUBE','channels')),1)
        self.assertIsNone(metadata.signals('YOUTUBE','r2','missing')[0]['observed_value'])
    def test_atomic_pool_guard_refuses_without_dispatch_or_spending_synthesis(self):
        ledger=self.rt.ledger(self.pid)
        exposure=self.rt.exposure(microusd=1200001,posts=1,users=1)
        sent=[]
        with ledger.owner():
            with self.assertRaisesRegex(SafetyError,'x_retrieval budget'):
                ledger.execute('x:oversized','X',{},exposure,lambda:sent.append(True),lambda r:{},lambda r:None)
        self.assertEqual(sent,[])
        with self.service.database.connect() as c:
            row=c.execute('SELECT status,held_microusd FROM live_attempts').fetchone()
            self.assertEqual(tuple(row),('DENIED',0))
    def test_unapproved_fields_and_foreign_metadata_fail_closed(self):
        with self.rt.ledger(self.pid).owner():
            for params in [dict(part='statistics',id='a',fields=YT_FIELDS,maxResults=50),
                           dict(part='snippet',id='a,a',fields=YT_FIELDS,maxResults=50)]:
                with self.assertRaises(SafetyError):GuardedYouTube(self.rt,self.pid)._get('channels',params,'test')
            with self.assertRaises(SafetyError):GuardedX(self.rt,self.pid)._get(FULL_ARCHIVE_ENDPOINT,
                {'query':'diet','max_results':10,'post.fields':POST_FIELDS,'expansions':'author_id,pinned_tweet_id'})
        self.assertEqual(self.fake.calls,[])
    def test_full_offline_calibration_uses_one_combined_synthesis(self):
        self.service.coordinator.run(self.pid)
        m=self.repo.qualification_measures(self.pid)
        self.assertGreater(m['qualified_experiences'],0)
        self.assertEqual(m['synthesis_records'],m['qualified_experiences'])
        self.assertEqual(self.fake.calls.count(('SOL','live_findings')),1)
        with self.service.database.connect() as c:
            self.assertLessEqual(c.execute('SELECT SUM(held_microusd) FROM live_attempts').fetchone()[0],4000000)
            for row in c.execute('SELECT metadata_json FROM sources'):
                self.assertNotIn('market_metadata',json.loads(row[0]))

class CalibrationReviewTests(unittest.TestCase):
    def records(self):
        return [dict(evidence_id=p+str(i),platform=p,admitted=i<25,rejection_reason='MARKET' if i%2 else 'CONTENT',
            origin_id=str(i%5),author_id=str(i)) for p in ['X','YOUTUBE'] for i in range(65)]
    def test_all_admissions_deterministic_stratified_rejections_and_defect_gate(self):
        from audience_intelligence.app.calibration_review import review_sample, assess
        records=self.records();sample=review_sample(records)
        self.assertEqual(set(sample),set(review_sample(list(reversed(records)))))
        self.assertEqual(len(sample),110)
        judgments={r['evidence_id']:{'qualified':r['admitted'],'defects':[]} for r in records if r['evidence_id'] in sample}
        self.assertEqual(assess(records,judgments,held_microusd=3000000,accounting_complete=True,synthesis_valid=True)['outcome'],'CALIBRATION_CRITERIA_MET')
        judgments['X0']['defects']=['UNSUPPORTED_MARKET']
        result=assess(records,judgments,held_microusd=3000000,accounting_complete=True,synthesis_valid=True)
        self.assertEqual(result['outcome'],'INVESTIGATE')
        self.assertEqual(result['sources']['X']['precision'],1)
    def test_missing_review_small_source_and_false_exclusions_cannot_pass(self):
        from audience_intelligence.app.calibration_review import review_sample, assess
        records=self.records();sample=review_sample(records)
        judgments={r['evidence_id']:{'qualified':r['admitted'],'defects':[]} for r in records if r['evidence_id'] in sample}
        del judgments['X0']
        self.assertEqual(assess(records,judgments,held_microusd=1,accounting_complete=True,synthesis_valid=True)['outcome'],'INCONCLUSIVE')
        for r in records:
            if r['evidence_id'] in judgments:judgments[r['evidence_id']]['qualified']=True
        self.assertEqual(assess(records,judgments,held_microusd=1,accounting_complete=True,synthesis_valid=True)['outcome'],'INVESTIGATE')

class RawMetadataBoundaryTests(unittest.TestCase):
    def test_location_projection_requires_explicit_transport_capability(self):
        from audience_intelligence.app.x_sol_diagnostic import XRawReadSender
        from audience_intelligence.app.phase2c_transports import YouTubeRawSender
        sent=[]
        class Response:
            status=200
            headers={}
            def read(self):return b'{"items": [], "data": [], "meta": {"result_count": 0}}'
            def __enter__(self):return self
            def __exit__(self,*a):return None
        def opener(request,**kwargs):sent.append(request.full_url);return Response()
        xparams={'query':'diet','max_results':10,'post.fields':POST_FIELDS+',geo','expansions':'author_id','user.fields':'id,location'}
        ytparams={'part':'snippet','id':'a','fields':YT_FIELDS,'maxResults':50}
        for sender,args in [(XRawReadSender('synthetic',timeout_seconds=1,opener=opener),(FULL_ARCHIVE_ENDPOINT,xparams)),
                            (YouTubeRawSender('synthetic',timeout_seconds=1,opener=opener),('channels',ytparams))]:
            with self.assertRaises(SafetyError):sender(*args)
        self.assertEqual(sent,[])
        XRawReadSender('synthetic',timeout_seconds=1,opener=opener,location_metadata=True)(FULL_ARCHIVE_ENDPOINT,xparams)
        YouTubeRawSender('synthetic',timeout_seconds=1,opener=opener,location_metadata=True)('channels',ytparams)
        self.assertEqual(len(sent),2)
        with self.assertRaises(SafetyError):
            XRawReadSender('synthetic',timeout_seconds=1,opener=opener,location_metadata=True)('https://api.x.com/2/users/a/tweets',xparams)
        with self.assertRaises(SafetyError):
            YouTubeRawSender('synthetic',timeout_seconds=1,opener=opener,location_metadata=True)('channels',dict(ytparams,part='statistics'))

class PersistedMarketVerdictTests(unittest.TestCase):
    def test_market_status_does_not_repeat_invalid_model_route(self):
        from audience_intelligence.app.live_integration import _qualified_market
        text='My diet failed.'
        args=dict(version=VERSION_V2,text=text,metadata=[signal()],record_id='r1',author_id='a1')
        self.assertEqual(_qualified_market(dims(text),**args),'ELIGIBLE')
        self.assertEqual(_qualified_market(dims(text,experience_market='OUTSIDE'),**args),'INELIGIBLE')
        self.assertEqual(_qualified_market(dims(text,experience_market='UNCERTAIN'),**args),'UNCERTAIN')
        self.assertEqual(_qualified_market(dims(text),**dict(args,metadata=[])),'UNCERTAIN')
        # Topic/promotion failure cannot qualify, but must not erase a separately
        # defensible market determination from the audit record.
        self.assertEqual(_qualified_market(dims(text,topic_match='EXCLUDED'),**args),'ELIGIBLE')
