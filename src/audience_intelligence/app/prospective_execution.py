"""Versioned live-adapter integration. No network implementation or activation authority.

The same GuardedSol/source adapters select this path in isolated execution tests.
Legacy DispatchLedger remains untouched; the tested atomic ledger is reused.
"""
import json
import time
import threading
from pathlib import Path
from .accounting_shadow import (ShadowLedger, DIMENSIONS, VERSION as MEASUREMENT,
    PRICING, Refused, encoded, digest, integer, measure, admission,
    provider_count_evidence, complete_synthesis, reserve_price, usage_price)
from .live_safety import CollectionBudgetExhausted, DispatchLedger


class BoundedCapacityExhausted(Refused, CollectionBudgetExhausted):
    """Known pre-dispatch capacity stop, compatible with legacy refusal callers."""


class ProspectiveDispatchLedger(DispatchLedger):
    def execute(self,key,kind,request,exposure,send,usage,validate):
        if kind=='SOL':raise Refused('Sol must use frozen counted adapter')
        engine=self.runtime.counted(self.project_id)
        engine.check(exposure['timeout'])
        dims=dict.fromkeys(engine.ledger.dimensions,0)
        dims.update({k:v for k,v in exposure.items() if k in dims})
        dims['serialized_bytes']=len(encoded(request).encode())
        dims['x_requests' if kind=='X' else 'youtube_requests']=1
        pool='x_retrieval' if kind=='X' else 'youtube_retrieval'
        def actual(raw):
            result=dict.fromkeys(engine.ledger.dimensions,0)
            result.update(usage(raw))
            result['serialized_bytes']=dims['serialized_bytes']
            result['x_requests' if kind=='X' else 'youtube_requests']=1
            return result
        work=None
        if engine.flexible:
            params=request.get('params',{})
            if kind=='X':
                units=int(params['max_results']) if 'max_results' in params else len(params['ids'].split(','))
                work=('x_evidence_classification',units)
            elif request.get('resource')=='videos':
                work=('source_relevance',len(params['id'].split(',')))
            elif request.get('resource')=='commentThreads':
                work=('comment_analysis',int(params['maxResults']))
            engine.ledger.collection_context.work=work
        def checked_output(raw):
            validate(raw)
            if work:
                returned=len(raw.get('data') or []) if kind=='X' else len(raw['items'])
                if work[0]!='source_relevance' and returned>work[1]:raise Refused('collection exceeds pending work bound')
                items=(raw.get('data') or []) if kind=='X' else raw['items']
                ids=[item.get('snippet',{}).get('topLevelComment',{}).get('id') if request.get('resource')=='commentThreads' else item.get('id') for item in items]
                if any(not isinstance(x,str) or not x for x in ids):raise Refused('missing collected record identity')
        try:
            raw=engine.dispatch('resource:'+key,request,dims,pool,lambda body:send(),actual,checked_output)
        finally:
            if engine.flexible:engine.ledger.collection_context.work=None
        if engine.flexible and work:
            items=(raw.get('data') or []) if kind=='X' else raw['items']
            ids=[item.get('snippet',{}).get('topLevelComment',{}).get('id') if request.get('resource')=='commentThreads' else item.get('id') for item in items]
            engine.ledger.collection_received('resource:'+key,len(items),ids)
        engine.mirror(key,kind,request,raw,usage(raw),None)
        return raw

VERSION = 'counted-execution-v1'
PROJECTION = 'count-projection-v1-20260912'
PROJECTION_WITH_GENERATION_INCLUDE = 'count-projection-v2-20260913-generation-include-omitted'
CODEC = 'responses-codec-v1'
STAGES = {'shared_interpretation': 10, 'semantic_search_planning': 12,
    'source_relevance': 60, 'comment_analysis': 150, 'x_evidence_classification': 150,
    'live_findings': 1, 'live_messaging_gap': 5, 'live_hooks': 6, 'live_marketing_brief': 6}

def selected(config): return config.get('prospective_execution', {}).get('version') == VERSION

def validate_count_liability(authority, run_id, attempts):
    """Required activation contract; not an authorization issuer or a live switch."""
    if not isinstance(authority,dict) or authority.get('run_id')!=run_id or not authority.get('approval_id'):
        raise Refused('count liability authorization missing or foreign run')
    if authority.get('diagnostic_only',True) is not False:
        raise Refused('diagnostic authorizations cannot fund production')
    if type(authority.get('maximum_attempts')) is not int or not attempts<=authority['maximum_attempts']<=400:
        raise Refused('count liability request boundary')
    if authority.get('kind')=='verified_pricing':
        if not authority.get('terms_reference') or not authority.get('pricing_version'):
            raise Refused('established count pricing required')
        integer(authority.get('maximum_microusd_per_request'))
    elif authority.get('kind')=='bounded_request_liability':
        if authority.get('all_inclusive_dollar_cap_guaranteed') is not False or authority.get('unknown_charge_accepted') is not True:
            raise Refused('unknown count charge cannot guarantee dollar cap')
    else:raise Refused('unsupported count charging contract')
    return dict(authority)

