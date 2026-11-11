"""Measurement-v2 offline shadow only. No transport, live flag or live-ledger migration.

Known request-specific receipt counts and explicit test-fixture bounds can exercise
interfaces. Unknown model tokenization/framing always refuses admission. This
module is intentionally not imported by the executable provider path.
"""
from dataclasses import dataclass, asdict
from pathlib import Path
import hashlib
import json
import sqlite3
from contextlib import contextmanager
from types import MappingProxyType

VERSION = 'measurement-v2-shadow'
PRICING = 'sol-public-standard-2026-09-12'
MODEL = 'gpt-5.6-sol'
DIMENSIONS = ('serialized_bytes', 'input_tokens', 'output_tokens', 'microusd', 'requests')

class Refused(ValueError):
    pass

def integer(value):
    if type(value) is not int or value < 0:
        raise Refused('missing, negative or non-integer usage/bound')
    return value

def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)

def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()

@dataclass(frozen=True)
class TokenEvidence:
    payload_sha256: str
    tokens: int
    basis: str
    model: str = MODEL

def provider_count_evidence(payload, count_payload, receipt):
    """Offline receipt adapter for the reviewed v1 projection; no provider transport."""
    countable = {'model', 'instructions', 'input', 'reasoning', 'text', 'tools'}
    allowed = countable | {'include', 'store', 'max_output_tokens'}
    if set(payload) - allowed:
        raise Refused('unsupported count projection fields')
    # `include` controls fields returned by generation. The input-token endpoint
    # rejects it and it contributes no prompt/tool tokens, while generation_sha256
    # below still binds the exact generation request that carries it.
    if count_payload != {k: v for k, v in payload.items() if k in countable}:
        raise Refused('count projection mismatch')
    identity = receipt.get('identity', {})
    projection_version = (
        'count-projection-v2-20260913-generation-include-omitted'
        if 'include' in payload else 'count-projection-v1-20260912'
    )
    if (identity.get('generation_sha256') != digest(payload)
            or identity.get('count_projection_sha256') != digest(count_payload)
            or identity.get('model') != MODEL or payload.get('model') != MODEL
            or identity.get('projection_version') != projection_version
            or identity.get('measurement_version') != VERSION
            or identity.get('serialized_bytes') != len(encoded(count_payload).encode())):
        raise Refused('count receipt identity mismatch')
    body = receipt.get('response_json', {})
    tokens = integer(body.get('input_tokens'))
    if (receipt.get('http_status') != 200 or receipt.get('outcome') != 'ACCEPTED'
            or body.get('object') != 'response.input_tokens'
            or receipt.get('input_tokens') != tokens):
        raise Refused('unsuccessful count receipt')
    return TokenEvidence(digest(payload), tokens, 'provider_count_receipt', MODEL)

@dataclass(frozen=True)
class Measurement:
    version: str
    pricing_version: str
    payload_sha256: str
    serialized_bytes: int
    guarded_bytes: int
    input_token_bound: object
    output_token_max: int
    token_basis: str
    reserved_microusd: object


def reserve_price(input_bound, output_max):
    """No cache discount: assume all input at the cache-write premium."""
    i, o = integer(input_bound), integer(output_max)
    return i * (10 if i > 272000 else 5) + o * (30 if i > 272000 else 20)


