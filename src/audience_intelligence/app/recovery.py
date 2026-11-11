"""Bounded recovery v1. No transport, authorization issuer, or evidence changes."""

import json

VERSION = 'bounded-recovery-v1'

def page_permitted(runtime, pid, query):
    """Advisory preflight; the real dispatch still atomically reserves/checks again."""
    from .prospective_execution import selected
    from .accounting_shadow import Refused, reserve_price
    if not selected(runtime.config):
        return False
    engine = runtime.counted(pid)
    engine.check(runtime.config['limits']['request_timeout'])
    ledger = engine.ledger
    maximum = query.max_results
    metadata = bool(runtime.config.get('market_metadata'))
    dims = dict.fromkeys(ledger.dimensions, 0)
    dims.update(posts=maximum, users=maximum if metadata else 0, x_requests=1,
                serialized_bytes=20000, microusd=maximum*(runtime.config['pricing']['x_post_microusd']+
                    (runtime.config['pricing']['x_user_microusd'] if metadata else 0)))
    with ledger.tx() as c:
        if c.execute("SELECT 1 FROM shadow_attempts WHERE state='AMBIGUOUS'").fetchone():
            return False
        totals = ledger.totals(c)
        if any(totals[k]+v > ledger.caps[k] for k,v in dims.items()): return False
        if ledger.totals(c,'x_retrieval')['microusd']+dims['microusd'] > ledger.pools['x_retrieval']: return False
        if engine.flexible:
            try:
                # Advisory only; actual collection atomically adds pending work too.
                ledger.check_capacity(c,'recovery-preflight','x_retrieval',dims)
                ledger.count_capacity(c,'x_evidence_classification')
            except Refused:return False
            return True
        used=c.execute("SELECT count(*) FROM counted_counts WHERE stage='x_evidence_classification'").fetchone()[0]
        if used >= runtime.config['prospective_execution']['count_stage_shares']['x_evidence_classification']: return False
        # Necessary output reservation floor, not an estimate of unknown future input.
        minimum_classification = reserve_price(0,runtime.config['limits']['stage_output_ceilings']['x_evidence_classification'])
        if ledger.totals(c,'x_classification')['microusd']+minimum_classification > ledger.pools['x_classification']: return False
        try: ledger.reserve_guard(c,'recovery-preflight','x_retrieval',dims)
        except Refused: return False
    return True

def terminal_reason(project):
    """Read persisted causes; unknown failure must not masquerade as evidence scarcity."""
    events=project.get('ledger') or []
    if any(e.get('event_type')=='INSUFFICIENT_EVIDENCE' for e in events): return 'INSUFFICIENT_ELIGIBLE_EVIDENCE'
    if any(e.get('event_type')=='OPERATIONAL_FAILURE' for e in events): return 'PROVIDER_OR_VALIDATION_FAILURE'
    if project.get('safety_error'): return 'PROVIDER_OR_VALIDATION_FAILURE'
    synthesis=project.get('synthesis') or {}
    if synthesis.get('status') in {'FAILED','RESUMABLE'}:
        reason=str(synthesis.get('error',''))+' '+str(synthesis.get('validation_error',''))
        if any(word in reason.lower() for word in ('budget','capacity','ceiling','reservation','limit','slot')):return 'CAPACITY_OR_BUDGET'
        return 'PROVIDER_OR_VALIDATION_FAILURE'
    for job in project.get('jobs') or []:
        reason=str(job.get('exhaustion_reason',''))+' '+str(job.get('terminal_error',''))
        if 'COLLECTION_BOUND' in reason: return 'COLLECTION_BOUND'
        if 'SOURCE_EXHAUSTED' in reason: return 'SOURCE_EXHAUSTED'
        if job.get('status') in {'FAILED','RESUMABLE'}:
            if any(w in reason.lower() for w in ('budget','ceiling','reservation','capacity','limit','bound','slot','protected pool')): return 'CAPACITY_OR_BUDGET'
            return 'PROVIDER_OR_VALIDATION_FAILURE'
    return 'UNKNOWN_FAILURE'

MESSAGES={
    'INSUFFICIENT_ELIGIBLE_EVIDENCE':'Research stopped because the collected evidence did not support recurring findings.',
    'COLLECTION_BOUND':'Research stopped at its collection limits. Your confirmed progress is saved.',
    'SOURCE_EXHAUSTED':'The available source results were exhausted. Your confirmed progress is saved.',
    'CAPACITY_OR_BUDGET':'Research stopped at its resource or budget limits. Your confirmed progress is saved.',
    'PROVIDER_OR_VALIDATION_FAILURE':'Research could not finish because of a provider or validation failure. Your confirmed progress is saved.',
    'UNKNOWN_FAILURE':'Research could not finish. Your confirmed progress is saved.',
}

def operational_message(project):
    for event in reversed(project.get('ledger') or []):
        if event.get('event_type')!='OPERATIONAL_FAILURE':continue
        try:payload=json.loads(event.get('payload_json') or '{}')
        except (TypeError,ValueError):continue
        message=str(payload.get('message','')).strip()
        if message:return message
    return ''
