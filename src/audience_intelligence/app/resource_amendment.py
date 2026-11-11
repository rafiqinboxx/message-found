"""One audited final-work capacity amendment per owner project. Grants nothing by itself.

The immutable run contract (journey config, identity hash, counted_run contract) is never
edited. An explicit founder approval is appended to the append-only execution ledger and
only raises two counters for that project: SOL generation requests and COUNT attempts.
Money ceilings, pools, reserves, deadlines, consumed attempts and accounting are unchanged,
and nothing is resent: an identical payload that was reserved stays refused, and any
AMBIGUOUS attempt still blocks all further work.
"""
import json
from .accounting_shadow import Refused, encoded

VERSION = 'final-work-capacity-v1'
EVENT = 'RESOURCE_CAP_AMENDMENT'
MAXIMUM_ADDITIONAL = 12


def approval_statement(project_id, additional, base):
    return (f'I approve adding {additional} generation requests and {additional} COUNT attempts to '
            f'{project_id} (from {base} to {base + additional} each) for saved-evidence synthesis and '
            f'downstream outputs only, within the existing $100 ceiling, with no resend of reserved '
            f'or ambiguous work and no deadline change.')


#: Separate, explicitly scoped amendment for the verified finding-support check. It is not
#: downstream work: it only lets that one stage run on the completed project inside its own
#: approved window, with its own extra slots and request byte ceiling.
SUPPORT_VERSION = 'finding-support-check-v1'
SUPPORT_EVENT = 'FINDING_SUPPORT_CHECK_AMENDMENT'
SUPPORT_STAGE = 'finding_support_check'
SUPPORT_MAXIMUM_ADDITIONAL = 24
SUPPORT_BYTE_CEILING = 64000
SUPPORT_MAXIMUM_WINDOW_SECONDS = 72 * 3600


def _amendments(connection, project_id, event=EVENT):
    rows = connection.execute("SELECT payload_json FROM execution_ledger WHERE project_id=? AND event_type=?",
                              (project_id, event)).fetchall()
    return [json.loads(r[0]) for r in rows]


def support_statement(project_id, additional, base_total, window_end_iso):
    return (f'I approve a finding-support check on {project_id}: adding {additional} generation requests and '
            f'{additional} COUNT attempts (from {base_total} to {base_total + additional} each), a '
            f'{SUPPORT_BYTE_CEILING}-byte request ceiling and a research window until {window_end_iso} for that '
            f'check only, within the existing $100 ceiling, with no resend of reserved or ambiguous work, no '
            f'collection and no change to findings, citations or other deadlines.')


def support_amendment(connection, project_id, config, identity_hash):
    """The validated support-check amendment for this project, or None."""
    found = _amendments(connection, project_id, SUPPORT_EVENT)
    if not found:
        return None
    if len(found) != 1:
        raise Refused('multiple support-check amendments')
    a = found[0]
    n = a.get('additional')
    from .owner_policy import product
    from datetime import datetime
    base_total = a.get('base_total')
    if not (product(config) and a.get('version') == SUPPORT_VERSION and a.get('project_id') == project_id
            and a.get('identity_hash') == identity_hash and a.get('stage') == SUPPORT_STAGE
            and type(n) is int and 1 <= n <= SUPPORT_MAXIMUM_ADDITIONAL and type(base_total) is int
            and a.get('request_byte_ceiling') == SUPPORT_BYTE_CEILING
            and isinstance(a.get('window_end'), (int, float)) and isinstance(a.get('recorded_epoch'), (int, float))
            and 0 < a['window_end'] - a['recorded_epoch'] <= SUPPORT_MAXIMUM_WINDOW_SECONDS
            and a.get('approval_statement') == support_statement(
                project_id, n, base_total, datetime.utcfromtimestamp(a['window_end']).strftime('%Y-%m-%d %H:%M UTC'))):
        raise Refused('invalid support-check amendment')
    return a


def effective_caps(connection, project_id, config, identity_hash):
    """(generation_requests, count_attempts) for this project, amended or not."""
    base_requests = config['limits']['requests']['SOL']
    base_counts = config['prospective_execution']['flexible_allocation']['maximum_count_attempts']
    support = support_amendment(connection, project_id, config, identity_hash)
    extra = support['additional'] if support else 0
    found = _amendments(connection, project_id)
    if not found:
        return base_requests + extra, base_counts + extra
    if len(found) != 1:
        raise Refused('multiple capacity amendments')
    a = found[0]
    n = a.get('additional')
    from .owner_policy import product
    if not (product(config) and a.get('version') == VERSION and a.get('project_id') == project_id
            and a.get('identity_hash') == identity_hash and type(n) is int and 1 <= n <= MAXIMUM_ADDITIONAL
            and a.get('base_generation_requests') == base_requests and a.get('base_count_attempts') == base_counts
            and base_requests == base_counts
            and a.get('approval_statement') == approval_statement(project_id, n, base_counts)):
        raise Refused('invalid capacity amendment')
    return base_requests + n + extra, base_counts + n + extra


