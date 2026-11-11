"""Authenticated owner product: automatic immutable journey settings, shared budget.
No research starts during construction. Provider credentials never enter snapshots.
"""
import json,threading,re
from pathlib import Path
from decimal import Decimal,InvalidOperation
from .accounting_shadow import encoded,digest,Refused
from .counted_transports import profile_hash,CountedProviderTransports
from .service import ResearchService

VERSION='private-owner-v1'
#: New research depths (distinct public conversations screened), default first.
DEPTHS=(500,1000,2000)
DEFAULT_DEPTH=500
#: New runs are not country-specific. Stored and shown as the project's market so no
#: country is implied, no YouTube regionCode is sent and no residence is filtered.
NO_COUNTRY='Not country-specific'
#: Classification packing for new runs (bytes, the estimator's own unit, including its
#: 4,096 allowance). Measured on prj_eb12c42651b14e7884ab: ~15 KB repeated prompt/schema/
#: context and <=1.3 KB per saved comment; the legacy 20,000 guard allowed 1-3 records per
#: request. Item ceilings bound structured output inside the unchanged stage output
#: ceilings (observed worst ~870 output tokens per X record incl. reasoning; 6,000 cap).
CLASSIFICATION_BYTE_CEILING=64000
CLASSIFICATION_ITEM_CEILINGS={'source_relevance':12,'comment_analysis':8,'x_evidence_classification':8}
def profile(template,db,user,depth,budget):
    c=json.loads(encoded(template));limit=int(budget*1000000)
    c['founder_journey'].update(version=VERSION,interactive_seconds=604800,one_submission=False)
    c['founder_journey'].pop('founder_only',None)
    c['founder_journey']['default_budget_usd']=str(budget)
    c['allocation']={'YOUTUBE':depth//2,'X':depth-depth//2}
    c['depth_contract']['source_weights']={'YOUTUBE':1,'X':1}
    c['source_topup_limits']={k:depth-v for k,v in c['allocation'].items()}
    # New runs use the country-free qualification contract; historical journeys keep theirs.
    # v7 (2026-09-15): v6 contract with whitespace-tolerant quote admission; saved v6 runs keep exact matching.
    c['qualification'].update(version='qualified-experience-v7',market_policy='country-independent-v7')
    # New runs anchor company identity on the optional website (company-understanding-v2); older journeys keep v1.
    c['company_understanding']={**c['company_understanding'],'version':'company-understanding-v2'}
    # Customer runs end with synthesis and its own validated citations (Rafiq, 2026-09-15). The post-synthesis support check
    # is internal evaluation only (recorded amendment + scripts); it never runs automatically for new submissions.
    # Journeys created before this change keep their saved configuration and behaviour.
    c['support_check']={'version':'finding-support-check-v4','enabled':False,'purpose':'INTERNAL_EVALUATION_ONLY'}
    # Synthesis contract v2 for new runs (complete-record judgement, two connected claims, advice vs experience,
    # multi-finding records, comprehensive bounded citations); historical journeys keep v1.
    c['synthesis']={'version':'live-findings-v2-2026-09-15'}
    # 2026-09-16: classification schemas restrict each returned item_id to that request's own IDs (YouTube source relevance,
    # YouTube comment analysis, X evidence classification). Historical journeys have no key and keep their request bytes.
    c['classification_contract']={'version':'classification-item-id-enum-v1'}
    c['research_context']={};c['activation_decision']={'approved':True,'basis':'FOUNDER_FULL_PRODUCT_20260913','priced_journey_budget_usd':str(budget),'count_charges':'UNKNOWN; bounded attempts; not included in a guaranteed dollar cap'}
    c.pop('calibration_stopping_conditions',None);c.pop('calibration_review',None)
    c['runs']['smoke'].update(allocation=c['allocation'],microusd=limit,research_context={})
    c['limits'].update(microusd=limit,duration_seconds=86400,input_tokens=20000000,output_tokens=4800000,posts=depth*3,users=depth*3,quota=10000,requests={'SOL':400,'X':200,'YOUTUBE':400})
    c['limits']['calibration_pools_microusd']={k:limit for k in c['limits']['calibration_pools_microusd']}
    c['limits']['stage_input_ceilings'].update({k:CLASSIFICATION_BYTE_CEILING for k in CLASSIFICATION_ITEM_CEILINGS})
    c['limits']['stage_item_ceilings']=dict(CLASSIFICATION_ITEM_CEILINGS)
    c['budgets'].update(total_microusd=limit,note='Owner journey budget; completion resources protected within this total.')
    p=c['prospective_execution'];p['aggregate_serialized_bytes']=16000000
    p['count_stage_shares']={k:0 for k in p['count_stage_shares']}
    p['count_stage_shares'].update(company_understanding=1,live_findings=1,live_messaging_gap=20,live_hooks=20,live_marketing_brief=20,shared_interpretation=1,semantic_search_planning=1,source_relevance=36,comment_analysis=150,x_evidence_classification=150)
    assert sum(p['count_stage_shares'].values())==400
    p['flexible_allocation'].update(research_microusd=limit,maximum_count_attempts=400)
    for v in c['founder_journey']['protected_downstream_resources'].values():v['microusd']=880000
    c['youtube'].update(metadata_candidate_ceiling=100,breadth_source_target=20,max_model_spend_usd=float(budget),
        # Coarse collector slices as whole multiples of the request item ceilings (8/12),
        # so a 25-record slice no longer leaves a one-record request behind.
        comment_analysis_batch_size=24,source_relevance_batch_size=24,
        # 2026-09-16 (Rafiq): while the screened allocation is unmet, keep assessing discovered candidates and follow
        # search next-page tokens; metadata_candidate_ceiling (100) is only the initial assessment step for these runs.
        incremental_discovery=True)
    c['x'].update(page_size=10,pages={k:20 for k in c['x']['pages']})
    policy=dict(enabled=True,approval_id='FOUNDER_FULL_PRODUCT_20260913',run_id='private-product-owner-20260913',founder_user_id=user['id'],founder_workspace_id=user['workspace_id'],database_path=str(db.resolve()),input_binding=VERSION,model='gpt-5.6-sol',priced_operations_cap_microusd=limit,max_count_attempts=400)
    c['owner_authorization']=policy;p['run_authorization']=dict(policy)
    p['count_liability'].update(run_id=policy['run_id'],approval_id=policy['approval_id'],maximum_attempts=400)
    policy['profile_sha256']=profile_hash(c);p['run_authorization']=dict(policy)
    return c

class ProductService:
    def __init__(self,base,template,root,credentials=None,opener=None):
        self.base=base;self.template=template;self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
        self.credentials=credentials;self.opener=opener;self.children={};self.lock=threading.RLock()
        self.config=base.config;self.read_only=False
        # Once per product process: a generation older than any live request left GENERATING by a
        # crash becomes FAILED with inputs preserved. Accounting keeps its own no-resend rules.
        base.repository.recover_downstream_generations(older_than_seconds=15*60)
        self._recover_interrupted_enrichment(base.repository)
    def __getattr__(self,name):return getattr(self.base,name)
    @staticmethod
    def _recover_interrupted_enrichment(repository):
        """A crash during support enrichment must not strand saved findings in SYNTHESIZING."""
        from .database import utc_now
        with repository.database.connect() as c:
            rows=c.execute("SELECT id FROM research_projects WHERE status='SYNTHESIZING'").fetchall()
        for row in rows:
            events=[e for e in repository.ledger(row['id']) if e['event_type'] in {'FINDING_SUPPORT_ENRICHMENT_STARTED','FINDING_SUPPORT_ENRICHMENT_FINISHED'}]
            if not events or events[-1]['event_type']!='FINDING_SUPPORT_ENRICHMENT_STARTED':continue
            final=json.loads(events[-1]['payload_json'])['final_status']
            with repository.database.transaction() as c:
                c.execute("UPDATE research_projects SET status=?, updated_at=? WHERE id=? AND status='SYNTHESIZING'",(final,utc_now(),row['id']))
                repository._append_ledger(c,row['id'],None,'FINDING_SUPPORT_ENRICHMENT_FINISHED',{'final_status':final,'status':'INTERRUPTED','note':'Process restarted during enrichment; findings preserved; no request resent.'})
    def _service(self,path):
        with self.lock:
            key=str(path)
            if key not in self.children:
                cfg=json.loads(path.read_text())
                deps=(CountedProviderTransports(cfg,self.credentials,opener=self.opener) if self.credentials is not None else CountedProviderTransports.real_from_environment(cfg,Path('.env')))
                self.children[key]=ResearchService.from_config(path,self.database.path,live_dependencies=deps)
            return self.children[key]
    def _project_service(self,pid):
        with self.database.connect() as c:
            row=c.execute('SELECT path FROM product_journeys WHERE project_id=?',(pid,)).fetchone()
        if not row:raise ValueError('Historical research is available for review; start a new research journey to use live APIs.')
        return self._service(Path(row['path']))
    def create_research(self,user,**kwargs):
        if user.get('role')!='ADMIN':raise ValueError('Owner access is required')
        kwargs.pop('journey_budget',None)  # Browser input cannot override owner configuration.
        try:budget=Decimal(str(self.config['founder_journey']['default_budget_usd']))
        except InvalidOperation:raise ValueError('Enter a valid journey budget')
        if not budget.is_finite() or budget<5 or budget>10000 or budget.as_tuple().exponent < -2:raise ValueError('Enter a journey budget from $5 to $10,000, with at most two decimal places')
        nonce=kwargs.get('submission_id');depth=kwargs.get('depth')
        if not isinstance(nonce,str) or not re.fullmatch('[a-f0-9]{32}',nonce):raise ValueError('Reload the form before submitting')
        if depth not in DEPTHS:raise ValueError('Choose 500, 1,000 or 2,000 conversations')
        from .company_website import normalize as normalize_website
        kwargs['company_website']=normalize_website(kwargs.get('company_website',''),
            **({'resolver':vars(self)['website_resolver']} if vars(self).get('website_resolver') else {}))
        kwargs['target_market']=NO_COUNTRY  # Region is not collected for new research.
        cfg=profile(self.template,self.database.path,user,depth,budget)
        path=self.root/(nonce+'.json')
        with self.lock:
            if path.exists():
                if path.read_text()!=encoded(cfg):raise ValueError('Submission settings changed; reload the form')
            else:
                with path.open('x') as f:f.write(encoded(cfg))
            child=self._service(path)
            # Register routing before scheduling; repeated nonce stays idempotent.
            start=kwargs.pop('start',True)
            pid=child.create_research(user,start=False,**kwargs)
            with self.database.transaction() as c:
                c.execute('INSERT OR IGNORE INTO product_journeys VALUES (?,?)',(pid,str(path.resolve())))
            if start:child.coordinator.start(pid)
            return pid
    def generate_demo_output(self,pid,user,kind,submission=None):
        from .saved_demo import designated,verify_submission
        if designated(self.database,pid):
            detail=self.project_detail(pid,user)
            if not detail:raise KeyError(pid)
            return verify_submission(detail,kind,submission)
        return self._project_service(pid).generate_demo_output(pid,user,kind,submission=submission)
    def library_projects(self,user):
        from .saved_demo import designated
        rows=self.repository.projects(str(user['workspace_id']))
        return [dict(r,topic=str(r['topic'])+' (saved demo)') if designated(self.database,r['id']) else r for r in rows]

    def resume(self,pid,*args,**kwargs):return self._project_service(pid).resume(pid,*args,**kwargs)
    def saved_evidence_preflight(self,pid,*args,**kwargs):return self._project_service(pid).saved_evidence_preflight(pid,*args,**kwargs)
    def finish_saved_evidence(self,pid,*args,**kwargs):return self._project_service(pid).finish_saved_evidence(pid,*args,**kwargs)
    def cancel(self,pid,*args,**kwargs):return self._project_service(pid).cancel(pid,*args,**kwargs)
    def project_detail(self,pid,*args,**kwargs):
        detail=self.base.project_detail(pid,*args,**kwargs)
        if detail:
            with self.database.connect() as c:known=c.execute('SELECT 1 FROM product_journeys WHERE project_id=?',(pid,)).fetchone()
            if not known:detail['recovery_ready']=False
        if detail:
            from .saved_demo import designated
            if designated(self.database,pid):
                detail=dict(detail,saved_demo=True,saved_live_output_replay=True,topic=str(detail['topic'])+' (saved demo)')
        return detail