def validate(config):
    p = config['prospective_execution']
    from .flexible_allocation import validate as validate_flexible, selected as flex_selected
    validate_flexible(config)
    if p.get('version') != VERSION or p.get('measurement') != MEASUREMENT or p.get('pricing') != PRICING:
        raise Refused('unsupported prospective version')
    if p.get('enabled') is True:
        from .counted_transports import require_authorization
        require_authorization(config)
    elif p.get('enabled') is not False or config.get('live_execution_enabled') is not False or config.get('authorization') != 'DISABLED' or p.get('count_liability') is not None or p.get('run_authorization') is not None:
        raise Refused('prospective production activation not authorized')
    shares=p['count_stage_shares']
    expected=set(STAGES)
    if config.get('company_understanding'):
        from .company_understanding import selected as company_selected
        company_selected(config)  # validates even while default-disabled
        expected.add('company_understanding')
    if set(shares)!=expected or any(type(v) is not int or v<0 or v>200 for v in shares.values()):
        raise Refused('invalid count stage shares')
    if 'company_understanding' in expected and shares['company_understanding']!=1:
        raise Refused('company lookup requires exactly one count/generation allowance')
    if shares['live_findings']!=1 or sum(shares.values())>400 or sum(shares.values())>config['limits']['requests']['SOL']:
        raise Refused('count shares exceed available generation slots')
    if not flex_selected(config) and max(shares.values())>config['limits']['max_requests_per_sol_stage']:
        raise Refused('count share exceeds generation stage ceiling')
    protected=p.get('protected_synthesis_resources')
    if protected is not None and protected!={'serialized_bytes':355904,'input_tokens':128000,'output_tokens':12000,'requests':1}:
        raise Refused('protected synthesis resource contract')
    from .owner_policy import product
    if p['count_timeout']!=45 or config['limits']['duration_seconds']!=(86400 if product(config) else 5400):
        raise Refused('count/deadline contract')
    if p['synthesis_guarded_bytes']!=360000 or p['input_tokens']!=128000 or config['limits']['max_output_tokens']!=12000:
        raise Refused('candidate envelope mismatch')
    if config['limits']['max_input_tokens']!=20000:
        raise Refused('classification byte guard changed')
    if config.get('maximum_retries')!=0 or config.get('model')!='gpt-5.6-sol':
        raise Refused('model/retry contract')
    for stage, value in {'live_findings':160000,'live_messaging_gap':120000,'live_hooks':60000,'live_marketing_brief':160000}.items():
        if config['limits']['stage_input_ceilings'].get(stage)!=value:raise Refused('legacy stage byte limits changed')
    for stage,value in {'source_relevance':4000,'comment_analysis':6000,'x_evidence_classification':6000}.items():
        if config['limits']['stage_output_ceilings'].get(stage)!=value:raise Refused('stricter stage output limit changed')

class IntegratedLedger(ShadowLedger):
    dimensions = DIMENSIONS + ('posts','users','quota','x_requests','youtube_requests')
    extra_tables = frozenset({'counted_run','counted_counts','counted_responses','counted_http_metadata'})

    def reserve_guard(self,c,key,scope,exposure):
        protected=dict(getattr(self,'journey_resources',None) or {})
        synthesis=getattr(self,'synthesis_resources',None)
        if synthesis:protected['synthesis']=synthesis
        if getattr(self,'journey_resources',None) and scope not in self.journey_resources:
            research=sum(self.totals(c,p)['microusd'] for p in self.pools if p not in self.journey_resources)
            if research+exposure['microusd']>6000000:raise Refused('protected research ceiling')
        remaining={pool:r for pool,r in protected.items() if pool!=scope and not c.execute(
            "SELECT 1 FROM shadow_attempts WHERE scope=? AND state!='CANCELLED'",(pool,)).fetchone()}
        totals=self.totals(c)
        for dimension in self.dimensions:
            reserve=sum(r.get(dimension,0) for r in remaining.values())
            if totals[dimension]+exposure[dimension]+reserve>self.caps[dimension]:
                raise Refused('protected synthesis resources or downstream resources')

    def settle(self, key, actual):
        """Resource/generation settlement with the same conservative overrun rules."""
        with self.tx() as c:
            r=c.execute('SELECT * FROM shadow_attempts WHERE key=?',(key,)).fetchone()
            if not r: raise Refused('unknown reservation')
            if r['state']=='RECONCILED':
                if r['receipt']!=digest(actual): raise Refused('conflicting settlement')
                return 'RECONCILED'
            if r['state'] not in {'DISPATCHED','AMBIGUOUS'}: raise Refused('undispatched receipt')
            old=json.loads(r['reserved'])
            valid=set(actual)==set(self.dimensions) and all(type(v) is int and v>=0 for v in actual.values())
            over=not valid or any(actual[k]>old[k] for k in self.dimensions)
            # A late response stays auditable; ambiguity is never silently released.
            state='AMBIGUOUS' if over or r['state']=='AMBIGUOUS' else 'RECONCILED'
            held={k:max(actual.get(k,0),old[k]) for k in self.dimensions} if valid and state=='AMBIGUOUS' else (old if state=='AMBIGUOUS' else dict.fromkeys(self.dimensions,0))
            c.execute('UPDATE shadow_attempts SET state=?,actual=?,held=?,receipt=? WHERE key=?',
                (state,encoded(actual),encoded(held),digest(actual),key))
            return state

