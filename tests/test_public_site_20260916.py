"""Public launch surface: early-access enquiries, founder-only viewing, indexing rules and social preview (2026-09-16).

The approved homepage already posted its early-access form to `/leads`; nothing served that route, so a submission was
lost. It is now stored, readable and exportable by the founder alone, excluded from search engines, and the page
carries the approved preview metadata. Offline: no network, no provider call, no design change.
"""
import json
import tempfile
import unittest
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread

from audience_intelligence.app import web
from audience_intelligence.app.database import Database
from audience_intelligence.app.repository import Repository
from audience_intelligence.app.workspace_views import _HONEYPOT, _public_page

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "src/audience_intelligence/app/templates/message-found-homepage.html"
OG_IMAGE = ROOT / "src/audience_intelligence/app/static/message-found/message-found-share-minimal-final.png"
APPROVED_SOURCE = ROOT / "message-found-share-minimal-final.png"
SHARE_URL = "/static/message-found/message-found-share-minimal-final.png?v=9d4b9b08"


def repository():
    tmp = tempfile.TemporaryDirectory()
    database = Database(Path(tmp.name) / "site.sqlite3")
    database.migrate()
    return tmp, Repository(database)


class InterestStorage(unittest.TestCase):
    def test_an_enquiry_is_stored_once_per_address_and_kind(self):
        tmp, repo = repository()
        self.addCleanup(tmp.cleanup)
        first = repo.save_interest(kind="WAITLIST", email="Jo@Example.com", company="Acme", source="homepage")
        again = repo.save_interest(kind="WAITLIST", email="jo@example.com", company="Acme Ltd", source="homepage")
        other = repo.save_interest(kind="DEMO", email="jo@example.com", company="Acme Ltd", source="homepage")
        rows = repo.interest_submissions()
        self.assertEqual(first, again, "a repeat updates the same row")
        self.assertNotEqual(first, other, "a different request type is its own row")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["company"], "Acme Ltd", "the newest details win")
        self.assertEqual(rows[0]["email"], "jo@example.com", "the address is stored as most recently entered")

    def test_the_export_carries_every_field_and_nothing_else(self):
        tmp, repo = repository()
        self.addCleanup(tmp.cleanup)
        repo.save_interest(kind="WAITLIST", email="jo@example.com", company="Acme", source="homepage")
        csv_text = web._leads_csv(repo.interest_submissions())
        self.assertEqual(csv_text.splitlines()[0], "created_at,kind,email,company,note,source")
        self.assertIn("jo@example.com", csv_text)
        self.assertEqual(len(csv_text.strip().splitlines()), 2)


class SubmissionValidation(unittest.TestCase):
    def test_valid_and_invalid_submissions(self):
        self.assertEqual(web._interest_problem("jo@example.com", "Acme", "WAITLIST"), "")
        for email in ("", "not-an-email", "jo@example", "jo @example.com", "a" * 250 + "@example.com"):
            with self.subTest(email=email[:20]):
                self.assertNotEqual(web._interest_problem(email, "Acme", "WAITLIST"), "")
        self.assertNotEqual(web._interest_problem("jo@example.com", "Acme", "SOMETHING"), "")
        self.assertNotEqual(web._interest_problem("jo@example.com", "x" * 201, "WAITLIST"), "")


