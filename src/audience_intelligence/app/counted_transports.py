"""Inert production bindings. Only an authorized, durable DISPATCHED slot can send.

HTTP injection is for offline tests; this module never grants run authorization.
"""
import copy
import hashlib
import json
import re
import sqlite3
import time
import urllib.request
import urllib.error
from pathlib import Path
from .accounting_shadow import digest, encoded, Refused, usage_price, MODEL
from .prospective_execution import validate_count_liability
from .x_sol_diagnostic import OpenAIRawSender, XRawReadSender
from .phase2c_transports import YouTubeRawSender
from audience_intelligence.environment import load_env_file, require_credentials

USAGE_VERSION='openai-responses-sol-usage-v1-20260913'

def profile_hash(config):
    c=copy.deepcopy(config)
    c['authorization']='DISABLED';c['live_execution_enabled']=False
    c.pop('owner_authorization',None)
    p=c['prospective_execution'];p['enabled']=False;p['run_authorization']=None;p['count_liability']=None
    return digest(c)

def require_authorization(config, now=None):
    p=config['prospective_execution'];a=p.get('run_authorization')
    from .owner_policy import selected, authority, product
    standing=selected(config)
    if standing:a=authority(config,now)
    if (p.get('enabled') is not True or config.get('live_execution_enabled') is not True
            or config.get('authorization')!='COUNTED_RUN_EXPLICITLY_APPROVED'):
        raise Refused('prospective dispatch disabled')
    if not isinstance(a,dict) or not a.get('approval_id') or not a.get('run_id'):
        raise Refused('explicit run approval missing')
    if not isinstance(a.get('database_path'),str) or not Path(a['database_path']).is_absolute():
        raise Refused('approval must name one isolated database')
    if a.get('profile_sha256')!=profile_hash(config) or a.get('model')!=MODEL:
        raise Refused('run authorization profile/model mismatch')
    if not product(config) and (type(a.get('expires_at')) not in (int,float) or a['expires_at'] <= (time.time() if now is None else now)):
        raise Refused('run approval expired')
    if config.get('founder_journey'):
        if (not a.get('founder_user_id') or not a.get('founder_workspace_id')
                or a.get('input_binding')!=('private-owner-v1' if product(config) else 'standing-owner-v1' if standing else 'founder-submission-v1')):
            raise Refused('founder user/workspace/input-binding authorization required')
        issued=a.get('issued_at')
        if not standing and (type(issued) not in (int,float) or issued>(time.time() if now is None else now) or not 0<a['expires_at']-issued<=86400):
            raise Refused('founder grant must expire within24 hours of issuance')
    if a.get('priced_operations_cap_microusd')!=config['limits']['microusd']:
        raise Refused('research spending authorization mismatch')
    if p.get('usage_mapping')!=USAGE_VERSION:raise Refused('provider usage mapping not selected')
    counts=sum(p['count_stage_shares'].values())
    if a.get('max_count_attempts')!=counts:raise Refused('count allowance mismatch')
    validate_count_liability(p.get('count_liability'),a['run_id'],counts)
    # Production binding currently supports only explicitly separate unknown liability.
    # A verified-price contract needs its own count-money settlement implementation.
    if p['count_liability']['kind']!='bounded_request_liability':
        raise Refused('count price reservation implementation not established')
    return a

def mapped_usage(raw):
    if not isinstance(raw,dict) or raw.get('model')!=MODEL or raw.get('service_tier')!='default':
        raise Refused('unsupported provider usage model/tier')
    # Missing usage, missing cache-write, conflicting totals and unknown dimensions refuse.
    return usage_price(raw.get('usage'))

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def strict_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect()).open

