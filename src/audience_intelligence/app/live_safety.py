"""Durable dispatch guard. No environment/credential loading or network construction."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
from pathlib import Path
import threading
import time
import uuid
from typing import Any, Callable, Mapping

from .database import utc_now

MODEL = 'gpt-5.6-sol'
PROFILE = {'profile_id': 'sol_release_medium', 'parameters': {
    'reasoning_effort': 'medium', 'text_verbosity': 'low'}}
LIVE = 'LIVE_VALIDATION'


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


class SafetyError(RuntimeError):
    pass


class CollectionBudgetExhausted(SafetyError):
    """Pre-dispatch source pool exhaustion, with no ambiguous provider outcome."""
    pass


class OwnershipError(SafetyError):
    pass


class KnownDispatchFailure(SafetyError):
    """The provider returned a definite terminal HTTP response."""

    def __init__(self, message: str = "known provider failure", *, safe_details=None):
        super().__init__(message)
        allowed = {
            "http_status", "category", "title", "type", "parameter", "provider_request_id",
            "x-rate-limit-limit", "x-rate-limit-remaining", "x-rate-limit-reset",
            "transport_category", "elapsed_ms",
        }
        self.safe_details = {
            key: value for key, value in dict(safe_details or {}).items()
            if key in allowed and value not in (None, "")
        }


class AmbiguousDispatchFailure(SafetyError):
    """A sanitized transport failure whose provider-side outcome is unknown."""

    def __init__(self, *, safe_details=None):
        super().__init__("ambiguous transport failure")
        allowed = {"transport_category", "elapsed_ms", "http_status", "provider_request_id"}
        self.safe_details = {
            key: value for key, value in dict(safe_details or {}).items()
            if key in allowed and value not in (None, "")
        }


class UnavailableError(SafetyError):
    pass


@dataclass(frozen=True)
class OfflineTransports:
    """Explicit offline-only capability; no CLI can construct real network clients.

    Senders receive only a public request, never credentials. A separately reviewed
    paid authorization boundary is deliberately required before network wiring.
    """
    sol: Callable
    youtube: Callable
    x: Callable
    offline_only: bool = True

    def validate(self):
        if self.offline_only is not True or not all(callable(v) for v in (self.sol, self.youtube, self.x)):
            raise SafetyError('Phase 2A accepts explicit offline transports only')


#: Dimensions released on a validated reconciliation. `users` is included for
#: completeness; `microusd` is handled separately by `held_microusd`, which already
#: settled correctly before this change.
RELEASABLE_DIMENSIONS = ('input_tokens','output_tokens','posts','users','quota')


def _current_exposure(row):
    """Outstanding exposure for one attempt.

    ``exposure_json`` is the immutable original reservation, kept for audit.
    ``current_exposure_json`` is written once, on a validated reconciliation, with
    the attempt's actual usage. Until then the full reservation stands, which is
    what every non-success state must keep.
    """
    try:
        settled = row['current_exposure_json']
    except (KeyError, IndexError):
        settled = None
    return json.loads(settled) if settled else json.loads(row['exposure_json'])


class DispatchLedger:
    def __init__(self, repository, project_id, identity, *, clock=time.time):
        self.repository = repository
        self.database = repository.database
        self.project_id = project_id
        self.identity = identity
        self.clock = clock
        self._owned = False
        self._lock = threading.Lock()
        self._check_identity()

    def _run(self, connection):
        row = connection.execute('SELECT * FROM live_runs WHERE project_id=?', (self.project_id,)).fetchone()
        if not row or row['identity_hash'] != digest(self.identity):
            raise SafetyError('live resume identity mismatch')
        from .deadline_amendment import effective_run
        return effective_run(connection,row)

    def _check_identity(self):
        with self.database.connect() as c:
            self._run(c)

    @contextmanager
    def owner(self):
        # One OS-held lock for the entire database; OS releases it after a crash.
        # The file remains, but its existence never grants ownership.
        with self._lock:
            if self._owned:
                raise OwnershipError('another execution owner is active')
            handle = Path(str(self.database.path)+'.dispatch-owner').open('a')
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                handle.close()
                raise OwnershipError('another execution owner is active') from None
            self._owned = True
        try:
            self._check_identity()
            with self.database.transaction() as c:
                rows = c.execute("SELECT id FROM live_attempts WHERE project_id=? AND status='DISPATCHED'", (self.project_id,)).fetchall()
                for row in rows:
                    self._state(c, row['id'], 'AMBIGUOUS', error='owner recovery found unknown outcome')
            yield self
        finally:
            with self._lock:
                self._owned = False
                fcntl.flock(handle, fcntl.LOCK_UN)
                handle.close()

    def _state(self, c, attempt, state, **fields):
        keys = ['status', *fields]
        c.execute('UPDATE live_attempts SET '+','.join(k+'=?' for k in keys)+' WHERE id=?',
                  (state, *fields.values(), attempt))
        c.execute('INSERT INTO live_attempt_events(attempt_id,state,created_at) VALUES (?,?,?)',
                  (attempt, state, utc_now()))

    def _deny_reason(self, c, run, exposure, kind, key=''):
        if not self._owned:
            return 'dispatch owner required'
        project = c.execute('SELECT status,execution_mode FROM research_projects WHERE id=?', (self.project_id,)).fetchone()
        if project['execution_mode'] != LIVE or project['status'] in {'FAILED','CANCELLED','CANCEL_REQUESTED'}:
            return 'project cancelled, failed or not live'
        if self.clock()+exposure['timeout'] >= run['deadline']:
            return 'deadline prevents dispatch'
        # An UNDIAGNOSED outcome freezes the whole project. AMBIGUOUS means the
        # provider outcome is genuinely unknown — the request may have been served,
        # charged and lost — so nothing anywhere may dispatch again. DENIED and
        # CANCELLED_BEFORE_DISPATCH are the ledger's own refusals. This set is
        # deliberately project-wide and must stay that way.
        if c.execute("SELECT 1 FROM live_attempts WHERE project_id=? AND status IN ('AMBIGUOUS','DENIED','CANCELLED_BEFORE_DISPATCH')", (self.project_id,)).fetchone():
            return 'prior unsafe attempt prevents new dispatch'
        # A DIAGNOSED outcome is terminal for its own source only. FAILED_KNOWN means
        # the provider gave an attributable answer — an HTTP 400, a 403 — so the
        # outcome is known, the exposure is still conservatively retained, and the
        # attempt is still never redispatched. What it carries no information about is
        # a *different* source's health. Blocking one source because another made a
        # syntax error is not spend protection: it breaks the source-isolation
        # invariant, that one source failing must not terminate the other's work.
        # Paid smoke run 2 is the evidence — an X 400 denied YouTube's already
        # reserved first request, and YouTube has still never dispatched.
        # A shared-stage failure is the exception: both sources depend on it.
        if self._known_failure_scope_blocks(c, key):
            return 'prior known failure for this source prevents new dispatch'
        limits = json.loads(run['limits_json'])
        if kind not in limits['requests']:
            return 'unknown operation kind'
        rows = c.execute("SELECT * FROM live_attempts WHERE project_id=? AND status NOT IN ('DENIED','CANCELLED_BEFORE_DISPATCH')", (self.project_id,)).fetchall()
        if sum(r['held_microusd'] for r in rows)+exposure['microusd'] > limits['microusd']:
            return 'shared monetary cap'
        if sum(r['kind']==kind for r in rows)+1 > limits['requests'][kind]:
            return 'request cap'
        # Named `dimension`, not `key`: `key` is now this method's operation-key
        # parameter and must not be shadowed.
        # CURRENT outstanding exposure, not every reservation ever made. A reconciled
        # attempt carries its actual usage in current_exposure_json; an unreconciled
        # one still holds its full original reservation because that column is NULL.
        for dimension in ('input_tokens','output_tokens','posts','users','quota'):
            if sum(_current_exposure(r)[dimension] for r in rows)+exposure[dimension] > limits[dimension]:
                return dimension+' cap'
        from .market_metadata import enabled as metadata_enabled, pool_denial
        config = self.identity.get('config', {})
        denial = pool_denial(limits.get('calibration_pools_microusd'), rows, kind, key, exposure['microusd'])
        if denial: return denial
        if exposure['users'] and not (kind == 'X' and key.startswith('x:') and metadata_enabled(config)):
            return 'User/profile resources forbidden'
        return ''

    @staticmethod
    def _scope(key):
        """The source an operation belongs to: 'x', 'youtube' or 'shared'.

        Operation keys are namespaced by source ('x:...', 'youtube:...',
        'shared:...'), which is the only place the source survives into the ledger:
        ``kind`` is the transport ('SOL', 'X', 'YOUTUBE') and both sources issue SOL
        calls, so ``kind`` cannot separate them.
        """
        return str(key).split(':', 1)[0]

    def _known_failure_scope_blocks(self, c, key):
        """True when a prior known failure forbids dispatching this operation.

        Blocks the failed source's own further dispatch, and nothing else — except a
        shared-stage failure, which is a prerequisite for both sources and so blocks
        everything.
        """
        scope = self._scope(key)
        rows = c.execute(
            "SELECT operation_key FROM live_attempts WHERE project_id=? AND status='FAILED_KNOWN'",
            (self.project_id,)).fetchall()
        return any(self._scope(row['operation_key']) in {'shared', scope} for row in rows)

    def execute(self, key, kind, request, exposure, send, usage, validate):
        """Cache only a known response; never replay a dispatched unknown attempt.

        All dimensions are conservative cumulative reservations. Only dollar
        exposure may be reduced after successful validation and known accounting.
        """
        required = {'microusd','input_tokens','output_tokens','posts','users','quota','timeout'}
        if set(exposure) != required or any(type(v) is not int or v < 0 for v in exposure.values()) or exposure['timeout'] <= 0:
            raise SafetyError('unknown or invalid maximum exposure')
        request_hash = digest({'request':request,'identity':self.identity,'kind':kind,'exposure':exposure})
        attempt = uuid.uuid4().hex
        denied = ''
        cached = None
        with self.database.transaction() as c:
            run = self._run(c)
            old = c.execute('SELECT * FROM live_attempts WHERE project_id=? AND operation_key=?', (self.project_id,key)).fetchone()
            if old:
                if old['request_hash'] != request_hash:
                    raise SafetyError('attempt resume request mismatch')
                if old['status'] == 'SUCCEEDED_RECONCILED':
                    return json.loads(old['response_json'])
                if old['status'] == 'RECEIVED':
                    if not self._owned:
                        raise SafetyError('dispatch owner required')
                    cached = json.loads(old['response_json'])
                    attempt = old['id']
                else:
                    raise SafetyError('attempt is not safe to replay: '+old['status'])
            else:
                denied = self._deny_reason(c,run,exposure,kind,key)
                # Columns are named, not positional: the table gained
                # current_exposure_json in migration 008 and a bare VALUES(...) would
                # silently depend on column order forever after.
                c.execute('INSERT INTO live_attempts(id,project_id,operation_key,kind,request_hash,'
                          'exposure_json,status,response_json,usage_json,held_microusd,error,'
                          'current_exposure_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                          (attempt,self.project_id,key,kind,request_hash,encoded(exposure),'RESERVED',
                           None,None,0 if denied else exposure['microusd'],'',None))
                self._state(c,attempt,'DENIED' if denied else 'RESERVED',error=denied)
        if denied:
            raise SafetyError(denied)
        if cached is None:
            with self.database.transaction() as c:
                run = self._run(c)
                p = c.execute('SELECT status FROM research_projects WHERE id=?',(self.project_id,)).fetchone()
                if not self._owned or p['status'] in {'CANCEL_REQUESTED','CANCELLED','FAILED'} or self.clock()+exposure['timeout'] >= run['deadline']:
                    self._state(c,attempt,'CANCELLED_BEFORE_DISPATCH',held_microusd=0)
                    cancelled = True
                else:
                    self._state(c,attempt,'DISPATCHED')
                    cancelled = False
            if cancelled:
                raise SafetyError('cancelled before dispatch')
            try:
                cached = send()
                raw = encoded(cached)
                with self.database.transaction() as c:
                    self._state(c,attempt,'RECEIVED',response_json=raw)
            except KnownDispatchFailure as exc:
                failure = {"failure": "KNOWN_TERMINAL_PROVIDER_RESPONSE", **exc.safe_details}
                with self.database.transaction() as c:
                    self._state(c,attempt,'FAILED_KNOWN',error=encoded(failure))
                raise SafetyError('known provider failure; no retry') from None
            except AmbiguousDispatchFailure as exc:
                failure = {"failure": "AMBIGUOUS_TRANSPORT_OUTCOME", **exc.safe_details}
                with self.database.transaction() as c:
                    self._state(c,attempt,'AMBIGUOUS',error=encoded(failure))
                raise SafetyError('unknown transport outcome; no retry') from None
            except BaseException:
                with self.database.transaction() as c:
                    self._state(c,attempt,'AMBIGUOUS',error='unknown transport outcome; full reservation retained')
                raise SafetyError('unknown transport outcome; no retry') from None
        try:
            actual = usage(cached)
            # Missing usage is UNKNOWN, never zero. Malformed, negative or
            # non-integer usage is equally unknown. Neither releases anything.
            if set(actual) != {'microusd','input_tokens','output_tokens','posts','users','quota'}:
                raise SafetyError('missing usage dimension')
            if any(type(v) is not int or v < 0 for v in actual.values()):
                raise SafetyError('invalid usage')
            # Receipt and usage are durable BEFORE identity/schema validation.
            with self.database.transaction() as c:
                self._state(c,attempt,'RECEIVED',usage_json=encoded(actual))
        except Exception:
            with self.database.transaction() as c:
                self._state(c,attempt,'AMBIGUOUS',error='unknown or out-of-bound usage')
            raise SafetyError('unknown usage; reservation retained') from None
        # Actuals are NEVER clamped down to the reservation. If a provider reported
        # more than was reserved, the real figure is what gets recorded — exposure
        # can increase, not only decrease — and dispatch then stops under the
        # existing unsafe-attempt policy rather than pretending the overrun did not
        # happen.
        overrun = sorted(k for k,v in actual.items() if v > exposure[k])
        if overrun:
            with self.database.transaction() as c:
                self._state(c,attempt,'AMBIGUOUS',
                            usage_json=encoded(actual),
                            current_exposure_json=encoded({k:actual[k] for k in RELEASABLE_DIMENSIONS}),
                            held_microusd=max(actual['microusd'],exposure['microusd']),
                            error='usage exceeded reservation: '+','.join(overrun))
            raise SafetyError('usage exceeded reservation; real usage recorded') from None
        try:
            validate(cached)
        except Exception:
            with self.database.transaction() as c:
                self._state(c,attempt,'FAILED_KNOWN',error='response contract rejected; full reservation retained')
            raise SafetyError('response contract rejected; no retry') from None
        # ONE indivisible reconciliation: actual usage, dollar exposure, resource
        # exposure, status and the audit event all commit together, or none do.
        # `transaction()` opens its own connection and BEGIN IMMEDIATE, so this
        # read-then-write is serialized against a concurrent reservation.
        with self.database.transaction() as c:
            self._state(c,attempt,'SUCCEEDED_RECONCILED',
                        usage_json=encoded(actual),
                        current_exposure_json=encoded({k:actual[k] for k in RELEASABLE_DIMENSIONS}),
                        held_microusd=actual['microusd'])
        return cached


#: The only two authorizations that may compose a live runtime. Anything else is
#: refused. The offline branch is unchanged; the paid branch additionally demands
#: the explicit enabled switch, the verified real pricing basis and the Phase 2C
#: database root. Credentials alone can never open either path.
OFFLINE_AUTHORIZATION = 'OFFLINE_ONLY'
PHASE2C_AUTHORIZATION = 'PAID_PHASE2C_DEPTH1000_APPROVED'
OFFLINE_PRICING_BASIS = 'OFFLINE_FAKE_NOT_FOR_BILLING'
PHASE2C_PRICING_BASIS = 'VERIFIED_REAL_2026_09_07'
PHASE2C_DATABASE_ROOT = 'var/live_validation/phase2c_20260908'
#: Depth-1,000 is the target run; 250 is the approved cheap combined smoke run
#: (founder decision D5) that proves YouTube's first real dispatch. No other
#: depth composes under the paid authorization.
#: 150 is the smoke-run-5 balanced split (YouTube 100 / X 50). X discovery is bounded
#: by concept count, not by allocation, so X yields ~4 PRIMARY whatever it is given;
#: halving YouTube improves the PRIMARY balance from 34:4 to ~17:4 and therefore the
#: chance that a single Finding cites both sources, while costing roughly half.
PHASE2C_SUPPORTED_DEPTHS = (150, 250, 1000)


def phase2c_authorized(config):
    """True only for a fully armed paid Phase 2C configuration."""
    return (config.get('authorization') == PHASE2C_AUTHORIZATION
            and config.get('live_execution_enabled') is True)


def validate_live_config(config):
    from audience_intelligence.qualification import enabled
    enabled(config)
    if 'depth_contract' in config:
        from audience_intelligence.depth import enabled as screened, allocation as allocate
        if not screened(config) or not enabled(config):
            raise SafetyError('screened depth requires known qualification and counting contracts')
        if allocate(config, sum(config['allocation'].values())) != config['allocation']:
            raise SafetyError('screened allocation differs from configured source weights')
    allocation = config.get('allocation', {})
    topups = config.get('source_topup_limits', {})
    if (set(topups) - set(allocation) or any(type(v) is not int or v < 0
            or v > sum(n for k,n in allocation.items() if k != source)
            for source,v in topups.items())):
        raise SafetyError('source redistribution exceeds donated allocation')
    authorization = config.get('authorization')
    if config.get('mode') != LIVE or authorization not in (OFFLINE_AUTHORIZATION, PHASE2C_AUTHORIZATION):
        raise SafetyError('explicit offline live-validation mode required')
    paid = authorization == PHASE2C_AUTHORIZATION
    if paid and config.get('live_execution_enabled') is not True:
        raise SafetyError('paid Phase 2C requires the explicit live execution switch')
    if not paid and config.get('live_execution_enabled'):
        raise SafetyError('offline validation must not enable live execution')
    if config.get('provider') != 'openai' or config.get('model') != MODEL or config.get('profile') != PROFILE or config.get('maximum_retries') != 0:
        raise SafetyError('exact Sol release profile and zero retries required')
    if config.get('fallback') is not False or config.get('demo_preview'):
        raise SafetyError('fallback/fixture configuration forbidden')
    pricing = config.get('pricing',{})
    if pricing.get('basis') != (PHASE2C_PRICING_BASIS if paid else OFFLINE_PRICING_BASIS):
        raise SafetyError('Phase 2A requires fake prices, not an approved live price')
    for key in ('input_microusd_per_token','output_microusd_per_token','x_post_microusd','youtube_request_microusd'):
        if type(pricing.get(key)) is not int or pricing[key] < 0:
            raise SafetyError('missing or invalid price: '+key)
    if not pricing['input_microusd_per_token'] or not pricing['output_microusd_per_token'] or not pricing['x_post_microusd']:
        raise SafetyError('unknown model/post price')
    limits = config['limits']
    for key in ('microusd','input_tokens','output_tokens','posts','quota','duration_seconds','request_timeout','max_output_tokens','max_input_tokens'):
        if type(limits.get(key)) is not int or limits[key] <= 0:
            raise SafetyError('invalid limit: '+key)
    from .market_metadata import enabled as metadata_enabled
    metadata = metadata_enabled(config)
    valid_users = (type(limits.get('users')) is int and 0 < limits['users'] <= limits['posts']) if metadata else limits.get('users') == 0
    if not valid_users or set(limits['requests']) != {'SOL','X','YOUTUBE'} or any(type(v) is not int or v <= 0 for v in limits['requests'].values()):
        raise SafetyError('invalid resource/request limits')
    for stage, value in limits.get('stage_output_ceilings', {}).items():
        if stage not in {'source_relevance','comment_analysis','x_evidence_classification'} or type(value) is not int or not 1 <= value <= limits['max_output_tokens']:
            raise SafetyError('invalid lower stage output bound')
    supported = PHASE2C_SUPPORTED_DEPTHS if paid else (1000,)
    if (set(config['allocation']) != {'YOUTUBE','X'}
            or sum(config['allocation'].values()) not in supported
            or min(config['allocation'].values()) <= 0):
        raise SafetyError('only combined depth 1000 is supported')
    if paid:
        _validate_phase2c_budgets(config)

    # Source bounds are validated offline; pricing/entitlement is never probed.
    from audience_intelligence.production.config import ProductionConfig
    yt = ProductionConfig.from_mapping(config['youtube'])
    if yt.provider != 'openai' or yt.model != MODEL or yt.maximum_retries != 0:
        raise SafetyError('YouTube configuration must use the exact Sol release')
    x = config['x']
    roles = {'TOPICAL_ANCHOR','DIRECT_REPLY_SUPPLEMENT','QUOTE_CONTRIBUTION','ANCHOR_CONVERSATION_EXPANSION'}
    if set(x['pages']) != roles or any(type(n) is not int or n <= 0 for n in x['pages'].values()):
        raise SafetyError('invalid X pagination bounds')
    if not 10 <= x['page_size'] <= 100 or any(type(x[k]) is not int or x[k] <= 0 for k in ('batch_size','anchors_per_concept','max_per_conversation')) or type(x['max_context_reads']) is not int or x['max_context_reads'] < 0:
        raise SafetyError('invalid X request bounds')
    quota_keys = {'search','videos','commentThreads'} | ({'channels'} if metadata else set())
    if set(config['youtube_quota']) != quota_keys or any(type(v) is not int or v <= 0 for v in config['youtube_quota'].values()):
        raise SafetyError('unknown YouTube quota basis')
    validate_calibration_envelope(config)


def _validate_phase2c_budgets(config):
    """Ring-fenced sub-budgets (founder decision D4) and the per-stage Sol bound.

    The shared hard cap stays the outer bound the ledger enforces atomically. The
    sub-budgets exist so a research overrun can never make the three downstream
    generations undispatchable. Nothing here relaxes an existing control.
    """
    # Founder decision D7: the two runs carry separate caps and never share a pool.
    # `active_run` names the single armed profile; every active value must equal
    # that profile exactly, so arming one run cannot arm or fund the other.
    runs = config.get('runs')
    if not isinstance(runs, dict) or set(runs) != {'smoke', 'depth1000'}:
        raise SafetyError('Phase 2C requires exactly the smoke and depth1000 run profiles')
    active = config.get('active_run')
    if active not in runs:
        raise SafetyError('Phase 2C requires active_run to name one armed run profile')
    profile = runs[active]
    for key in ('microusd', 'downstream_microusd'):
        if type(profile.get(key)) is not int or profile[key] < 0:
            raise SafetyError('invalid Phase 2C run profile budget: ' + key)
    if config['allocation'] != profile['allocation']:
        raise SafetyError('active allocation must match the armed run profile')
    if config['limits']['microusd'] != profile['microusd']:
        raise SafetyError('active hard cap must match the armed run profile')
    ceiling = profile.get('youtube_max_model_spend_usd')
    if not isinstance(ceiling, (int, float)) or ceiling <= 0:
        raise SafetyError('invalid Phase 2C YouTube model-spend ceiling')
    if config['youtube']['max_model_spend_usd'] != ceiling:
        raise SafetyError('active YouTube model-spend ceiling must match the armed run profile')
    if config.get('cost_purpose') != 'PHASE2C_LIVE':
        raise SafetyError('the paid Phase 2C path must declare the PHASE2C_LIVE cost purpose')

    budgets = config.get('budgets')
    if not isinstance(budgets, dict):
        raise SafetyError('Phase 2C requires explicit ring-fenced budgets')
    if type(budgets.get('total_microusd')) is not int or budgets['total_microusd'] <= 0:
        raise SafetyError('invalid Phase 2C budget: total_microusd')
    if budgets['total_microusd'] != config['limits']['microusd']:
        raise SafetyError('Phase 2C budget total must equal the armed hard cap')
    if budgets.get('downstream_microusd') != profile['downstream_microusd']:
        raise SafetyError('the downstream ring-fence must match the armed run profile')
    if budgets['downstream_microusd'] >= budgets['total_microusd']:
        raise SafetyError('the downstream ring-fence must be a strict subset of the cap')
    downstream = budgets.get('downstream_requests', {})
    if type(downstream.get('SOL')) is not int or downstream['SOL'] <= 0:
        raise SafetyError('Phase 2C requires a ring-fenced downstream Sol request budget')
    if downstream['SOL'] >= config['limits']['requests']['SOL']:
        raise SafetyError('downstream Sol budget must be a strict subset of the run budget')
    # Per-stage packing bound stays independent of the run-level request budget
    # (founder decision D1 sizes the run budget; D2 keeps per-request tokens frozen).
    stage = config['limits'].get('max_requests_per_sol_stage')
    if type(stage) is not int or stage <= 0 or stage > config['limits']['requests']['SOL']:
        raise SafetyError('invalid per-stage Sol request bound')
    if config['limits'].get('max_input_tokens') != 20000:
        raise SafetyError('the 20,000 estimated-input-token request bound is frozen')


def validate_calibration_envelope(config):
    from .market_metadata import enabled as metadata_enabled
    pools = config['limits'].get('calibration_pools_microusd')
    if not pools: return
    expected = {'x_retrieval','youtube_retrieval','shared_planning','youtube_planning',
                'youtube_classification','x_classification','synthesis'}
    if (set(pools) != expected or any(type(v) is not int or v < 0 for v in pools.values())
            or sum(pools.values()) != config['limits']['microusd']
            or config['limits']['microusd'] != 4000000):
        raise SafetyError('invalid $4 calibration reservations')
    if not metadata_enabled(config): raise SafetyError('calibration requires versioned metadata semantics')
    m = config['market_metadata']
    if (type(m.get('youtube_max_authors')) is not int or not 1 <= m['youtube_max_authors'] <= 300
            or type(m.get('youtube_max_lookup_requests')) is not int or not 1 <= m['youtube_max_lookup_requests'] <= 12
            or config['pricing'].get('x_user_microusd') != 10000
            or config['youtube_quota'].get('channels') != 1):
        raise SafetyError('unknown or unbounded metadata cost')
    x = config['x']
    if x.get('max_concepts') != 2 or x['max_context_reads'] != 0 or any(v != 1 for v in x['pages'].values()) or x['page_size'] != 10:
        raise SafetyError('unreviewed calibration X envelope')
    if 80*(config['pricing']['x_post_microusd']+config['pricing']['x_user_microusd']) > pools['x_retrieval']:
        raise SafetyError('X resources exceed retrieval pool')
    synthesis = (config['limits']['stage_input_ceilings']['live_findings']*config['pricing']['input_microusd_per_token']
                 + config['limits']['max_output_tokens']*config['pricing']['output_microusd_per_token'])
    if pools['synthesis'] < synthesis: raise SafetyError('single synthesis not reserved')
    batch_max = config['limits']['max_input_tokens']*config['pricing']['input_microusd_per_token'] + config['limits']['max_output_tokens']*config['pricing']['output_microusd_per_token']
    if any(pools[k] < batch_max for k in ('youtube_classification','x_classification','shared_planning','youtube_planning')):
        raise SafetyError('classification/planning request cannot be reserved')
