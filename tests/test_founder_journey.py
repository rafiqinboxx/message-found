"""Founder input fidelity through real service, adapters and external fake boundaries."""
import copy,json,socket,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from audience_intelligence.app.service import ResearchService
from audience_intelligence.app.live_safety import OfflineTransports
from audience_intelligence.app.founder_journey import verify
from audience_intelligence.app.accounting_shadow import Refused
from audience_intelligence.app.workspace_views import _new_research_page
from tests.test_market_refinement import MetadataFake
from tests.test_phase2c_live_wiring_offline import Phase2CTree
ROOT=Path(__file__).resolve().parents[1]
CFG=ROOT/'artifacts/live_validation/founder_journey_20260913/journey.proposed.disabled.json'

class JourneyFake(MetadataFake):
    counting_qa=True;offline_only=True;provenance='OFFLINE_FOUNDER_QA'
    def __init__(self,topic,market):
        super().__init__();self.topic=topic;self.market=market;self.payloads=[];self.counts=[];self.source_payloads=[]
    def validate(self):pass
    def count(self,p,identity,timeout):
        self.counts.append(copy.deepcopy(p))
        return dict(identity=identity,outcome='ACCEPTED',input_tokens=100,http_status=200,response_json=dict(object='response.input_tokens',input_tokens=100))
    def sol(self,p):
        self.payloads.append(copy.deepcopy(p));body=json.loads(p['input']);name=p['text']['format']['name']
        if name=='live_shared_interpretation':
            submitted=next(v for v in body.values() if isinstance(v,list))[0]
            self.topic=submitted['topic'];self.market=submitted['market']
        # Existing fixture boundary supplies schema-correct shapes. Replace fixture
        # semantics with this test's submitted topic before returning any fake data.
        if name in {'live_messaging_gap','live_hooks','live_marketing_brief'}:
            from audience_intelligence.app.downstream import BRIEF_TITLES
            item=next(v for v in body.values() if isinstance(v,list))[0]
            inputs=item['brand_inputs'];pack=item['evidence_pack'];findings=pack['findings'];fid=findings[0]['finding_id'];eid=findings[0]['evidence'][0]['evidence_id']
            if name=='live_messaging_gap':
                classifications=[dict(finding_id=f['finding_id'],classification='Aligned') for f in findings]
                row=dict(item_id=name,overall_alignment=dict(aligned=len(findings),framed_differently=0,not_addressed=0),overall_finding_classifications=classifications,project_summary='Submitted messages address the supplied audience experiences.',cards=[dict(message_index=i+1,what_you_say=m['text'],audience_says='Authors describe constraints after their daily work.',gap='The message addresses daily constraints.',why_it_matters='The audience describes difficulty fitting choices around work.',opportunity='Explain how the message relates to those constraints.',suggested_rewrite='Make room for your choices after a difficult working day.',finding_classifications=classifications,finding_ids=[fid],evidence_ids=[eid]) for i,m in enumerate(inputs['messages'])])
            elif name=='live_hooks':
                texts=['After work your own plans still need room','Some evenings leave little space for your choices','When the shift ends another challenge begins','Daily routines can make small choices feel difficult','Finding time starts with understanding your day','Small wins can begin inside a crowded evening','Evening routines reveal where practice can fit','Your working day should not erase personal progress','French practice can start with the time you actually have','Busy schedules still leave room for one useful step']
                row=dict(item_id=name,include_mode='GUIDANCE' if inputs['include'] else 'NONE',required_phrase='',hooks=[dict(text=t,why='This reflects the reported difficulty fitting personal plans around daily work.',finding_id=fid,evidence_ids=[eid]) for t in texts[:inputs['count']]])
            else:
                basis=pack['project']['research_basis'];sections=[]
                from audience_intelligence.app.downstream import BRIEF_TITLES_V3
                for n,title in enumerate(BRIEF_TITLES_V3,1):
                    text='The supplied experiences describe choices constrained by daily routines. Explore this tension with clear language and avoid promising results that the evidence does not establish.'
                    recipient=inputs.get('brief_recipient',inputs.get('audience',''))
                    if n==2:text=inputs['purpose']+' Prepared for '+recipient+'.'
                    if n==3:text=f"{basis['conversation_count']} conversations, {basis.get('synthesis_record_count','')} synthesised, {basis['finding_count']} insights, {basis['evidence_count']} evidence records."
                    if n==4:text='Campaign audience described by the findings; an inference, not a demographic claim.'
                    if n==7 and not inputs['use_gap']:text='Messaging Gap was not included'
                    if n==8:text='Concept: time that fits the day. Example 1: a short evening routine video. Example 2: a checklist post for the commute.'
                    if n==14:text=inputs['metrics'] or 'Not supplied'
                    if n==15:text=''
                    items=['Draft the Example 1 script and test clarity with five people.','Build a landing page that continues the concept; measure sign-ups per visit.','Record the current baseline before launch.'] if n==15 else []
                    sections.append(dict(number=n,title=title,body=text,items=items,finding_ids=[fid],evidence_ids=[eid]))
                row=dict(item_id=name,sections=sections,appendix_evidence_ids=[eid])
            return dict(model='gpt-5.6-sol',service_tier='default',status='completed',output_text=json.dumps({'classifications':[row]}),usage=dict(input_tokens=100,output_tokens=100,input_tokens_details=dict(cached_tokens=0,cache_write_tokens=0),output_tokens_details=dict(reasoning_tokens=0)))
        raw=super().sol(p)
        rows=json.loads(raw['output_text'])['classifications']
        if name=='live_shared_interpretation':
            rows[0].update(interpreted_topic=self.topic,inclusion=self.market+' lived '+self.topic,
                concepts=[dict(concept_id='D1',label=self.topic,base_query='('+self.topic+') '+self.market)])
        if name=='live_findings':
            for row in rows:row.update(title=self.topic,summary='Authors describe '+self.topic+' after work.',tension='Daily schedules constrain their choices.')
        if name=='production_search_planning':
            for f in rows[0]['families']:
                f['concept']=f['concept'].replace('India financial debt',self.market+' '+self.topic)
                f['query']=f['query'].replace('India financial debt',self.market+' '+self.topic)
        if name in {'production_comment_analysis','x_diagnostic_evidence_classification'}:
            items=next(v for k,v in body.items() if k!='shared_research' and isinstance(v,list))
            for row,item in zip(rows,items):
                text=item.get('comment_text',item.get('verbatim_evidence',''))
                row.update(relevance='PRIMARY',qualification=dict(topic_match='MATCH',lived_experience='CONCRETE',promotion='NONE',experience_basis='SPEAKER_EXPERIENCE',relationship_quote='',experience_quote=text,market_quote=self.market,market_basis='EXPLICIT_LOCATION',experience_market='TARGET',metadata_ids=[],market_reason='Explicit QA country in author text'))
        raw['output_text']=json.dumps({'classifications':rows});raw.update(service_tier='default')
        raw['usage']=dict(input_tokens=100,output_tokens=100,input_tokens_details=dict(cached_tokens=0,cache_write_tokens=0),output_tokens_details=dict(reasoning_tokens=0))
        return raw
    def youtube(self,resource,params):
        self.source_payloads.append(('YOUTUBE',resource,copy.deepcopy(params)))
        raw=super().youtube(resource,params)
        if resource=='search':
            for row in raw.get('items',[]):row['snippet']={'publishedAt':'2026-06-01T00:00:00Z'}
        if resource=='commentThreads':
            for row in raw.get('items',[]):
                x=row['snippet']['topLevelComment'];x['snippet']['textOriginal']=f'In {self.market} I struggled with {self.topic} after my shift. मैं परेशान था。 '+x['id']
        if resource=='videos':
            for row in raw['items']:row['snippet']['title']=self.market+' '+self.topic;row['snippet']['description']='Personal experiences '+self.topic
        return raw
    def x(self,endpoint,params):
        self.source_payloads.append(('X',endpoint,copy.deepcopy(params)))
        raw=super().x(endpoint,params)
        for row in raw.get('data',[]):row['text']=f'In {self.market} I struggled with {self.topic} after my shift and postponed my plans. '+row['id']
        return raw