class CountedProviderTransports:
    offline_only=False
    counting_qa=False
    provenance='AUTHORIZED_COUNTED_OPENAI_X_YOUTUBE_V1'
    def __init__(self,config,credentials,*,opener=None,clock=time.time):
        require_authorization(config,clock())
        self.config=json.loads(encoded(config));self.clock=clock;self._legacy_engine=None
        import threading
        self._context=threading.local();self._engines={}
        self._opener=opener or strict_opener();self._key=credentials['openai']
        self._sol=OpenAIRawSender(self._key,endpoint='https://api.openai.com/v1/responses',
            timeout_seconds=config['limits']['sol_request_timeout'],opener=self._generation_open)
        self._x=XRawReadSender(credentials['x'],timeout_seconds=config['limits']['request_timeout'],opener=self._opener,location_metadata=True)
        self._youtube=YouTubeRawSender(credentials['youtube'],timeout_seconds=config['limits']['request_timeout'],opener=self._opener,location_metadata=True)
    @classmethod
    def real_from_environment(cls,config,env_file):
        require_authorization(config) # BEFORE any credential loading or HTTP construction.
        load_env_file(env_file)
        names=config.get('credential_names') or dict(openai='OPENAI_API_KEY',x='X_BEARER_TOKEN',youtube='YOUTUBE_API_KEY')
        keys=require_credentials(names.values())
        return cls(config,{k:keys[v] for k,v in names.items()})
    @property
    def engine(self):
        from .owner_policy import selected
        return getattr(self._context,'engine',None) if selected(self.config) else self._legacy_engine
    def scope(self,engine):
        from contextlib import contextmanager
        @contextmanager
        def scoped():
            if self._engines.get(engine.pid) is not engine:raise Refused('unbound project transport')
            old=getattr(self._context,'engine',None);self._context.engine=engine
            try:yield
            finally:self._context.engine=old
        return scoped()
    def validate(self):require_authorization(self.config,self.clock())
    def bind(self,engine):
        a=require_authorization(self.config,self.clock())
        if digest(self.config)!=digest(engine.rt.config):raise Refused('transport/run config mismatch')
        if Path(a['database_path']).resolve()!=engine.rt.repository.database.path.resolve():
            raise Refused('authorized database mismatch')
        project=engine.rt.repository.project(engine.pid)
        from .founder_journey import enabled as founder_mode, verify
        if founder_mode(self.config):
            if project.get('workspace_id')!=a.get('founder_workspace_id'):
                raise Refused('authorized founder workspace mismatch')
            values=verify(engine.rt,engine.pid)
            expected=dict(company_name=values['company_name'],topic=values['topic'],market=values['target_market'])
        else:expected=self.config.get('research_context') or {}
        for key,field in [('company_name','company_name'),('topic','topic'),('market','target_market')]:
            if str(project.get(field,'')).strip().casefold()!=str(expected.get(key,'')).strip().casefold():
                raise Refused('authorized company/topic/market mismatch')
        if project['requested_depth']!=sum(self.config['allocation'].values()):raise Refused('authorized depth mismatch')
        from .owner_policy import selected
        standing=selected(self.config)
        if not standing and self._legacy_engine is not None and self._legacy_engine.pid!=engine.pid:raise Refused('transport already bound')
        # Durable grant-to-project claim across processes/restarts; no diagnostic grant reuse.
        path=engine.rt.root/'counted-authorization-claims.sqlite3'
        with sqlite3.connect(path) as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute('CREATE TABLE IF NOT EXISTS claims (grant_id TEXT PRIMARY KEY,project_id TEXT NOT NULL)')
            old=c.execute('SELECT project_id FROM claims WHERE grant_id=?',(a['run_id']+(':'+engine.pid if standing else ''),)).fetchone()
            if old and old[0]!=engine.pid:raise Refused('authorization already consumed by another project')
            if not old:c.execute('INSERT INTO claims VALUES (?,?)',(a['run_id']+(':'+engine.pid if standing else ''),engine.pid))
        self._engines[engine.pid]=engine
        if not standing:self._legacy_engine=engine
    def _permit(self,key,payload,count=False):
        self.validate()
        if self.engine is None:raise Refused('transport not bound to owned run')
        self.engine.check()
        from .founder_journey import enabled as founder_mode, verify
        if founder_mode(self.config):verify(self.engine.rt,self.engine.pid)
        with self.engine.ledger.tx() as c:
            table='counted_counts' if count else 'shadow_attempts'
            row=c.execute('SELECT * FROM '+table+' WHERE key=?',(key,)).fetchone()
            if not row or row['state']!='DISPATCHED':raise Refused('durable dispatch marker missing')
            if count:
                i=json.loads(row['identity'])
                if i['count_projection_sha256']!=digest(payload) or i['run_id']!=self.engine.run_id:raise Refused('count payload binding')
            else:
                pending=self.engine.pending_payloads.get(key)
                if pending!=digest(payload):raise Refused('generation/source payload binding')
    def count(self,payload,identity,*,timeout):
        if timeout!=45:raise Refused('count timeout mismatch')
        self._permit(digest(identity),payload,count=True)
        raw=encoded(payload).encode();start=time.monotonic()
        receipt=dict(identity=identity,started_at=self.clock(),http_status=None,provider_request_id=None,
            input_tokens=None,outcome='FAILED',charge=None,charge_status='UNKNOWN')
        request=urllib.request.Request('https://api.openai.com/v1/responses/input_tokens',data=raw,method='POST',
            headers={'Authorization':'Bearer '+self._key,'Content-Type':'application/json','Accept':'application/json'})
        try:
            with self._opener(request,timeout=45) as response:
                body=response.read();status=response.getcode();headers=response.headers
        except urllib.error.HTTPError as error:
            body=error.read();status=error.code;headers=error.headers
        except Exception as error:
            receipt.update(error_type=type(error).__name__,elapsed_seconds=time.monotonic()-start,finished_at=self.clock())
            return receipt
        clean=body.replace(self._key.encode(),b'[REDACTED]')
        receipt.update(http_status=status,raw_response=clean.decode('utf-8',errors='replace'),response_sha256=hashlib.sha256(clean).hexdigest(),elapsed_seconds=time.monotonic()-start,finished_at=self.clock())
        rid=(headers or {}).get('x-request-id')
        if rid and re.fullmatch(r'[A-Za-z0-9_.:-]{1,256}',rid):receipt['provider_request_id']=rid
        try:
            parsed=json.loads(clean);receipt['response_json']=parsed
            if status==200 and parsed.get('object')=='response.input_tokens' and type(parsed.get('input_tokens')) is int and parsed['input_tokens']>=0:
                receipt.update(outcome='ACCEPTED',input_tokens=parsed['input_tokens'])
        except (ValueError,AttributeError):pass
        return receipt
    def sol(self,payload):
        key=self.engine.active_key_for(payload,'gen:') if self.engine else ''
        self._permit(key,payload)
        return self._sol(payload)
    def _generation_open(self,request,timeout):
        # Metadata is recorded against the existing durable generation slot; response body
        # still goes unchanged through the proven raw sender and accounting validator.
        response=self._opener(request,timeout=timeout)
        payload=json.loads(request.data)
        key=self.engine.active_key_for(payload,'gen:')
        rid=(response.headers or {}).get('x-request-id')
        if rid and not re.fullmatch(r'[A-Za-z0-9_.:-]{1,256}',rid):rid=None
        with self.engine.ledger.tx() as c:
            c.execute('CREATE TABLE IF NOT EXISTS counted_http_metadata (key TEXT PRIMARY KEY,metadata TEXT NOT NULL)')
            c.execute('INSERT INTO counted_http_metadata VALUES (?,?)',(key,encoded(dict(http_status=response.getcode(),provider_request_id=rid,received_headers_at=self.clock()))))
        return response
    def x(self,endpoint,params):
        payload={'endpoint':endpoint,'params':params};key='resource:x:'+digest([endpoint,params])
        self._permit(key,payload);return self._x(endpoint,params)
    def youtube(self,resource,params):
        payload={'resource':resource,'params':params};key='resource:youtube:'+digest([resource,params])
        self._permit(key,payload);return self._youtube(resource,params)
