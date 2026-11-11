"""Explicitly gated X/Sol diagnostic built on the Phase 2A safety ledger.

Importing this module, validating its default config, and running preflight do
not load credentials or construct a network transport.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping

from audience_intelligence.environment import load_env_file, require_credentials
from audience_intelligence.production.provider_http import OpenAIResponsesTransport
from audience_intelligence.x_diagnostic.transport import (
    FULL_ARCHIVE_ENDPOINT, LOOKUP_ENDPOINT, POST_FIELDS,
)

from .database import Database, utc_now
from .domain import SourceAllocation
from .live_integration import LiveXAdapter
from .live_safety import (
    AmbiguousDispatchFailure, DispatchLedger, KnownDispatchFailure, LIVE, MODEL, PROFILE, SafetyError,
    digest, encoded,
)
from .repository import Repository

OPENAI_ENDPOINT = OpenAIResponsesTransport.endpoint
LIVE_AUTHORIZATION = "PAID_PHASE2B_DIAGNOSTIC_APPROVED"
PRICING_BASIS = "PM_VERIFIED_2026-09-07_X_POST_READ_OPENAI_STANDARD_SHORT_CONTEXT"
PRICING_VERIFIED_AT = "2026-09-07T07:25:56Z"
ISOLATED_ROOT = Path("var/live_validation/phase2b_20260906").resolve()
X_FULL_ARCHIVE_MIN_START_INTERVAL_SECONDS = 1.25


def _read_response(response: Any) -> Mapping[str, Any]:
    with response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("provider response must be an object")
    return payload


def _http_status(error: urllib.error.HTTPError) -> int:
    return int(getattr(error, "code", 0) or 0)


class OpenAIRawSender:
    """One-attempt raw Responses sender; the ledger owns accounting/replay."""

    def __init__(self, api_key: str, *, endpoint: str, timeout_seconds: int,
                 opener: Callable[..., Any] = urllib.request.urlopen,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        if not api_key or endpoint != OPENAI_ENDPOINT:
            raise SafetyError("OpenAI sender identity is invalid")
        self._key, self.endpoint = api_key, endpoint
        self.timeout_seconds, self._opener = int(timeout_seconds), opener
        self._monotonic = monotonic

    def __call__(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        if (payload.get("model") != MODEL or payload.get("store") is not False
                or payload.get("reasoning") != {"effort": "medium"}
                or payload.get("text", {}).get("verbosity") != "low"):
            raise SafetyError("unapproved Sol request payload")
        tools=payload.get('tools')
        if tools is not None:
            if (tools != [{'type':'web_search'}]
                    or payload.get('include') != ['web_search_call.action.sources']
                    or payload.get('text',{}).get('format',{}).get('name') != 'live_company_understanding'):
                raise SafetyError('unapproved Sol tool payload')
        elif 'include' in payload:
            raise SafetyError('unapproved Sol include payload')
        body = encoded(payload).encode("utf-8")
        request = urllib.request.Request(self.endpoint, data=body, method="POST", headers={
            "Authorization": "Bearer " + self._key,
            "Content-Type": "application/json", "Accept": "application/json",
        })
        started = float(self._monotonic())
        try:
            return _read_response(self._opener(request, timeout=self.timeout_seconds))
        except urllib.error.HTTPError as exc:
            details = self._transport_details("HTTP", started, exc)
            details["http_status"] = _http_status(exc)
            raise KnownDispatchFailure(safe_details=details) from None
        except Exception as exc:
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            if isinstance(reason, (TimeoutError, socket.timeout)):
                category = "TIMEOUT"
            elif isinstance(reason, ssl.SSLError):
                category = "TLS"
            elif isinstance(exc, (urllib.error.URLError, ConnectionError, OSError)):
                category = "CONNECTION"
            else:
                category = "UNKNOWN"
            raise AmbiguousDispatchFailure(
                safe_details=self._transport_details(category, started, exc)
            ) from None

    def _transport_details(self, category: str, started: float, error: Exception) -> dict[str, Any]:
        details: dict[str, Any] = {
            "transport_category": category,
            "elapsed_ms": max(0, round((float(self._monotonic()) - started) * 1000)),
        }
        headers = error.headers if isinstance(error, urllib.error.HTTPError) else {}
        headers = headers or {}
        request_id = (headers.get("x-request-id") or headers.get("openai-request-id")
                      or headers.get("request-id"))
        if request_id:
            candidate = str(request_id).strip()
            if re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", candidate):
                details["provider_request_id"] = candidate
        return details


class XRawReadSender:
    """One-attempt GET sender restricted to the two approved X read endpoints."""

    def __init__(self, bearer_token: str, *, timeout_seconds: int,
                 opener: Callable[..., Any] = urllib.request.urlopen,
                 monotonic: Callable[[], float] = time.monotonic,
                 sleeper: Callable[[float], None] = time.sleep,
                 location_metadata: bool = False) -> None:
        if not bearer_token:
            raise SafetyError("X bearer token is required")
        self._token, self.timeout_seconds, self._opener = bearer_token, int(timeout_seconds), opener
        self._monotonic, self._sleeper = monotonic, sleeper
        self.location_metadata = location_metadata
        self._last_full_archive_start: float | None = None

    def __call__(self, endpoint: str, params: Mapping[str, Any]) -> Mapping[str, Any]:
        if endpoint not in {FULL_ARCHIVE_ENDPOINT, LOOKUP_ENDPOINT}:
            raise SafetyError("unapproved X endpoint")
        from .market_metadata import X_USER_FIELDS
        metadata_fields = (self.location_metadata and params.get('post.fields') == POST_FIELDS+',geo'
            and params.get('expansions') == 'author_id' and params.get('user.fields') == X_USER_FIELDS
            and 'place.fields' not in params)
        legacy_fields = (params.get('post.fields') == POST_FIELDS
            and not any(k in params for k in ('expansions','user.fields','place.fields')))
        if not (metadata_fields or legacy_fields):
            raise SafetyError("unapproved X fields or expansion")
        if endpoint == FULL_ARCHIVE_ENDPOINT:
            if int(params.get("max_results", 0)) != 10:
                raise SafetyError("diagnostic search must reserve exactly ten returned posts")
        else:
            ids = [item for item in str(params.get("ids", "")).split(",") if item]
            if not ids or len(ids) > 10:
                raise SafetyError("diagnostic context lookup exceeds ten posts")
        url = endpoint + "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(url, method="GET", headers={
            "Authorization": "Bearer " + self._token, "Accept": "application/json",
        })
        if endpoint == FULL_ARCHIVE_ENDPOINT:
            self._pace_full_archive_start()
        try:
            return _read_response(self._opener(request, timeout=self.timeout_seconds))
        except urllib.error.HTTPError as exc:
            raise KnownDispatchFailure(safe_details=self._safe_failure(exc)) from None

    def _pace_full_archive_start(self) -> None:
        now = float(self._monotonic())
        if self._last_full_archive_start is not None:
            earliest = self._last_full_archive_start + X_FULL_ARCHIVE_MIN_START_INTERVAL_SECONDS
            if now < earliest:
                self._sleeper(earliest - now)
                now = float(self._monotonic())
                if now < earliest:
                    raise SafetyError("X Full-Archive pacing clock did not advance")
        self._last_full_archive_start = now

    def _safe_failure(self, error: urllib.error.HTTPError) -> Mapping[str, Any]:
        """Extract allowlisted diagnostics without retaining a body or headers."""
        try:
            raw = error.read(16_384)
            payload = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        errors = payload.get("errors")
        first = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}
        details: dict[str, Any] = {"http_status": _http_status(error)}
        for key in ("category", "title", "type"):
            value = first.get(key, payload.get(key))
            if value not in (None, ""):
                details[key] = self._safe_label(value, allow_x_problem_url=key == "type")
        parameter = first.get("parameter", payload.get("parameter"))
        if parameter not in (None, ""):
            candidate = str(parameter).strip()
            details["parameter"] = candidate if re.fullmatch(r"[A-Za-z0-9_.\[\]-]{1,100}", candidate) else "[REDACTED]"
        headers = error.headers or {}
        request_id = (headers.get("x-request-id") or headers.get("x-transaction-id")
                      or headers.get("request-id"))
        if request_id:
            candidate = str(request_id).strip()
            if re.fullmatch(r"[A-Za-z0-9_.:-]{1,256}", candidate):
                details["provider_request_id"] = candidate
        for name in ("x-rate-limit-limit", "x-rate-limit-remaining", "x-rate-limit-reset"):
            value = headers.get(name)
            if value not in (None, ""):
                candidate = str(value).strip()
                if re.fullmatch(r"[0-9]{1,20}", candidate):
                    details[name] = candidate
        return details

    def _safe_label(self, value: Any, *, allow_x_problem_url: bool = False) -> str:
        text = str(value).replace(self._token, "[REDACTED]")
        text = re.sub(r"(?i)bearer\s+\S+|\bsk-[A-Za-z0-9_-]{8,}\b", "[REDACTED]", text)
        text = re.sub(r"@[A-Za-z0-9_]{1,50}", "[REDACTED]", text)
        if allow_x_problem_url:
            parsed = urllib.parse.urlparse(text)
            if (parsed.scheme == "https" and parsed.hostname in {"api.x.com", "api.twitter.com"}
                    and parsed.path.startswith("/2/problems/") and not parsed.query and not parsed.fragment):
                return text[:200]
        text = re.sub(r"https?://\S+", "[REDACTED]", text)
        return " ".join(text.split())[:200]


@dataclass(frozen=True)
class DiagnosticTransports:
    sol: Callable[[Mapping[str, Any]], Mapping[str, Any]]
    x: Callable[[str, Mapping[str, Any]], Mapping[str, Any]]
    provenance: str = "OFFLINE_FAKE"

    def validate(self, config: Mapping[str, Any]) -> None:
        if not callable(self.sol) or not callable(self.x):
            raise SafetyError("diagnostic transports must be callable")
        is_real = self.provenance == "REAL_X_OPENAI"
        if is_real != bool(config["live_execution_enabled"]):
            raise SafetyError("transport provenance does not match the explicit live switch")

    @classmethod
    def real_from_environment(cls, config: Mapping[str, Any], env_file: Path) -> "DiagnosticTransports":
        validate_diagnostic_config(config, require_live=True)
        load_env_file(env_file)
        names = config["credential_names"]
        credentials = require_credentials((names["openai"], names["x"]))
        x_timeout = config["limits"]["request_timeout"]
        sol_timeout = config["limits"]["sol_request_timeout"]
        return cls(
            sol=OpenAIRawSender(credentials[names["openai"]], endpoint=config["endpoints"]["openai"],
                                timeout_seconds=sol_timeout),
            x=XRawReadSender(credentials[names["x"]], timeout_seconds=x_timeout),
            provenance="REAL_X_OPENAI",
        )


def validate_diagnostic_config(config: Mapping[str, Any], *, require_live: bool = False) -> None:
    if config.get("mode") != "X_SOL_DIAGNOSTIC":
        raise SafetyError("explicit X/Sol diagnostic mode required")
    enabled = config.get("live_execution_enabled")
    if type(enabled) is not bool:
        raise SafetyError("live switch must be an explicit boolean")
    if require_live and (enabled is not True or config.get("authorization") != LIVE_AUTHORIZATION):
        raise SafetyError("paid diagnostic remains disabled")
    if not require_live and enabled:
        raise SafetyError("offline preflight refuses a live-enabled config")
    if config.get("provider") != "openai" or config.get("model") != MODEL or config.get("profile") != PROFILE:
        raise SafetyError("exact Sol release identity required")
    if config.get("maximum_retries") != 0 or config.get("fallback") is not False:
        raise SafetyError("diagnostic retries and fallback must be disabled")
    if config.get("endpoints") != {
        "openai": OPENAI_ENDPOINT, "x_search": FULL_ARCHIVE_ENDPOINT, "x_lookup": LOOKUP_ENDPOINT,
    }:
        raise SafetyError("diagnostic endpoint identity mismatch")
    if config.get("credential_names") != {"openai": "OPENAI_API_KEY", "x": "X_BEARER_TOKEN"}:
        raise SafetyError("diagnostic credential-variable identity mismatch")
    pricing = config.get("pricing", {})
    expected_prices = {"basis": PRICING_BASIS, "input_microusd_per_token": 4,
                       "cached_input_microusd_per_token": 0.4,
                       "cache_write_microusd_per_token": 5,
                       "output_microusd_per_token": 20,
                       "reasoning_billed_as": "output_tokens", "x_post_microusd": 5000}
    if any(pricing.get(key) != value for key, value in expected_prices.items()):
        raise SafetyError("missing or changed repository pricing basis")
    verified = pricing.get("current_quote_verified")
    verified_at = pricing.get("verified_at_utc")
    if type(verified) is not bool or not isinstance(verified_at, str):
        raise SafetyError("pricing verification state is invalid")
    if not verified or verified_at != PRICING_VERIFIED_AT:
        raise SafetyError("current provider pricing has not been verified")
    limits = config.get("limits", {})
    required_limits = {"microusd": 2_000_000, "input_tokens": 40_000,
        "output_tokens": 24_000, "posts": 50, "users": 0, "quota": 1,
        "requests": {"SOL": 2, "X": 5}, "duration_seconds": 900,
        "request_timeout": 30, "sol_request_timeout": 300,
        "max_output_tokens": 12_000, "max_input_tokens": 20_000}
    if limits != required_limits:
        raise SafetyError("diagnostic limits must match the reviewed two-dollar envelope")
    x = config.get("x", {})
    roles = {"TOPICAL_ANCHOR", "DIRECT_REPLY_SUPPLEMENT", "QUOTE_CONTRIBUTION", "ANCHOR_CONVERSATION_EXPANSION"}
    if (x.get("page_size") != 10 or x.get("pages") != {role: 1 for role in roles}
            or x.get("max_context_reads") != 10 or x.get("batch_size") != 25
            or x.get("anchors_per_concept") != 3 or x.get("max_per_conversation") != 3):
        raise SafetyError("diagnostic X bounds mismatch")
    research = config.get("research", {})
    if (research.get("topic") != "Financial Freedom" or research.get("target_market") != "India"
            or set(research.get("concept", {})) != {"concept_id", "label", "base_query"}):
        raise SafetyError("diagnostic research identity mismatch")
    query = str(research["concept"]["base_query"])
    if "lang:" in query.casefold() or "is:retweet" in query.casefold():
        raise SafetyError("base query contains an unapproved surface operator")


class DiagnosticRuntime:
    def __init__(self, repository: Repository, config: Mapping[str, Any],
                 dependencies: DiagnosticTransports, root: Path, *, clock=time.time) -> None:
        validate_diagnostic_config(config, require_live=dependencies.provenance == "REAL_X_OPENAI")
        dependencies.validate(config)
        self.repository, self.config, self.dependencies = repository, json.loads(encoded(config)), dependencies
        self.root, self.clock, self.ledgers, self.contexts = root.resolve(), clock, {}, {}
        self.identity = {"config": self.config, "execution_mode": LIVE,
            "transport_provenance": dependencies.provenance,
            "x_post_fields": POST_FIELDS,
            "x_classification_contract": digest(__import__(
                "audience_intelligence.x_diagnostic.classifier", fromlist=["X_CLASSIFICATION_INSTRUCTIONS"]
            ).X_CLASSIFICATION_INSTRUCTIONS)}

    def register(self, project_id: str) -> None:
        directory = self.root / project_id
        directory.mkdir(parents=True, exist_ok=False)
        point = datetime.fromtimestamp(self.clock(), timezone.utc) - timedelta(seconds=30)
        window = {"start": (point - timedelta(days=365)).isoformat(), "end": point.isoformat()}
        with self.repository.database.transaction() as connection:
            connection.execute("INSERT INTO live_runs VALUES (?,?,?,?,?,?,?)", (
                project_id, encoded(self.identity), digest(self.identity), encoded(self.config["limits"]),
                encoded(window), str(directory), self.clock() + self.config["limits"]["duration_seconds"],
            ))
            self.repository._append_ledger(connection, project_id, None, "PHASE2B_DIAGNOSTIC_REGISTERED", {
                "identity_hash": digest(self.identity), "window": window,
                "maximum_posts": 50, "maximum_retries": 0, "maximum_microusd": 2_000_000,
            })
        self._set_context(project_id)

    def _set_context(self, project_id: str) -> None:
        research = self.config["research"]
        self.contexts[project_id] = {"interpreted_topic": research["topic"],
                                     "concepts": [research["concept"]]}

    def ledger(self, project_id: str) -> DispatchLedger:
        if project_id not in self.ledgers:
            self.ledgers[project_id] = DispatchLedger(self.repository, project_id, self.identity, clock=self.clock)
        return self.ledgers[project_id]

    def run_info(self, project_id: str) -> Mapping[str, Any]:
        with self.repository.database.connect() as connection:
            row = connection.execute("SELECT * FROM live_runs WHERE project_id=?", (project_id,)).fetchone()
        if not row:
            raise SafetyError("diagnostic run is not registered")
        return dict(row)

    def exposure(self, **values: int) -> Mapping[str, int]:
        result = dict(microusd=0, input_tokens=0, output_tokens=0, posts=0, users=0, quota=0,
                      timeout=self.config["limits"]["request_timeout"])
        result.update(values)
        return result

    def admit(self, project_id: str, row: Any, item_id: str) -> None:
        from .live_integration import LiveRuntime
        return LiveRuntime.admit(self, project_id, row, item_id)


class DiagnosticSession:
    def __init__(self, config: Mapping[str, Any], database_path: Path, output_root: Path,
                 dependencies: DiagnosticTransports, *, clock=time.time) -> None:
        database_path, output_root = database_path.resolve(), output_root.resolve()
        if not database_path.is_relative_to(ISOLATED_ROOT) or not output_root.is_relative_to(ISOLATED_ROOT):
            raise SafetyError("Phase 2B diagnostic paths must remain under the isolated QA root")
        self.database = Database(database_path)
        self.database.migrate()
        self.repository = Repository(self.database)
        self.runtime = DiagnosticRuntime(self.repository, config, dependencies, output_root, clock=clock)

    def project_id(self) -> str:
        with self.database.connect() as connection:
            row = connection.execute("SELECT project_id FROM live_runs ORDER BY rowid LIMIT 1").fetchone()
        if row:
            project_id = str(row["project_id"])
            self.runtime._set_context(project_id)
            self.runtime.ledger(project_id)
            return project_id
        user_id = self.repository.create_admin(
            "phase2b-diagnostic@example.test", "Phase 2B diagnostic", "no-interactive-login",
            workspace_name="Isolated Phase 2B QA", per_user_limit=1, global_limit=1, cost_ceiling_usd=2.0,
        )
        user = self.repository.user_by_email("phase2b-diagnostic@example.test")
        if not user or user["id"] != user_id:
            raise SafetyError("isolated diagnostic user creation failed")
        research = self.runtime.config["research"]
        allocation = SourceAllocation(
            platform="X", assigned_depth=50, reason="Bounded Phase 2B X/Sol diagnostic",
            maximum_topup=0, config_snapshot={"identity": self.runtime.identity, "supports_coordinator_topup": False},
            model_snapshot={"provider": "openai", "model": MODEL, "profile": PROFILE},
            spend_snapshot={"maximum_microusd": 2_000_000, "maximum_posts": 50},
        )
        project_id, _ = self.repository.create_project_with_plan(
            user=user, company_name=research["company_name"], sector_context=research["sector_context"],
            topic=research["topic"], target_market=research["target_market"], depth=50,
            interpretation={"execution_mode": LIVE, "diagnostic": "X_SOL_PHASE2B"},
            allocations=[allocation], allocator_label="Fixed bounded X/Sol diagnostic", cost_purpose="TEST",
            execution_mode=LIVE,
        )
        self.runtime.register(project_id)
        return project_id

    def run(self) -> Mapping[str, Any]:
        project_id = self.project_id()
        job = self.repository.jobs(project_id)[0]
        if job["status"] in {"COMPLETED", "EXHAUSTED_PARTIAL"}:
            return self.summary(project_id)
        adapter = LiveXAdapter(self.runtime)
        with self.runtime.ledger(project_id).owner():
            if self.repository.start_job(str(job["id"])) is False:
                raise SafetyError("diagnostic project does not permit dispatch")
            try:
                result = adapter.run(project_id=project_id, job_id=str(job["id"]), assigned_depth=50,
                    repository=self.repository, progress=lambda stage, checkpoint, elapsed:
                    self.repository.update_job_progress(str(job["id"]), stage_seq=stage,
                                                        checkpoint=checkpoint, elapsed_seconds=elapsed))
                self.repository.complete_job(str(job["id"]), status=result.status,
                                             reason=result.exhaustion_reason)
            except Exception as exc:
                self.repository.complete_job(str(job["id"]), status="FAILED",
                                             error=f"{type(exc).__name__}: diagnostic stopped")
                raise
        return self.summary(project_id)

    def summary(self, project_id: str) -> Mapping[str, Any]:
        with self.database.connect() as connection:
            attempts = list(connection.execute(
                "SELECT kind,status,held_microusd FROM live_attempts WHERE project_id=?", (project_id,)
            ))
        evidence = self.repository.all_evidence(project_id)
        return {"project_id": project_id, "status": self.repository.jobs(project_id)[0]["status"],
            "evidence_count": len(evidence), "primary_count": sum(row["classification"] == "PRIMARY" for row in evidence),
            "attempts": len(attempts), "held_microusd": sum(int(row["held_microusd"]) for row in attempts)}


def load_config(path: Path) -> Mapping[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise SafetyError("diagnostic config must be an object")
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bounded X/Sol diagnostic (disabled by default)")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--execute-live", action="store_true")
    parser.add_argument("--authorization", default="")
    args = parser.parse_args(argv)
    config = load_config(args.config)
    if not args.execute_live:
        validate_diagnostic_config(config)
        print(json.dumps({"status": "OFFLINE_PREFLIGHT_ONLY", "live_execution_enabled": False,
                          "maximum_posts": 50, "maximum_retries": 0, "maximum_spend_usd": 2.0}))
        return 0
    if args.authorization != LIVE_AUTHORIZATION:
        raise SafetyError("separate paid Phase 2B authorization is required")
    dependencies = DiagnosticTransports.real_from_environment(config, args.env_file)
    session = DiagnosticSession(config, args.database, args.output_root, dependencies)
    print(json.dumps(session.run(), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
