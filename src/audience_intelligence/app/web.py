from __future__ import annotations

from dataclasses import dataclass
import csv
from html import escape
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import mimetypes
from pathlib import Path
import re
import threading
import time
from typing import Any, Mapping
from urllib.parse import parse_qs, quote, urlparse

from .domain import STAGES
from .service import ClarificationRequired, ResearchService


SESSION_COOKIE = "ai_session"
CSRF_COOKIE = "ai_csrf"
PROJECT_PATH = re.compile(r"^/research/(prj_[a-f0-9]+)$")
PROJECT_SECTION_PATH = re.compile(
    r"^/research/(prj_[a-f0-9]+)/(what-we-found|messaging-gap|language-gap|hooks|marketing-brief|evidence)$"
)
PROJECT_ACTION_PATH = re.compile(r"^/research/(prj_[a-f0-9]+)/(cancel|resume)$")
PROJECT_GENERATE_PATH = re.compile(
    r"^/research/(prj_[a-f0-9]+)/(generate-messaging-gap|generate-hooks|generate-marketing-brief)$"
)
PROJECT_PROGRESS_PATH = re.compile(r"^/api/research/(prj_[a-f0-9]+)/progress$")
DOWNSTREAM_PROGRESS_PATH = re.compile(r"^/api/research/(prj_[a-f0-9]+)/downstream/(dsg_[a-f0-9]+)$")
PROJECT_EVIDENCE_DOWNLOAD_PATH = re.compile(
    r"^/research/(prj_[a-f0-9]+)/evidence\.(csv|xlsx)$"
)
STATIC_ROOT = Path(__file__).with_name("static").resolve()
TEMPLATE_ROOT = Path(__file__).with_name("templates").resolve()

#: Depths offered by the customer form, which replay the approved deterministic
#: demonstration. Other fixture depths stay on the raw frozen corpus.
APPROVED_DEMO_DEPTHS = frozenset({1000, 2000, 3000})


@dataclass(frozen=True)
class WebConfig:
    secure_cookies: bool = False
    fixture_routes: bool = False


#: Public enquiry limits, as (scope, allowed requests, window in seconds). Every POST counts against the sending
#: address; only a valid submission counts against its email. Kept in memory by the server process, so a restart
#: forgets them: enough to stop a flood, without storing addresses anywhere.
ENQUIRY_LIMITS = (("address", 5, 600), ("address", 30, 86_400), ("email", 3, 3_600))
TOO_MANY_ENQUIRIES = "Too many requests just now. Please try again later."


