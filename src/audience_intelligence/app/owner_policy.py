"""Bounded standing-owner submissions; inert without separately approved policy.

A fixed policy lifetime and maximum project count bound aggregate exposure. Claims
are never refunded on cancellation/failure; changing inputs requires a new nonce.
No authority is manufactured here. Existing one-run grants retain their semantics.
"""
import json,re,time
from .accounting_shadow import Refused,digest,encoded
VERSION='standing-owner-v1'
PRODUCT_VERSION='private-owner-v1'
def product(config):return config.get('founder_journey',{}).get('version')==PRODUCT_VERSION
def selected(config):return config.get('founder_journey',{}).get('version')in {VERSION,PRODUCT_VERSION}

def authority(config,now=None):
    now=time.time() if now is None else now
    a=config.get('owner_authorization')
    if not isinstance(a,dict) or a.get('enabled') is not True or not a.get('approval_id'):
        raise Refused('standing owner authorization missing or disabled')
    if not a.get('founder_user_id') or not a.get('founder_workspace_id') or not a.get('run_id'):
        raise Refused('owner identity/policy identity missing')
    if product(config):
        if a.get('approval_id')!='FOUNDER_FULL_PRODUCT_20260913' or a.get('input_binding')!=PRODUCT_VERSION:
            raise Refused('private owner policy not approved')
        return a
    if type(a.get('max_projects')) is not int or not 1<=a['max_projects']<=100:
        raise Refused('finite owner project allowance required')
    if not isinstance(a.get('issued_at'),(int,float)) or not isinstance(a.get('expires_at'),(int,float)) or not a['issued_at']<=now<a['expires_at'] or a['expires_at']-a['issued_at']>31*86400:
        raise Refused('owner policy must have a valid bounded lifetime')
    return a

def tables(c):
    c.execute('CREATE TABLE IF NOT EXISTS owner_submissions (policy_id TEXT NOT NULL, nonce TEXT NOT NULL, project_id TEXT, inputs TEXT NOT NULL, config_hash TEXT NOT NULL, owner TEXT NOT NULL, workspace TEXT NOT NULL, PRIMARY KEY(policy_id,nonce))')
    c.execute("CREATE TRIGGER IF NOT EXISTS owner_submission_immutable BEFORE UPDATE ON owner_submissions WHEN OLD.project_id IS NOT NULL OR NEW.policy_id!=OLD.policy_id OR NEW.nonce!=OLD.nonce OR NEW.inputs!=OLD.inputs OR NEW.config_hash!=OLD.config_hash OR NEW.owner!=OLD.owner OR NEW.workspace!=OLD.workspace BEGIN SELECT RAISE(ABORT,'owner submission immutable'); END")
    c.execute("CREATE TRIGGER IF NOT EXISTS owner_submission_durable BEFORE DELETE ON owner_submissions BEGIN SELECT RAISE(ABORT,'owner submission durable'); END")

def claim(service,user,inputs,nonce):
    # Offline injection does not supply authority implicitly: tests explicitly supply
    # a temporary policy to their isolated configuration, never a live grant.
    a=authority(service.config,service.live_runtime.clock())
    if user['role']!='ADMIN' or user['id']!=a['founder_user_id'] or user['workspace_id']!=a['founder_workspace_id']:
        raise Refused('standing policy belongs to another owner/workspace')
    if not isinstance(nonce,str) or not re.fullmatch('[a-f0-9]{32}',nonce):raise Refused('submission identity required')
    with service.database.transaction() as c:
        tables(c)
        row=c.execute('SELECT * FROM owner_submissions WHERE policy_id=? AND nonce=?',(a['run_id'],nonce)).fetchone()
        if row:
            if row['inputs']!=encoded(inputs) or row['config_hash']!=digest(service.config):raise Refused('submission identity reused with changed inputs/configuration')
            if not row['project_id']:raise Refused('submission preparation unresolved; no duplicate attempt')
            return row['project_id']
        n=c.execute('SELECT COUNT(*) FROM owner_submissions WHERE policy_id=?',(a['run_id'],)).fetchone()[0]
        if not product(service.config) and n>=a['max_projects']:raise Refused('owner project allowance exhausted')
        c.execute('INSERT INTO owner_submissions VALUES (?,?,NULL,?,?,?,?)',(a['run_id'],nonce,encoded(inputs),digest(service.config),user['id'],user['workspace_id']))
    return None

def bind(service,pid,nonce):
    a=authority(service.config,service.live_runtime.clock())
    with service.database.transaction() as c:
        result=c.execute('UPDATE owner_submissions SET project_id=? WHERE policy_id=? AND nonce=? AND project_id IS NULL',(pid,a['run_id'],nonce))
        if result.rowcount!=1:raise Refused('owner submission already bound')
    verify(service.live_runtime,pid)

def verify(rt,pid):
    a=authority(rt.config,rt.clock())
    with rt.repository.database.connect() as c:
        row=c.execute('SELECT * FROM owner_submissions WHERE project_id=?',(pid,)).fetchone()
    p=rt.repository.project(pid)
    if not row or row['policy_id']!=a['run_id'] or row['owner']!=a['founder_user_id'] or row['workspace']!=a['founder_workspace_id'] or row['config_hash']!=digest(rt.config) or p['workspace_id']!=row['workspace']:
        raise Refused('owner project/configuration binding mismatch')
    inputs=json.loads(row['inputs'])
    if any(p.get(k)!=v for k,v in inputs.items()):raise Refused('owner submitted inputs changed')
    return inputs
