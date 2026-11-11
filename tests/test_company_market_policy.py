"""Focused AJ-65 checks. Fake data only; sockets are never opened."""
import json
from datetime import datetime, timezone
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from audience_intelligence.app.company_understanding import (
    VERSION as COMPANY_VERSION, request as company_request, strategy_context,
    validate as validate_company,
)
from audience_intelligence.app.database import Database
from audience_intelligence.app.domain import SourceAllocation
from audience_intelligence.app.downstream import compact_evidence_pack, build_request
from audience_intelligence.app.live_integration import (
    SolFindingsProvider, _qualified_market, build_shared_request, compact_synthesis_corpus,
)
from audience_intelligence.app.live_safety import MODEL, SafetyError
from audience_intelligence.app.repository import Repository
from audience_intelligence.app.prospective_execution import validate as validate_candidate
from audience_intelligence.qualification import VERSION_V3, VERSION_V4, qualifies


def dimensions(**changes):
    value = dict(topic_match='MATCH', lived_experience='CONCRETE', market_basis='UNCERTAIN',
        promotion='NONE', experience_quote='I tried changing dinner', market_quote='',
        experience_market='UNSPECIFIED', metadata_ids=[], market_reason='Relevant to India; author location unknown',
        experience_basis='SPEAKER_EXPERIENCE', relationship_quote='',
        market_relevance='CONTEXTUALLY_RELEVANT')
    value.update(changes);return value


