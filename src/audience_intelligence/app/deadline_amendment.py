"""One audited research-window amendment; immutable run contract stays intact."""
import json

def effective_run(connection, row):
    run=dict(row)
    events=connection.execute("SELECT payload_json FROM execution_ledger WHERE project_id=? AND event_type='RESEARCH_DEADLINE_AMENDMENT'",(run['project_id'],)).fetchall()
    if not events:return run
    if len(events)!=1:raise ValueError('multiple deadline amendments')
    amendment=json.loads(events[0]['payload_json'])
    cfg=json.loads(run['identity_json'])['config']
    original=run['deadline']
    downstream=original+cfg['founder_journey']['interactive_seconds']-cfg['limits']['duration_seconds']
    expiry=cfg['owner_authorization']['expires_at']
    if not (amendment['version']=='same-project-window-v1' and amendment['identity_hash']==run['identity_hash']
            and amendment['original_deadline']==original and amendment['downstream_deadline']==downstream
            and amendment['new_deadline']==amendment['applied_at']+5400
            and original<amendment['new_deadline']<=min(expiry,downstream)
            and amendment['approval']=='FOUNDER_APPROVED_AJ69_ONE_TIME_90_MINUTES'):
        raise ValueError('invalid deadline amendment')
    run['original_deadline']=original
    run['deadline']=amendment['new_deadline']
    return run