class PublicPageContract(unittest.TestCase):
    def test_the_approved_form_still_posts_where_the_server_listens(self):
        markup = TEMPLATE.read_text(encoding="utf-8")
        self.assertIn('action="/leads"', markup)
        self.assertIn('name="email"', markup)
        self.assertIn('name="kind" value="WAITLIST"', markup)

    def test_social_preview_and_indexing_metadata(self):
        page = _public_page(False, "messagefound.com")
        self.assertNotIn("{{ORIGIN}}", page)
        for expected in (
            '<link rel="canonical" href="https://messagefound.com/">',
            '<meta name="robots" content="index, follow, max-image-preview:large">',
            '<meta property="og:title" content="Their language. Your next message.">',
            '<meta property="og:description" content="Use AI to uncover recurring experiences and everyday language in '
            'public conversations and shape clearer brand messaging.">',
            f'<meta property="og:image" content="https://messagefound.com{SHARE_URL}">',
            '<meta name="twitter:card" content="summary_large_image">',
            '<meta name="twitter:title" content="Their language. Your next message.">',
            f'<meta name="twitter:image" content="https://messagefound.com{SHARE_URL}">',
        ):
            self.assertIn(expected, page)
        # The approved favicon is reused, not replaced.
        self.assertIn('href="/static/message-found/message-found-favicon-32.svg"', page)

    def test_the_approved_share_image_ships_unchanged(self):
        self.assertTrue(OG_IMAGE.exists(), "the approved share image ships with the app")
        if APPROVED_SOURCE.exists():
            self.assertEqual(OG_IMAGE.read_bytes(), APPROVED_SOURCE.read_bytes(),
                             "the served file is the approved asset, byte for byte")
        header = OG_IMAGE.read_bytes()[:33]
        self.assertEqual(header[1:4], b"PNG")
        width = int.from_bytes(header[16:20], "big")
        height = int.from_bytes(header[20:24], "big")
        self.assertEqual((width, height), (1200, 630))

    def test_the_share_image_url_is_versioned_and_public(self):
        page = _public_page(False, "messagefound.com")
        self.assertIn(f'content="https://messagefound.com{SHARE_URL}"', page)
        self.assertIn("?v=", SHARE_URL, "the URL carries a version so a replaced asset is not served from cache")
        # /static is answered before any session check, so the image needs no sign-in.
        self.assertTrue(SHARE_URL.startswith("/static/"))

    def test_the_public_origin_is_fixed_whichever_host_served_the_page(self):
        # 2026-09-17: one canonical home. The app host is a duplicate and is kept out of the index.
        for host in ("messagefound.com", "app.messagefound.com", "127.0.0.1", ""):
            with self.subTest(host=host):
                page = _public_page(False, host)
                self.assertIn('<link rel="canonical" href="https://messagefound.com/">', page)
                self.assertIn('<meta property="og:url" content="https://messagefound.com/">', page)
                self.assertNotIn("app.messagefound.com/\"", page)
        public = _public_page(False, "messagefound.com")
        self.assertIn('href="https://app.messagefound.com/login">Sign In</a>', public)
        self.assertIn('content="index, follow, max-image-preview:large"', public)
        app = _public_page(False, "app.messagefound.com")
        self.assertIn('href="/login">Sign In</a>', app, "on the app host sign-in stays on the same host")
        self.assertIn('<meta name="robots" content="noindex, follow">', app)
        self.assertNotIn("index, follow, max-image-preview", app)

    def test_the_honeypot_is_invisible_and_nothing_else_changes(self):
        template = TEMPLATE.read_text(encoding="utf-8")
        page = _public_page(False, "messagefound.com")
        self.assertEqual(page.count('name="website"'), 1)
        self.assertIn('tabindex="-1" autocomplete="off"', page)
        self.assertIn('aria-hidden="true" style="position:absolute;left:-10000px', page)
        # Removing the honeypot and the three host-dependent substitutions gives back the approved template.
        restored = page.replace(_HONEYPOT, "")
        restored = restored.replace('href="https://app.messagefound.com/login"', 'href="/login"')
        self.assertEqual(restored, template.replace("{{ORIGIN}}", "https://messagefound.com"))

    def test_robots_allows_the_homepage_and_refuses_everything_private(self):
        robots = web.ROBOTS.format(host="https://messagefound.com")
        self.assertIn("Allow: /$", robots)
        for private in ("/login", "/research", "/account", "/leads", "/internal"):
            self.assertIn(f"Disallow: {private}", robots)
        self.assertIn("Sitemap: https://messagefound.com/sitemap.xml", robots)
        self.assertIn("<loc>https://messagefound.com/</loc>", web.SITEMAP.format(host=web.PUBLIC_ORIGIN))
        self.assertEqual(web.PRIVATE_PREFIXES, ("/research", "/account", "/login", "/leads", "/internal"))