class CompanyMarketPolicyTests(unittest.TestCase):
    def setUp(self):
        self.net=patch.object(socket,'socket',side_effect=AssertionError('network forbidden'))
        self.net.start();self.addCleanup(self.net.stop)

    def test_contextual_market_v4_and_frozen_v3(self):
        text='I tried changing dinner and struggled to keep it going after work.'
        self.assertTrue(qualifies(dimensions(), 'PRIMARY', text, version=VERSION_V4))
        self.assertEqual(_qualified_market(dimensions(),version=VERSION_V4,text=text),
                         'CONTEXTUAL_UNVERIFIED')
        old={k:v for k,v in dimensions().items() if k!='market_relevance'}
        self.assertFalse(qualifies(old,'PRIMARY',text,version=VERSION_V3))
        for changed in (
            dict(market_relevance='CONFLICTING'), dict(topic_match='EXCLUDED'),
            dict(promotion='SOLICITATION'), dict(experience_basis='THIRD_PARTY_ACCOUNT')):
            self.assertFalse(qualifies(dimensions(**changed),'PRIMARY',text,version=VERSION_V4))

    def test_company_request_is_one_native_lookup_and_citations_are_bound(self):
        req=company_request('Amura Health','India',30)
        self.assertEqual(list(req.tools),[{'type':'web_search'}])
        self.assertEqual(list(req.include),['web_search_call.action.sources'])
        url='https://example.org/company'
        row=dict(item_id='company',status='RESOLVED',canonical_name='Example Company',
            facts=[dict(kind=k,statement=s,basis='SUPPORTED_FACT',source_urls=[url]) for k,s in (
                ('OFFERING','Offers a supported service.'),('AUDIENCE','Serves a stated audience.'),
                ('POSITIONING','Describes a stated position.'))],
            sources=[dict(title='Company page',url=url)],notice='')
        raw={'output':[{'type':'web_search_call','action':{'sources':[{'url':url}]}}]}
        validate_company(raw,row)
        from audience_intelligence.app.company_understanding import reconcile, retrieved_sources
        retrieved=retrieved_sources(raw)
        self.assertEqual(reconcile(row,retrieved)[0],row)
        # 2026-09-17: a source search never returned is dropped by reconciliation, not a stop; claims on an
        # unconfirmed company are removed and a notice supplied.
        foreign,report=reconcile({**row,'sources':[{'title':'Foreign','url':'https://foreign.example/'}]},retrieved)
        self.assertEqual((foreign['sources'],len(report['added_sources']),len(report['dropped_sources'])),([dict(title='',url=url)],1,1))
        claims,_=reconcile({**row,'status':'AMBIGUOUS','canonical_name':'','notice':'Which company?'},retrieved)
        self.assertEqual((claims['facts'],claims['notice']),([],'Which company?'))
        with self.assertRaisesRegex(SafetyError,'identity mismatch'):
            validate_company(raw,{**row,'item_id':'other'})
        for status in ('AMBIGUOUS','UNAVAILABLE'):
            uncertain={**row,'status':status,'canonical_name':'','facts':[],'sources':[],
                       'notice':'Please confirm the company.'}
            validate_company({'output':[]},uncertain)
            self.assertEqual(reconcile(uncertain,{})[0],uncertain)
            self.assertEqual(strategy_context(uncertain)['supported_facts'],[])
            # 2026-09-15: candidate pages returned by the search may be listed, never as claims or strategy sources.
            candidates={**uncertain,'sources':[dict(title='Candidate page',url=url)]}
            self.assertEqual(reconcile(candidates,retrieved)[0],candidates)
            self.assertEqual(strategy_context(candidates)['sources'],())
            self.assertEqual(reconcile({**candidates,'sources':[dict(title='Foreign',url='https://foreign.example/')]},retrieved)[0]['sources'],[])
            self.assertTrue(reconcile({**candidates,'notice':' '},retrieved)[0]['notice'].strip())

    def test_one_project_candidate_is_disabled_and_explicitly_bounded(self):
        path=Path(__file__).resolve().parents[1]/'artifacts/live_validation/partial_owner_20260913/candidate.capacity.disabled.json'
        cfg=json.loads(path.read_text());validate_candidate(cfg)
        self.assertFalse(cfg['company_understanding']['enabled'])
        self.assertEqual(cfg['company_understanding']['request_allowance'],1)
        self.assertEqual(cfg['company_understanding']['protected_microusd'],800000)
        self.assertEqual(cfg['limits']['microusd'],10300000)
        self.assertEqual(sum(cfg['prospective_execution']['count_stage_shares'].values()),101)
        self.assertEqual(cfg['activation_decision']['owner_policy_proposal']['maximum_projects'],1)

    def test_profile_persistence_reuse_and_real_request_packs(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        db=Database(Path(temp.name)/'app.sqlite3');db.migrate();repo=Repository(db)
        uid=repo.create_admin('qa@example.test','QA','unused',workspace_name='QA')
        with db.connect() as c:user=dict(c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone())
        def project():
            return repo.create_project_with_plan(user=user,topic='weight loss',target_market='India',depth=1,
                interpretation={},allocations=[SourceAllocation(platform='X',assigned_depth=1,
                    eligible=True,active=True,reason='qa')],allocator_label='qa',
                company_name='Amura Health',sector_context='Company context: Amura Health',
                execution_mode='LIVE_VALIDATION')[0]
        pid=project();now='2026-09-13T00:00:00Z'
        with db.transaction() as c:
            c.execute('INSERT INTO live_runs VALUES (?,?,?,?,?,?,?)',(pid,'{}','h','{}','{}',temp.name+'/run',9999999999))
            c.execute("INSERT INTO live_attempts(id,project_id,operation_key,kind,request_hash,exposure_json,status,response_json,usage_json,held_microusd,error,current_exposure_json) VALUES ('a',?,'company','SOL','h','{}','SUCCEEDED_RECONCILED','{}','{}',0,'','{}')",(pid,))
        url='https://amura.example/about'
        result=dict(status='RESOLVED',canonical_name='Amura Health',notice='',sources=[{'title':'About','url':url}],
            facts=[{'kind':k,'statement':v,'basis':'SUPPORTED_FACT','source_urls':[url]} for k,v in (
                ('OFFERING','Provides metabolic health care.'),('AUDIENCE','Serves adults.'),('POSITIONING','Uses a care-led approach.'))])
        profile_id=repo.save_company_understanding(repo.project(pid),result,'a',COMPANY_VERSION)
        stored=repo.company_understanding(pid)
        # The retrieval date is the day the profile was resolved, not a fixed date.
        self.assertEqual(stored['retrieval_date'],datetime.now(timezone.utc).date().isoformat())
        second=project();repo.link_company_understanding(second,profile_id,reused=True)
        self.assertTrue(repo.company_understanding(second)['reused'])

        context=strategy_context(stored)
        shared=build_shared_request(repo.project(pid),30,context)
        self.assertEqual(shared.context['company_understanding']['supported_facts'][0]['kind'],'OFFERING')
        evidence=[dict(evidence_id='E1',platform='X',origin_unit_id='O1',incident_group='I1',
            contributor_id='A1',verbatim_text='I tried changing dinner',evidence_basis='DIRECT',
            richness='HIGH',language='en',source_title='Post',source_timestamp=now,
            project_id=pid,config_version='live:x',model_version=MODEL,classification='PRIMARY',
            market_eligibility='CONTEXTUAL_UNVERIFIED',market_reason='Author location unknown')]
        compact,_=compact_synthesis_corpus(evidence,preserve_market_uncertainty=True)
        self.assertEqual(compact[0]['market_reason'],'Author location unknown')
        finding=dict(id='F1',ordinal=1,title='Dinner changes are hard',summary='People struggle.',
            tension='Intent versus routine.',opportunity='',evidence=[{**evidence[0],
                'source_url':'https://x.com/a/status/1'}])
        project_row={**repo.project(pid),'status':'COMPLETED','conversations_analyzed':1,
                     'company_understanding':context}
        for kind,inputs in (
            ('LANGUAGE_GAP',{}),('HOOK',{'source':1}),('MARKETING_BRIEF',{})):
            pack=compact_evidence_pack(project_row,[finding],kind,inputs)
            payload=json.loads(build_request(kind,{},pack).items[0]['evidence_pack']['project']['company_understanding']['supported_facts'][0]['statement'] and json.dumps(pack))
            self.assertEqual(payload['project']['company_understanding']['status'],'RESOLVED')
            self.assertEqual(payload['findings'][0]['evidence'][0]['market_eligibility'],'CONTEXTUAL_UNVERIFIED')

        captured=[]
        class Gateway:
            def __init__(self,*args):pass
            def request(self,request):
                captured.append(request)
                return SimpleNamespace(rows=[dict(title='Dinner routines are difficult',summary='People struggle.',
                    tension='Intent versus routine.',evidence_ids=['E1'],representative_ids=['E1'])])
        runtime=SimpleNamespace(repository=repo,config={'qualification':{
            'version':'qualified-experience-v4','market_policy':'contextual-market-relevance-v4',
            'promotion_policy':'exclude-solicitation-and-uncertainty-v1'},
            'limits':{'request_timeout':30}})
        with patch('audience_intelligence.app.live_integration.GuardedSol',Gateway):
            SolFindingsProvider(runtime).synthesize(evidence=evidence,company_name='Amura Health',
                sector_context='Company context',topic='weight loss',target_market='India')
        synthesis_context=captured[0].context
        self.assertEqual(synthesis_context['company_understanding']['status'],'RESOLVED')
        self.assertEqual(synthesis_context['market_policy']['version'],'contextual-market-relevance-v4')


if __name__ == '__main__':unittest.main()
