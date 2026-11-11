"""Real provider transports for the approved paid Phase 2C run.

Construction is inert: nothing here opens a socket until a guarded wrapper calls
one of the three callables, and a guarded wrapper only exists once
``validate_live_config`` has accepted the exact Phase 2C authorization together
with the explicit live-execution switch.

The three callables satisfy the dependency contract the guarded wrappers already
expect (``sol(payload)``, ``youtube(resource, params)``, ``x(endpoint, params)``),
so every dispatch still runs through ``GuardedSol`` / ``GuardedYouTube`` /
``GuardedX`` and therefore through ``DispatchLedger``: atomic pre-dispatch
reservation, conservative retention on unsafe outcomes, immutable attempt ids,
request/config/contract fingerprints and duplicate-dispatch prevention.

No new provider client is written here. The Sol and X senders are the ones proven
by the paid Phase 2B diagnostic. Only the YouTube sender is new, because
**YouTube has never been dispatched against a real provider through the ledger** —
it is treated as a first integration, not a proven one.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from .live_safety import (
    AmbiguousDispatchFailure, KnownDispatchFailure, SafetyError, phase2c_authorized,
)
from .x_sol_diagnostic import (
    OpenAIRawSender, XRawReadSender, _read_response, load_env_file, require_credentials,
)

YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"
APPROVED_YOUTUBE_RESOURCES = frozenset({"search", "videos", "commentThreads"})
REAL_PROVENANCE = "REAL_YOUTUBE_X_OPENAI"

#: Google reason tokens that definitely mean "this key may not call this API".
YOUTUBE_AUTHORIZATION_REASONS = frozenset({
    "accessnotconfigured", "forbidden", "keyinvalid", "keyexpired",
    "ipreferrerblocked", "ipreferernotallowed", "autherror", "unauthorized",
})
#: Google reason tokens that definitely mean "the quota for this key is spent".
YOUTUBE_QUOTA_REASONS = frozenset({
    "quotaexceeded", "dailylimitexceeded", "ratelimitexceeded",
    "userratelimitexceeded", "servinglimitexceeded",
})
#: Google reason tokens that mean "this ONE item has no comments to return" — a
#: property of that video, not of the key, the quota or the run. A video with
#: comments turned off answers 403 `commentsDisabled`, which the generic 403 branch
#: below would otherwise classify as an authorization failure. In the Depth-1,000
#: verification run exactly that happened: one such video ended YouTube collection at
#: 434 of 820, because a KnownDispatchFailure is correctly terminal for its own
#: source. These are benign and per-item, so they are raised as a skippable
#: condition and the funnel moves to the next video.
YOUTUBE_BENIGN_ITEM_REASONS = frozenset({
    "commentsdisabled", "commentthreadsdisabled",
})
#: The three classifications a future reader will see in the ledger.
YOUTUBE_AUTHORIZATION_FAILURE = "YOUTUBE_AUTHORIZATION_OR_API_NOT_ENABLED"
YOUTUBE_QUOTA_FAILURE = "YOUTUBE_PROVIDER_QUOTA_EXHAUSTED"
YOUTUBE_CLIENT_FAILURE = "YOUTUBE_TERMINAL_CLIENT_ERROR"

_SAFE_TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_SAFE_REQUEST_ID = re.compile(r"[A-Za-z0-9_.:-]{1,256}")


class SkippableYouTubeItem(SafetyError):
    """One video cannot supply comments. Skip it; the run continues.

    Deliberately NOT a KnownDispatchFailure: that is terminal for its source, which
    is right for a key or quota problem and wrong for a video whose owner turned
    comments off. Carries the same allowlisted safe details so the skip is still
    recorded and auditable.
    """

    def __init__(self, safe_details):
        super().__init__("youtube item has no comments available")
        self.safe_details = dict(safe_details)


class YouTubeRawSender:
    """Minimal official YouTube Data API v3 reader.

    Mirrors the shape of the Sol and X senders. It adds the API key itself so the
    key never travels through the guarded layer, which explicitly refuses a
    request carrying one. Zero retries: a failure is terminal for the run, exactly
    as the frozen safeguards require.
    """

    def __init__(self, api_key: str, *, timeout_seconds: int,
                 opener: Callable[..., Any] = urllib.request.urlopen, location_metadata: bool = False) -> None:
        if not api_key:
            raise SafetyError("YouTube credential missing")
        self.location_metadata = location_metadata
        self._key = api_key
        self.timeout_seconds = int(timeout_seconds)
        self._opener = opener

    def __call__(self, resource: str, params: Mapping[str, Any]) -> Mapping[str, Any]:
        from .market_metadata import valid_channels_params
        if resource not in APPROVED_YOUTUBE_RESOURCES and not (self.location_metadata and resource == 'channels' and valid_channels_params(params)):
            raise SafetyError("unapproved YouTube resource")
        if "key" in params:
            raise SafetyError("credential must not be supplied by the caller")
        query = dict(params)
        query["key"] = self._key
        url = f"{YOUTUBE_API_BASE}/{resource}?" + urllib.parse.urlencode(query, doseq=True)
        request = urllib.request.Request(url, method="GET", headers={"Accept": "application/json"})
        try:
            return _read_response(self._opener(request, timeout=self.timeout_seconds))
        except urllib.error.HTTPError as exc:
            details = self._safe_failure(exc)
            if details.get("type", "").casefold() in YOUTUBE_BENIGN_ITEM_REASONS:
                # Benign and specific: this video has comments disabled. Never let it
                # end the run.
                raise SkippableYouTubeItem(dict(details, category="YOUTUBE_ITEM_NO_COMMENTS")) from None
            if details.get("category"):
                # Definite, attributable terminal response: classified, not ambiguous.
                raise KnownDispatchFailure(safe_details=details) from None
            # A 5xx or unclassifiable status leaves the provider outcome genuinely
            # unknown, so the conservative ambiguous path remains correct.
            raise AmbiguousDispatchFailure(safe_details=dict(
                details, transport_category="YOUTUBE_SERVER_OR_UNCLASSIFIED")) from None
        except Exception:
            raise AmbiguousDispatchFailure(
                safe_details={"transport_category": "YOUTUBE_TRANSPORT_OUTCOME_UNKNOWN"}) from None

    def _safe_failure(self, error: urllib.error.HTTPError) -> dict:
        """Allowlisted diagnostics only — never a body, header or credential.

        Mirrors the X sender: a bounded read, enum-like tokens validated against a
        strict pattern, and one allowlisted request id. The provider ``message``
        field is deliberately never persisted because it is free text.
        """
        status = int(getattr(error, "code", 0) or 0)
        try:
            raw = error.read(16_384)
            payload = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        envelope = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        errors = envelope.get("errors")
        first = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}

        # Reuse the existing safe-detail allowlist rather than widening it:
        #   category -> our classification, type -> the provider reason token,
        #   title -> the provider domain. Nothing else is persistable.
        details: dict = {"http_status": status}
        reason = self._safe_token(first.get("reason"))
        domain = self._safe_token(first.get("domain"))
        if reason:
            details["type"] = reason
        if domain:
            details["title"] = domain
        request_id = (error.headers or {}).get("x-request-id") if error.headers else None
        if request_id:
            candidate = str(request_id).strip()
            if _SAFE_REQUEST_ID.fullmatch(candidate):
                details["provider_request_id"] = candidate

        folded = reason.casefold()
        if status == 401 or (status == 403 and folded in YOUTUBE_AUTHORIZATION_REASONS):
            details["category"] = YOUTUBE_AUTHORIZATION_FAILURE
        elif folded in YOUTUBE_QUOTA_REASONS or status == 429:
            details["category"] = YOUTUBE_QUOTA_FAILURE
        elif status == 403:
            # A 403 with no attributable reason is still definitely terminal, but
            # cannot be split into authorization versus quota; say exactly that.
            details["category"] = YOUTUBE_AUTHORIZATION_FAILURE
            details.setdefault("type", "unattributed_403")
        elif 400 <= status < 500:
            details["category"] = YOUTUBE_CLIENT_FAILURE
        return details

    def _safe_token(self, value: Any) -> str:
        """Reduce a provider label to an allowlisted enum-like token, or drop it."""
        text = str(value).replace(self._key, "[REDACTED]").strip()
        return text if _SAFE_TOKEN.fullmatch(text) else ""


class ReadOnlyTransports:
    """No provider capability at all, for serving saved research.

    Viewing a completed project reads only the database. Requiring the paid
    authorization to do that meant a reader had to arm a live run, which is a real
    hazard: an armed server will start a paid run if anyone submits the research
    form. These callables exist solely so the composition contract is satisfied;
    every one of them refuses, so a read-only server cannot reach a provider even
    if a code path tried.
    """

    provenance = "READ_ONLY_NO_PROVIDER_CAPABILITY"
    offline_only = True

    @staticmethod
    def _refuse(*_args, **_kwargs):
        raise SafetyError("this server is read-only; no provider dispatch is possible")

    def __init__(self):
        self.sol = self._refuse
        self.youtube = self._refuse
        self.x = self._refuse

    def validate(self):
        return None


@dataclass(frozen=True)
class Phase2CTransports:
    """Explicit real-provider capability for one approved paid Phase 2C run."""

    sol: Callable[[Mapping[str, Any]], Mapping[str, Any]]
    youtube: Callable[[str, Mapping[str, Any]], Mapping[str, Any]]
    x: Callable[[str, Mapping[str, Any]], Mapping[str, Any]]
    provenance: str = REAL_PROVENANCE
    offline_only: bool = False

    def validate(self) -> None:
        if self.offline_only is not False or self.provenance != REAL_PROVENANCE:
            raise SafetyError("Phase 2C transports must declare real provenance")
        if not all(callable(value) for value in (self.sol, self.youtube, self.x)):
            raise SafetyError("Phase 2C requires three callable transports")

    @classmethod
    def real_from_environment(cls, config: Mapping[str, Any], env_file: Path) -> "Phase2CTransports":
        """Build the real transports. Never called unless the run is armed.

        Credentials are read from the supplied environment file at execution time
        only. This function is not invoked during offline preparation or testing.
        """
        if not phase2c_authorized(config):
            raise SafetyError("real transports require the exact Phase 2C authorization and switch")
        load_env_file(env_file)
        names = config.get("credential_names") or {
            "openai": "OPENAI_API_KEY", "x": "X_BEARER_TOKEN", "youtube": "YOUTUBE_API_KEY",
        }
        credentials = require_credentials((names["openai"], names["x"], names["youtube"]))
        limits = config["limits"]
        from .market_metadata import enabled as metadata_enabled
        return cls(
            sol=OpenAIRawSender(
                credentials[names["openai"]],
                endpoint=config.get("endpoints", {}).get("openai", "https://api.openai.com/v1/responses"),
                timeout_seconds=limits["sol_request_timeout"],
            ),
            x=XRawReadSender(credentials[names["x"]], timeout_seconds=limits["request_timeout"], location_metadata=metadata_enabled(config)),
            youtube=YouTubeRawSender(
                credentials[names["youtube"]], timeout_seconds=limits["request_timeout"], location_metadata=metadata_enabled(config)
            ),
        )
