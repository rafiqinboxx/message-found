"""Narrow public location projections; no profile enrichment or independent client.

Missing fields are cached too. Billing uses every returned resource; provider-side
soft deduplication is never assumed. Durable ledger receipts supply timestamps.
"""
import json
from .live_safety import SafetyError, digest, encoded
from audience_intelligence.qualification import VERSION_V2, VERSION_V3, version_for

YT_FIELDS = 'items(id,snippet/country)'
X_USER_FIELDS = 'id,location'


def enabled(config):
    return (version_for(config), config.get('market_metadata', {}).get('version')) in {
        (VERSION_V2, 'public-location-v1'), (VERSION_V3, 'public-location-v2')}


def valid_channels_params(params):
    ids = str(params.get('id', '')).split(',')
    return (set(params) == {'part', 'id', 'fields', 'maxResults'} and params['part'] == 'snippet'
        and params['fields'] == YT_FIELDS and params['maxResults'] == 50
        and 0 < len(ids) <= 50 and len(ids) == len(set(ids))
        and all(i and all(c.isalnum() or c in '_-' for c in i) for i in ids))


def clear_target(value, field, market, *, version='public-location-v1'):
    # Conservative country declarations only. No gazetteer guessing; cities alone,
    # mixed countries, jokes and phrases remain unresolved. Expand only by version.
    if version not in {'public-location-v1', 'public-location-v2'}:
        raise ValueError('unknown location normalization version')
    if market.strip().casefold() != 'india' or not isinstance(value, str): return False
    if field == 'snippet.country': return value.upper() == 'IN'
    forms = {
        'india', 'bharat', 'भारत', 'mumbai, india', 'delhi, india', 'new delhi, india',
        'bengaluru, india', 'bangalore, india', 'chennai, india', 'kolkata, india',
        'hyderabad, india', 'pune, india'}
    if version == 'public-location-v2':
        if field != 'includes.users[].location': return False
        # Only the three reviewed, explicit country-bearing calibration forms.
        # No substring matching, city inference, or unrestricted geography resolver.
        forms |= {'maharashtra, india', 'pandharpur/pune, india', 'india, gurgaon'}
    return value.strip().casefold() in forms