from .flexible_allocation import FlexibleMixin, ForecastMixin, FORECAST_VERSION

class FlexibleLedger(FlexibleMixin, IntegratedLedger):
    extra_tables = IntegratedLedger.extra_tables | frozenset({'flexible_work','flexible_events','flexible_records'})

class ForecastLedger(ForecastMixin, IntegratedLedger):
    extra_tables = FlexibleLedger.extra_tables

class CountedExecution:
    def __init__(self, runtime, project_id):
        validate(runtime.config)
        # Explicit offline capability at the actual transport boundary. No live client implements it.
        qa=getattr(runtime.dependencies,'counting_qa',False) is True and runtime.dependencies.offline_only is True
        if not qa:
            from .counted_transports import CountedProviderTransports
            if not isinstance(runtime.dependencies,CountedProviderTransports): raise Refused('authorized production transports required')
            runtime.dependencies.validate()
        self.rt,self.pid=runtime,project_id
        self.stage_context=threading.local()
        self.pending_payloads={}
        self.active_counts=set()
        self.p=runtime.config['prospective_execution']
        info=runtime.run_info(project_id)
        self.run_id=info['identity_hash']+':'+project_id
        self.deadline=info['deadline']
        self.original_deadline=info.get('original_deadline',self.deadline)
        caps=runtime.config['limits']
        dims=dict(serialized_bytes=self.p['aggregate_serialized_bytes'],input_tokens=caps['input_tokens'],
            output_tokens=caps['output_tokens'],microusd=caps['microusd'],requests=caps['requests']['SOL'],
            posts=caps['posts'],users=caps['users'],quota=caps['quota'],x_requests=caps['requests']['X'],youtube_requests=caps['requests']['YOUTUBE'])
        from .flexible_allocation import selected as flex_selected, RESEARCH
        self.flexible=flex_selected(runtime.config)
        # A recorded founder-approved final-work amendment may raise only these two
        # counters for this project; the run contract below stays byte-identical.
        amended=None
        if self.flexible:
            from .resource_amendment import effective_caps
            with runtime.repository.database.connect() as c:
                amended=effective_caps(c,project_id,runtime.config,info['identity_hash'])
        pools=dict(caps['calibration_pools_microusd'])
        if self.flexible:
            pools.update({pool:self.p['flexible_allocation']['research_microusd'] for pool in RESEARCH})
        cls=(ForecastLedger if self.p['flexible_allocation']['version']==FORECAST_VERSION else FlexibleLedger) if self.flexible else IntegratedLedger
        self.ledger=cls(Path(info['output_dir'])/'accounting-v1.shadow.sqlite3',dims,pools)
        self.ledger.synthesis_resources=self.p.get('protected_synthesis_resources')
        self.ledger.journey_resources=runtime.config.get('founder_journey',{}).get('protected_downstream_resources')
        if self.flexible:
            self.ledger.setup_flex(runtime.config)
            # The shadow contract keeps the original caps; the recorded amendment is
            # re-applied in memory on every construction, never persisted into it.
            if amended!=(dims['requests'],self.ledger.flex['maximum_count_attempts']):
                from types import MappingProxyType
                self.ledger.caps=MappingProxyType(dict(self.ledger.caps,requests=amended[0]))
                self.ledger.flex=dict(self.ledger.flex,maximum_count_attempts=amended[1])
            self.ledger.collection_context=threading.local()
            self.ledger.active_counts=self.active_counts
        with self.ledger.tx() as c:
            c.execute('CREATE TABLE IF NOT EXISTS counted_run (identity TEXT PRIMARY KEY, contract TEXT NOT NULL)')
            contract=encoded({'run':self.run_id,'candidate':self.p,'deadline':self.original_deadline})
            old=c.execute('SELECT * FROM counted_run').fetchone()
            if old and old['contract']!=contract: raise Refused('run/measurement contract changed')
            if not old:c.execute('INSERT INTO counted_run VALUES (?,?)',(self.run_id,contract))
            c.execute('CREATE TABLE IF NOT EXISTS counted_counts (key TEXT PRIMARY KEY,stage TEXT NOT NULL,state TEXT NOT NULL,identity TEXT NOT NULL,started REAL NOT NULL,receipt TEXT,error TEXT)')
            c.execute('CREATE TABLE IF NOT EXISTS counted_responses (key TEXT PRIMARY KEY,payload_hash TEXT NOT NULL,raw TEXT NOT NULL)')
        if not qa: runtime.dependencies.bind(self)

    def transport_scope(self):
        from contextlib import nullcontext
        scope=getattr(self.rt.dependencies,'scope',None)
        return scope(self) if scope else nullcontext()

    def check(self, timeout=0, connection=None):
        if not self.rt.ledger(self.pid)._owned: raise Refused('execution owner required')
        if self.rt.repository.is_cancel_requested(self.pid):
            if self.flexible:self.ledger.cancel_planning_work(connection)
            raise Refused('cancelled')
        project=self.rt.repository.project(self.pid)
        from .founder_journey import enabled as founder_mode, verify
        journey=founder_mode(self.rt.config)
        if journey:verify(self.rt,self.pid)
        downstream=getattr(self.stage_context,'stage','') in {'live_messaging_gap','live_hooks','live_marketing_brief'}
        # The verified support check is research work on completed findings. It runs only under
        # its own recorded amendment and window; it is never treated as downstream.
        support=getattr(self.stage_context,'stage','')=='finding_support_check'
        support_amendment=self.support_amendment() if support else None
        completed=project and project['status'] in {'COMPLETED','COMPLETED_PARTIAL'}
        enriching=bool(project and project['status']=='SYNTHESIZING' and support_amendment and support_amendment.get('source')=='RUN_CONFIG'
                       and (self.rt.repository.latest_synthesis(self.pid) or {}).get('status')=='COMPLETED')
        if support and not (journey and (completed or enriching) and support_amendment):
            raise Refused('support check requires completed research and its recorded amendment')
        if enriching:completed=True
        if not project or project['status'] in {'CANCELLED','FAILED'} or (completed and not (journey and (downstream or support))):
            raise Refused('terminal/cancelled project')
        if downstream and not completed:raise Refused('downstream requires completed research')
        deadline=support_amendment['window_end'] if support else self.deadline
        if journey and downstream:
            deadline=self.original_deadline+self.rt.config['founder_journey']['interactive_seconds']-self.rt.config['limits']['duration_seconds']
        if self.rt.clock()+timeout>=deadline: raise Refused('overall deadline')

    def mirror(self,key,kind,payload,raw,actual,measurement):
        """Prospective audit projection for existing evidence/provenance readers, never history."""
        attempt=digest({'run':self.run_id,'key':key})
        u=dict(posts=0,users=0,quota=0,input_tokens=0,output_tokens=0,**{})
        u.update(actual)
        exposure=dict(u,timeout=self.rt.config['limits']['request_timeout'])
        if measurement is not None:
            exposure.update(microusd=measurement.reserved_microusd,input_tokens=measurement.input_token_bound,output_tokens=measurement.output_token_max)
        with self.rt.repository.database.transaction() as c:
            c.execute('INSERT OR IGNORE INTO live_attempts(id,project_id,operation_key,kind,request_hash,exposure_json,status,response_json,usage_json,held_microusd,error,current_exposure_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                (attempt,self.pid,key,kind,digest(payload),encoded(exposure),'SUCCEEDED_RECONCILED',encoded(raw),encoded(u),u['microusd'],VERSION,encoded(u)))
            if not c.execute("SELECT 1 FROM live_attempt_events WHERE attempt_id=? AND state='RECEIVED'",(attempt,)).fetchone():
                from .database import utc_now
                c.execute("INSERT INTO live_attempt_events(attempt_id,state,created_at) VALUES (?,'RECEIVED',?)",(attempt,utc_now()))
        return attempt

    def pending_inventory(self):
        """Internal audit inventory; retrieval never increments screened counts."""
        if not self.flexible:return []
        with self.ledger.tx() as c:
            records=[dict(r) for r in c.execute('SELECT stage,record_id FROM flexible_records')]
        with self.rt.repository.database.connect() as c:
            rows=c.execute('SELECT row_json FROM screened_experiences WHERE project_id=?',(self.pid,)).fetchall()
        screened=set()
        for row in rows:
            evidence=json.loads(row['row_json'])
            record_id=(evidence.get('source_metadata') or {}).get('market_record_id')
            if record_id:
                stage='comment_analysis' if evidence['platform']=='YOUTUBE' else 'x_evidence_classification'
                screened.add((stage,str(record_id)))
        return [dict(r,status='SCREENED' if (r['stage'],r['record_id']) in screened else 'RETRIEVED_NOT_SCREENED')
                for r in records if r['stage']!='source_relevance']

    def pool(self, stage, source):
        if stage=='company_understanding':return 'company_understanding'
        if stage in {'live_messaging_gap','live_hooks','live_marketing_brief'}:return stage
        if stage=='live_findings':return 'synthesis'
        if stage=='shared_interpretation':return 'shared_planning'
        if stage=='semantic_search_planning':return 'youtube_planning'
        if stage in {'source_relevance','comment_analysis'}:return 'youtube_classification'
        if stage=='x_evidence_classification':return 'x_classification'
        if stage=='finding_support_check' and self.support_amendment():return 'synthesis'
        raise Refused('no approved protected pool for stage')

    def support_amendment(self):
        """Support-check allowance: a recorded amendment, or the run's own support_check config."""
        from .support_check import allowance
        limits=allowance(self.rt,self.rt.repository,self.pid)
        return dict(limits,request_byte_ceiling=limits['request_byte_ceiling'],window_end=limits['window_end']) if limits else None

    def preflight_minimum_generation(self, stage, source, payload):
        """Refuse before COUNT when even output-only reservation cannot fit.

        Exact input exposure still comes only from the bound COUNT receipt. This
        check is deliberately limited to a necessary lower bound; it neither
        estimates input nor relaxes the later atomic admission.
        """
        pool = self.pool(stage, source)
        key = 'gen:'+stage+':'+digest(payload)
        floor = dict.fromkeys(self.ledger.dimensions, 0)
        floor.update(output_tokens=integer(payload['max_output_tokens']),
                     microusd=reserve_price(0, payload['max_output_tokens']), requests=1)
        if self.flexible and self.p['flexible_allocation']['version']==FORECAST_VERSION:
            floor['serialized_bytes']=len(encoded(payload).encode())
            floor['input_tokens']=1
            floor['microusd']=reserve_price(1,payload['max_output_tokens'])
        if stage=='company_understanding':
            floor['microusd']+=self.rt.config['company_understanding']['tool_microusd_per_call']
        with self.ledger.tx() as c:
            cached = c.execute(
                "SELECT state FROM shadow_attempts WHERE key=?", (key,)
            ).fetchone()
            if cached and cached['state'] == 'RECONCILED':
                return
            if self.ledger.totals(c, pool)['microusd'] + floor['microusd'] > self.ledger.pools[pool]:
                raise BoundedCapacityExhausted('protected pool')
            totals = self.ledger.totals(c)
            if any(totals[dimension] + floor[dimension] > self.ledger.caps[dimension]
                   for dimension in self.ledger.dimensions):
                raise BoundedCapacityExhausted('aggregate limit')
            try:
                self.ledger.reserve_guard(c, key if self.flexible else 'pre-count:'+key, pool, floor)
            except Refused as exc:
                raise BoundedCapacityExhausted(str(exc)) from exc

    def count(self, stage, payload, eligible_hash):
        countable={'model','instructions','input','reasoning','text','tools'}
        if set(payload)-countable-{'include','store','max_output_tokens'}:raise Refused('unsupported projection')
        # `include` is a generation response-shape option. The provider's
        # input-token endpoint rejects it, so omit it only from the count body.
        # The full generation payload remains independently hash-bound.
        projection={k:v for k,v in payload.items() if k in countable}
        projection_version=(PROJECTION_WITH_GENERATION_INCLUDE
                            if 'include' in payload else PROJECTION)
        identity=dict(generation_sha256=digest(payload),count_projection_sha256=digest(projection),
            model=payload['model'],projection_version=projection_version,measurement_version=MEASUREMENT,
            pricing_version=PRICING,codec_version=CODEC,eligible_rows_sha256=eligible_hash,
            run_id=self.run_id,serialized_bytes=len(encoded(projection).encode()),
            count_liability=(self.p.get('count_liability') or 'OFFLINE_QA_ONLY_NO_PROVIDER_DISPATCH_NOT_A_PRICE'))
        key=digest(identity)
        with self.ledger.tx() as c:
            self.check(45,connection=c)
            old=c.execute('SELECT * FROM counted_counts WHERE key=?',(key,)).fetchone()
            if old:
                if old['state']!='COUNTED':raise Refused('count consumed; no restart resend')
                return provider_count_evidence(payload,projection,json.loads(old['receipt']))
            if c.execute("SELECT 1 FROM shadow_attempts WHERE state='AMBIGUOUS'").fetchone():
                raise Refused('unresolved generation/resource exposure blocks counting')
            unresolved=c.execute("SELECT key,state FROM counted_counts WHERE state NOT IN ('COUNTED','REJECTED')").fetchall()
            if any(r['state']!='DISPATCHED' or r['key'] not in self.active_counts for r in unresolved):
                raise Refused('unresolved count blocks run')
            n=c.execute('SELECT COUNT(*) FROM counted_counts').fetchone()[0]
            per=c.execute('SELECT COUNT(*) FROM counted_counts WHERE stage=?',(stage,)).fetchone()[0]
            if self.flexible:
                from .flexible_allocation import FINAL
                # The support check has no share in the immutable contract; its recorded amendment
                # supplies its slots, and the global count capacity below still applies.
                if stage not in self.p['count_stage_shares'] and not (stage=='finding_support_check' and self.support_amendment()):
                    raise Refused('unknown counting stage')
                from .owner_policy import product
                if stage in FINAL and (not product(self.rt.config) or stage=='live_findings') and per>=self.p['count_stage_shares'][stage]:raise BoundedCapacityExhausted('final count slots')
                work_key='gen:'+stage+':'+digest(payload)
                try:self.ledger.count_capacity(c,stage,work_key)
                except Refused as exc:raise BoundedCapacityExhausted(str(exc)) from exc
                c.execute('UPDATE flexible_work SET count_slots=0 WHERE key=?',(work_key,))
            elif stage not in self.p['count_stage_shares'] or per>=self.p['count_stage_shares'][stage] or n>=sum(self.p['count_stage_shares'].values()):
                raise BoundedCapacityExhausted('count stage/global slots')
            # Non-synthesis shares sum to <=399, reserving final synthesis regardless of ordering.
            generated=c.execute('SELECT COUNT(*) FROM shadow_attempts WHERE key LIKE ?',('gen:'+stage+':%',)).fetchone()[0]
            if not self.flexible and generated>=self.p['count_stage_shares'][stage]:raise BoundedCapacityExhausted('generation stage slots')
            c.execute('INSERT INTO counted_counts VALUES (?,?,?,?,?,?,?)',(key,stage,'DISPATCHED',encoded(identity),self.rt.clock(),None,None))
            self.active_counts.add(key)
        started=time.monotonic()
        try:
            self.check()
            # Fake boundary obeys timeout; no SDK, network or redirect implementation here.
            with self.transport_scope():
                receipt=self.rt.dependencies.count(projection,identity,timeout=45)
            frozen_receipt=json.loads(encoded(receipt))
            if frozen_receipt.get('identity')!=identity:raise Refused('foreign run/receipt identity')
            evidence=provider_count_evidence(payload,projection,frozen_receipt)
            if time.monotonic()-started>45:raise Refused('count timeout')
            with self.ledger.tx() as c:
                c.execute("UPDATE counted_counts SET state='COUNTED',receipt=? WHERE key=?",(encoded(frozen_receipt),key))
            self.check()
            return evidence
        except BaseException as exc:
            with self.ledger.tx() as c:
                c.execute("UPDATE counted_counts SET state='AMBIGUOUS',receipt=COALESCE(receipt,?),error=? WHERE key=?",
                    (encoded(locals().get('receipt')),type(exc).__name__,key))
            raise
        finally:
            self.active_counts.discard(key)

    def failure_detail(self):
        """Return allowlisted detail for the latest failed count, without mutation."""
        with self.ledger.tx() as c:
            row=c.execute("SELECT * FROM counted_counts WHERE state NOT IN ('COUNTED','REJECTED') ORDER BY started DESC LIMIT 1").fetchone()
        if not row:return getattr(self,'last_failure',None)
        receipt=json.loads(row['receipt'] or '{}')
        error=(receipt.get('response_json') or {}).get('error') or {}
        detail={'stage':row['stage'],'count_state':row['state'],
                'http_status':receipt.get('http_status'),'outcome':receipt.get('outcome'),
                'provider_request_id':receipt.get('provider_request_id'),
                'error_code':str(error.get('code',''))[:100],
                'error_parameter':str(error.get('param',''))[:100]}
        if (row['stage']=='company_understanding' and row['state']=='AMBIGUOUS'
                and receipt.get('outcome')=='FAILED' and receipt.get('http_status')==400
                and error.get('code')=='unknown_parameter' and error.get('param')=='include'):
            detail.update(
                recovery_kind='DEFINITIVE_COUNT_REQUEST_REJECTION',
                recovery_ready=True,
                message=('Company understanding could not start because its token-count request '
                         'included a generation-only response option that the count endpoint rejected.'),
            )
        else:
            detail.update(recovery_kind='NONE',recovery_ready=False,
                          message='Research stopped during provider request preparation.')
        return detail

    def company_replay_available(self):
        with self.ledger.tx() as c:
            rows=c.execute("SELECT a.*,r.payload_hash,r.raw FROM shadow_attempts a JOIN counted_responses r USING(key) WHERE a.scope='company_understanding' AND a.state='AMBIGUOUS'").fetchall()
            if len(rows)!=1:raise Refused('one saved company response required')
            row=rows[0]
            if row['key']!='gen:company_understanding:'+row['payload_hash'] or json.loads(row['raw']).get('status')!='completed':raise Refused('company replay identity/completeness')
            if c.execute("SELECT 1 FROM shadow_attempts WHERE state IN ('AMBIGUOUS','DISPATCHED','RESERVED') AND key!=?",(row['key'],)).fetchone():raise Refused('other unresolved exposure')
        return {'stage':'company_understanding','recovery_kind':'COMPANY_USAGE_REPLAY','response_hash':digest(json.loads(row['raw'])),'no_resend':True}

    def reconcile_definitive_count_rejection(self):
        """Consume one definitive rejected COUNT attempt; never resend or erase it."""
        with self.ledger.tx() as c:
            rows=c.execute("SELECT * FROM counted_counts WHERE state NOT IN ('COUNTED')").fetchall()
            if len(rows)!=1:raise Refused('one definitive count rejection required')
            row=rows[0];receipt=json.loads(row['receipt'] or '{}')
            if row['state'] not in {'AMBIGUOUS','REJECTED'} or (
                    row['state']=='REJECTED' and row['error']!='DEFINITIVE_HTTP_400_UNKNOWN_PARAMETER_INCLUDE'):
                raise Refused('count rejection is not safely reconciled')
            error=(receipt.get('response_json') or {}).get('error') or {}
            if not (row['stage']=='company_understanding' and receipt.get('outcome')=='FAILED'
                    and receipt.get('http_status')==400 and error.get('code')=='unknown_parameter'
                    and error.get('param')=='include' and receipt.get('provider_request_id')):
                raise Refused('count outcome is not a definitive supported rejection')
            if c.execute('SELECT 1 FROM shadow_attempts LIMIT 1').fetchone():
                raise Refused('priced generation/resource exposure exists')
            c.execute("UPDATE counted_counts SET state='REJECTED',error=? WHERE key=?",
                      ('DEFINITIVE_HTTP_400_UNKNOWN_PARAMETER_INCLUDE',row['key']))
        return {'stage':'company_understanding','count_key':row['key'],
                'provider_request_id':receipt['provider_request_id'],
                'http_status':400,'count_charge':'UNKNOWN','attempt_consumed':True}

    def execute(self, request, payload, source, validate_output):
        self.stage_context.stage=request.stage
        try:return self._execute(request,payload,source,validate_output)
        except Exception as exc:
            import traceback
            self.last_failure={'stage':request.stage,'error_type':type(exc).__name__,
                'effective_research_deadline':self.deadline,'original_research_deadline':self.original_deadline,
                'checked_at':self.rt.clock(),
                'exception_site':[{'file':Path(f.filename).name,'line':f.lineno,'function':f.name} for f in traceback.extract_tb(exc.__traceback__)[-5:]]}
            if str(exc) in {'overall deadline','usage ambiguous/overrun','generation/resource consumed; no resend','idempotency mismatch','unresolved exposure'}:
                self.last_failure['local_failure_code']=str(exc)
            raise
        finally:self.stage_context.stage=''

    def _execute(self, request, payload, source, validate_output):
        self.check(self.rt.config['limits'].get('sol_request_timeout',300))
        frozen=encoded(payload);p=json.loads(frozen)
        stage=request.stage
        if self.flexible and stage=='live_findings':
            with self.rt.repository.database.connect() as c:
                jobs=c.execute('SELECT id,platform,status FROM source_jobs WHERE project_id=?',(self.pid,)).fetchall()
            # A FAILED source is closed: it can dispatch nothing further. The coordinator
            # admits partial-source synthesis only when no paid outcome is uncertain.
            if any(j['status'] not in {'COMPLETED','EXHAUSTED_PARTIAL','FAILED'} for j in jobs):raise Refused('sources not closed for final work release')
            for job in jobs:
                self.ledger.release_closed_source('comment_analysis' if job['platform']=='YOUTUBE' else 'x_evidence_classification',job['id'],job['status'])
                if job['platform']=='YOUTUBE':self.ledger.release_closed_source('source_relevance',job['id'],job['status'])
        byte_limit=self.p['synthesis_guarded_bytes'] if stage=='live_findings' else self.rt.config['limits'].get('stage_input_ceilings',{}).get(stage,20000)
        if stage=='finding_support_check':
            amendment=self.support_amendment()
            if not amendment:raise Refused('support check requires its recorded amendment')
            byte_limit=amendment['request_byte_ceiling']
        if len(frozen.encode())+4096>byte_limit:raise Refused('independent byte guard')
        rows=None
        if stage=='live_findings':
            from audience_intelligence.qualification import unpack_corpus
            from .live_integration import compact_synthesis_corpus
            from audience_intelligence.qualification import version_for, VERSION_V4
            rows=compact_synthesis_corpus(
                self.rt.repository.primary_corpus(self.pid),
                preserve_market_uncertainty=version_for(self.rt.config) == VERSION_V4)[0]
            if unpack_corpus(json.loads(p['input'])['corpus'][0]['evidence_table'])!=rows:
                raise Refused('not complete eligible combined corpus')
        if self.flexible:
            try:self.ledger.prepare_work('gen:'+stage+':'+digest(p),stage,len(request.items),digest(p))
            except Refused as exc:raise BoundedCapacityExhausted(str(exc)) from exc
        self.preflight_minimum_generation(stage, source, p)
        evidence=self.count(stage,p,digest(rows) if rows is not None else digest(request.items))
        m=measure(p,evidence)
        limits=dict(byte_limit=byte_limit,token_limit=self.p['input_tokens'],output_limit=p['max_output_tokens'])
        if rows is not None:complete_synthesis(p,rows,evidence,limits)
        exposure=admission(m,**limits)
        tool_fee=(self.rt.config['company_understanding']['tool_microusd_per_call']
                  if stage=='company_understanding' else 0)
        if stage=='company_understanding':
            # COUNT covers submitted input, not later web-search results.
            exposure['input_tokens']=self.p['input_tokens']
            exposure['microusd']=reserve_price(self.p['input_tokens'],p['max_output_tokens'])
        exposure['microusd']+=tool_fee
        exposure.update(posts=0,users=0,quota=0,x_requests=0,youtube_requests=0)
        self.check(self.rt.config['limits'].get('sol_request_timeout',300))
        key='gen:'+stage+':'+digest(p)
        return self.dispatch(key,p,exposure,self.pool(stage,source),
            lambda body:self.rt.dependencies.sol(body),
            lambda raw:dict(self.provider_usage(raw),microusd=self.provider_usage(raw)['microusd']+self.company_tool_fee(raw,tool_fee),
                serialized_bytes=m.serialized_bytes,requests=1,
                posts=0,users=0,quota=0,x_requests=0,youtube_requests=0),validate_output),key,m

    @staticmethod
    def company_tool_fee(raw,unit_fee):
        return unit_fee*sum(item.get('type')=='web_search_call' for item in raw.get('output',[]))

    @staticmethod
    def provider_usage(raw):
        from .counted_transports import mapped_usage
        return mapped_usage(raw)

    def active_key_for(self,payload,prefix):
        matches=[k for k,v in self.pending_payloads.items() if k.startswith(prefix) and v==digest(payload)]
        if len(matches)!=1:raise Refused('no unique bound dispatch')
        return matches[0]

    def dispatch(self,key,payload,exposure,pool,send,usage,validate_output):
        frozen=encoded(payload)
        self.check()
        with self.ledger.tx() as c:
            cached=c.execute('SELECT * FROM counted_responses WHERE key=?',(key,)).fetchone()
            state=c.execute('SELECT state FROM shadow_attempts WHERE key=?',(key,)).fetchone()
            if cached and state and state[0]=='RECONCILED':
                if cached['payload_hash']!=digest(payload):raise Refused('replay payload changed')
                return json.loads(cached['raw'])
        if cached and state and state[0]=='AMBIGUOUS' and pool=='company_understanding':
            if cached['payload_hash']!=digest(payload):raise Refused('replay payload changed')
            raw=json.loads(cached['raw'])
            if raw.get('status')!='completed':raise Refused('incomplete company response')
            validate_output(raw)
            actual=usage(raw)
            # Release only a complete, hash-bound, schema/source-validated response.
            # Retain the original reservation and prior overrun in the audit event.
            with self.ledger.tx() as c:
                old=c.execute('SELECT * FROM shadow_attempts WHERE key=?',(key,)).fetchone()
                if old['state']!='AMBIGUOUS':raise Refused('company reconciliation state changed')
                prior_actual=json.loads(old['actual'] or '{}')
                legacy_actual=dict(actual,microusd=actual['microusd']-self.company_tool_fee(raw,self.rt.config['company_understanding']['tool_microusd_per_call'])+self.rt.config['company_understanding']['tool_microusd_per_call'])
                if old['receipt']!=digest(prior_actual) or prior_actual not in (actual,legacy_actual):raise Refused('saved company usage receipt mismatch')
                if c.execute("SELECT 1 FROM shadow_attempts WHERE state='AMBIGUOUS' AND key!=?",(key,)).fetchone():raise Refused('other unresolved exposure')
                if set(actual)!=set(self.ledger.dimensions) or any(type(v) is not int or v<0 for v in actual.values()):raise Refused('invalid company usage')
                c.execute("UPDATE shadow_attempts SET state='RECONCILED',actual=?,held=?,receipt=? WHERE key=?",(encoded(actual),encoded(dict.fromkeys(self.ledger.dimensions,0)),digest(actual),key))
                totals=self.ledger.totals(c)
                if any(totals[k]>self.ledger.caps[k] for k in totals) or self.ledger.totals(c,pool)['microusd']>self.ledger.pools[pool]:raise Refused('company reconciliation capacity')
                self.ledger.reserve_guard(c,key,pool,dict.fromkeys(self.ledger.dimensions,0))
                self.ledger.event(c,'KNOWN_COMPANY_USAGE_RECONCILED',key,{'prior':dict(old),'actual':actual,'payload_hash':digest(payload),'response_hash':digest(raw)})
            return raw
        try:
            state=self.ledger.reserve_exposure(key,pool,exposure,digest({'run':self.run_id,'payload':payload,'exposure':exposure,'pool':pool}))
        except Refused as exc:
            if str(exc).startswith('flexible ') or str(exc) in {'aggregate limit','protected pool','protected research ceiling',
                    'protected synthesis resources or downstream resources'}:
                raise BoundedCapacityExhausted(str(exc)) from exc
            raise
        if state!='RESERVED':raise Refused('generation/resource consumed; no resend')
        try:
            self.check()
            self.ledger.dispatch_marker(key)
            self.pending_payloads[key]=digest(payload)
            try:
                with self.transport_scope():raw=send(json.loads(frozen))
            finally:self.pending_payloads.pop(key,None)
            with self.ledger.tx() as c:
                c.execute('INSERT INTO counted_responses VALUES (?,?,?)',(key,digest(payload),encoded(raw)))
            actual=usage(raw)
            if self.ledger.settle(key,actual)!='RECONCILED':raise Refused('usage ambiguous/overrun')
            validate_output(raw)
            self.check()
            return raw
        except BaseException:
            self.ledger.cancel(key)
            with self.ledger.tx() as c:
                # Even invalid output with known usage must stop further generation.
                c.execute("UPDATE shadow_attempts SET state='AMBIGUOUS',held=COALESCE(actual,held) WHERE key=? AND state='RECONCILED'",(key,))
            raise
