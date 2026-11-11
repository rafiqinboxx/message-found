"""Prospective planning holds, distinct from provider spend. No transport or authority.

All work transfers run in the same BEGIN IMMEDIATE transaction as admission.
Unknown text uses the existing maximum admissible input, not a byte/token guess.
"""
import json
from .accounting_shadow import Refused, encoded, integer, reserve_price

VERSION = 'flexible-research-v1'
FORECAST_VERSION = 'flexible-research-v2'
RESEARCH = frozenset({'shared_planning','youtube_planning','youtube_classification',
                     'x_classification','x_retrieval','youtube_retrieval'})
CLASSIFICATION = {'source_relevance':'youtube_classification','comment_analysis':'youtube_classification',
                  'x_evidence_classification':'x_classification'}
FINAL = {'live_findings':'synthesis','live_messaging_gap':'live_messaging_gap',
         'live_hooks':'live_hooks','live_marketing_brief':'live_marketing_brief'}


def selected(config):
    return config.get('prospective_execution',{}).get('flexible_allocation',{}).get('enabled') is True


def validate(config):
    p=config['prospective_execution']; f=p.get('flexible_allocation')
    if f is None:return
    if f.get('version') not in {VERSION,FORECAST_VERSION} or type(f.get('enabled')) is not bool:
        raise Refused('unsupported flexible allocation contract')
    if set(f)!={'version','enabled','research_microusd','maximum_count_attempts','pending_input_tokens'}:
        raise Refused('unknown flexible allocation setting')
    for k in ('research_microusd','maximum_count_attempts','pending_input_tokens'):integer(f[k])
    if not 0<f['research_microusd']<=config['limits']['microusd']:
        raise Refused('invalid shared research ceiling')
    if f['maximum_count_attempts']!=sum(p['count_stage_shares'].values()):
        raise Refused('flexibility cannot increase count authorization')
    if f['pending_input_tokens']!=p['input_tokens']:
        raise Refused('pending input must cover maximum admissible request')
    # No unsupported completion budget: existing explicit final envelopes required.
    if not p.get('protected_synthesis_resources'):
        raise Refused('explicit synthesis completion reserve required')
    if not config.get('founder_journey',{}).get('protected_downstream_resources'):
        raise Refused('explicit downstream completion reserves required')