class FounderTests(unittest.TestCase):
    def setup_service(self,topic='managing household debt',market='India'):
        cfg=json.loads(CFG.read_text());tree=Phase2CTree(cfg);self.addCleanup(tree.close)
        tree.database=tree.dir/'var/live_validation/phase2a_20260906/founder.sqlite3'
        fake=JourneyFake(topic,market)
        service=ResearchService.from_config(tree.config_path,tree.database,live_dependencies=fake)
        service.initialize_admin('qa@example.test','Founder QA','offline-test-only','QA')
        self.addCleanup(service.coordinator._projects.shutdown,True)
        self.addCleanup(service.downstream_coordinator._pool.shutdown,True)
        return service,service.repository.user_by_email('qa@example.test'),fake
    def test_two_submitted_contexts_and_duplicate_binding(self):
        proof=[]
        with patch.object(socket,'socket',side_effect=AssertionError('external sockets disabled')):
            for company,topic,market in [('Harbor Finance','managing household debt','India'),('North Learning','learning French after work','Canada')]:
                service,user,fake=self.setup_service(topic,market)
                pid=service.create_research(user,company_name=company,topic=topic,target_market=market,depth=150,start=False)
                self.assertEqual(service.create_research(user,company_name=company,topic=topic,target_market=market,depth=150,start=False),pid)
                with self.assertRaises(Refused):service.create_research(user,company_name=company,topic=topic+' changed',target_market=market,depth=150,start=False)
                with service.live_runtime.ledger(pid).owner():service.live_runtime.prepare(pid)
                request=json.loads(fake.payloads[0]['input']);self.assertIn(company,json.dumps(request));self.assertIn(topic,json.dumps(request));self.assertIn(market,json.dumps(request))
                self.assertNotIn('Amura',json.dumps(fake.payloads))
                service.coordinator.start(pid);service.coordinator.wait(pid,timeout=45)
                detail=service.project_detail(pid,user)
                self.assertTrue(detail.get('findings'),str([(j['platform'],j.get('terminal_error')) for j in detail.get('jobs',[])]))
                for name in ['production_search_planning','production_comment_analysis','x_diagnostic_evidence_classification','live_findings']:
                    payloads=[p for p in fake.payloads if p['text']['format']['name']==name]
                    self.assertTrue(payloads,name+str([(j["platform"],j.get("terminal_error"),j.get("exhaustion_reason")) for j in detail.get("jobs",[])]))
                    self.assertIn(topic,json.dumps(payloads,ensure_ascii=False));self.assertIn(market,json.dumps(payloads,ensure_ascii=False));self.assertIn(company,json.dumps(payloads,ensure_ascii=False))
                self.assertIn(topic,json.dumps(fake.source_payloads,ensure_ascii=False))
                if market=='Canada':
                    searches=[params for platform,resource,params in fake.source_payloads if platform=='YOUTUBE' and resource=='search']
                    self.assertTrue(searches)
                    self.assertTrue(all(params.get('regionCode')!='IN' and 'Canada' in params['q'] for params in searches))
                from audience_intelligence.app.workspace_views import _evidence_xlsx, _project_page
                import io,zipfile
                exported=_evidence_xlsx(detail,scope='used')
                with zipfile.ZipFile(io.BytesIO(exported)) as z:
                    self.assertIn('xl/worksheets/sheet1.xml',z.namelist())
                rendered=_project_page(detail,'csrf',section='evidence')
                self.assertIn(company,rendered);self.assertIn(topic,rendered);self.assertIn(market,rendered)
                for kind,inputs in [('LANGUAGE_GAP',dict(messages=[dict(text=company+' helps make time for daily choices.',where='Homepage')],website='',response='')),('HOOK',dict(source=1,count=5,include='after work',avoid='guaranteed')),('MARKETING_BRIEF',dict(purpose='Explain '+company+' to new customers.',audience='Working adults — समय की कमी',metrics='42 enquiries at ₹900',use_gap=True))]:
                    generation=service.generate_demo_output(pid,user,kind,inputs)
                    service.wait_downstream(generation['id'],10)
                    saved=service.repository.latest_downstream_generation(pid,kind)
                    self.assertEqual(saved['status'],'SUCCEEDED',saved.get('error'))
                    self.assertEqual(saved['inputs'].get('metrics'),inputs.get('metrics'))
                    before=len(fake.counts)
                    self.assertEqual(service.generate_demo_output(pid,user,kind,inputs)['id'],saved['id'])
                    self.assertEqual(len(fake.counts),before)
                from audience_intelligence.app.accounting_shadow import digest
                proof.append(dict(company=company,topic=topic,market=market,project_id=pid,status=detail['status'],requested_depth=detail['requested_depth'],insights=len(detail['findings']),fake_count_attempts=len(fake.counts),stage_payload_hashes=[dict(stage=p['text']['format']['name'],sha256=digest(p)) for p in fake.payloads],source_requests=len(fake.source_payloads),downstream='three saved successful outputs; exact resubmission reused',external_provider_calls=0))
                with service.database.transaction() as c:c.execute('UPDATE research_projects SET topic=? WHERE id=?',('mutated',pid))
                with self.assertRaises(Refused):verify(service.live_runtime,pid)
        (CFG.parent/'input-fidelity-proof.json').write_text(json.dumps(proof,indent=2)+'\n')
    def test_cancel_and_invalid_inputs_do_not_dispatch(self):
        service,user,fake=self.setup_service()
        with self.assertRaises(ValueError):service.create_research(user,company_name='QA',topic='freedom',target_market='Canada',depth=150,start=False)
        self.assertEqual(fake.counts,[])
        pid=service.create_research(user,company_name='QA',topic='managing household debt',target_market='India',depth=150,start=False)
        service.cancel(pid,user)
        with service.live_runtime.ledger(pid).owner():
            with self.assertRaises(Refused):service.live_runtime.counted(pid).check()
        self.assertEqual(fake.counts,[])

    def test_all_final_insights_and_long_verbatim_preserved(self):
        from audience_intelligence.app.downstream import compact_evidence_pack
        project=dict(id='P',company_name='QA',topic='Chosen topic',target_market='Canada',conversations_analyzed=150,status='COMPLETED')
        text='Long verbatim — पूरा अनुभव。 '+('complete text ' * 140)
        findings=[dict(id=str(i),ordinal=i,title='Insight',summary='Summary',evidence=[dict(evidence_id='E'+str(i),verbatim_text=text,source_url='https://source.test/'+str(i),platform='X',richness='HIGH')]) for i in range(1,13)]
        pack=compact_evidence_pack(project,findings,'LANGUAGE_GAP',{},None)
        self.assertEqual(len(pack['findings']),12)
        self.assertEqual(pack['findings'][0]['audience_phrases'][0],text)

    def test_founder_production_grant_requires_owner_and_bounded_expiry(self):
        import time
        from audience_intelligence.app.counted_transports import require_authorization,profile_hash
        c=json.loads(CFG.read_text());p=c['prospective_execution'];p['enabled']=True;c['live_execution_enabled']=True;c['authorization']='COUNTED_RUN_EXPLICITLY_APPROVED'
        p['count_liability']=dict(kind='bounded_request_liability',run_id='TEST',approval_id='TEST_ONLY',maximum_attempts=52,diagnostic_only=False,unknown_charge_accepted=True,all_inclusive_dollar_cap_guaranteed=False)
        now=time.time()
        a=dict(run_id='TEST',approval_id='TEST_ONLY',database_path='/private/tmp/test-only.sqlite3',profile_sha256=profile_hash(c),model='gpt-5.6-sol',issued_at=now,expires_at=now+3600,founder_user_id='QA',founder_workspace_id='WS',input_binding='founder-submission-v1',priced_operations_cap_microusd=8500000,max_count_attempts=52)
        p['run_authorization']=a
        require_authorization(c)
        a['expires_at']=now+86401
        with self.assertRaises(Refused):require_authorization(c)

    def test_diagnostic_depth_and_normal_options(self):
        normal=_new_research_page('csrf')
        for depth in (1000,2000,3000):self.assertIn('value="'+str(depth)+'"',normal)
        page=_new_research_page('csrf',user={'role':'ADMIN'},founder={'version':'founder-submission-v1'})
        self.assertIn('value="150"',page);self.assertNotIn('value="1000"',page)
        self.assertIn('<span class="depth-top"><span class="radio"></span><span class="depth-n">150</span></span>',page)
        self.assertIn('<span class="depth-sub">screened conversations</span>',page)
        self.assertIn('<span class="depth-t">Founder test</span>',page)
        self.assertIn('<span class="depth-d">Bounded research</span>',page)
        self.assertIn('<span class="depth-meta">60 YouTube · 90 X</span>',page)
        self.assertNotIn('value="India"',page);self.assertIn('Start Audience Research',page)