def usage_price(usage):
    """Cache reads/writes partition input; reasoning is already inside output.

    Missing write/read dimensions are unknown, not assumed zero. The binding of
    provider fields to these disjoint categories requires a supported receipt.
    """
    required = {'input_tokens', 'output_tokens', 'input_tokens_details', 'output_tokens_details'}
    if not isinstance(usage, dict) or not required <= set(usage) or set(usage) - required - {'total_tokens'}:
        raise Refused('unsupported usage dimensions')
    d, r = usage['input_tokens_details'], usage['output_tokens_details']
    if not isinstance(d, dict) or set(d) != {'cached_tokens', 'cache_write_tokens'}:
        raise Refused('cache accounting unverified')
    if not isinstance(r, dict) or set(r) != {'reasoning_tokens'}:
        raise Refused('output accounting unverified')
    i, o = integer(usage['input_tokens']), integer(usage['output_tokens'])
    if 'total_tokens' in usage and integer(usage['total_tokens']) != i + o:
        raise Refused('inconsistent total token usage')
    cached, write, reasoning = integer(d['cached_tokens']), integer(d['cache_write_tokens']), integer(r['reasoning_tokens'])
    if cached + write > i or reasoning > o:
        raise Refused('overlapping or impossible usage dimensions')
    long = i > 272000
    # Tenths of a microdollar preserve the fractional cache-read price; round up once.
    tenths = (i-cached-write)*(80 if long else 40) + cached*(8 if long else 4) + write*(100 if long else 50) + o*(300 if long else 200)
    return {'input_tokens':i, 'output_tokens':o, 'microusd':(tenths+9)//10}


def measure(payload, evidence=None):
    if payload.get('model') != MODEL or payload.get('service_tier', 'default') != 'default':
        raise Refused('unsupported model or pricing tier')
    size = len(encoded(payload).encode())
    maximum = integer(payload.get('max_output_tokens'))
    if not 1 <= maximum <= 128000:
        raise Refused('unsupported model output maximum')
    tokens, basis = None, 'UNVERIFIED_TOKENIZER_AND_FRAMING'
    if evidence is not None:
        if evidence.model != MODEL or evidence.payload_sha256 != digest(payload):
            raise Refused('token evidence does not match exact payload/model')
        if evidence.basis not in {'reconciled_request_receipt', 'offline_test_fixture', 'provider_count_receipt'}:
            raise Refused('unverified token evidence')
        tokens, basis = integer(evidence.tokens), evidence.basis
    return Measurement(VERSION, PRICING, digest(payload), size, size+4096, tokens, maximum, basis,
                       None if tokens is None else reserve_price(tokens, maximum))


def admission(measurement, *, byte_limit, token_limit, output_limit, context_limit=1050000):
    """Independent byte guard remains in addition to token/output/context guards."""
    if measurement.version != VERSION or measurement.pricing_version != PRICING:
        raise Refused("measurement/pricing version mismatch")
    for value in (byte_limit, token_limit, output_limit, context_limit): integer(value)
    if measurement.guarded_bytes > byte_limit:
        raise Refused('independent byte guard')
    if measurement.input_token_bound is None:
        raise Refused('tokenizer/framing unverified')
    if measurement.input_token_bound > token_limit or measurement.output_token_max > output_limit:
        raise Refused('token or output bound')
    if measurement.input_token_bound + measurement.output_token_max > context_limit:
        raise Refused('context bound')
    return dict(serialized_bytes=measurement.serialized_bytes, input_tokens=measurement.input_token_bound,
                output_tokens=measurement.output_token_max, microusd=measurement.reserved_microusd, requests=1)


def pack(items, build_payload, token_evidence, limits):
    """Classification packing uses the same measurement/admission as reservation.

    This function cannot be used for synthesis: call complete_synthesis instead.
    """
    batches, current = [], []
    for item in items:
        candidate = [*current, item]
        payload = build_payload(candidate)
        if "corpus" in json.loads(payload.get("input", "{}")):
            raise Refused("synthesis cannot use a batch packer")
        m = measure(payload, token_evidence(payload))
        try:
            admission(m, **limits)
        except Refused:
            if not current: raise
            prior = build_payload(current)
            admission(measure(prior, token_evidence(prior)), **limits)
            batches.append(current)
            current = [item]
            one = build_payload(current)
            admission(measure(one, token_evidence(one)), **limits)
        else:
            current = candidate
    if current: batches.append(current)
    return batches


def complete_synthesis(payload, eligible_compact_rows, evidence, limits):
    """Enforce exact ordered rows, including every verbatim/provenance field."""
    from audience_intelligence.qualification import unpack_corpus
    body = json.loads(payload['input'])
    items = body.get('corpus')
    if not isinstance(items, list) or len(items) != 1:
        raise Refused('single combined corpus required')
    rows = unpack_corpus(items[0]['evidence_table'])
    ids = [r['evidence_id'] for r in rows]
    if not rows or len(ids) != len(set(ids)) or rows != eligible_compact_rows:
        raise Refused('eligible corpus changed, truncated, duplicated or omitted')
    m = measure(payload, evidence)
    return m, admission(m, **limits)


class ShadowLedger:
    """Atomic isolated ledger; never opens an existing application database."""
    dimensions = DIMENSIONS
    extra_tables = frozenset()

    def __init__(self, path, caps, pools):
        self.path = Path(path)
        if not self.path.name.endswith('.shadow.sqlite3'):
            raise Refused('explicit isolated shadow path required')
        if set(caps) != set(self.dimensions) or not pools:
            raise Refused('complete explicit shadow limits required')
        for n in [*caps.values(), *pools.values()]: integer(n)
        contract = encoded({'version':VERSION,'pricing':PRICING,'caps':dict(caps),'pools':dict(pools)})
        with self.tx() as c:
            tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables - ({'shadow_contract','shadow_attempts'} | set(self.extra_tables)):
                raise Refused('not an isolated shadow database')
            c.execute('CREATE TABLE IF NOT EXISTS shadow_contract (contract TEXT NOT NULL)')
            old = c.execute('SELECT contract FROM shadow_contract').fetchone()
            if old and old[0] != contract: raise Refused('immutable shadow contract')
            if not old:c.execute('INSERT INTO shadow_contract VALUES (?)',(contract,))
            c.execute('CREATE TABLE IF NOT EXISTS shadow_attempts (key TEXT PRIMARY KEY, identity TEXT NOT NULL, scope TEXT NOT NULL, state TEXT NOT NULL, reserved TEXT NOT NULL, actual TEXT, held TEXT NOT NULL, receipt TEXT)')
        self.caps, self.pools = MappingProxyType(dict(caps)), MappingProxyType(dict(pools))

    @contextmanager
    def tx(self):
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            c.execute('BEGIN IMMEDIATE')
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:c.close()

    def totals(self, c, scope=None):
        result = dict.fromkeys(self.dimensions,0)
        for row in c.execute('SELECT state,actual,held FROM shadow_attempts'+(' WHERE scope=?' if scope else ''),(scope,) if scope else ()):
            # Reconciled actual OR outstanding exposure, never both for one attempt.
            values = json.loads(row['actual'] if row['state']=='RECONCILED' else row['held'])
            for k in self.dimensions:result[k]+=values[k]
        return result

    def reserve(self, key, scope, measurement, limits):
        exposure = admission(measurement, **limits)
        identity = digest({'measurement':asdict(measurement),'scope':scope,'limits':limits})
        return self.reserve_exposure(key, scope, exposure, identity)

    def reserve_exposure(self, key, scope, exposure, identity):
        if set(exposure) != set(self.dimensions): raise Refused('exposure dimensions')
        for value in exposure.values(): integer(value)
        with self.tx() as c:
            old = c.execute('SELECT * FROM shadow_attempts WHERE key=?',(key,)).fetchone()
            if old:
                if old['identity'] != identity:raise Refused('idempotency mismatch')
                return old['state']
            if scope not in self.pools:raise Refused('unknown protected pool')
            self.reserve_guard(c, key, scope, exposure)
            # Uncertain/overrun receipts stop the shadow run; no source can hide them.
            if c.execute("SELECT 1 FROM shadow_attempts WHERE state='AMBIGUOUS'").fetchone():
                raise Refused('unresolved exposure')
            totals = self.totals(c)
            if any(totals[k]+exposure[k]>self.caps[k] for k in self.dimensions):raise Refused('aggregate limit')
            if self.totals(c,scope)['microusd']+exposure['microusd']>self.pools[scope]:raise Refused('protected pool')
            c.execute('INSERT INTO shadow_attempts VALUES (?,?,?,?,?,?,?,?)',(key,identity,scope,'RESERVED',encoded(exposure),None,encoded(exposure),None))
            self.reservation_created(c, key)
        return 'RESERVED'

    def reserve_guard(self, connection, key, scope, exposure):
        """Optional prospective resource ring-fence; legacy shadow contract unchanged."""
        return None

    def reservation_created(self, connection, key):
        """Optional atomic transfer hook; historical ledger has no planning holds."""
        return None

    def dispatch_marker(self, key):
        """Simulation marker only; no network function exists."""
        with self.tx() as c:
            r=c.execute('SELECT state FROM shadow_attempts WHERE key=?',(key,)).fetchone()
            if not r or r[0]!='RESERVED':raise Refused('not reservable for simulated dispatch')
            c.execute("UPDATE shadow_attempts SET state='DISPATCHED' WHERE key=?",(key,))

    def cancel(self, key):
        with self.tx() as c:
            r=c.execute('SELECT * FROM shadow_attempts WHERE key=?',(key,)).fetchone()
            if not r:raise Refused('unknown attempt')
            if r['state'] in {'CANCELLED','RECONCILED'}:return r['state']
            if r['state']=='RESERVED':
                c.execute("UPDATE shadow_attempts SET state='CANCELLED',held=? WHERE key=?",(encoded(dict.fromkeys(self.dimensions,0)),key))
                return 'CANCELLED'
            c.execute("UPDATE shadow_attempts SET state='AMBIGUOUS' WHERE key=?",(key,))
            return 'AMBIGUOUS'

    def reconcile(self, key, usage):
        receipt = digest(usage)
        with self.tx() as c:
            r=c.execute('SELECT * FROM shadow_attempts WHERE key=?',(key,)).fetchone()
            if not r:raise Refused('unknown attempt')
            if r['state']=='RECONCILED':
                if r['receipt']!=receipt:raise Refused('reconciliation identity mismatch')
                return 'RECONCILED'
            if r['state']!='DISPATCHED':raise Refused('ambiguous or undispatched attempt cannot release')
            try:actual=usage_price(usage)
            except (Refused,TypeError,KeyError):
                c.execute("UPDATE shadow_attempts SET state='AMBIGUOUS',receipt=? WHERE key=?",(receipt,key))
                return 'AMBIGUOUS'
            reserved=json.loads(r['reserved'])
            actual.update(serialized_bytes=reserved['serialized_bytes'],requests=1)
            overrun=any(actual[k]>reserved[k] for k in self.dimensions)
            state='AMBIGUOUS' if overrun else 'RECONCILED'
            held={k:max(actual[k],reserved[k]) for k in self.dimensions} if overrun else dict.fromkeys(self.dimensions,0)
            c.execute('UPDATE shadow_attempts SET state=?,actual=?,held=?,receipt=? WHERE key=?',(state,encoded(actual),encoded(held),receipt,key))
            return state