class FlexibleMixin:
    """Composed with IntegratedLedger only for new explicitly selected contracts."""
    def setup_flex(self,config):
        self.flex=config['prospective_execution']['flexible_allocation']
        self.flex_config=config
        self.research_scopes=RESEARCH | ({'company_understanding'} if config.get('company_understanding') else set())
        with self.tx() as c:
            c.execute('CREATE TABLE IF NOT EXISTS flexible_work (key TEXT PRIMARY KEY, stage TEXT NOT NULL, units INTEGER NOT NULL, exposure TEXT NOT NULL, count_slots INTEGER NOT NULL, identity TEXT NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS flexible_records (stage TEXT NOT NULL, record_id TEXT NOT NULL, PRIMARY KEY(stage,record_id))')
            c.execute('CREATE TABLE IF NOT EXISTS flexible_events (sequence INTEGER PRIMARY KEY, action TEXT NOT NULL, key TEXT NOT NULL, detail TEXT NOT NULL)')

    def envelope(self,stage,units=1):
        cfg=self.flex_config
        output=cfg['limits']['stage_output_ceilings'].get(stage,cfg['limits']['max_output_tokens'])
        byte_limit=cfg['limits']['stage_input_ceilings'].get(stage,cfg['limits']['max_input_tokens'])
        if stage=='live_findings':byte_limit=cfg['prospective_execution']['synthesis_guarded_bytes']
        result=dict.fromkeys(self.dimensions,0)
        result.update(input_tokens=self.flex['pending_input_tokens'],output_tokens=output,
                      microusd=reserve_price(self.flex['pending_input_tokens'],output),
                      serialized_bytes=byte_limit-4096,requests=1)
        if stage=='company_understanding':
            result['microusd']+=cfg['company_understanding']['tool_microusd_per_call']
        return {k:v*units for k,v in result.items()}

    def work(self,c,exclude=None):
        rows=c.execute('SELECT * FROM flexible_work').fetchall()
        return [r for r in rows if r['key']!=exclude]

    def event(self,c,action,key,detail):
        c.execute('INSERT INTO flexible_events(action,key,detail) VALUES (?,?,?)',(action,key,encoded(detail)))

    def completion(self,c,scope):
        protected={**self.journey_resources,'synthesis':self.synthesis_resources}
        remaining={}
        for pool,resources in protected.items():
            if pool==scope:continue
            if c.execute("SELECT 1 FROM shadow_attempts WHERE scope=? AND state!='CANCELLED'",(pool,)).fetchone():continue
            # A pending request replaces, rather than duplicates, its final reserve.
            stage=next(s for s,p in FINAL.items() if p==pool)
            if c.execute('SELECT 1 FROM flexible_work WHERE stage=?',(stage,)).fetchone():continue
            from .owner_policy import product
            money=reserve_price(resources['input_tokens'],resources['output_tokens']) if product(self.flex_config) else self.pools[pool]
            remaining[pool]={**resources,'microusd':money}
        return remaining

    def check_capacity(self,c,key,scope,exposure):
        totals=self.totals(c)
        pending=self.work(c,key)
        reserves=list(self.completion(c,scope).values())+[json.loads(r['exposure']) for r in pending]
        for dimension in self.dimensions:
            if totals[dimension]+exposure[dimension]+sum(r.get(dimension,0) for r in reserves)>self.caps[dimension]:
                raise Refused('flexible global/completion capacity')
        research=sum(self.totals(c,p)['microusd'] for p in self.research_scopes)
        research+=sum(json.loads(r['exposure'])['microusd'] for r in pending if r['stage'] not in FINAL)
        if scope in RESEARCH:research+=exposure['microusd']
        # Synthesis is research too, and its untouched money must remain available.
        research+=self.totals(c,'synthesis')['microusd']
        research+=sum(json.loads(r['exposure'])['microusd'] for r in pending if r['stage']=='live_findings')
        research+=self.completion(c,scope).get('synthesis',{}).get('microusd',0)
        if scope=='synthesis':research+=exposure['microusd']
        if research>self.flex['research_microusd']:raise Refused('flexible research capacity')
        from .owner_policy import product
        if self.flex_config.get('company_understanding') and not product(self.flex_config):
            existing=sum(self.totals(c,p)['microusd'] for p in RESEARCH | {'synthesis'})
            existing+=sum(json.loads(r['exposure'])['microusd'] for r in pending
                          if (r['stage'] not in FINAL and r['stage']!='company_understanding')
                          or r['stage']=='live_findings')
            if scope in RESEARCH | {'synthesis'}:existing+=exposure['microusd']
            existing+=self.completion(c,scope).get('synthesis',{}).get('microusd',0)
            ceiling=self.flex['research_microusd']-self.flex_config['company_understanding']['protected_microusd']
            if existing>ceiling:raise Refused('existing research capacity preserved')

    def count_capacity(self,c,stage,own_key=None,extra=1):
        n=c.execute('SELECT COUNT(*) FROM counted_counts').fetchone()[0]
        pending=sum(r['count_slots'] for r in self.work(c,own_key))
        final=sum(1 for s in FINAL if s!=stage and not c.execute('SELECT 1 FROM counted_counts WHERE stage=?',(s,)).fetchone()
                  and not c.execute('SELECT 1 FROM flexible_work WHERE stage=?',(s,)).fetchone())
        if n+pending+final+extra>self.flex['maximum_count_attempts']:
            raise Refused('flexible count/completion capacity')

    def prepare_work(self,key,stage,item_count,payload_hash):
        """Convert pending record units into one exact-payload planning hold before COUNT."""
        with self.tx() as c:
            old=c.execute('SELECT * FROM flexible_work WHERE key=?',(key,)).fetchone()
            if old:
                if old['identity']!=payload_hash:raise Refused('work identity changed')
                return
            if c.execute('SELECT 1 FROM shadow_attempts WHERE key=?',(key,)).fetchone():return
            if c.execute("SELECT 1 FROM shadow_attempts WHERE state='AMBIGUOUS'").fetchone():raise Refused('unresolved exposure')
            if stage in CLASSIFICATION:
                available=c.execute("SELECT * FROM flexible_work WHERE stage=? AND key LIKE 'collection:%' ORDER BY key",(stage,)).fetchall()
                remaining=item_count
                for row in available:
                    used=min(remaining,row['units']);remaining-=used
                    left=row['units']-used
                    if left:c.execute('UPDATE flexible_work SET units=?,exposure=?,count_slots=? WHERE key=?',
                                      (left,encoded(self.envelope(stage,left)),left,row['key']))
                    else:c.execute('DELETE FROM flexible_work WHERE key=?',(row['key'],))
                    if not remaining:break
                # Saved/offline batches can be registered without a new collection;
                # their full exposure still must fit before COUNT.
            exposure=self.envelope(stage)
            scope=CLASSIFICATION.get(stage,FINAL.get(stage,{'company_understanding':'company_understanding','shared_interpretation':'shared_planning','semantic_search_planning':'youtube_planning','source_relevance':'youtube_classification'}.get(stage)))
            if scope is None:raise Refused('unknown work stage')
            self.check_capacity(c,key,scope,exposure)
            self.count_capacity(c,stage,key)
            c.execute('INSERT INTO flexible_work VALUES (?,?,?,?,?,?)',(key,stage,1,encoded(exposure),1,payload_hash))
            self.event(c,'PREPARE',key,{'stage':stage,'items':item_count,'exposure':exposure})

    def reserve_guard(self,c,key,scope,exposure):
        # A collection reservation and all possible resulting classification work
        # enter the same transaction. A denied request rolls both back.
        pending=getattr(self,'collection_context',None)
        proposed=getattr(pending,'work',None) if pending else None
        if proposed:
            stage,units=proposed
            if stage=='source_relevance':
                # Only the configured bounded metadata candidate set is assessed.
                outstanding=sum(r['units'] for r in self.work(c) if r['stage']==stage)
                units=min(units,max(0,self.flex_config['youtube']['metadata_candidate_ceiling']-outstanding))
            work_key='collection:'+key
            if not c.execute('SELECT 1 FROM flexible_work WHERE key=?',(work_key,)).fetchone():
                integer(units)
                c.execute('INSERT INTO flexible_work VALUES (?,?,?,?,?,?)',
                          (work_key,stage,units,encoded(self.envelope(stage,units)),units,key))
                self.event(c,'COLLECT_HOLD',work_key,{'units':units,'stage':stage})
            self.count_capacity(c,stage,extra=0)
        self.check_capacity(c,key,scope,exposure)

    def reservation_created(self,c,key):
        # Exact generation exposure now occupies the real attempt; no double hold.
        if c.execute('SELECT 1 FROM flexible_work WHERE key=?',(key,)).fetchone():
            c.execute('DELETE FROM flexible_work WHERE key=?',(key,))
            self.event(c,'TRANSFER_TO_ATTEMPT',key,{})

    def cancel(self,key):
        state=super().cancel(key)
        if state=='CANCELLED':
            with self.tx() as c:
                c.execute('DELETE FROM flexible_work WHERE key=?',('collection:'+key,))
                self.event(c,'CANCEL_BEFORE_DISPATCH',key,{})
        return state

    def collection_received(self,key,returned,record_ids=None):
        with self.tx() as c:
            attempt=c.execute('SELECT state FROM shadow_attempts WHERE key=?',(key,)).fetchone()
            if not attempt or attempt['state']!='RECONCILED':raise Refused('collection not reconciled')
            if c.execute("SELECT 1 FROM flexible_events WHERE action='COLLECTION_RECONCILED' AND key=?",(key,)).fetchone():return
            row=c.execute('SELECT * FROM flexible_work WHERE key=?',('collection:'+key,)).fetchone()
            if not row:return
            if record_ids is not None:
                if len(record_ids)!=returned or any(not isinstance(x,str) or not x for x in record_ids):raise Refused('missing collected record identity')
                fresh=0
                for record_id in set(record_ids):
                    fresh+=c.execute('INSERT OR IGNORE INTO flexible_records VALUES (?,?)',(row['stage'],record_id)).rowcount
                returned=fresh
            if row['stage']=='source_relevance':returned=min(returned,row['units'])
            if returned>row['units']:raise Refused('collection exceeds work reservation')
            c.execute('UPDATE flexible_work SET units=?,exposure=?,count_slots=? WHERE key=?',
                      (returned,encoded(self.envelope(row['stage'],returned)),returned,row['key']))
            self.event(c,'COLLECTION_RECONCILED',key,{'returned':returned})

    def release_closed_source(self,stage,source_job_id,status):
        if status not in {'COMPLETED','EXHAUSTED_PARTIAL','CANCELLED','FAILED'}:return
        with self.tx() as c:
            if c.execute("SELECT 1 FROM shadow_attempts WHERE state IN ('RESERVED','DISPATCHED','AMBIGUOUS')").fetchone():return
            rows=c.execute("SELECT key FROM flexible_work WHERE stage=? AND key LIKE 'collection:%'",(stage,)).fetchall()
            for row in rows:
                c.execute('DELETE FROM flexible_work WHERE key=?',(row['key'],))
                self.event(c,'SOURCE_CLOSED_UNUSED_WORK',row['key'],{'job_id':source_job_id,'status':status})

    def cancel_planning_work(self,connection=None):
        # Called only after authoritative application cancellation. These are future
        # work allowances, never provider-attempt holds or COUNT billing receipts.
        from contextlib import nullcontext
        with (nullcontext(connection) if connection is not None else self.tx()) as c:
            for row in self.work(c):self.event(c,'APPLICATION_CANCELLED_WORK',row['key'],{})
            c.execute('DELETE FROM flexible_work')