class RateLimiter:
    """Sliding-window counts per key, thread-safe, bounded in size. A refused request is not recorded."""

    def __init__(self, max_keys: int = 10_000, clock=time.monotonic):
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys
        self._clock = clock

    def allow(self, rules: list[tuple[str, int, int]]) -> bool:
        """Record one hit under every (key, limit, window) rule, or none of them if any rule is already full."""
        now = self._clock()
        with self._lock:
            current = {}
            for key, limit, window in rules:
                slot = f"{window}:{key}"
                hits = [t for t in self._hits.get(slot, ()) if now - t < window]
                if len(hits) >= limit:
                    self._hits[slot] = hits
                    return False
                current[slot] = hits
            for slot, hits in current.items():
                hits.append(now)
                self._hits[slot] = hits
            if len(self._hits) > self._max_keys:
                # Drop the keys whose latest hit is oldest; a burst of new addresses cannot grow memory without bound.
                for slot in sorted(self._hits, key=lambda k: self._hits[k][-1] if self._hits[k] else 0.0)[
                        : len(self._hits) - self._max_keys // 2]:
                    del self._hits[slot]
            return True


def make_handler(service: ResearchService, config: WebConfig = WebConfig()):
    preview = dict(service.config.get("demo_preview", {}))
    enquiry_limiter = RateLimiter()

    class AudienceHandler(BaseHTTPRequestHandler):
        server_version = "AudienceIntelligence/Stage1"

        def log_message(self, format: str, *args: Any) -> None:
            # Request bodies, cookies, credentials, and headers are never logged.
            super().log_message(format, *args)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path.startswith("/static/"):
                return self._static(path.removeprefix("/static/"))
            user = self._user()
            if path == "/":
                host = self._request_host()
                self._html(_public_page(bool(user), host), noindex=host not in PUBLIC_HOSTS)
            elif path == "/robots.txt":
                # The public pages may be indexed; everything behind sign-in must not be.
                self._text(ROBOTS.format(host=PUBLIC_ORIGIN), "text/plain")
            elif path == "/sitemap.xml":
                self._text(SITEMAP.format(host=PUBLIC_ORIGIN), "application/xml")
            elif path == "/leads":
                # Personal data: the founder's own list, never public, never indexed.
                if not user or str(user.get("role")) != "ADMIN":
                    return self._login_redirect()
                self._html(_leads_page(service.repository.interest_submissions(), self._csrf_cookie()))
            elif path == "/leads.csv":
                if not user or str(user.get("role")) != "ADMIN":
                    return self._login_redirect()
                self._csv(_leads_csv(service.repository.interest_submissions()), "message-found-enquiries.csv")
            elif path == "/login":
                self._html(_login_page("", _safe_next(parse_qs(parsed.query).get("next", [""])[-1])))
            elif path == "/research":
                if not user:
                    return self._login_redirect()
                self._html(_library_page(
                    (service.library_projects(user) if hasattr(service,"library_projects") else service.repository.projects(str(user["workspace_id"]))), user,
                    self._csrf_cookie(), preview,
                ))
            elif path == "/research/new":
                if not user:
                    return self._login_redirect()
                self._html(_new_research_page(
                    self._csrf_cookie(), preview=preview, user=user, founder=service.config.get("founder_journey"),
                ))
            elif path in {"/account", "/account/usage"}:
                if not user:
                    return self._login_redirect()
                workspace = service.repository.workspace_summary(str(user["workspace_id"]))
                self._html(_account_page(
                    user, workspace or {}, self._csrf_cookie(),
                    section="usage" if path.endswith("/usage") else "profile",
                    preview=preview,
                ))
            elif path == "/internal/fixture-replay":
                if not config.fixture_routes:
                    return self._error(404, "Page not found")
                if not user:
                    return self._login_redirect()
                if str(user.get("role")) != "ADMIN":
                    return self._error(403, "Admin access is required.")
                self._html(_internal_fixture_page(self._csrf_cookie()))
            elif match := PROJECT_PATH.match(path):
                if not user:
                    return self._login_redirect()
                detail = service.project_detail(match.group(1), user)
                if not detail:
                    return self._error(404, "Research project not found")
                self._html(_project_page(detail, self._csrf_cookie(), preview=preview))
            elif match := PROJECT_SECTION_PATH.match(path):
                if not user:
                    return self._login_redirect()
                detail = service.project_detail(match.group(1), user)
                if not detail:
                    return self._error(404, "Research project not found")
                self._html(_project_page(
                    detail, self._csrf_cookie(), section=match.group(2), preview=preview,
                    query=parse_qs(parsed.query, keep_blank_values=True),
                ))
            elif match := PROJECT_EVIDENCE_DOWNLOAD_PATH.match(path):
                if not user:
                    return self._login_redirect()
                project_id, extension = match.groups()
                detail = service.project_detail(project_id, user)
                if not detail:
                    return self._error(404, "Research project not found")
                scope = parse_qs(parsed.query).get("scope", ["used"])[-1]
                if scope not in ({"used", "all", "screened"} if detail.get("screened_evidence") else {"used", "all"}):
                    return self._error(400, "Unknown evidence export")
                all_stem = 'qualified-experiences' if detail.get('screened_evidence') else 'audience-experiences' if detail.get('qualification_measures') is not None else 'all-analysed-conversations'
                stem = f"{detail['id']}-{'used-in-findings' if scope == 'used' else 'all-screened-conversations' if scope == 'screened' else all_stem}"
                if extension == "xlsx":
                    self._binary(
                        _evidence_xlsx(detail, scope), f"{stem}.xlsx",
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                else:
                    self._csv(_evidence_csv(detail, scope), f"{stem}.csv")
            elif match := PROJECT_PROGRESS_PATH.match(path):
                if not user:
                    return self._json({"error": "authentication required"}, 401)
                detail = service.project_detail(match.group(1), user)
                if not detail:
                    return self._json({"error": "not found"}, 404)
                self._json(_progress_payload(detail))
            elif match := DOWNSTREAM_PROGRESS_PATH.match(path):
                if not user:
                    return self._json({"error": "authentication required"}, 401)
                project_id, generation_id = match.groups()
                detail = service.project_detail(project_id, user)
                row = service.repository.downstream_generation(generation_id, str(user["workspace_id"]))
                if not detail or not row or row["project_id"] != project_id:
                    return self._json({"error": "not found"}, 404)
                self._json({"status": row["status"], "elapsed_ms": row["elapsed_ms"]})
            else:
                self._error(404, "Page not found")

        #: POSTs a read-only server still allows: signing in and out. Everything
        #: else either starts work, spends money or mutates a project.
        READ_ONLY_POSTS = frozenset({"/login", "/logout"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            form = self._form()
            # A read-only server composes transports that refuse every dispatch, so
            # nothing here could reach a provider anyway. Refusing the routes as well
            # means a reader cannot start research, generate downstream output,
            # resume, cancel or delete — the guarantee is structural, not a promise.
            if getattr(service, "read_only", False) and path not in self.READ_ONLY_POSTS:
                return self._error(
                    403, "This server is read-only. It is serving saved research and "
                         "cannot start work or change a project.")
            if path == "/leads":
                # The approved homepage posts the early-access form here. It is the one public write route:
                # it stores an enquiry and nothing else, and answers JSON for the page's own fetch().
                wants_json = "application/json" in str(self.headers.get("Accept", ""))
                address = self._client_address()
                if not enquiry_limiter.allow([(f"address:{address}", n, w)
                                              for scope, n, w in ENQUIRY_LIMITS if scope == "address"]):
                    return self._json({"ok": False, "error": TOO_MANY_ENQUIRIES}, 429) if wants_json else \
                        self._html(_message_page(TOO_MANY_ENQUIRIES), 429)
                if str(form.get(HONEYPOT_FIELD, "")).strip():
                    # Filled by a machine, not a person: answer exactly as a success would, store nothing.
                    return self._json({"ok": True}) if wants_json else self._html(
                        _message_page("Thank you — you are on the early-access list."))
                email = str(form.get("email", "")).strip()
                company = str(form.get("company", "")).strip()
                kind = str(form.get("kind", "WAITLIST")).strip().upper() or "WAITLIST"
                problem = _interest_problem(email, company, kind)
                if problem:
                    return self._json({"ok": False, "error": problem}, 400) if wants_json else self._html(
                        _message_page(problem), 400)
                if not enquiry_limiter.allow([(f"email:{email.lower()}", n, w)
                                              for scope, n, w in ENQUIRY_LIMITS if scope == "email"]):
                    return self._json({"ok": False, "error": TOO_MANY_ENQUIRIES}, 429) if wants_json else \
                        self._html(_message_page(TOO_MANY_ENQUIRIES), 429)
                try:
                    service.repository.save_interest(
                        kind=kind, email=email[:200], company=company[:200], source="homepage")
                except Exception:
                    return self._json({"ok": False, "error": "Could not record that just now."}, 503) if wants_json \
                        else self._html(_message_page("Could not record that just now."), 503)
                if wants_json:
                    return self._json({"ok": True})
                return self._html(_message_page("Thank you — you are on the early-access list."))
            if path == "/login":
                destination = _safe_next(str(form.get("next", "")))
                result = service.authenticate(form.get("email", ""), form.get("password", ""))
                if not result:
                    # A wrong password must not lose where the visitor was going.
                    return self._html(_login_page("Email or password was not recognized.", destination), 401)
                session_token, csrf_token = result
                self.send_response(303)
                self._set_cookie(SESSION_COOKIE, session_token, http_only=True)
                self._set_cookie(CSRF_COOKIE, csrf_token, http_only=False)
                # Land on the library, not the new-research form. `Repository.projects`
                # already orders RUNNING/QUEUED/SYNTHESIZING first, so a user signing in
                # during an active run sees that run at the top and can open its progress
                # screen. Landing on the form instead offered to start a second run that
                # the one-active-run limit would then refuse on submit.
                self.send_header("Location", destination or "/research")
                self.end_headers()
                return
            if path == "/leads":
                kind = form.get("kind", "WAITLIST").upper()
                if kind not in {"WAITLIST", "DEMO"} or "@" not in form.get("email", ""):
                    return self._error(400, "Please provide a valid request and email.")
                service.repository.add_lead(
                    kind, form["email"], form.get("company", ""), form.get("message", ""),
                )
                if "application/json" in self.headers.get("Accept", ""):
                    return self._json({"status": "saved"}, 201)
                return self._html(_message_page("Thanks — your request has been saved."), 201)

            user = self._user()
            if not user:
                return self._redirect("/login")
            if not self._valid_csrf(form.get("csrf_token", ""), user):
                return self._error(403, "The form expired. Refresh and try again.")
            if path == "/logout":
                service.repository.delete_session(self._cookie(SESSION_COOKIE))
                self.send_response(303)
                self._clear_cookie(SESSION_COOKIE)
                self._clear_cookie(CSRF_COOKIE)
                self.send_header("Location", "/")
                self.end_headers()
            elif path == "/research/manage/delete":
                service.delete_projects(form.get("_project_values", []), user)
                self._redirect("/research")
            elif path in {"/research/new", "/internal/fixture-replay"}:
                if path.startswith("/internal") and not config.fixture_routes:
                    return self._error(404, "Page not found")
                if path.startswith("/internal") and str(user.get("role")) != "ADMIN":
                    return self._error(403, "Admin access is required.")
                try:
                    requested_depth = int(form.get("depth", "0"))
                    # The customer-facing form replays the approved deterministic
                    # demonstration: observable six-stage progress and the curated
                    # ten-finding corpus at every selectable depth. The admin-only
                    # /internal/fixture-replay route, and the depth-100 engineering
                    # fixture, keep using the raw frozen corpus so exhaustion and other
                    # exceptional states stay reachable for testing.
                    extra = {"company_website": form.get("company_website", "")} if "company_website" in form else {}
                    project_id = service.create_research(
                        user, company_name=form.get("company_name", ""),
                        topic=form.get("topic", ""), target_market=form.get("target_market", ""), **extra,
                        depth=requested_depth, submission_id=form.get("submission_id"),
                        approved_demo=(
                            not path.startswith("/internal")
                            and requested_depth in APPROVED_DEMO_DEPTHS
                            # A live-validation configuration has no demo branch to
                            # route to, so depth alone must not mark the request as a
                            # demonstration — that veto is reserved for a caller who
                            # actually asks for one.
                            and service.config.get("mode") != "LIVE_VALIDATION"
                        ),
                    )
                except (ValueError, RuntimeError, ClarificationRequired) as exc:
                    page = (
                        _internal_fixture_page(self._csrf_cookie(), str(exc))
                        if path.startswith("/internal")
                        else _new_research_page(self._csrf_cookie(), str(exc), preview=preview, user=user, founder=service.config.get("founder_journey"),
                                                values={k: form.get(k, "") for k in ("company_name", "company_website", "topic")})
                    )
                    return self._html(page, 400)
                self._redirect(f"/research/{project_id}")
            elif match := PROJECT_ACTION_PATH.match(path):
                project_id, action = match.groups()
                try:
                    service.cancel(project_id, user) if action == "cancel" else service.resume(project_id, user)
                except KeyError:
                    return self._error(404, "Research project not found")
                self._redirect(f"/research/{project_id}")
            elif match := PROJECT_GENERATE_PATH.match(path):
                project_id, action = match.groups()
                output_type, section = {
                    "generate-messaging-gap": ("LANGUAGE_GAP", "messaging-gap"),
                    "generate-hooks": ("HOOK", "hooks"),
                    "generate-marketing-brief": ("MARKETING_BRIEF", "marketing-brief"),
                }[action]
                try:
                    submission = None
                    if output_type == "LANGUAGE_GAP":
                        messages = form.get("_message_values", [])
                        where_values = form.get("_where_values", [])
                        submission = {
                            "messages": [
                                {
                                    "text": value,
                                    "where": where_values[index] if index < len(where_values) else "",
                                }
                                for index, value in enumerate(messages)
                            ],
                            "website": form.get("website", ""),
                            "response": form.get("response", ""),
                            "generation_version": form.get("generation_version", ""),
                        }
                    elif output_type == "HOOK":
                        submission = {
                            "source": form.get("source", ""),
                            "count": form.get("count", ""),
                            "include": form.get("include", ""),
                            "avoid": form.get("avoid", ""),
                            "generation_version": form.get("generation_version", ""),
                        }
                    elif output_type == "MARKETING_BRIEF":
                        submission = {
                            "purpose": form.get("purpose", ""),
                            "audience": form.get("audience", ""),
                            "metrics": form.get("metrics", ""),
                            "use_gap": form.get("use_gap", ""),
                            "generation_version": form.get("generation_version", ""),
                        }
                    result = service.generate_demo_output(
                        project_id, user, output_type, submission=submission,
                    )
                except KeyError:
                    return self._error(404, "Research project not found")
                except (ValueError, RuntimeError) as exc:
                    detail = service.project_detail(project_id, user) if output_type == "LANGUAGE_GAP" else None
                    if detail is None:
                        return self._error(409, str(exc))
                    # Keep what was typed: the same input page, the submitted values and the reason beside the field.
                    return self._html(_project_page(
                        detail, self._csrf_cookie(), section=section,
                        submitted=submission, error=str(exc),
                    ), 400)
                self._redirect(f"/research/{project_id}/{section}" + ("?saved_output=1" if result and result.get("saved_replay") else ""))
            else:
                self._error(404, "Page not found")

        def _user(self) -> Mapping[str, Any] | None:
            return service.repository.session_user(self._cookie(SESSION_COOKIE))

        def _valid_csrf(self, value: str, user: Mapping[str, Any]) -> bool:
            cookie_value = self._csrf_cookie()
            return bool(value and value == cookie_value and service.repository.csrf_valid(
                str(user["session_id"]), value,
            ))

        def _csrf_cookie(self) -> str:
            return self._cookie(CSRF_COOKIE)

        def _cookie(self, name: str) -> str:
            jar = cookies.SimpleCookie(self.headers.get("Cookie", ""))
            return jar[name].value if name in jar else ""

        def _form(self) -> dict[str, Any]:
            try:
                length = min(int(self.headers.get("Content-Length", "0")), 65_536)
            except ValueError:
                length = 0
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            parsed = parse_qs(raw, keep_blank_values=True)
            form: dict[str, Any] = {key: values[-1] for key, values in parsed.items()}
            form["_message_values"] = parsed.get("message", [])
            form["_where_values"] = parsed.get("where", [])
            form["_project_values"] = parsed.get("project_id", [])
            return form

        def _set_cookie(self, name: str, value: str, *, http_only: bool) -> None:
            parts = [f"{name}={value}", "Path=/", "SameSite=Strict", "Max-Age=43200"]
            if http_only:
                parts.append("HttpOnly")
            if config.secure_cookies:
                parts.append("Secure")
            self.send_header("Set-Cookie", "; ".join(parts))

        def _clear_cookie(self, name: str) -> None:
            self.send_header("Set-Cookie", f"{name}=; Path=/; SameSite=Strict; Max-Age=0; HttpOnly")

        def _login_redirect(self) -> None:
            """Send a signed-out visitor to sign in, remembering where they were going."""
            target = _safe_next(self.path)
            # The destination's own query must be encoded, or it would merge into the sign-in URL's query and be lost.
            return self._redirect(f"/login?next={quote(target, safe='/-._~')}" if target else "/login")

        def _redirect(self, location: str) -> None:
            self.send_response(303)
            self.send_header("Location", location)
            self.end_headers()

        def _html(self, body: str, status: int = 200, noindex: bool = False) -> None:
            payload = body.encode("utf-8")
            self.send_response(status)
            # Anything that needs a sign-in must never be indexed, even by a crawler that ignores robots.txt.
            if noindex or str(urlparse(self.path).path).startswith(PRIVATE_PREFIXES):
                self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'")
            self.end_headers()
            self.wfile.write(payload)

        def _static(self, relative_path: str) -> None:
            try:
                target = (STATIC_ROOT / relative_path).resolve()
                target.relative_to(STATIC_ROOT)
            except (ValueError, OSError):
                return self._error(404, "Asset not found")
            if not target.is_file():
                return self._error(404, "Asset not found")
            payload = target.read_bytes()
            content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)

        def _text(self, body: str, content_type: str) -> None:
            payload = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _request_host(self) -> str:
            # Only compared against known names, never echoed into a page or a URL.
            return str(self.headers.get("Host", "")).split(":")[0].strip().lower()

        def _client_address(self) -> str:
            # Behind Caddy on loopback the visitor is the last X-Forwarded-For entry, which Caddy writes itself and a
            # client cannot forge. A direct connection is its own address.
            peer = str(self.client_address[0]) if self.client_address else ""
            forwarded = str(self.headers.get("X-Forwarded-For", ""))
            if peer in {"127.0.0.1", "::1"} and forwarded.strip():
                return forwarded.split(",")[-1].strip()[:64]
            return peer

        def _json(self, value: Mapping[str, Any], status: int = 200) -> None:
            payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)

        def _csv(self, value: str, filename: str) -> None:
            payload = value.encode("utf-8-sig")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)

        def _binary(self, payload: bytes, filename: str, content_type: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)

        def _error(self, status: int, message: str) -> None:
            self._html(_message_page(message), status)

    return AudienceHandler


def serve(service: ResearchService, host: str, port: int, *, secure_cookies: bool = False) -> None:
    service.coordinator.resume_incomplete()
    server = ThreadingHTTPServer((host, port), make_handler(service, WebConfig(secure_cookies)))
    server.serve_forever()


def _layout(
    title: str, content: str, *, nav: bool = True, csrf: str = "",
    preview: Mapping[str, Any] | None = None, active: str = "",
) -> str:
    preview = preview or {}
    badge = (
        f'<span class="preview-badge" title="{escape(str(preview.get("notice", "")))}">'
        f'{escape(str(preview.get("label", "Demo Preview")))}</span>'
        if preview.get("enabled") else ""
    )
    if not nav:
        return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)} — Message Found</title><link rel="icon" href="/static/message-found/message-found-favicon-32.svg" type="image/svg+xml"><link rel="stylesheet" href="/static/fonts/instrument-sans.css"><link rel="stylesheet" href="/static/message-found/workspace.css?v=rc1"></head><body><main class="standalone-main">{content}</main><div id="live" class="sr" role="status" aria-live="polite"></div><script>{_workspace_script()}</script></body></html>"""
    active = active or ("new" if title == "New Research" else "library" if title == "Your Research" else "")
    new_current = ' aria-current="page"' if active == "new" else ""
    library_current = ' aria-current="page"' if active == "library" else ""
    account_current = ' aria-current="page"' if active == "account" else ""
    rail = f"""<aside class="rail" aria-label="Workspace navigation"><a class="brand" href="/research/new">{_brand_icon()}<span class="brand-name">Message Found</span></a><p class="rail-label">Research</p><nav class="rail-nav" aria-label="Research"><a class="rail-link" href="/research/new"{new_current}>New Research</a><a class="rail-link" href="/research"{library_current}>Your Research</a></nav><div class="rail-spacer"></div><div class="rail-foot"><a class="rail-link" href="/account"{account_current}>Account / Settings</a><form method="post" action="/logout"><input type="hidden" name="csrf_token" value="{escape(csrf)}"><button class="rail-link" type="submit">Sign Out</button></form></div></aside>"""
    topbar = f"""<header class="topbar"><button class="icon-btn" type="button" data-open-drawer aria-label="Open navigation" aria-expanded="false"><span class="burger" aria-hidden="true"><i></i><i></i><i></i></span></button><a class="brand compact" href="/research/new">{_brand_icon()}<span class="brand-name">Message Found</span></a>{badge}</header><div class="drawer-scrim" data-drawer-scrim hidden></div><aside class="drawer" data-drawer hidden aria-label="Mobile navigation"><div class="drawer-head"><span class="brand compact">{_brand_icon()}<span class="brand-name">Message Found</span></span><button class="icon-btn" type="button" data-close-drawer aria-label="Close navigation">×</button></div><p class="rail-label">Research</p><nav class="rail-nav" aria-label="Research"><a class="rail-link" href="/research/new"{new_current}>New Research</a><a class="rail-link" href="/research"{library_current}>Your Research</a></nav><div class="rail-spacer"></div><div class="rail-foot"><a class="rail-link" href="/account"{account_current}>Account / Settings</a><form method="post" action="/logout"><input type="hidden" name="csrf_token" value="{escape(csrf)}"><button class="rail-link" type="submit">Sign Out</button></form></div></aside>"""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)} — Message Found</title><link rel="icon" href="/static/message-found/message-found-favicon-32.svg" type="image/svg+xml"><link rel="stylesheet" href="/static/fonts/instrument-sans.css"><link rel="stylesheet" href="/static/message-found/workspace.css?v=rc1"></head><body><div class="app">{rail}{topbar}<main class="main">{content}</main></div><div id="live" class="sr" role="status" aria-live="polite"></div><script>{_workspace_script()}</script></body></html>"""