class ServedSite(unittest.TestCase):
    """The routes as a browser and a crawler actually see them."""

    def setUp(self):
        from audience_intelligence.app.service import ResearchService
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        # The stage-1 configuration as it ships: its fixture paths resolve from the repository.
        self.service = ResearchService.from_config(
            ROOT / "config" / "walking_skeleton_stage1.json", Path(self.tmp.name) / "qa.sqlite3")
        self.service.initialize_admin("founder@example.test", "Founder", "correct horse battery staple", "QA")
        server = __import__("http.server", fromlist=["ThreadingHTTPServer"]).ThreadingHTTPServer(
            ("127.0.0.1", 0), web.make_handler(self.service, web.WebConfig(False)))
        self.port = server.server_address[1]
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

    def get(self, path, headers=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode("utf-8", "replace")

    def post(self, path, body, headers=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("POST", path, body=body,
                           headers={"Content-Type": "application/x-www-form-urlencoded", **(headers or {})})
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8", "replace")

    def test_anyone_can_submit_and_only_the_founder_can_read(self):
        status, body = self.post("/leads", "kind=WAITLIST&email=jo%40example.com&company=Acme",
                                 {"Accept": "application/json"})
        self.assertEqual((status, json.loads(body)), (200, {"ok": True}))
        self.assertEqual(len(self.service.repository.interest_submissions()), 1)

        bad, body = self.post("/leads", "kind=WAITLIST&email=nope", {"Accept": "application/json"})
        self.assertEqual(bad, 400)
        self.assertFalse(json.loads(body)["ok"])
        self.assertEqual(len(self.service.repository.interest_submissions()), 1, "an invalid address stores nothing")

        # Without a session the list and the export are not served at all; the destination rides along so the
        # visitor lands back on it after signing in.
        for path in ("/leads", "/leads.csv"):
            status, headers, _ = self.get(path)
            self.assertEqual(status, 303, path)
            self.assertEqual(headers["Location"], f"/login?next={path}")

    def test_public_pages_are_indexable_and_private_pages_are_not(self):
        status, headers, body = self.get("/", {"Host": "messagefound.com"})
        self.assertEqual(status, 200)
        self.assertNotIn("X-Robots-Tag", headers, "the homepage may be indexed on the public domain")
        self.assertIn("Their language. Your next message.", body)
        status, headers, _ = self.get("/", {"Host": "app.messagefound.com"})
        self.assertEqual((status, headers.get("X-Robots-Tag")), (200, "noindex, nofollow"),
                         "the app host's homepage is a duplicate and stays out of the index")

        image, headers, _ = self.get(SHARE_URL.split("?")[0])
        self.assertEqual((image, headers["Content-Type"]), (200, "image/png"), "the share image needs no sign-in")

        status, headers, robots = self.get("/robots.txt")
        self.assertEqual((status, headers["Content-Type"]), (200, "text/plain; charset=utf-8"))
        self.assertIn("Disallow: /research", robots)

        status, headers, sitemap = self.get("/sitemap.xml")
        self.assertEqual(status, 200)
        self.assertIn("<loc>https://messagefound.com/</loc>", sitemap)
        self.assertIn("Sitemap: https://messagefound.com/sitemap.xml", robots)
        self.assertIn('xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"', sitemap, "the sitemap namespace must be exact")

        status, headers, _ = self.get("/login")
        self.assertEqual(headers.get("X-Robots-Tag"), "noindex, nofollow")

    def test_the_canonical_url_is_the_public_domain_on_every_host(self):
        for host in ("messagefound.com", "app.messagefound.com", "evil host header"):
            with self.subTest(host=host):
                _, _, body = self.get("/", {"Host": host})
                self.assertIn('<link rel="canonical" href="https://messagefound.com/">', body)
                self.assertNotIn("evil", body)
        _, _, body = self.get("/", {"Host": "messagefound.com"})
        self.assertIn('href="https://app.messagefound.com/login">Sign In</a>', body)


class EnquirySpamProtection(ServedSite):
    """Honeypot and rate limits on the one public write route (2026-09-17). Normal submissions are unchanged."""

    FORM = "kind=WAITLIST&email={email}&company=Acme&website="

    def submit(self, email, honeypot="", headers=None):
        body = f"kind=WAITLIST&email={email}&company=Acme&website={honeypot}"
        status, text = self.post("/leads", body, {"Accept": "application/json", **(headers or {})})
        return status, json.loads(text)

    def test_a_person_submitting_the_form_is_stored(self):
        self.assertEqual(self.submit("jo%40example.com"), (200, {"ok": True}))
        self.assertEqual([r["email"] for r in self.service.repository.interest_submissions()], ["jo@example.com"])

    def test_a_filled_honeypot_looks_like_success_and_stores_nothing(self):
        self.assertEqual(self.submit("bot%40example.com", honeypot="http%3A%2F%2Fspam.example"), (200, {"ok": True}))
        self.assertEqual(self.service.repository.interest_submissions(), [])
        status, text = self.post("/leads", "kind=WAITLIST&email=bot%40example.com&company=A&website=x")
        self.assertEqual(status, 200)
        self.assertIn("Thank you", text)
        self.assertEqual(self.service.repository.interest_submissions(), [])

    def test_one_address_is_limited_and_others_are_not(self):
        for n in range(5):
            self.assertEqual(self.submit(f"p{n}%40example.com")[0], 200)
        status, body = self.submit("p9%40example.com")
        self.assertEqual((status, body["ok"]), (429, False))
        self.assertEqual(len(self.service.repository.interest_submissions()), 5, "the refused request stores nothing")
        # Behind the proxy each visitor is told apart by the address the proxy appends last.
        other = {"X-Forwarded-For": "198.51.100.7"}
        self.assertEqual(self.submit("q%40example.com", headers=other)[0], 200)
        spoofed = {"X-Forwarded-For": "203.0.113.1, 198.51.100.7"}
        for n in range(4):
            self.submit(f"r{n}%40example.com", headers=spoofed)
        self.assertEqual(self.submit("s%40example.com", headers=spoofed)[0], 429,
                         "a client-supplied earlier entry does not reset the count")

    def test_one_email_is_limited_across_addresses(self):
        for n in range(3):
            self.assertEqual(self.submit("same%40example.com", headers={"X-Forwarded-For": f"192.0.2.{n}"})[0], 200)
        self.assertEqual(self.submit("Same%40example.com", headers={"X-Forwarded-For": "192.0.2.50"})[0], 429)
        self.assertEqual(len(self.service.repository.interest_submissions()), 1, "still one row for that address")

    def test_the_private_list_stays_protected(self):
        self.submit("jo%40example.com")
        for path in ("/leads", "/leads.csv"):
            status, headers, body = self.get(path)
            self.assertEqual((status, headers["Location"]), (303, f"/login?next={path}"))
            self.assertNotIn("jo@example.com", body)


class LimiterUnit(unittest.TestCase):
    def test_windows_slide_and_refusals_are_not_recorded(self):
        now = [0.0]
        limiter = web.RateLimiter(clock=lambda: now[0])
        rules = [("a", 2, 10), ("a", 3, 100)]
        self.assertTrue(limiter.allow(rules)); self.assertTrue(limiter.allow(rules))
        self.assertFalse(limiter.allow(rules))
        now[0] = 11
        self.assertTrue(limiter.allow(rules))
        self.assertFalse(limiter.allow(rules), "the longer window is now full")
        now[0] = 101
        self.assertTrue(limiter.allow(rules))

    def test_memory_is_bounded(self):
        limiter = web.RateLimiter(max_keys=100)
        for n in range(1000):
            limiter.allow([(f"k{n}", 1, 60)])
        self.assertLessEqual(len(limiter._hits), 100)


class ReturnAfterLogin(ServedSite):
    """Signed out, asking for a private page, then signing in, returns to that page (2026-09-16)."""

    def login(self, email, password, next_field=None):
        body = f"email={email}&password={password}" + (f"&next={next_field}" if next_field else "")
        connection = HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("POST", "/login", body=body,
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
        response = connection.getresponse()
        page = response.read().decode("utf-8", "replace")
        return response.status, dict(response.getheaders()), page

    def test_the_visitor_returns_to_the_page_they_asked_for(self):
        status, headers, _ = self.get("/leads")
        self.assertEqual((status, headers["Location"]), (303, "/login?next=/leads"))

        _, _, form = self.get("/login?next=/leads")
        self.assertIn('<input type="hidden" name="next" value="/leads">', form)

        status, headers, _ = self.login("founder%40example.test", "correct+horse+battery+staple", "/leads")
        self.assertEqual((status, headers["Location"]), (303, "/leads"))

    def test_a_wrong_password_keeps_the_destination(self):
        status, _, page = self.login("founder%40example.test", "wrong+password", "/leads")
        self.assertEqual(status, 401)
        self.assertIn('<input type="hidden" name="next" value="/leads">', page, "the retry still remembers it")
        status, headers, _ = self.login("founder%40example.test", "correct+horse+battery+staple", "/leads")
        self.assertEqual((status, headers["Location"]), (303, "/leads"))

    def test_ordinary_sign_in_is_unchanged(self):
        _, _, form = self.get("/login")
        self.assertNotIn('name="next"', form, "a direct visit carries no destination")
        status, headers, _ = self.login("founder%40example.test", "correct+horse+battery+staple")
        self.assertEqual((status, headers["Location"]), (303, "/research"))

    def test_only_safe_internal_destinations_are_honoured(self):
        for hostile in ("//evil.example/x", "https%3A%2F%2Fevil.example", "/login", "/logout", "/static/x.png"):
            with self.subTest(hostile):
                status, headers, _ = self.login(
                    "founder%40example.test", "correct+horse+battery+staple", hostile)
                self.assertEqual(headers["Location"], "/research", "anything unsafe falls back to the library")

    def test_a_deeper_page_with_a_query_survives_the_round_trip(self):
        status, headers, _ = self.get("/research/prj_abc/evidence?scope=all")
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/login?next=/research/prj_abc/evidence%3Fscope%3Dall")
        status, headers, _ = self.login("founder%40example.test", "correct+horse+battery+staple",
                                        "/research/prj_abc/evidence%3Fscope%3Dall")
        self.assertEqual(headers["Location"], "/research/prj_abc/evidence?scope=all")


if __name__ == "__main__":
    unittest.main()