class ForecastMixin(FlexibleMixin):
    """V2: undispatched work is a forecast, not reserved provider liability."""
    def completion(self,c,scope):
        protected={**self.journey_resources,'synthesis':self.synthesis_resources}
        from .owner_policy import product
        return {pool:{**resources,'microusd':reserve_price(resources['input_tokens'],resources['output_tokens']) if product(self.flex_config) else self.pools[pool]} for pool,resources in protected.items()
                if pool!=scope and not c.execute("SELECT 1 FROM shadow_attempts WHERE scope=? AND state!='CANCELLED'",(pool,)).fetchone()}

    def check_capacity(self,c,key,scope,exposure):
        totals=self.totals(c)
        reserves=self.completion(c,scope)
        for dimension in self.dimensions:
            if totals[dimension]+exposure[dimension]+sum(r.get(dimension,0) for r in reserves.values())>self.caps[dimension]:
                raise Refused('flexible global/completion capacity')
        research=sum(self.totals(c,p)['microusd'] for p in self.research_scopes | {'synthesis'})
        if scope in self.research_scopes | {'synthesis'}:research+=exposure['microusd']
        research+=reserves.get('synthesis',{}).get('microusd',0)
        if research>self.flex['research_microusd']:raise Refused('flexible research capacity')
        from .owner_policy import product
        if self.flex_config.get('company_understanding') and not product(self.flex_config):
            existing=sum(self.totals(c,p)['microusd'] for p in RESEARCH | {'synthesis'})
            if scope in RESEARCH | {'synthesis'}:existing+=exposure['microusd']
            existing+=reserves.get('synthesis',{}).get('microusd',0)
            ceiling=self.flex['research_microusd']-self.flex_config['company_understanding']['protected_microusd']
            if existing>ceiling:raise Refused('existing research capacity preserved')

    def count_capacity(self,c,stage,own_key=None,extra=1):
        used=c.execute('SELECT COUNT(*) FROM counted_counts').fetchone()[0]
        final=sum(1 for s in FINAL if s!=stage and not c.execute('SELECT 1 FROM counted_counts WHERE stage=?',(s,)).fetchone())
        if used+final+extra>self.flex['maximum_count_attempts']:
            raise Refused('flexible count/completion capacity')

    def prepare_work(self,key,stage,item_count,payload_hash):
        with self.tx() as c:
            old=c.execute('SELECT * FROM flexible_work WHERE key=?',(key,)).fetchone()
            if old:
                if old['identity']!=payload_hash:raise Refused('work identity changed')
                return
            if c.execute('SELECT 1 FROM shadow_attempts WHERE key=?',(key,)).fetchone():return
            if c.execute("SELECT 1 FROM shadow_attempts WHERE state='AMBIGUOUS'").fetchone():raise Refused('unresolved exposure')
            scope=CLASSIFICATION.get(stage,FINAL.get(stage,{'company_understanding':'company_understanding','shared_interpretation':'shared_planning','semantic_search_planning':'youtube_planning','finding_support_check':'synthesis'}.get(stage)))
            if scope is None:raise Refused('unknown work stage')
            forecast=self.envelope(stage)
            floor=dict.fromkeys(self.dimensions,0)
            floor.update(output_tokens=forecast['output_tokens'],microusd=reserve_price(0,forecast['output_tokens']),requests=1)
            self.check_capacity(c,key,scope,floor)
            self.count_capacity(c,stage,key)
            c.execute('INSERT INTO flexible_work VALUES (?,?,?,?,?,?)',(key,stage,item_count,encoded(forecast),0,payload_hash))
            self.event(c,'UNDISPATCHED_FORECAST',key,{'stage':stage,'items':item_count,'not_provider_liability':True})

    def reserve_guard(self,c,key,scope,exposure):
        unresolved=c.execute("SELECT key,state FROM counted_counts WHERE state NOT IN ('COUNTED','REJECTED')").fetchall()
        if any(r['state']!='DISPATCHED' or r['key'] not in getattr(self,'active_counts',set()) for r in unresolved):
            raise Refused('unresolved count blocks run')
        proposed=getattr(getattr(self,'collection_context',None),'work',None)
        if proposed:
            stage,units=proposed
            # Collection must leave room for at least the next classification operation.
            # Its exact input is not known; byte packing and COUNT admission check it later.
            output=self.flex_config['limits']['stage_output_ceilings'][stage]
            next_operation=dict(exposure)
            next_operation['requests']+=1
            next_operation['input_tokens']+=1
            next_operation['serialized_bytes']+=1
            next_operation['output_tokens']+=output
            next_operation['microusd']+=reserve_price(1,output)
            self.check_capacity(c,key,scope,next_operation)
            self.count_capacity(c,stage,extra=1)
            work_key='collection:'+key
            if not c.execute('SELECT 1 FROM flexible_work WHERE key=?',(work_key,)).fetchone():
                c.execute('INSERT INTO flexible_work VALUES (?,?,?,?,?,?)',(work_key,stage,units,encoded(self.envelope(stage,units)),0,key))
                self.event(c,'COLLECTION_FORECAST',work_key,{'maximum_records':units,'not_provider_liability':True})
        self.check_capacity(c,key,scope,exposure)
