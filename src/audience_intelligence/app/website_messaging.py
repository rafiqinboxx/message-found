"""Bounded single-page reading of a supplied company website for Messaging Gap.

One public http(s) page, no JavaScript, no crawling, no paid fallback. Every hop (including
redirects) must resolve only to public addresses, and the connection is made to the validated
address, so a later DNS answer cannot redirect it to localhost, a private network or cloud
metadata. The page text is untrusted data: it is extracted verbatim, bounded, and passed to the
model as a separate labelled section, never as instructions. Failure never blocks generation.
"""
from __future__ import annotations

import html
import http.client
import ipaddress
import re
import socket
import ssl
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

VERSION = "website-messaging-single-page-v1"
TIMEOUT_SECONDS = 6
MAX_BYTES = 1_000_000
MAX_REDIRECTS = 3
MAX_ITEMS = 25
MAX_ITEM_CHARS = 400
MAX_TOTAL_CHARS = 5000
MIN_ITEMS = 2
USER_AGENT = "MessageFound-website-check/1.0"


class NotChecked(Exception):
    pass


def _public_addresses(host, port, resolver):
    try:
        infos = resolver(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise NotChecked("the website address could not be resolved") from exc
    addresses = []
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split("%", 1)[0])
        if (not address.is_global or address.is_multicast or address.is_reserved
                or address.is_loopback or address.is_link_local or address.is_private):
            raise NotChecked("the website address is not a public internet address")
        addresses.append(str(address))
    if not addresses:
        raise NotChecked("the website address could not be resolved")
    return addresses


def _validate(url):
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise NotChecked("only public http or https website addresses can be checked")
    if parsed.username or parsed.password:
        raise NotChecked("website addresses with credentials are not checked")
    if parsed.port not in (None, 80, 443):
        raise NotChecked("only standard web ports are checked")
    try:
        ipaddress.ip_address(parsed.hostname)
        raise NotChecked("enter the website's domain name rather than an IP address")
    except ValueError:
        pass
    return parsed


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, address, host, **kwargs):
        super().__init__(host, **kwargs)
        self._address = address

    def connect(self):
        sock = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class _PinnedHTTP(http.client.HTTPConnection):
    def __init__(self, address, host, **kwargs):
        super().__init__(host, **kwargs)
        self._address = address

    def connect(self):
        self.sock = socket.create_connection((self._address, self.port), self.timeout)


def _get(parsed, resolver):
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    address = _public_addresses(parsed.hostname, port, resolver)[0]
    if parsed.scheme == "https":
        connection = _PinnedHTTPS(address, parsed.hostname, port=port, timeout=TIMEOUT_SECONDS,
                                  context=ssl.create_default_context())
    else:
        connection = _PinnedHTTP(address, parsed.hostname, port=port, timeout=TIMEOUT_SECONDS)
    path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
    try:
        connection.request("GET", path, headers={"User-Agent": USER_AGENT, "Accept": "text/html",
                                                 "Accept-Encoding": "identity", "Host": parsed.netloc})
        response = connection.getresponse()
        body = response.read(MAX_BYTES + 1) if 200 <= response.status < 300 else b""
        return response.status, response.getheader("Location"), response.getheader("Content-Type", ""), body
    except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
        raise NotChecked("the website did not respond in time or refused the connection") from exc
    finally:
        connection.close()


def _same_site(a, b):
    strip = lambda host: host.lower()[4:] if host.lower().startswith("www.") else host.lower()
    return strip(a) == strip(b)