class MarketMetadata:
    def __init__(self, runtime, project_id):
        self.runtime, self.pid = runtime, project_id

    def _rows(self, platform):
        with self.runtime.repository.database.connect() as c:
            return {r['resource_id']: dict(r) for r in c.execute(
                'SELECT * FROM market_metadata_cache WHERE project_id=? AND platform=?', (self.pid, platform))}

    def _save(self, platform, resource_id, payload, operation_key):
        with self.runtime.repository.database.transaction() as c:
            a = c.execute("SELECT id FROM live_attempts WHERE project_id=? AND operation_key=? AND status='SUCCEEDED_RECONCILED'", (self.pid, operation_key)).fetchone()
            if not a: raise SafetyError('metadata without reconciled response')
            # Event time is stable on a cached replay and represents local observation.
            observed = c.execute("SELECT created_at FROM live_attempt_events WHERE attempt_id=? AND state='RECEIVED' ORDER BY rowid LIMIT 1", (a['id'],)).fetchone()
            if not observed: raise SafetyError('metadata observation time missing')
            c.execute('INSERT OR IGNORE INTO market_metadata_cache VALUES (?,?,?,?,?,?)',
                (self.pid, platform, resource_id, encoded(payload), a['id'], observed[0]))

    def ingest_x(self, raw, operation_key):
        users = {u['id']: u for u in raw.get('includes', {}).get('users', [])}
        places = {p['id']: p for p in raw.get('includes', {}).get('places', [])}
        for post in raw.get('data') or []:
            author = str(post.get('author_id', ''))
            geo = post.get('geo') or {}
            self._save('X', post['id'], {'author_id': author,
                'location': users.get(author, {}).get('location'),
                'post_geo': geo, 'post_place': places.get(geo.get('place_id'), {}),
                'availability': 'RETURNED' if author in users else 'MISSING_EXPANSION'}, operation_key)

    def youtube_authors(self, comments, gateway):
        # Repair a cache interrupted after reconciliation, without re-dispatching.
        with self.runtime.repository.database.connect() as c:
            receipts = c.execute("SELECT operation_key,response_json FROM live_attempts WHERE project_id=? AND kind='YOUTUBE' AND status='SUCCEEDED_RECONCILED'", (self.pid,)).fetchall()
        lookup_count = 0
        for receipt in receipts:
            raw = json.loads(receipt['response_json'])
            if not raw.get('market_requested_ids'): continue
            lookup_count += 1
            by_id = {r['id']: r for r in raw.get('items', []) if isinstance(r.get('id'), str)}
            for author in raw.get('market_requested_ids', []):
                self._save('YOUTUBE', author, {'country': by_id.get(author, {}).get('snippet', {}).get('country'),
                    'availability': 'RETURNED' if author in by_id else 'MISSING_CHANNEL'}, receipt['operation_key'])
        existing = self._rows('YOUTUBE')
        ids = sorted({c.contributor_id for c in comments if c.contributor_id} - set(existing))
        bound = self.runtime.config['market_metadata']['youtube_max_authors']
        # Bounded absence is still uncertainty; no extension or extra provider request.
        ids = ids[:max(0, bound-len(existing))]
        for offset in range(0, len(ids), 50):
            if lookup_count >= self.runtime.config['market_metadata']['youtube_max_lookup_requests']: break
            batch = ids[offset:offset+50]
            params = {'part': 'snippet', 'id': ','.join(batch), 'fields': YT_FIELDS, 'maxResults': 50}
            raw = gateway._get('channels', params, 'author_country')
            lookup_count += 1
            by_id = {r['id']: r for r in raw['items']}
            key = 'youtube:'+digest(['channels', params])
            for author in batch:
                self._save('YOUTUBE', author, {'country': by_id.get(author, {}).get('snippet', {}).get('country'),
                    'availability': 'RETURNED' if author in by_id else 'MISSING_CHANNEL'}, key)

    def signals(self, platform, record_id, author_id):
        row = self._rows(platform).get(record_id if platform == 'X' else author_id)
        if not row: return []
        p = json.loads(row['payload_json'])
        if platform == 'X' and p.get('author_id') != author_id: raise SafetyError('foreign metadata author')
        market = self.runtime.repository.project(self.pid)['target_market']
        field, value = ('includes.users[].location', p.get('location')) if platform == 'X' else ('snippet.country', p.get('country'))
        base = {'source_record_id': record_id, 'author_id': author_id,
            'observed_at': row['observed_at'], 'attempt_id': row['attempt_id']}
        result = [{**base, 'scope': 'AUTHOR', 'field_path': field, 'observed_value': value,
            'availability': p['availability'], 'clear_target': clear_target(value, field, market,
                version=self.runtime.config['market_metadata']['version'])}]
        if platform == 'X' and p.get('post_geo'):
            result.append({**base, 'scope': 'POST', 'field_path': 'data[].geo',
                'observed_value': p['post_geo'], 'clear_target': False})
        if platform == 'X' and p.get('post_place'):
            result.append({**base, 'scope': 'POST', 'field_path': 'includes.places[]',
                'observed_value': p['post_place'], 'clear_target': False})
        return [dict(s, signal_id='metadata:'+digest(s)) for s in result]


def calibration_pool(kind, key):
    if kind == 'X': return 'x_retrieval'
    if kind == 'YOUTUBE': return 'youtube_retrieval'
    if key.startswith('findings:live_findings:'): return 'synthesis'
    if key.startswith('youtube:comment_analysis:'): return 'youtube_classification'
    if key.startswith('youtube:'): return 'youtube_planning'
    if key.startswith('x:x_evidence_classification:'): return 'x_classification'
    if key.startswith('shared:shared_interpretation:'): return 'shared_planning'
    return 'unapproved'


def pool_denial(pools, rows, kind, key, microusd):
    if not pools: return ''
    pool = calibration_pool(kind, key)
    if pool not in pools: return 'operation outside calibration envelope'
    held = sum(r['held_microusd'] for r in rows if calibration_pool(r['kind'], r['operation_key']) == pool)
    return 'calibration '+pool+' budget exhausted' if held+microusd > pools[pool] else ''
