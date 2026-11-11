"""Versioned source-record depth, separate from content eligibility."""
VERSION = 'screened-depth-v1'
DEPTHS = (1000, 2000, 3000)

def enabled(config):
    return config.get('depth_contract', {}).get('version') == VERSION

def allocation(config, depth):
    if not enabled(config):
        result = dict(config['allocation'])
    else:
        if depth not in DEPTHS and depth != sum(config['allocation'].values()):
            raise ValueError('unsupported screened depth')
        weights = config['depth_contract']['source_weights']
        if set(weights) != {'YOUTUBE','X'} or any(type(v) is not int or v <= 0 for v in weights.values()):
            raise ValueError('positive integer weights for both sources required')
        x = depth * weights['X'] // sum(weights.values())
        result = {'YOUTUBE':depth-x,'X':x}
    if sum(result.values()) != depth or min(result.values()) <= 0:
        raise ValueError('allocation must sum to submitted depth')
    return result

def counting_contract(provider):
    from .qualification import provider_version
    if getattr(provider, 'screened_depth', False): return VERSION
    return provider_version(provider) if getattr(provider, 'qualified_depth', False) else 'legacy-screened'

def is_screened(connection, project_id):
    return connection.execute('SELECT 1 FROM research_depth_contracts WHERE project_id=?',(project_id,)).fetchone() is not None

def count(connection, project_id, job_id=None):
    table = 'screened_experiences' if is_screened(connection,project_id) else 'evidence'
    return connection.execute(f'SELECT COUNT(*) FROM {table} WHERE project_id=?'+(' AND source_job_id=?' if job_id else ''),
                              (project_id,job_id) if job_id else (project_id,)).fetchone()[0]