def record(service, project_id, user, additional, statement):
    """Append the founder-approved amendment. Refuses while any paid outcome is uncertain."""
    from .owner_policy import product
    from .database import utc_now
    if user.get('role') != 'ADMIN':
        raise ValueError('Owner access is required')
    if not product(service.config):
        raise ValueError('Capacity amendments apply to owner-product projects only')
    base = service.config['prospective_execution']['flexible_allocation']['maximum_count_attempts']
    if type(additional) is not int or not 1 <= additional <= MAXIMUM_ADDITIONAL:
        raise ValueError(f'Additional capacity must be 1-{MAXIMUM_ADDITIONAL}')
    if statement != approval_statement(project_id, additional, base):
        raise ValueError('Approval statement does not match the exact amendment')
    if service.config['limits']['requests']['SOL'] != base:
        raise ValueError('Generation and COUNT bases differ; amendment not supported')
    project = service.repository.project(project_id, str(user['workspace_id']))
    if not project:
        raise KeyError(project_id)
    blockers = service.coordinator.uncertain_paid_work(project_id)
    if blockers:
        raise ValueError('Resolve uncertain paid work first: ' + '; '.join(blockers))
    runtime = service.live_runtime
    info = runtime.run_info(project_id)
    engine = runtime.counted(project_id)
    with engine.ledger.tx() as c:
        used_counts = c.execute('SELECT COUNT(*) FROM counted_counts').fetchone()[0]
        used = engine.ledger.totals(c)
    with service.database.transaction() as c:
        if _amendments(c, project_id):
            raise ValueError('A capacity amendment already exists for this project')
        service.repository._append_ledger(c, project_id, None, EVENT, {
            'version': VERSION, 'project_id': project_id, 'identity_hash': info['identity_hash'],
            'additional': additional, 'base_generation_requests': base, 'base_count_attempts': base,
            'approval_statement': statement, 'approved_by': user['id'], 'recorded_at': utc_now(),
            'project_status_at_approval': project['status'],
            'consumed_at_approval': {'count_attempts': used_counts, 'generation_requests': used['requests'],
                                     'priced_microusd': used['microusd']},
            'unchanged': ['microusd ceiling', 'pools and completion reserves', 'deadlines',
                          'consumed attempts and accounting', 'no-resend and ambiguity rules']})
    # Engines read caps once; rebuild on next use so the recorded amendment applies.
    with runtime.counted_engine_lock:
        runtime.counted_engines.pop(project_id, None)
    return base + additional


def record_support(service, project_id, user, additional, window_end_epoch, statement):
    """Append the founder-approved support-check amendment. Refuses while any paid outcome is uncertain."""
    from .owner_policy import product
    from .database import utc_now
    from datetime import datetime
    if user.get('role') != 'ADMIN':
        raise ValueError('Owner access is required')
    if not product(service.config):
        raise ValueError('Support-check amendments apply to owner-product projects only')
    if type(additional) is not int or not 1 <= additional <= SUPPORT_MAXIMUM_ADDITIONAL:
        raise ValueError(f'Additional capacity must be 1-{SUPPORT_MAXIMUM_ADDITIONAL}')
    runtime = service.live_runtime
    now = runtime.clock()
    if not 0 < window_end_epoch - now <= SUPPORT_MAXIMUM_WINDOW_SECONDS:
        raise ValueError('The support-check window must end within 72 hours of approval')
    project = service.repository.project(project_id, str(user['workspace_id']))
    if not project or project['status'] not in {'COMPLETED', 'COMPLETED_PARTIAL'}:
        raise ValueError('Support checks apply to completed research with findings')
    blockers = service.coordinator.uncertain_paid_work(project_id)
    if blockers:
        raise ValueError('Resolve uncertain paid work first: ' + '; '.join(blockers))
    info = runtime.run_info(project_id)
    engine = runtime.counted(project_id)
    base_total = engine.ledger.flex['maximum_count_attempts']
    window_iso = datetime.utcfromtimestamp(window_end_epoch).strftime('%Y-%m-%d %H:%M UTC')
    if statement != support_statement(project_id, additional, base_total, window_iso):
        raise ValueError('Approval statement does not match the exact support-check amendment')
    with engine.ledger.tx() as c:
        used_counts = c.execute('SELECT COUNT(*) FROM counted_counts').fetchone()[0]
        used = engine.ledger.totals(c)
    with service.database.transaction() as c:
        if _amendments(c, project_id, SUPPORT_EVENT):
            raise ValueError('A support-check amendment already exists for this project')
        service.repository._append_ledger(c, project_id, None, SUPPORT_EVENT, {
            'version': SUPPORT_VERSION, 'project_id': project_id, 'identity_hash': info['identity_hash'],
            'stage': SUPPORT_STAGE, 'additional': additional, 'base_total': base_total,
            'request_byte_ceiling': SUPPORT_BYTE_CEILING, 'window_end': window_end_epoch,
            'recorded_epoch': now, 'recorded_at': utc_now(), 'approval_statement': statement,
            'approved_by': user['id'],
            'consumed_at_approval': {'count_attempts': used_counts, 'generation_requests': used['requests'],
                                     'priced_microusd': used['microusd']},
            'unchanged': ['microusd ceiling', 'findings and original citations', 'other stage deadlines',
                          'consumed attempts and accounting', 'no-resend and ambiguity rules']})
    with runtime.counted_engine_lock:
        runtime.counted_engines.pop(project_id, None)
    return base_total + additional
