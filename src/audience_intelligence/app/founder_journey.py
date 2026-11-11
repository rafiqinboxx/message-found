"""One founder submission, bound before dispatch. Does not grant authorization."""
import json
from .accounting_shadow import digest, encoded, Refused

VERSION='founder-submission-v1'

def enabled(config):
    return config.get('founder_journey',{}).get('version') in {VERSION, 'standing-owner-v1', 'private-owner-v1'}

def clean_inputs(user,company,topic,market,depth,*,product=False,website=''):
    if user.get('role')!='ADMIN':raise Refused('Founder test requires admin access')
    result={}
    for key,value,maximum in [('company_name',company,200),('topic',topic,500),('target_market',market,100)]:
        value=value.strip()
        if not value or len(value)>maximum or any(ord(c)<32 for c in value):
            raise ValueError('Enter a valid '+key.replace('_',' '))
        result[key]=value
    if depth not in ({500,1000,2000} if product else {150}):raise ValueError('Founder test requires the visible 150-screen depth')
    result.update(requested_depth=depth,sector_context='Company context: '+result['company_name'])
    if product:
        # Already normalized by the product service; bound with the other submitted inputs and checked against the project.
        result['company_website']=str(website or '')
    return result

def claim(service,user,inputs,nonce=None):
    from . import owner_policy
    if owner_policy.selected(service.config):return owner_policy.claim(service,user,inputs,nonce)
    """A crash during preparation consumes the submission; never silently recreate it."""
    approved=service.config.get('founder_journey',{}).get('authorized_inputs')
    if approved:
        expected={k:approved[k] for k in ('company_name','topic','target_market','requested_depth')}
        actual={k:inputs[k] for k in expected}
        if actual!=expected:raise Refused('Founder submission differs from the authorized experiment')
    auth=service.config.get('prospective_execution',{}).get('run_authorization')
    if auth and auth.get('founder_user_id')!=user['id']:raise Refused('Founder authorization belongs to another user')
    if auth and auth.get('founder_workspace_id')!=user['workspace_id']:raise Refused('Founder authorization belongs to another workspace')
    token=digest({'workspace':user['workspace_id'],'user':user['id'],'inputs':inputs})
    with service.database.transaction() as c:
        c.execute('CREATE TABLE IF NOT EXISTS founder_submission (slot INTEGER PRIMARY KEY CHECK(slot=1),token TEXT NOT NULL,project_id TEXT,inputs TEXT NOT NULL,config_hash TEXT NOT NULL)')
        c.execute("CREATE TRIGGER IF NOT EXISTS founder_submission_immutable BEFORE UPDATE ON founder_submission WHEN OLD.project_id IS NOT NULL OR NEW.token!=OLD.token OR NEW.inputs!=OLD.inputs OR NEW.config_hash!=OLD.config_hash BEGIN SELECT RAISE(ABORT,'founder submission is immutable'); END")
        c.execute("CREATE TRIGGER IF NOT EXISTS founder_submission_no_delete BEFORE DELETE ON founder_submission BEGIN SELECT RAISE(ABORT,'founder submission is durable'); END")
        row=c.execute('SELECT * FROM founder_submission WHERE slot=1').fetchone()
        if row:
            if row['token']==token and row['project_id']:
                verify(service.live_runtime,row['project_id']);return row['project_id']
            raise Refused('Founder submission already consumed; no additional paid submission is permitted')
        c.execute('INSERT INTO founder_submission VALUES (1,?,NULL,?,?)',(token,encoded(inputs),digest(service.config)))
    return None

def bind(service,pid,nonce=None):
    from . import owner_policy
    if owner_policy.selected(service.config):return owner_policy.bind(service,pid,nonce)
    with service.database.transaction() as c:
        c.execute('UPDATE founder_submission SET project_id=? WHERE slot=1 AND project_id IS NULL',(pid,))
    verify(service.live_runtime,pid)

def verify(runtime,pid):
    from . import owner_policy
    if owner_policy.selected(runtime.config):return owner_policy.verify(runtime,pid)
    with runtime.repository.database.connect() as c:
        c.execute("CREATE TRIGGER IF NOT EXISTS founder_submission_immutable BEFORE UPDATE ON founder_submission WHEN OLD.project_id IS NOT NULL OR NEW.token!=OLD.token OR NEW.inputs!=OLD.inputs OR NEW.config_hash!=OLD.config_hash BEGIN SELECT RAISE(ABORT,'founder submission is immutable'); END")
        c.execute("CREATE TRIGGER IF NOT EXISTS founder_submission_no_delete BEFORE DELETE ON founder_submission BEGIN SELECT RAISE(ABORT,'founder submission is durable'); END")
        row=c.execute('SELECT * FROM founder_submission WHERE slot=1').fetchone()
    project=runtime.repository.project(pid)
    if not row or row['project_id']!=pid or row['config_hash']!=digest(runtime.config):
        raise Refused('Founder project/configuration binding mismatch')
    inputs=json.loads(row['inputs'])
    if any(project.get(k)!=v for k,v in inputs.items()):raise Refused('Founder submitted inputs changed')
    return inputs