class _Extractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe"}
    KEEP = {"title": "title", "h1": "headline", "h2": "heading", "h3": "heading", "p": "text", "li": "text"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items, self._skip, self._stack = [], 0, []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "meta":
            values = dict(attrs)
            if (values.get("name") or values.get("property") or "").lower() in {"description", "og:description"}:
                self.items.append(("description", values.get("content") or ""))
        elif tag in self.KEEP and not self._skip:
            self._stack.append([tag, []])

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif self._stack and self._stack[-1][0] == tag:
            name, parts = self._stack.pop()
            self.items.append((self.KEEP[name], "".join(parts)))

    def handle_data(self, data):
        if not self._skip and self._stack:
            self._stack[-1][1].append(data)


class _Declarations(HTMLParser):
    """The page's own statements of where it lives: <link rel=canonical>, <link rel=alternate hreflang=...> and
    og:url. Nothing else is collected."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.urls = []

    def handle_starttag(self, tag, attrs):
        values = {k.lower(): (v or "") for k, v in attrs}
        rel = set(values.get("rel", "").lower().split())
        if tag == "link" and values.get("href") and ("canonical" in rel or ("alternate" in rel and values.get("hreflang"))):
            self.urls.append(values["href"])
        elif tag == "meta" and values.get("property", "").lower() == "og:url" and values.get("content"):
            self.urls.append(values["content"])


MAX_DECLARED_SITES = 20


def declared_sites(body, content_type, base_url):
    """Distinct https origins the page declares for itself, bounded; relative links resolve against the page."""
    charset = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    parser = _Declarations()
    try:
        parser.feed(body[:MAX_BYTES].decode(charset.group(1) if charset else "utf-8", errors="replace"))
    except (LookupError, ValueError):
        return []
    origins = []
    for href in parser.urls:
        target = urlparse(urljoin(base_url, href.strip()))
        if target.scheme != "https" or not target.hostname or target.username or target.password:
            continue
        origin = f"https://{target.hostname.lower()}/"
        if origin not in origins:
            origins.append(origin)
        if len(origins) >= MAX_DECLARED_SITES:
            break
    return origins


def extract(body, content_type):
    charset = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    text = body[:MAX_BYTES].decode(charset.group(1) if charset else "utf-8", errors="replace")
    parser = _Extractor()
    parser.feed(text)
    seen, items, total = set(), [], 0
    for kind, raw in parser.items:
        value = re.sub(r"\s+", " ", html.unescape(raw)).strip()
        minimum = 25 if kind == "text" else 3
        key = value.casefold()
        if len(value) < minimum or key in seen:
            continue
        seen.add(key)
        value = value[:MAX_ITEM_CHARS]
        if total + len(value) > MAX_TOTAL_CHARS or len(items) >= MAX_ITEMS:
            break
        items.append({"kind": kind, "text": value})
        total += len(value)
    return items


def check(url, *, resolver=socket.getaddrinfo, getter=None, now=None, company_identity=False):
    """Return a JSON-safe record: status CHECKED or NOT_CHECKED, never raises.

    `company_identity` (company understanding only, 2026-09-17): a redirect to another site is followed instead of
    refused, because where a company's own address sends visitors is evidence of which site is theirs (a regional or
    language domain). Every hop still passes `_validate` and the public-address check in the getter. The record then
    also lists the redirect hops and the sites the page declares as its own (canonical, og:url, hreflang alternates);
    the extracted `items` are unchanged. Messaging Gap keeps the same-site-only behaviour."""
    getter = getter or _get
    checked_at = (now or datetime.now(timezone.utc)).isoformat()
    record = {"version": VERSION, "requested_url": url, "final_url": None, "status": "NOT_CHECKED",
              "checked_at": checked_at, "reason": "", "items": [],
              "scope": "One page only; not the whole website or brand."}
    redirects = []
    try:
        parsed = _validate(url)
        start_host = parsed.hostname
        for _ in range(MAX_REDIRECTS + 1):
            status, location, content_type, body = getter(parsed, resolver)
            if status in (301, 302, 303, 307, 308) and location:
                target = urljoin(parsed.geturl(), location)
                parsed = _validate(target)
                if not _same_site(parsed.hostname, start_host):
                    if not company_identity:
                        raise NotChecked("the website redirected to a different site")
                    redirects.append(parsed.geturl())
                continue
            if not 200 <= status < 300:
                raise NotChecked(f"the website returned HTTP {status}")
            if "html" not in (content_type or "").lower():
                raise NotChecked("the address did not return a web page")
            items = extract(body, content_type)
            if len(items) < MIN_ITEMS:
                raise NotChecked("too little readable text was found on the page")
            record.update(status="CHECKED", final_url=parsed.geturl(), items=items,
                          truncated=len(body) > MAX_BYTES)
            if company_identity:
                record.update(redirect_urls=redirects, declared_sites=declared_sites(body, content_type, parsed.geturl()))
            return record
        raise NotChecked("the website redirected too many times")
    except NotChecked as exc:
        record["reason"] = str(exc)
        return record
    except Exception:
        record["reason"] = "the website could not be read"
        return record
