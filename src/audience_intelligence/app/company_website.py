"""Optional company website supplied with New Research (2026-09-15).

It anchors company identity: companies that share a name are told apart by their site. Input accepts a bare domain or
a full http(s) URL; a missing scheme becomes https://. Validation reuses the Messaging Gap safe-fetch protections
(`website_messaging._validate` and its public-address check), so the same addresses that could never be read there
are refused before research starts.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlparse, urlunparse

from . import website_messaging

ERROR = "Enter a valid company website, for example amura.ai or https://amura.ai"
_HOST_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")


class WebsiteInputError(ValueError):
    """Invalid company website; the form shows the message beside the field."""


def with_scheme(raw: str) -> str:
    """The scheme-completing half of `normalize`: "" stays "", a bare domain becomes https://, an http(s) address is
    left as entered, and anything that is not a plain web address (javascript:, mailto:, control characters, an
    over-long value) is refused. No name resolution and no page read, so callers that fetch the page still apply the
    safe-fetch protections themselves (Messaging Gap, 2026-09-16)."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if len(text) > 300 or any(ord(ch) < 33 for ch in text):
        raise WebsiteInputError(ERROR)
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", text):
        if ":" in text.split("/", 1)[0] and not re.match(r"^[^/:]+:\d+(/|$)", text):
            raise WebsiteInputError(ERROR)  # e.g. "javascript:alert(1)", "mailto:x@y"
        text = "https://" + text
    return text


def normalize(raw: str, *, resolver=socket.getaddrinfo) -> str:
    """'' when nothing was supplied; otherwise a normalized https/http URL, or WebsiteInputError."""
    text = with_scheme(raw)
    if not text:
        return ""
    try:
        parsed = website_messaging._validate(text)
    except website_messaging.NotChecked as exc:
        raise WebsiteInputError(ERROR) from exc
    host = (parsed.hostname or "").rstrip(".").lower()
    try:
        ipaddress.ip_address(host)
        raise WebsiteInputError(ERROR)  # a company website is a named site, never a bare IP address
    except ValueError:
        pass
    labels = host.split(".")
    if len(labels) < 2 or not all(_HOST_LABEL.match(label) for label in labels) or labels[-1].isdigit():
        raise WebsiteInputError(ERROR)
    if host in {"localhost"} or labels[-1] in {"localhost", "local", "internal", "lan", "home", "test", "invalid", "example"}:
        raise WebsiteInputError(ERROR)
    try:
        website_messaging._public_addresses(host, parsed.port or (443 if parsed.scheme == "https" else 80), resolver)
    except website_messaging.NotChecked as exc:
        raise WebsiteInputError(ERROR) from exc
    path = parsed.path if parsed.path not in ("", "/") else ""
    return urlunparse((parsed.scheme, host if not parsed.port else f"{host}:{parsed.port}", path, "", "", ""))


def normalize_for_comparison(raw: str) -> str:
    """Scheme-tolerant form for comparing an already-accepted address (no network, no validation)."""
    text = str(raw or "").strip()
    return text if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", text) else ("https://" + text if text else "")


def site_key(url: str) -> str:
    """Identity key for a website: its host without a leading www. ('' for no website)."""
    if not url:
        return ""
    host = (urlparse(url).hostname or "").rstrip(".").lower()
    return host[4:] if host.startswith("www.") else host


def same_site(a: str, b: str) -> bool:
    """True when both URLs belong to the same site (equal host, or one is a subdomain of the other)."""
    ka, kb = site_key(a), site_key(b)
    return bool(ka and kb) and (ka == kb or ka.endswith("." + kb) or kb.endswith("." + ka))
