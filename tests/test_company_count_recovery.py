"""Focused AJ-66 failure/recovery checks; all external HTTP is replaced."""
import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from audience_intelligence.app.auth import hash_password
from audience_intelligence.app.counted_transports import CountedProviderTransports, profile_hash
from audience_intelligence.app.database import Database
from audience_intelligence.app.repository import Repository
from audience_intelligence.app.service import ResearchService
from audience_intelligence.app.workspace_views import _project_page


ROOT=Path(__file__).resolve().parents[1]
ACTIVE=ROOT/'artifacts/live_validation/founder_company_market_20260913/journey.active.approved.json'


class Response(io.BytesIO):
    def __init__(self,body):
        super().__init__(json.dumps(body).encode())
        self.headers={'x-request-id':'OFFLINE_HTTP'}
    def getcode(self):return 200


def provider_response(row,*,sources=()):
    output=[{'type':'web_search_call','action':{'sources':[{'url':url} for url in sources]}}] if sources else []
    return {'model':'gpt-5.6-sol','service_tier':'default','status':'completed',
        'output_text':json.dumps({'classifications':[row]}),'output':output,
        'usage':{'input_tokens':100,'output_tokens':100,'total_tokens':200,
            'input_tokens_details':{'cached_tokens':0,'cache_write_tokens':0},
            'output_tokens_details':{'reasoning_tokens':0}}}


class CompanyCountRecoveryTests(unittest.TestCase):
    def test_real_founder_prepare_path_omits_include_only_from_count(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        base=Path(temp.name)/'var/live_validation/phase2c_20260908/aj66'
        dbpath=base/'founder.sqlite3';repo=Repository(Database(dbpath));repo.database.migrate()
        uid=repo.create_admin('founder@test.local','Founder',hash_password('offline-test-password-123'),workspace_name='QA')
        user=repo.user_by_email('founder@test.local')
        config=json.loads(ACTIVE.read_text());now=time.time();run='OFFLINE_AJ66';approval='OFFLINE_ONLY'
        liability=config['prospective_execution']['count_liability']
        liability.update(run_id=run,approval_id=approval)
        grant=config['owner_authorization']
        grant.update(run_id=run,approval_id=approval,database_path=str(dbpath.resolve()),issued_at=now-1,
            expires_at=now+3600,founder_user_id=uid,founder_workspace_id=user['workspace_id'])
        grant['profile_sha256']=profile_hash(config)
        config['prospective_execution']['run_authorization']=dict(grant)
        cfgpath=Path(temp.name)/'active.json';cfgpath.write_text(json.dumps(config))
        calls=[];url='https://company.test/about'
        def opener(request,timeout):
            body=json.loads(request.data);calls.append((request.full_url,body))
            if request.full_url.endswith('/input_tokens'):
                return Response({'object':'response.input_tokens','input_tokens':100})
            name=body['text']['format']['name']
            if name=='live_company_understanding':
                row={'item_id':'company','status':'RESOLVED','canonical_name':'Amura Health','notice':'',
                    'sources':[{'title':'About','url':url}],
                    'facts':[{'kind':kind,'statement':statement,'basis':'SUPPORTED_FACT','source_urls':[url]}
                        for kind,statement in [('OFFERING','Offers metabolic health care.'),
                            ('AUDIENCE','Serves adults.'),('POSITIONING','Uses a care-led approach.')]]}
                return Response(provider_response(row,sources=[url]))
            self.assertEqual(name,'live_shared_interpretation')
            return Response(provider_response({'item_id':'topic','interpreted_topic':'diet and weight loss',
                'inclusion':'personal diet and weight-loss experiences','exclusion':'unrelated material',
                'concepts':[{'concept_id':'D1','label':'diet experience','base_query':'("diet" OR "weight loss") India'}]}))
        deps=CountedProviderTransports(config,{'openai':'FAKE','x':'FAKE','youtube':'FAKE'},opener=opener)
        service=ResearchService.from_config(cfgpath,dbpath,live_dependencies=deps)
        self.addCleanup(service.coordinator._projects.shutdown,True)
        self.addCleanup(service.downstream_coordinator._pool.shutdown,True)
        pid=service.create_research(user,company_name='Amura Health',topic='can diet help me lose weight?',
            target_market='India',depth=150,start=False,submission_id='a'*32)
        with service.live_runtime.ledger(pid).owner():service.live_runtime.prepare(pid)
        company_count=next(body for endpoint,body in calls if endpoint.endswith('/input_tokens') and body.get('tools'))
        company_generation=next(body for endpoint,body in calls if endpoint.endswith('/responses') and body.get('tools'))
        self.assertNotIn('include',company_count)
        self.assertEqual(company_generation['include'],['web_search_call.action.sources'])
        self.assertEqual(service.repository.company_understanding(pid)['status'],'RESOLVED')

    def test_recoverable_failure_renders_actual_status_and_same_project_action(self):
        project={'id':'P','topic':'Topic','company_name':'Company','target_market':'India',
            'conversations_analyzed':0,'requested_depth':150,'status':'RESUMABLE','current_stage':1,
            'findings':[],'jobs':[],'synthesis':None,'depth_contract':{},'qualification_measures':{},
            'execution_stages':[1],'grant_consumed':True,'recovery_ready':True,
            'ledger':[{'event_type':'OPERATIONAL_FAILURE','payload_json':json.dumps({
                'message':'Company understanding count request was rejected.','recovery_ready':True})}]}
        html=_project_page(project,'csrf')
        self.assertIn('Company understanding count request was rejected.',html)
        self.assertIn('action="/research/P/resume"',html)
        self.assertNotIn('href="/research/new">Retry',html)


if __name__=='__main__':unittest.main()