#: Public pages are open to search engines; everything that needs a sign-in is kept out of the index. The
#: application also sends `X-Robots-Tag: noindex` on those routes, so a crawler that ignores this file still
#: gets an instruction it must honour.
ROBOTS = """User-agent: *
Allow: /$
Allow: /static/
Disallow: /login
Disallow: /research
Disallow: /account
Disallow: /leads
Disallow: /internal

Sitemap: {host}/sitemap.xml
"""

SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{host}/</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>
</urlset>
"""

#: Routes that must never be indexed, matched by prefix.
PRIVATE_PREFIXES = ("/research", "/account", "/login", "/leads", "/internal")


#: Where a visitor may be returned to after signing in. Only a path on this site, never a URL, never the sign-in
#: pages themselves, and never anything that could read as another host ("//elsewhere") or a scheme.
_SAFE_NEXT = re.compile(r"/[A-Za-z0-9/._~-]*(\?[A-Za-z0-9=&%._~-]*)?")


def _safe_next(value: str) -> str:
    """The internal destination to return to after sign-in, or "" when there is nothing safe to use."""
    candidate = str(value or "").strip()
    if not candidate.startswith("/") or candidate.startswith("//") or "\\" in candidate:
        return ""
    if not _SAFE_NEXT.fullmatch(candidate):
        return ""
    path = candidate.split("?", 1)[0]
    if path in {"/login", "/logout", "/"} or path.startswith("/static/"):
        return ""
    return candidate


def _interest_problem(email: str, company: str, kind: str) -> str:
    """The one public write route validates plainly and says what is wrong, without hinting at storage."""
    if kind not in {"WAITLIST", "DEMO", "CONTACT"}:
        return "Choose a valid request type."
    if not email or len(email) > 200 or not re.fullmatch(r"[^@\s]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", email):
        return "Enter a valid work email address."
    if len(company) > 200:
        return "Company name is too long."
    return ""


def _leads_csv(rows: list[Mapping[str, Any]]) -> str:
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=("created_at", "kind", "email", "company", "note", "source"),
                            extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return stream.getvalue()


def _leads_page(rows: list[Mapping[str, Any]], csrf: str) -> str:
    """Founder-only list of early-access enquiries. Existing card and table styling, no new design."""
    del csrf
    if rows:
        body_rows = "".join(
            f'<tr><td>{escape(_display_date(str(row["created_at"])))}</td>'
            f'<td>{escape(str(row["kind"]))}</td>'
            f'<td>{escape(str(row["email"]))}</td>'
            f'<td>{escape(str(row["company"]))}</td></tr>' for row in rows)
        table = ('<div class="card" style="overflow-x:auto"><table class="ev-table" style="width:100%">'
                 '<thead><tr><th>Received</th><th>Type</th><th>Email</th><th>Company</th></tr></thead>'
                 f'<tbody>{body_rows}</tbody></table></div>')
    else:
        table = ('<div class="card pad"><p class="lead" style="margin:0">No early-access enquiries yet. '
                 'They appear here as soon as someone submits the homepage form.</p></div>')
    content = (f'<header class="pagehead"><div><p class="eyebrow">Private</p>'
               f'<h1>{len(rows)} early-access {"enquiry" if len(rows) == 1 else "enquiries"}</h1>'
               '<p>Only you can see this page. It is excluded from search engines and never shown on the public site.'
               '</p></div><a class="button" href="/leads.csv">Download CSV</a></header>'
               f'{table}')
    return _layout("Early access", content, center=False)


def _public_page(signed_in: bool) -> str:
    page = _template("message-found-homepage.html")
    if signed_in:
        page = page.replace('href="/login">Sign In</a>', 'href="/research">Open Workspace</a>', 1)
    return page


def _login_page(error: str = "") -> str:
    alert = (
        f'<div class="mf-err" role="alert"><span class="mf-err-icon" aria-hidden="true">!</span>'
        f'<span>{escape(error)}</span></div>' if error else ""
    )
    return _template("message-found-sign-in.html").replace("{{LOGIN_ERROR}}", alert)


def _template(name: str) -> str:
    return (TEMPLATE_ROOT / name).read_text(encoding="utf-8")


def _workspace_script() -> str:
    return (STATIC_ROOT / "message-found" / "workspace.js").read_text(encoding="utf-8")


def _brand_icon() -> str:
    return """<svg class="brand-mark" width="32" height="32" viewBox="0 0 48 48" fill="none" aria-hidden="true"><rect x="12" y="8.4" width="29" height="3.2" rx="1.6" fill="#B6C4CB"/><rect x="7" y="14.7" width="22" height="4.6" rx="2.3" fill="#1F5F5B"/><rect x="15" y="22.4" width="17" height="3.2" rx="1.6" fill="#B6C4CB"/><rect x="7" y="28.7" width="22" height="4.6" rx="2.3" fill="#1F5F5B"/><rect x="10" y="36.4" width="25" height="3.2" rx="1.6" fill="#B6C4CB"/></svg>"""


def _preview_notice(preview: Mapping[str, Any]) -> str:
    if not preview.get("enabled"):
        return ""
    return f'<aside class="preview-notice"><strong>{escape(str(preview.get("label", "Demo Preview")))}</strong><span>{escape(str(preview.get("notice", "")))}</span></aside>'


def _library_page(
    projects: list[Mapping[str, Any]], user: Mapping[str, Any], csrf: str,
    preview: Mapping[str, Any] | None = None,
) -> str:
    preview = preview or {}
    completed = [row for row in projects if str(row["status"]) not in {"RUNNING", "QUEUED", "SYNTHESIZING", "RESUMABLE", "CANCEL_REQUESTED"}]
    cards = "".join(_project_card(row) for row in projects)
    if not cards:
        cards = '<div class="empty"><h2>No completed projects yet</h2><p>Completed projects appear here with their findings, evidence and generated outputs.</p><a class="button" href="/research/new">New Research</a></div>'
    content = f"""{_preview_notice(preview)}<header class="pagehead split-head"><div><p class="eyebrow">Your Research</p><h1>{len(completed)} completed {'project' if len(completed) == 1 else 'projects'}</h1><p>Open a completed project to review its findings, evidence and generated outputs.</p></div><a class="button" href="/research/new">New Research</a></header><section class="projects">{cards}</section>"""
    return _layout("Your Research", content, csrf=csrf, preview=preview, active="library")


def _project_card(row: Mapping[str, Any]) -> str:
    return f"""<a class="project" href="/research/{escape(str(row['id']))}"><div class="project-id"><span class="status {escape(str(row['status']).casefold())}">{escape(_status_label(str(row['status'])))}</span><h2>{escape(str(row['topic']))}</h2><p>{escape(str(row['company_name']))} · <span class="sr-only">Region: </span>{escape(str(row['target_market']))}</p></div><dl><div><dt>Requested</dt><dd>{int(row['requested_depth']):,}</dd></div><div><dt>Analyzed</dt><dd>{int(row['conversations_analyzed']):,}</dd></div><div><dt>Findings</dt><dd>{int(row['finding_count']):,}</dd></div></dl><div class="project-end"><span class="project-open">Open</span><time>{escape(_date_label(str(row['updated_at'])))}</time></div></a>"""


def _new_research_page(
    csrf: str, error: str = "", *, preview: Mapping[str, Any] | None = None,
    user: Mapping[str, Any] | None = None,
) -> str:
    preview = preview or {"enabled": True, "label": "Demo Preview", "notice": "This local preview uses saved research data. Live source collection is not connected in this environment."}
    alert = f'<div class="notice notice-err" role="alert"><strong>Check your research setup</strong><span>{escape(error)}</span></div>' if error else ""
    depths = "".join(
        f"""<label class="depth-card"><input type="radio" name="depth" value="{value}" {'checked' if value == 1000 else ''}><span class="depth-top"><span class="radio"></span><strong>{value:,}</strong></span><span class="depth-sub">conversations</span><span class="depth-title">{title}</span><span class="depth-desc">{description}</span></label>"""
        for value, title, description in (
            (1000, "Focused research", "One clear market question"),
            (2000, "Broader coverage", "A wider range of experiences"),
            (3000, "Deepest coverage", "The most thorough coverage"),
        )
    )
    content = f"""{_preview_notice(preview)}<section class="request-shell"><header class="request-intro"><p class="eyebrow">New Research</p><h1>How does your audience describe the problem?</h1><p>Define your company, topic and market. We’ll analyse relevant public conversations and surface the recurring experiences behind them.</p></header>{alert}<form class="card request-card" method="post" action="/research/new"><input type="hidden" name="csrf_token" value="{escape(csrf)}"><div class="field"><label for="company-name">Company or brand</label><input id="company-name" name="company_name" value="Demo Financial Services Company" autocomplete="organization" required><small>Adds business context without narrowing discovery.</small></div><div class="field-row"><div class="field"><label for="research-topic">Topic</label><input id="research-topic" name="topic" value="Financial Freedom" required><small>Describe the problem in 4–15 words.</small></div><div class="field"><label for="research-market">Region</label><input id="research-market" name="target_market" value="India" required><small>Choose one market to research.</small></div></div><fieldset class="depth-field"><legend>Research Depth</legend><div class="depth">{depths}</div></fieldset><p class="estimate">Saved-data preview · Sources: X and YouTube · no external provider calls</p><button type="submit">Start Audience Research</button></form></section>"""
    return _layout("New Research", content, csrf=csrf, preview=preview, active="new")


def _internal_fixture_page(csrf: str, error: str = "") -> str:
    alert = f'<p class="alert">{escape(error)}</p>' if error else ""
    content = f"""<section class="internal-card"><p class="eyebrow">INTERNAL TOOL</p><h1>Fixture replay</h1><p>This authenticated engineering route replays the frozen Stage 1 corpus and is not part of customer navigation.</p>{alert}<form method="post" action="/internal/fixture-replay"><input type="hidden" name="csrf_token" value="{escape(csrf)}"><label>Company<input name="company_name" value="Demo Financial Services Company" readonly></label><label>Topic<input name="topic" value="Financial Freedom" readonly></label><label>Region<input name="target_market" value="India" readonly></label><label>Fixture depth<select name="depth"><option value="100">100</option><option value="1000">1,000</option></select></label><button>Start fixture replay</button></form></section>"""
    return _layout("Internal fixture replay", content, csrf=csrf)


def _project_page(
    project: Mapping[str, Any], csrf: str, *, section: str = "what-we-found",
    preview: Mapping[str, Any] | None = None,
    query: Mapping[str, list[str]] | None = None,
) -> str:
    preview = preview or {}
    findings = project.get("findings", [])
    if not findings:
        body = _progress_view(project, csrf)
    elif section in {"messaging-gap", "language-gap"}:
        body = _language_gap(project, csrf)
    elif section == "hooks":
        body = _hooks(project, csrf)
    elif section == "marketing-brief":
        body = _marketing_brief(project, csrf)
    elif section == "evidence":
        body = _evidence_library(project, query=query)
    else:
        body = _findings(project, findings)
    return _layout(str(project["topic"]), _preview_notice(preview) + body, csrf=csrf, preview=preview)


def _research_header(project: Mapping[str, Any], active: str) -> str:
    tabs = (("what-we-found", "Findings"), ("evidence", "Evidence"), ("messaging-gap", "Messaging Gap"), ("hooks", "Hooks"), ("marketing-brief", "Marketing Brief"))
    links = "".join(f'<a role="tab" aria-selected="{"true" if slug == active else "false"}" class="{"active" if slug == active else ""}" href="/research/{escape(str(project["id"]))}/{slug}">{label}</a>' for slug, label in tabs)
    return f"""<a class="ctx-back" href="/research">← Your Research</a><header class="ctx-strip"><h1 class="sr-only">{escape(str(project['topic']))}</h1><div class="ctx-cell"><span class="ctx-k">Topic</span><span class="ctx-v">{escape(str(project['topic']))}</span></div><div class="ctx-cell"><span class="ctx-k">Company</span><span class="ctx-v">{escape(str(project['company_name']))}</span></div><div class="ctx-cell"><span class="ctx-k">Market</span><span class="ctx-v">{escape(str(project['target_market']))}</span></div><div class="ctx-cell"><span class="ctx-k">Conversations analysed</span><span class="ctx-v">{int(project['conversations_analyzed']):,}{' · limited coverage' if project['status'] in {'COMPLETED_LIMITED', 'COMPLETED_PARTIAL'} else ''}</span></div></header><nav class="result-tabs" role="tablist" aria-label="Project sections">{links}</nav>"""


def _progress_view(project: Mapping[str, Any], csrf: str) -> str:
    status = str(project["status"])
    stages = "".join(f'<li class="{"done" if index < int(project["current_stage"]) else "active" if index == int(project["current_stage"]) else ""}"><span>{"✓" if index < int(project["current_stage"]) else index}</span><strong>{escape(label)}</strong></li>' for index, label in STAGES.items())
    eta = "Estimating completion time…" if project.get("eta_seconds") is None else f'About {max(1, round(int(project["eta_seconds"])/60))} minutes remaining'
    controls = ""
    if status in {"RUNNING", "QUEUED"}:
        controls = f'<form method="post" action="/research/{project["id"]}/cancel" onsubmit="return confirm(\'Stop this research after the current safe batch? Work already saved will be preserved.\')"><input type="hidden" name="csrf_token" value="{escape(csrf)}"><button class="button secondary">Cancel research</button></form>'
    elif status == "RESUMABLE":
        controls = f'<p class="alert">Something interrupted this run. The conversations already analyzed are safe.</p><form method="post" action="/research/{project["id"]}/resume"><input type="hidden" name="csrf_token" value="{escape(csrf)}"><button>Resume safely</button></form>'
    elif status == "FAILED":
        controls = '<p class="alert">This research stopped safely. Available evidence remains saved for review.</p>'
    elif status == "CANCELLED":
        controls = '<p class="alert">This research was cancelled after the last safe batch. Completed work remains saved.</p>'
    analyzed, requested = int(project["conversations_analyzed"]), int(project["requested_depth"])
    return f"""<header class="progress-head"><a href="/research">← Your Research</a><p class="eyebrow">{escape(_status_label(status))}</p><h1>{escape(str(project['topic']))}</h1><p>{escape(str(project['company_name']))} · {escape(str(project['target_market']))}</p></header><section class="progress"><div class="progress-metric"><p id="counter" class="counter">{analyzed:,} <span>of {requested:,}</span></p><p id="useful">{int(project['useful_experiences']):,} useful experiences found so far</p><div class="bar"><i id="bar" style="width:{min(100, 100*analyzed/requested):.1f}%"></i></div><p id="eta" class="muted">{escape(eta)}</p>{controls}</div><ol id="stages">{stages}</ol></section><script>{_progress_script(str(project['id']))}</script>"""


def _coverage_notice(project: Mapping[str, Any]) -> str:
    if project["status"] not in {"COMPLETED_LIMITED", "COMPLETED_PARTIAL"}:
        return ""
    analyzed, requested = int(project["conversations_analyzed"]), int(project["requested_depth"])
    if analyzed < requested:
        title = "Available conversations exhausted"
        explanation = (
            f"This project analyzed {analyzed:,} unique saved conversations against the "
            f"requested {requested:,}. Findings remain available without duplicating evidence."
        )
    else:
        title = "Coverage is limited"
        explanation = (
            f"The requested {requested:,} conversations were analyzed, but one planned "
            "conversation environment was unavailable. The available findings remain traceable."
        )
    return f'<aside class="coverage"><strong>{title}</strong><span>{explanation}</span></aside>'


def _findings(project: Mapping[str, Any], findings: list[Mapping[str, Any]]) -> str:
    cards = "".join(_finding_card(index, item) for index, item in enumerate(findings, 1))
    platforms = sorted({_platform_label(str(row["platform"])) for item in findings for row in item["evidence"]})
    return f"""{_research_header(project, 'what-we-found')}{_coverage_notice(project)}<section class="section-intro"><div><p class="eyebrow">Findings</p><h2>{len(findings)} recurring lived experiences</h2><p class="scope-note">Patterns found in these conversations, not the wider market.</p></div><p>Grounded in {int(project['conversations_analyzed']):,} public conversations across {', '.join(platforms)}. Every finding remains linked to exact audience evidence.</p></section><section class="findings card">{cards}</section>"""


def _finding_card(index: int, item: Mapping[str, Any]) -> str:
    evidence = item["evidence"]
    platforms = ", ".join(sorted({_platform_label(str(row["platform"])) for row in evidence}))
    quotes = "".join(_evidence_quote(row) for row in evidence[:3])
    all_rows = "".join(_evidence_row(row) for row in evidence)
    return f"""<details id="{escape(str(item['id']))}" class="finding" {'open' if index == 1 else ''}><summary><span class="num">{index:02d}</span><div><h2>{escape(str(item['title']))}</h2><p>{escape(str(item['summary']))}</p></div><span class="plus" aria-hidden="true"></span></summary><div class="findingbody"><div class="finding-main"><p class="eyebrow">Exact audience language</p>{quotes}<details class="all"><summary>View all {int(item['conversation_count'])} supporting conversations</summary>{all_rows}</details></div><aside class="implication"><p class="eyebrow">Strategic implication</p><p>{escape(str(item['tension']))}</p><div class="finding-stats"><span>{int(item['conversation_count'])} conversations</span><span>{int(item['source_count'])} sources</span><span>{escape(platforms)}</span></div><a class="button secondary small" href="/research/{escape(str(item['project_id']))}/evidence?finding={index}">See Evidence</a></aside></div></details>"""


def _language_gap(project: Mapping[str, Any], csrf: str = "") -> str:
    items = project.get("outputs", {}).get("LANGUAGE_GAP", [])
    if not items:
        return _output_empty(
            project, csrf, active="messaging-gap", eyebrow="MESSAGING GAP",
            title="See where category language misses lived reality",
            explanation="Generate a saved messaging contrast grounded in this project’s completed findings.",
            action="generate-messaging-gap", button="Generate Messaging Gap",
        )
    cards = "".join(f"""<details class="gap-card" {'open' if index == 1 else ''}><summary><span>Gap {index:02d}</span><strong>{escape(str(item['content']['title']))}</strong><span class="plus" aria-hidden="true"></span></summary><div class="gap-grid"><section><h3>What companies often say</h3><p>{escape(str(item['content']['company_language']))}</p></section><section class="tint"><h3>What the audience actually says</h3><p>{escape(str(item['content']['audience_language']))}</p></section><section><h3>The gap</h3><p>{escape(str(item['content']['gap']))}</p></section><section class="tint"><h3>Messaging opportunity</h3><p>{escape(str(item['content']['opportunity']))}</p></section></div>{_output_support(item)}</details>""" for index, item in enumerate(items, 1))
    return f"""{_research_header(project, 'messaging-gap')}<section class="section-intro output-head"><div><p class="eyebrow">Messaging Gap</p><h2>Your messaging gaps</h2></div><p>Illustrative messaging contrasts built from the saved findings—not an audit of this company’s actual marketing.</p></section><section class="output-grid">{cards}</section>"""


def _hooks(project: Mapping[str, Any], csrf: str = "") -> str:
    items = project.get("outputs", {}).get("HOOK", [])
    if not items:
        return _output_empty(
            project, csrf, active="hooks", eyebrow="HOOKS",
            title="Create campaign openings from audience tension",
            explanation="Generate saved, illustrative hook directions grounded in this project’s completed findings.",
            action="generate-hooks", button="Generate Hooks",
        )
    cards = "".join(f"""<article class="hook-card" data-copy-group="hooks"><header><p class="eyebrow">Hook {index:02d}</p><button class="copy" type="button" data-copy-text="{escape(str(item['content']['headline']), quote=True)}" data-copy-label="Copy">Copy</button></header><h2 data-copy-value>{escape(str(item['content']['headline']))}</h2><div class="hook-body"><p>{escape(str(item['content']['tension']))}</p><span class="use-case">{escape(str(item['content']['use_case']))}</span>{_output_support(item)}</div></article>""" for index, item in enumerate(items, 1))
    return f"""{_research_header(project, 'hooks')}<section class="section-intro output-head"><div><p class="eyebrow">Hooks</p><h2>{len(items)} hooks</h2></div><div class="head-actions"><button class="button secondary small" type="button" data-copy-all="hooks" data-copy-label="Copy all">Copy all</button></div></section><p class="scope-note">Illustrative creative directions, not performance-tested claims. Each one traces back to project evidence.</p><section class="hooks-grid">{cards}</section>"""


def _marketing_brief(project: Mapping[str, Any], csrf: str = "") -> str:
    items = project.get("outputs", {}).get("MARKETING_BRIEF", [])
    if not items:
        return _output_empty(
            project, csrf, active="marketing-brief", eyebrow="MARKETING BRIEF",
            title="Build a grounded direction for the next creative step",
            explanation="Generate a saved working brief from this project’s completed findings.",
            action="generate-marketing-brief", button="Generate Marketing Brief",
        )
    sections = "".join(f"""<section class="brief-section" id="brief-{index:02d}"><span>{index:02d}</span><div><h2>{escape(str(item['content']['section']))}</h2><p>{escape(str(item['content']['body']))}</p>{_output_support(item, compact=True)}</div></section>""" for index, item in enumerate(items, 1))
    return f"""{_research_header(project, 'marketing-brief')}<section class="section-intro output-head"><div><p class="eyebrow">Marketing Brief</p><h2>Your Marketing Brief</h2></div><div class="head-actions"><button class="button secondary small" type="button" data-copy-target="marketing-brief-content" data-copy-label="Copy brief">Copy brief</button><button class="button secondary small" type="button" data-print-brief>Download PDF</button></div></section><p class="scope-note">A research-grounded working brief, not a finished strategy. Every recommendation traces to the findings and evidence beneath it.</p><article class="brief" id="marketing-brief-content"><header class="brief-cover"><p class="eyebrow">Message Found</p><h1>Your Marketing Brief</h1><p>{escape(str(project['topic']))} · {escape(str(project['company_name']))} · {escape(str(project['target_market']))}</p></header>{sections}</article>"""


def _output_empty(
    project: Mapping[str, Any], csrf: str, *, active: str, eyebrow: str,
    title: str, explanation: str, action: str, button: str,
) -> str:
    project_id = escape(str(project["id"]))
    return f"""{_research_header(project, active)}<section class="output-empty card"><p class="eyebrow">{escape(eyebrow.title())}</p><h2>{escape(title)}</h2><p>{escape(explanation)}</p><form method="post" action="/research/{project_id}/{escape(action)}"><input type="hidden" name="csrf_token" value="{escape(csrf)}"><button type="submit">{escape(button)}</button></form><small>Uses only the saved research findings in this local demo. No provider call is made.</small></section>"""


def _output_support(item: Mapping[str, Any], *, compact: bool = False) -> str:
    findings = ", ".join(
        f'Finding {int(row["ordinal"]):02d} · {row["id"]}'
        for row in item.get("findings", [])
    )
    if compact:
        return f'<p class="support-line">Supports: {escape(findings)}</p>'
    quotes = "".join(_evidence_quote(row) for row in item.get("evidence", [])[:1])
    return f'<details class="output-support"><summary>Supporting evidence · {escape(findings)}</summary>{quotes}</details>'


def _evidence_library(
    project: Mapping[str, Any], *, query: Mapping[str, list[str]] | None = None,
) -> str:
    query = query or {}
    all_rows = list(project.get("evidence", []))
    finding_links: dict[str, set[str]] = {}
    used_ids: set[str] = set()
    for finding in project.get("findings", []):
        ids = {str(row["evidence_id"]) for row in finding.get("evidence", [])}
        finding_links[str(finding["ordinal"])] = ids
        used_ids.update(ids)
    scope = query.get("view", ["used"])[-1]
    if scope not in {"used", "all"}:
        scope = "used"
    platform = query.get("platform", ["all"])[-1]
    finding = query.get("finding", ["all"])[-1]
    search = query.get("q", [""])[-1].strip()
    per_page = int(query.get("per_page", ["25"])[-1]) if query.get("per_page", ["25"])[-1] in {"25", "50"} else 25
    rows = [row for row in all_rows if scope == "all" or str(row["evidence_id"]) in used_ids]
    if platform != "all":
        rows = [row for row in rows if _platform_label(str(row["platform"])) == platform]
    if finding != "all":
        rows = [row for row in rows if str(row["evidence_id"]) in finding_links.get(finding, set())]
    if search:
        needle = search.casefold()
        rows = [row for row in rows if needle in str(row["verbatim_text"]).casefold() or needle in str(row["evidence_id"]).casefold()]
    pages = max(1, (len(rows) + per_page - 1) // per_page)
    raw_page = query.get("page", ["1"])[-1]
    page = min(pages, max(1, int(raw_page) if raw_page.isdigit() else 1))
    start = (page - 1) * per_page
    shown = rows[start:start + per_page]
    base = f"/research/{escape(str(project['id']))}/evidence"
    def href(**changes: str) -> str:
        from urllib.parse import urlencode
        values = {"view": scope, "platform": platform, "finding": finding, "q": search, "per_page": str(per_page), "page": str(page)}
        values.update(changes)
        return f"{base}?{urlencode(values)}"
    content = "".join(_evidence_row(row, number=start + index) for index, row in enumerate(shown, 1))
    finding_options = "".join(f'<option value="{ordinal}" {"selected" if finding == ordinal else ""}>Finding {int(ordinal):02d}</option>' for ordinal in finding_links)
    pager = "".join(f'<a class="pg" {"aria-current=page" if number == page else ""} href="{href(page=str(number))}">{number}</a>' for number in range(max(1, page - 2), min(pages, page + 2) + 1))
    empty = '<div class="empty compact"><h2>No evidence matches these filters</h2><p>The evidence itself is unchanged. Clear the filters to see everything again.</p><a class="button secondary small" href="'+base+'?view='+scope+'">Clear filters</a></div>'
    return f"""{_research_header(project, 'evidence')}<header class="section-intro output-head"><div><p class="eyebrow">Evidence</p><h2>Inspect what the findings are built on</h2><p class="scope-note">Verbatim text, stable Evidence IDs and canonical sources.</p></div><div class="download-actions"><a class="button secondary small" href="{base}.csv?scope=used">Download used evidence</a><a class="button secondary small" href="{base}.csv?scope=all">Download all analysed</a></div></header><nav class="evidence-scope" aria-label="Evidence view"><a class="{'active' if scope == 'used' else ''}" href="{href(view='used', page='1')}">Used in findings · {len(used_ids)}</a><a class="{'active' if scope == 'all' else ''}" href="{href(view='all', page='1')}">All analysed conversations · {len(all_rows):,}</a></nav><section class="evidence-list card"><form class="evidence-toolbar" method="get" action="{base}"><input type="hidden" name="view" value="{escape(scope)}"><input type="search" name="q" value="{escape(search, quote=True)}" placeholder="Search this evidence" aria-label="Search this evidence"><select name="platform" aria-label="Filter by platform"><option value="all">Platform: All</option><option value="YouTube" {'selected' if platform == 'YouTube' else ''}>YouTube</option><option value="X" {'selected' if platform == 'X' else ''}>X</option></select><select name="finding" aria-label="Filter by linked finding"><option value="all">Linked finding: All</option>{finding_options}</select><select name="per_page" aria-label="Rows per page"><option value="25" {'selected' if per_page == 25 else ''}>25 per page</option><option value="50" {'selected' if per_page == 50 else ''}>50 per page</option></select><button class="button secondary small" type="submit">Apply</button></form>{content or empty}<footer class="evidence-footer"><span>Results {start + 1 if rows else 0}–{min(start + per_page, len(rows))} of {len(rows):,}</span><nav class="pager" aria-label="Evidence pages">{pager}</nav></footer></section>"""


def _evidence_quote(row: Mapping[str, Any]) -> str:
    label = row.get("channel_name") or row.get("source_title") or "Public conversation"
    return f"""<blockquote>{escape(str(row['verbatim_text']))}<footer><span>{escape(_platform_label(str(row['platform'])))} · {escape(str(label))}</span><a href="{escape(_safe_url(str(row['source_url'])))}" target="_blank" rel="noopener noreferrer">Original source ↗</a></footer></blockquote>"""


def _evidence_row(row: Mapping[str, Any], *, number: int | None = None) -> str:
    label = row.get("channel_name") or row.get("source_title") or "Public conversation"
    number_html = f'<span class="evidence-number">{number:02d}</span>' if number is not None else ""
    detail = " · ".join(filter(None, (
        str(row.get("evidence_basis", "")),
        f'{row.get("richness", "")} richness' if row.get("richness") else "",
        str(row.get("language", "")),
    )))
    return f"""<article class="evidence">{number_html}<div><p>{escape(str(row['verbatim_text']))}</p><footer><span class="mono">{escape(str(row['evidence_id']))}</span><span>{escape(_platform_label(str(row['platform'])))}</span><span>{escape(str(row.get('source_timestamp', ''))[:10])}</span><span>{escape(str(label))}</span><details class="analysis-detail"><summary>Analysis detail</summary><p>{escape(detail)}</p></details><a href="{escape(_safe_url(str(row['source_url'])))}" target="_blank" rel="noopener noreferrer">Original source ↗</a></footer></div></article>"""


def _evidence_csv(project: Mapping[str, Any], scope: str) -> str:
    used_ids = {
        str(row["evidence_id"])
        for finding in project.get("findings", [])
        for row in finding.get("evidence", [])
    }
    rows = [
        row for row in project.get("evidence", [])
        if scope == "all" or str(row["evidence_id"]) in used_ids
    ]
    linked: dict[str, list[str]] = {}
    for finding in project.get("findings", []):
        for row in finding.get("evidence", []):
            linked.setdefault(str(row["evidence_id"]), []).append(
                f'Finding {int(finding["ordinal"]):02d}'
            )
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow((
        "evidence_id", "verbatim_text", "platform", "source_date", "linked_finding",
        "evidence_basis", "richness", "language", "source_title", "channel_name",
        "canonical_url",
    ))
    for row in rows:
        writer.writerow((
            row["evidence_id"], row["verbatim_text"], _platform_label(str(row["platform"])),
            str(row.get("source_timestamp", ""))[:10], "; ".join(linked.get(str(row["evidence_id"]), [])),
            row.get("evidence_basis", ""), row.get("richness", ""), row.get("language", ""),
            row.get("source_title", ""), row.get("channel_name", ""), row["source_url"],
        ))
    return output.getvalue()


def _account_page(
    user: Mapping[str, Any], workspace: Mapping[str, Any], csrf: str, *,
    section: str = "profile", preview: Mapping[str, Any] | None = None,
) -> str:
    tabs = f"""<nav class="account-tabs" role="tablist" aria-label="Account sections"><a role="tab" aria-selected="{'true' if section == 'profile' else 'false'}" href="/account">Profile &amp; workspace</a><a role="tab" aria-selected="{'true' if section == 'usage' else 'false'}" href="/account/usage">Usage</a></nav>"""
    if section == "profile":
        initials = "".join(part[:1].upper() for part in str(user.get("display_name", "User")).split()[:2]) or "U"
        content = f"""<p class="eyebrow">Account</p><h1>Profile &amp; workspace</h1>{tabs}<section class="account-grid"><article class="card account-card"><h2>Profile</h2><div class="profile-row"><span class="avatar" aria-hidden="true">{escape(initials)}</span><div><strong>{escape(str(user.get('display_name', '')))}</strong><span>{escape(str(user.get('email', '')))}</span></div></div><div class="field-row"><div class="field"><label>Display name</label><input value="{escape(str(user.get('display_name', '')), quote=True)}" readonly></div><div class="field"><label>Email</label><input value="{escape(str(user.get('email', '')), quote=True)}" readonly></div></div><p class="scope-note">Profile editing is not connected in this local release candidate.</p></article><article class="card account-card"><h2>Workspace</h2><dl class="account-facts"><div><dt>Workspace</dt><dd>{escape(str(workspace.get('name', user.get('workspace_name', ''))))}</dd></div><div><dt>Role</dt><dd>{escape(str(user.get('role', '')).title())}</dd></div><div><dt>Research projects</dt><dd>{int(workspace.get('project_count', 0)):,}</dd></div></dl><a class="button secondary small" href="/account/usage">View usage</a></article></section>"""
    else:
        content = f"""<p class="eyebrow">Account</p><h1>Usage</h1>{tabs}<section class="usage-summary"><article class="usage-stat"><span>Conversations analysed</span><strong>{int(workspace.get('conversations_analyzed', 0)):,}</strong></article><article class="usage-stat"><span>Useful experiences</span><strong>{int(workspace.get('useful_experiences', 0)):,}</strong></article><article class="usage-stat"><span>Completed projects</span><strong>{int(workspace.get('project_count', 0)):,}</strong></article></section><section class="card usage-card"><header><div><h2>Credits</h2><p>The current local preview has no connected billing or credit ledger.</p></div><button class="button small" type="button" data-add-credits>Add credits</button></header><div class="usage-empty"><strong>Credit balance unavailable</strong><span>Connect the approved billing system before displaying or changing a balance.</span></div></section><div class="modal-scrim" data-credit-scrim hidden></div><section class="credit-modal" data-credit-modal hidden role="dialog" aria-modal="true" aria-labelledby="credit-title"><header><div><p class="eyebrow">Request window</p><h2 id="credit-title">Add credits</h2></div><button class="icon-btn" type="button" data-credit-close aria-label="Close">×</button></header><p>Credits are used by research runs and generated outputs.</p><div class="field"><label for="credit-amount">Amount (USD)</label><input id="credit-amount" value="10" inputmode="decimal" aria-describedby="credit-help"><small id="credit-help">Enter an amount between $5 and $90.</small></div><div class="credit-total"><span>You would receive</span><strong data-credit-total>100 credits</strong></div><div class="field"><label for="credit-method">Payment method</label><select id="credit-method"><option>Visa ending in 1995</option><option>+ Add payment method</option></select></div><footer><button class="button secondary small" type="button" data-credit-close>Cancel</button><button class="button small" type="button" data-credit-continue>Continue</button></footer><p class="scope-note">No payment provider is connected. Continue cannot charge or change a balance.</p></section>"""
    return _layout("Account", _preview_notice(preview or {}) + content, csrf=csrf, preview=preview, active="account")


def _progress_payload(detail: Mapping[str, Any]) -> Mapping[str, Any]:
    depth = int(detail["requested_depth"])
    analyzed = int(detail["conversations_analyzed"])
    return {"status": detail["status"], "stage": int(detail["current_stage"]), "stage_label": STAGES[int(detail["current_stage"])], "analyzed": analyzed, "depth": depth, "useful": int(detail["useful_experiences"]), "percent": round(min(100, 100 * analyzed / depth), 1), "eta_seconds": detail["eta_seconds"], "terminal": detail["status"] not in {"QUEUED", "RUNNING", "SYNTHESIZING", "CANCEL_REQUESTED"}}


def _progress_script(project_id: str) -> str:
    return f"""setInterval(async()=>{{const r=await fetch('/api/research/{project_id}/progress');if(!r.ok)return;const p=await r.json();document.getElementById('counter').innerHTML=p.analyzed.toLocaleString()+' <span>of '+p.depth.toLocaleString()+'</span>';document.getElementById('useful').textContent=p.useful.toLocaleString()+' useful experiences found so far';document.getElementById('bar').style.width=p.percent+'%';document.getElementById('eta').textContent=p.eta_seconds===null?'Estimating completion time…':('About '+Math.max(1,Math.round(p.eta_seconds/60))+' minutes remaining');if(p.terminal||p.stage===6)location.reload();}},900);"""


def _message_page(message: str) -> str:
    return _layout("Audience Intelligence", f'<section class="auth-card standalone"><h1>{escape(message)}</h1><a class="button" href="/">Back home</a></section>', nav=False)


def _status_label(status: str) -> str:
    return {"COMPLETED_LIMITED": "Completed with available data", "COMPLETED_PARTIAL": "Partially completed", "CANCEL_REQUESTED": "Finishing current batch", "SYNTHESIZING": "Finding what repeats"}.get(status, status.replace("_", " ").title())


def _date_label(value: str) -> str:
    return value[:10] if value else ""


def _safe_url(value: str) -> str:
    return value if value.startswith(("https://", "http://")) else "#"


def _platform_label(value: str) -> str:
    return "YouTube" if value.upper() == "YOUTUBE" else value.title()


CSS = """
:root{--ink:#14232b;--muted:#5e7078;--canvas:#f3f7f7;--card:#fff;--line:#d6e0e1;--soft:#e7eff0;--blue:#2457d6;--blue-dark:#173e9e;--mint:#d9f3e8;--green:#17644b;--coral:#df6d55;--shadow:0 18px 50px rgba(20,35,43,.08)}*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:var(--canvas);color:var(--ink);font:16px/1.55 "Instrument Sans",system-ui,-apple-system,"Segoe UI",sans-serif}a{color:inherit}button,input,select{font:inherit}button,.button{display:inline-flex;align-items:center;justify-content:center;border:0;border-radius:10px;padding:13px 20px;background:var(--blue);color:#fff;text-decoration:none;font-weight:750;cursor:pointer;transition:transform .16s,background .16s}button:hover,.button:hover{background:var(--blue-dark);transform:translateY(-1px)}button:focus-visible,a:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible{outline:3px solid rgba(36,87,214,.28);outline-offset:3px}.button.secondary{background:#fff;color:var(--ink);border:1px solid var(--line)}nav[aria-label="Primary navigation"]{height:72px;display:flex;align-items:center;justify-content:space-between;padding:0 max(28px,5vw);background:rgba(255,255,255,.94);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:20;backdrop-filter:blur(12px)}.brand{display:flex;align-items:center;gap:11px;text-decoration:none;font-weight:850;letter-spacing:-.02em}.brand-mark{display:block;width:32px;height:32px;flex:none}.navlinks{display:flex;align-items:center;gap:24px}.navlinks>a{font-size:.9rem;text-decoration:none;font-weight:650}.navlinks form{margin:0}.nav-signout{background:none;color:var(--muted);padding:4px;font-size:.9rem}.nav-signout:hover{background:none;color:var(--ink);transform:none}.preview-badge{padding:5px 9px;background:var(--mint);color:var(--green);border-radius:99px;font-size:.7rem;font-weight:850;letter-spacing:.08em;text-transform:uppercase}main{max-width:1440px;margin:0 auto;padding:0 max(28px,5vw) 80px}.eyebrow{margin:0 0 10px;color:var(--blue);font:800 .7rem/1.2 ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:.14em}.hero{padding:12vh 0 10vh;max-width:930px}.hero h1,.auth-context h1{font:650 clamp(3.2rem,7vw,6.7rem)/.94 "Instrument Sans",system-ui,sans-serif;letter-spacing:-.055em;margin:.15em 0}.lede{font-size:1.3rem;max-width:720px;color:var(--muted)}.actions{display:flex;gap:12px;margin-top:30px}.strip{display:grid;grid-template-columns:repeat(3,1fr);border:1px solid var(--line);background:var(--line);gap:1px}.strip span{background:#fff;padding:23px;font-weight:700}.access{display:grid;grid-template-columns:1fr 1fr;gap:8vw;padding:90px 0}.access h2{font:650 2.5rem/1.1 "Instrument Sans",system-ui,sans-serif}.access form,.auth-card form,.request-card form,.internal-card form{display:grid;gap:18px}.auth-shell{min-height:100vh;display:grid;grid-template-columns:1.15fr .85fr;margin:0 min(-5vw,-28px);background:var(--ink)}.auth-context{padding:9vh 8vw;color:#fff;background:radial-gradient(circle at 20% 90%,#2457d6 0,transparent 42%),var(--ink);display:flex;flex-direction:column;justify-content:center}.auth-context .eyebrow{color:#94b5ff}.auth-context h1{font-size:clamp(3rem,6vw,5.6rem);max-width:800px}.auth-context p:last-child{color:#c3d0d4;max-width:580px;font-size:1.1rem}.auth-card{align-self:center;margin:7vw;padding:42px;background:#fff;border-radius:18px;box-shadow:var(--shadow)}.auth-card h2{font:650 2.2rem/1.1 "Instrument Sans",system-ui,sans-serif;margin:.2em 0 26px}.auth-card.standalone{max-width:560px;margin:12vh auto}.auth-card.standalone h1{font:650 2.4rem/1.1 "Instrument Sans",system-ui,sans-serif}label{display:grid;gap:7px;font-weight:720}label small{font-weight:450;color:var(--muted)}input,select{width:100%;padding:13px 14px;border:1px solid #aebfc3;border-radius:9px;background:#fff;color:var(--ink)}input:hover,select:hover{border-color:#7d949a}.alert{padding:13px 15px;background:#fff0eb;color:#873420;border-left:3px solid var(--coral);border-radius:6px}.muted{color:var(--muted)}.preview-notice{max-width:720px;display:flex;gap:10px;margin:24px 0 0;padding:9px 12px;background:#eef5ff;border:1px solid #d6e4ff;border-radius:8px;color:#3d5065;font-size:.8rem}.preview-notice strong{color:var(--blue);white-space:nowrap}.request-grid{min-height:calc(100vh - 110px);display:grid;grid-template-columns:minmax(300px,.82fr) minmax(520px,1.18fr);gap:7vw;align-items:center;padding:42px 0 64px}.request-intro h1,.pagehead h1,.progress-head h1,.research-head h1{font:650 clamp(2.8rem,5vw,5.1rem)/.98 "Instrument Sans",system-ui,sans-serif;letter-spacing:-.045em;margin:.16em 0}.request-intro>p:not(.eyebrow){max-width:570px;color:var(--muted);font-size:1.08rem}.context-note{display:grid;gap:8px;margin-top:42px;padding-left:18px;border-left:3px solid var(--blue)}.context-note span{color:var(--muted);font-size:.78rem;text-transform:uppercase;letter-spacing:.1em}.request-card{padding:36px;background:#fff;border:1px solid var(--line);border-radius:18px;box-shadow:var(--shadow)}.request-card form{gap:21px}.field-row{display:grid;grid-template-columns:1fr 1fr;gap:16px}.internal-card{max-width:720px;margin:8vh auto;padding:38px;background:#fff;border:1px dashed #809398;border-radius:14px}.pagehead{padding:64px 0 28px}.pagehead h1{font-size:4rem}.pagehead p:last-child{color:var(--muted)}.projects{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px}.project{display:block;padding:25px;background:#fff;border:1px solid var(--line);border-radius:14px;text-decoration:none;transition:transform .16s,box-shadow .16s,border .16s}.project:hover{transform:translateY(-2px);box-shadow:var(--shadow);border-color:#b9c7ca}.project-top{display:flex;justify-content:space-between;align-items:center}.project time{color:var(--muted);font-size:.78rem}.project h2{font:650 1.8rem/1.1 "Instrument Sans",system-ui,sans-serif;margin:20px 0 3px}.project-company{margin:0;color:var(--muted)}.project dl,.research-head dl{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:24px 0 0;padding-top:18px;border-top:1px solid var(--line)}dt{font-size:.68rem;text-transform:uppercase;letter-spacing:.1em;color:var(--muted)}dd{margin:3px 0 0;font-weight:750}.status{display:inline-flex;padding:5px 8px;border-radius:99px;background:var(--soft);font-size:.68rem;font-weight:850;letter-spacing:.07em;text-transform:uppercase}.status.completed,.status.completed_limited,.status.completed_partial{background:var(--mint);color:var(--green)}.empty{grid-column:1/-1;padding:70px 30px;text-align:center;background:#fff;border:1px dashed #aebfc3;border-radius:14px}.empty-mark{display:grid;place-items:center;width:42px;height:42px;margin:auto;border-radius:12px;background:var(--mint);color:var(--green);font-size:1.4rem}.empty h2{font:650 2rem/1.1 "Instrument Sans",system-ui,sans-serif;margin:18px 0 8px}.empty p{color:var(--muted)}.progress-head{padding:58px 0 30px}.progress-head>a{color:var(--muted);text-decoration:none;font-size:.85rem}.progress-head h1{font-size:4rem}.progress-head>p:last-child{color:var(--muted)}.progress{display:grid;grid-template-columns:.8fr 1.2fr;gap:6vw;padding:42px;background:#fff;border:1px solid var(--line);border-radius:18px;box-shadow:var(--shadow)}.counter{font:650 4rem/1 "Instrument Sans",system-ui,sans-serif;margin:0}.counter span{font:500 1rem/1.2 "Instrument Sans",system-ui,sans-serif;color:var(--muted)}.bar{height:9px;margin:22px 0 10px;background:var(--soft);border-radius:10px;overflow:hidden}.bar i{display:block;height:100%;background:linear-gradient(90deg,var(--blue),#47a4d8);transition:width .3s}.progress ol{list-style:none;padding:0;margin:0;display:grid}.progress ol li{display:grid;grid-template-columns:34px 1fr;gap:13px;align-items:center;padding:11px 0;color:#8a9a9f;border-bottom:1px solid var(--soft)}.progress ol li span{display:grid;place-items:center;width:28px;height:28px;border:1px solid;border-radius:50%;font-size:.72rem}.progress ol li strong{font-size:.78rem;letter-spacing:.06em}.progress ol .done,.progress ol .active{color:var(--ink)}.progress ol .active span{background:var(--blue);border-color:var(--blue);color:#fff}.research-head{display:grid;grid-template-columns:1fr auto;gap:40px;align-items:end;padding:54px 0 26px}.research-head h1{font-size:4.2rem}.research-head>div>p:last-child{color:var(--muted)}.research-head dl{min-width:430px;margin:0;grid-template-columns:repeat(3,1fr)}.result-tabs{display:flex;gap:4px;position:static;height:auto;padding:0;background:transparent;border:0;border-bottom:1px solid var(--line);backdrop-filter:none}.result-tabs a{padding:13px 17px;text-decoration:none;color:var(--muted);font-weight:700;font-size:.88rem;border-bottom:3px solid transparent}.result-tabs a.active{color:var(--ink);border-color:var(--blue)}.section-intro{display:grid;grid-template-columns:1fr 1fr;gap:8vw;align-items:end;padding:52px 0 26px}.section-intro h2{font:650 clamp(2rem,3.7vw,3.5rem)/1.02 "Instrument Sans",system-ui,sans-serif;letter-spacing:-.035em;margin:.1em 0}.section-intro>p{color:var(--muted);max-width:550px}.coverage{display:grid;grid-template-columns:auto 1fr;gap:18px;margin-top:28px;padding:15px 18px;background:#fff7e9;border:1px solid #f1d9ab;border-radius:9px}.coverage span{color:#68583c}.findings{display:grid;gap:14px}.finding{background:#fff;border:1px solid var(--line);border-radius:14px;overflow:hidden}.finding>summary{list-style:none;display:grid;grid-template-columns:48px 1fr 26px;gap:20px;padding:25px;cursor:pointer}.finding h2{font:650 1.75rem/1.12 "Instrument Sans",system-ui,sans-serif;margin:0}.finding summary p{margin:8px 0;color:var(--muted)}.num{font:800 .78rem/1 ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--blue);padding-top:7px}.plus{font-size:1.7rem}.finding-stats{display:flex;flex-wrap:wrap;gap:8px}.finding-stats span,.use-case{padding:5px 8px;border-radius:6px;background:var(--soft);font-size:.72rem;font-weight:700;color:#455960}.findingbody{border-top:1px solid var(--line);padding:28px 28px 34px;margin-left:68px}.tension{font-weight:750}.all summary,.output-support summary{cursor:pointer;font-weight:750;color:var(--blue)}blockquote{margin:20px 0;padding:18px 20px;border-left:3px solid var(--blue);background:#f7f9fb;font:500 1.1rem/1.55 "Instrument Sans",system-ui,sans-serif}blockquote footer{display:flex;justify-content:space-between;gap:12px;margin-top:10px;font:500 .72rem/1.4 "Instrument Sans",system-ui,sans-serif;color:var(--muted)}blockquote footer a{color:var(--blue)}.text-link{display:inline-block;margin:26px 0;color:var(--blue);font-weight:750;text-decoration:none}.output-grid{display:grid;gap:18px}.gap-card,.hook-card,.brief{background:#fff;border:1px solid var(--line);border-radius:14px}.gap-card{padding:28px}.gap-card>h2,.hook-card h2{font:650 1.8rem/1.12 "Instrument Sans",system-ui,sans-serif;margin:0 0 22px}.gap-compare,.gap-conclusion{display:grid;grid-template-columns:1fr 1fr;gap:1px;background:var(--line);border:1px solid var(--line)}.gap-compare>div,.gap-conclusion>div{padding:20px;background:#f8fbfb}.gap-conclusion{margin-top:1px}.gap-conclusion>div:last-child{background:#eef5ff}.gap-card h3{margin:0 0 7px;font-size:.75rem;text-transform:uppercase;letter-spacing:.08em}.gap-card p{margin:0}.output-support{margin-top:20px;padding-top:15px;border-top:1px solid var(--line)}.hooks-grid{display:grid;grid-template-columns:1fr 1fr;gap:18px}.hook-card{padding:26px;display:flex;flex-direction:column}.hook-card>p{color:var(--muted)}.hook-top{display:flex;justify-content:space-between}.copy{padding:5px 9px;background:#eef5ff;color:var(--blue);font-size:.72rem}.copy:hover{background:#dce9ff;color:var(--blue-dark)}.hook-card .use-case{align-self:flex-start;margin-top:auto}.brief{overflow:hidden}.brief-section{display:grid;grid-template-columns:48px 1fr;gap:24px;padding:25px;border-bottom:1px solid var(--line)}.brief-section:last-child{border:0}.brief-section>span{font:800 .75rem/1 ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--blue);padding-top:7px}.brief-section h2{font:650 1.45rem/1.15 "Instrument Sans",system-ui,sans-serif;margin:0}.brief-section p{margin:8px 0 0}.support-line{color:var(--blue);font-size:.74rem!important;font-weight:700}.evidence-list{display:grid;gap:10px}.evidence{padding:20px;background:#fff;border:1px solid var(--line);border-radius:10px}.evidence p{margin:0 0 14px}.evidence footer{display:flex;flex-wrap:wrap;gap:8px;color:var(--muted);font-size:.7rem}.evidence footer span{padding:4px 7px;background:var(--soft);border-radius:5px}.evidence footer a{margin-left:auto;color:var(--blue)}.output-empty{max-width:760px;margin:64px auto;padding:42px;background:#fff;border:1px solid var(--line);border-radius:18px;box-shadow:var(--shadow);text-align:center}.output-empty h2{font:650 clamp(2rem,4vw,3.1rem)/1.08 "Instrument Sans",system-ui,sans-serif;letter-spacing:-.035em;margin:.2em 0}.output-empty>p:not(.eyebrow){color:var(--muted);font-size:1.05rem}.output-empty form{margin:26px 0 14px}.output-empty small{display:block;color:var(--muted)}
@media(max-width:960px){.auth-shell,.request-grid,.research-head,.section-intro{grid-template-columns:1fr}.auth-shell{margin:0 min(-5vw,-28px)}.auth-card{margin:30px}.request-grid{gap:30px}.context-note{display:none}.research-head dl{min-width:0}.projects,.hooks-grid{grid-template-columns:1fr}.research-head{gap:20px}.section-intro{gap:15px}.progress{grid-template-columns:1fr}.coverage{grid-template-columns:1fr}}@media(max-width:680px){nav[aria-label="Primary navigation"]{height:auto;padding:13px 18px;align-items:flex-start}.brand span:last-child{display:none}.navlinks{gap:12px;flex-wrap:wrap;justify-content:flex-end}.preview-badge{order:4}.auth-shell{grid-template-columns:1fr;margin:0 -28px}.auth-context{display:none}.auth-card{margin:24px}.field-row,.gap-compare,.gap-conclusion{grid-template-columns:1fr}.request-card{padding:24px}.pagehead h1,.progress-head h1,.research-head h1{font-size:3rem}.project dl,.research-head dl{grid-template-columns:1fr 1fr}.result-tabs{overflow-x:auto}.result-tabs a{white-space:nowrap;padding:12px 10px}.finding>summary{grid-template-columns:32px 1fr}.finding .plus{display:none}.findingbody{margin-left:0;padding:22px}.section-intro{padding-top:38px}.preview-notice{display:grid}.coverage{margin-top:20px}blockquote footer{display:grid}.evidence footer a{margin-left:0}.brief-section{grid-template-columns:30px 1fr}}@media(prefers-reduced-motion:reduce){*{scroll-behavior:auto!important;transition:none!important}}
"""

# The approved Message Found workspace is maintained separately from the HTTP
# transport so the visual handoff can be reproduced without altering route,
# authentication, CSRF, or persistence behavior above.
from .workspace_views import (  # noqa: E402,F401
    _account_page, _display_date, _evidence_csv, _evidence_xlsx, _hooks, _internal_fixture_page, _language_gap,
    _layout, _library_page, _login_page, _marketing_brief, _message_page,
    _new_research_page, _preview_notice, _progress_payload, _project_page,
    _public_page, _workspace_script, APP_ORIGIN, HONEYPOT_FIELD, PUBLIC_HOSTS, PUBLIC_ORIGIN,
)
