"""Company lookup reconciles recoverable source inconsistencies instead of stopping research (2026-09-17, L56).

Offline with a fictional page and response that exercise omitted-citation reconciliation.
"""
import json
import socket
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from audience_intelligence.app import company_understanding as CU
from audience_intelligence.app import website_messaging as WM
from audience_intelligence.app.live_integration import _retrieval_metadata
from audience_intelligence.app.live_safety import SafetyError
from audience_intelligence.app.workspace_views import _state_notice
from audience_intelligence.production.provider_http import OpenAIResponsesTransport
from audience_intelligence.production.provider_contract import validate_rows_exactly_once

from tests.test_company_website_20260915 import Runtime, Store

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "company_lookup_synthetic.json").read_text())
PUBLIC = lambda host, port, type=None: [(2, 1, 6, "", ("93.184.216.34", port))]
PRIVATE = lambda host, port, type=None: [(2, 1, 6, "", ("10.0.0.7", port))]


def facts(*specs):
    return [{"kind": k, "statement": f"{k.title()} statement.", "basis": b, "source_urls": list(urls)} for k, b, urls in specs]


def answer(sources, fact_list, identity="MATCHES_SUPPLIED_WEBSITE", status="RESOLVED", name="Brand Ltd"):
    return dict(item_id="company", status=status, canonical_name=name, notice="", identity=identity,
                sources=[{"title": "Page", "url": u} for u in sources], facts=fact_list)


class ProviderFake(Runtime):
    """Returns an answer together with the web-search URLs it retrieved, exactly as GuardedSol now reports them."""

    def __init__(self, repo, answers, retrieved, pages=None):
        super().__init__(repo, answers, pages)
        self.retrieved = list(retrieved)

    def guard_company(self, pid):
        runtime = self

        class Guard:
            def request(self, request):
                runtime.requests.append(request)
                row, urls = runtime.rows.pop(0), runtime.retrieved.pop(0)
                raw = {"output": [{"type": "web_search_call", "action": {"sources": [{"url": u} for u in urls]}}]}
                CU.validate(raw, row, request.items[0])
                return SimpleNamespace(rows=[row], metadata={"attempt_id": "att_" + pid, **_retrieval_metadata(request, raw)})
        return Guard()


def ledger(db, pid, event):
    with db.connect() as c:
        return [json.loads(r[0]) for r in c.execute(
            "SELECT payload_json FROM execution_ledger WHERE project_id=? AND event_type=? ORDER BY id", (pid, event))]


class SyntheticCompanyResponse(Store, unittest.TestCase):
    WEBSITE = "https://example-learning.example"

    def parsed(self):
        page = FIXTURE["website_page"]
        request = CU.request_v2("Example Learning", self.WEBSITE, page, "Why people quit language learning", 30)
        raw = FIXTURE["response"]
        response = OpenAIResponsesTransport("offline-codec-only").parse_response(request, raw)
        return request, raw, response

    def test_the_synthetic_answer_is_accepted_and_the_omitted_citation_is_added_with_provenance(self):
        request, raw, response = self.parsed()
        row = response.rows[0]
        # The provider-acceptance checks that used to raise "company fact has foreign support" now pass.
        validate_rows_exactly_once(list(response.rows), ["company"], request.schema["properties"]["classifications"]["items"])
        CU.validate(raw, row, request.items[0])
        self.assertNotIn("https://en.example-learning.example/", {s["url"] for s in row["sources"]})
        kept, report = CU.reconcile(row, CU.retrieved_sources(raw), request.items[0])
        self.assertEqual(kept["status"], "RESOLVED")
        self.assertEqual([f["kind"] for f in kept["facts"]], ["OFFERING", "AUDIENCE", "POSITIONING"])
        self.assertIn("https://en.example-learning.example/", {s["url"] for s in kept["sources"]})
        self.assertEqual([a["url"] for a in report["added_sources"]], ["https://en.example-learning.example/"])
        self.assertEqual((report["dropped_sources"], report["excluded_facts"]), ([], []))
        self.assertLessEqual(len(kept["sources"]), 6)

    def test_through_resolve_research_proceeds_with_confirmed_context_and_one_request(self):
        request, raw, response = self.parsed()
        pid = self.project(self.WEBSITE, company="Example Learning", topic="Why people quit language learning")

        class Saved(Runtime):
            def guard_company(self, project_id):
                runtime = self

                class Guard:
                    def request(self, req):
                        runtime.requests.append(req)
                        CU.validate(raw, response.rows[0], req.items[0])
                        return SimpleNamespace(rows=list(response.rows),
                                               metadata={"attempt_id": "att_" + project_id, **_retrieval_metadata(req, raw)})
                return Guard()

        rt = Saved(self.repo, [], {self.WEBSITE: FIXTURE["website_page"]})
        profile = CU.resolve(rt, self.repo.project(pid))
        self.assertEqual((profile["status"], profile["website"]["identity"]), ("RESOLVED", "MATCHES_SUPPLIED_WEBSITE"))
        context = CU.strategy_context(profile)
        self.assertEqual([f["kind"] for f in context["supported_facts"]], ["OFFERING", "AUDIENCE", "POSITIONING"])
        events = ledger(self.db, pid, "COMPANY_SOURCES_RECONCILED")
        self.assertEqual([a["url"] for a in events[0]["added_sources"]], ["https://en.example-learning.example/"])
        self.assertEqual(ledger(self.db, pid, "COMPANY_IDENTITY_NOT_CONFIRMED"), [])
        # Same project again, and a new project with the same company and website: no further request.
        CU.resolve(rt, self.repo.project(pid))
        again = self.project(self.WEBSITE, company="Example Learning", topic="Another topic")
        self.assertEqual(CU.resolve(rt, self.repo.project(again))["profile_id"], profile["profile_id"])
        self.assertEqual(len(rt.requests), 1)


class RelatedSites(Store, unittest.TestCase):
    def resolve(self, website, page, sources, retrieved, fact_list=None, company="Brand"):
        pid = self.project(website, company=company)
        fact_list = fact_list or facts(("OFFERING", "SUPPORTED_FACT", sources[:1]), ("AUDIENCE", "SUPPORTED_FACT", sources[:1]),
                                       ("POSITIONING", "INFERENCE", sources[:1]))
        rt = ProviderFake(self.repo, [answer(sources, fact_list)], [retrieved], {website: page} if page else {})
        return pid, rt, CU.resolve(rt, self.repo.project(pid))

    def checked(self, website, final_url, **extra):
        return {"status": "CHECKED", "requested_url": website, "final_url": final_url,
                "items": [{"kind": "title", "text": "Brand"}], **extra}

    def test_language_subdomain_of_the_supplied_site(self):
        _, _, profile = self.resolve("https://brand.com", self.checked("https://brand.com", "https://www.brand.com/"),
                                     ["https://fr.brand.com/a-propos"], ["https://fr.brand.com/a-propos"])
        self.assertEqual(profile["status"], "RESOLVED")

    def test_regional_domain_declared_by_the_checked_page(self):
        page = self.checked("https://brand.com", "https://www.brand.com/", declared_sites=["https://www.brand.co.uk/"])
        pid, _, profile = self.resolve("https://brand.com", page, ["https://www.brand.co.uk/about"], ["https://www.brand.co.uk/about"])
        self.assertEqual(profile["status"], "RESOLVED")
        self.assertEqual(profile["website"]["declared_sites"], ["https://www.brand.co.uk/"])
        self.assertEqual(ledger(self.db, pid, "COMPANY_IDENTITY_NOT_CONFIRMED"), [])

    def test_redirect_to_another_domain_establishes_it(self):
        page = self.checked("https://brand.in", "https://www.brand.com/", redirect_urls=["https://www.brand.com/"])
        _, _, profile = self.resolve("https://brand.in", page, ["https://www.brand.com/company"], ["https://www.brand.com/company"])
        self.assertEqual(profile["status"], "RESOLVED")

    def test_an_unrelated_lookalike_domain_is_not_trusted(self):
        page = self.checked("https://brand.com", "https://www.brand.com/", declared_sites=["https://www.brand.co.uk/"])
        pid, rt, profile = self.resolve("https://brand.com", page, ["https://brand-app.com/about"], ["https://brand-app.com/about"])
        self.assertEqual((profile["status"], profile["facts"]), ("AMBIGUOUS", []))
        self.assertIn("brand.com", profile["notice"]); self.assertIn("check the company name and website", profile["notice"])
        self.assertEqual(len(ledger(self.db, pid, "COMPANY_IDENTITY_NOT_CONFIRMED")), 1)
        self.assertFalse(CU.on_trusted_site("https://brand-app.com/", "https://brand.com", page))
        self.assertFalse(CU.on_trusted_site("https://notbrand.com/", "https://brand.com", page))
        # Without the page's evidence a regional domain is not assumed either.
        self.assertFalse(CU.on_trusted_site("https://www.brand.co.uk/", "https://brand.com", {}))

    def test_messaging_gap_reads_a_regional_site_the_company_page_declared_but_not_a_lookalike(self):
        from audience_intelligence.app.downstream import DownstreamCoordinator
        page = self.checked("https://brand.com", "https://www.brand.com/", declared_sites=["https://www.brand.co.uk/"])
        pid, _, profile = self.resolve("https://brand.com", page, ["https://www.brand.co.uk/about"], ["https://www.brand.co.uk/about"])
        project = {**self.repo.project(pid), "status": "COMPLETED", "conversations_analyzed": 1}
        read, captured = [], {}
        coordinator = DownstreamCoordinator(self.repo, lambda g, s: None, website_checker=lambda url: read.append(url) or
                                            {"status": "CHECKED", "final_url": url, "items": []})
        finding = dict(id="F1", ordinal=1, title="T", summary="S", tension="X", evidence=[dict(
            evidence_id="E1", platform="X", verbatim_text="I tried", source_url="https://x.com/a/status/1")])

        def begin(project_, output_type, clean, pack, **kw):
            captured["pack"] = pack; raise RuntimeError("stop before dispatch")
        with patch.object(self.repo, "begin_downstream_generation", begin):
            for site, conflict in (("https://www.brand.co.uk", False), ("https://brand-app.com", True)):
                with self.assertRaises(RuntimeError):
                    coordinator.start(project, [finding], "LANGUAGE_GAP", {"messages": [{"text": "Learn daily", "where": ""}],
                                      "website": site, "response": ""}, expected_version=1)
                self.assertEqual("identity_conflict" in captured["pack"]["website_messaging"], conflict, site)
        self.assertEqual(read, ["https://www.brand.co.uk"])

    def test_the_reader_records_redirects_and_declarations_only_for_company_identity(self):
        html = (b'<html><head><title>Brand</title><link rel="canonical" href="https://www.brand.com/">'
                b'<link rel="alternate" hreflang="en-gb" href="https://www.brand.co.uk/">'
                b'<link rel="alternate" href="https://feeds.example/rss">'
                b'<meta property="og:url" content="https://www.brand.com/home"></head>'
                b'<body><h1>Brand learning</h1><p>Learn a language with short daily lessons at home.</p></body></html>')

        def getter(parsed, resolver):
            resolver(parsed.hostname, 443)
            if parsed.hostname == "brand.in":
                return 301, "https://www.brand.com/", "", b""
            return 200, None, "text/html; charset=utf-8", html

        company = WM.check("https://brand.in", resolver=PUBLIC, getter=getter, company_identity=True)
        self.assertEqual((company["status"], company["final_url"]), ("CHECKED", "https://www.brand.com/"))
        self.assertEqual(company["redirect_urls"], ["https://www.brand.com/"])
        self.assertEqual(company["declared_sites"], ["https://www.brand.com/", "https://www.brand.co.uk/"])
        gap = WM.check("https://brand.in", resolver=PUBLIC, getter=getter)
        self.assertEqual((gap["status"], gap["reason"]), ("NOT_CHECKED", "the website redirected to a different site"))
        self.assertNotIn("declared_sites", gap)
        self.assertEqual(company["items"], WM.check("https://www.brand.com/", resolver=PUBLIC, getter=getter)["items"])
        # Every hop still has to be a public address.
        private = WM.check("https://brand.in", resolver=lambda h, p, type=None: (PUBLIC if h == "brand.in" else PRIVATE)(h, p),
                           getter=lambda parsed, resolver: (WM._public_addresses(parsed.hostname, 443, resolver),
                                                             getter(parsed, resolver))[1], company_identity=True)
        self.assertEqual(private["status"], "NOT_CHECKED")


class FactsAndContext(Store, unittest.TestCase):
    SITE = "https://brand.com"
    PAGE = {"status": "CHECKED", "requested_url": SITE, "final_url": "https://brand.com/", "items": [{"kind": "title", "text": "Brand"}]}
    ABOUT = "https://brand.com/about"

    def run_lookup(self, fact_list, sources=None, retrieved=None, company="Brand"):
        pid = self.project(self.SITE, company=company)
        rt = ProviderFake(self.repo, [answer(sources or [self.ABOUT], fact_list)], [retrieved or [self.ABOUT]], {self.SITE: self.PAGE})
        return pid, rt, CU.resolve(rt, self.repo.project(pid))

    def test_an_ordinary_valid_profile_is_unchanged(self):
        fact_list = facts(("OFFERING", "SUPPORTED_FACT", [self.ABOUT]), ("AUDIENCE", "SUPPORTED_FACT", [self.ABOUT]),
                          ("POSITIONING", "SUPPORTED_FACT", [self.ABOUT]))
        pid, rt, profile = self.run_lookup(fact_list)
        self.assertEqual((profile["status"], profile["facts"], profile["sources"]),
                         ("RESOLVED", fact_list, [{"title": "Page", "url": self.ABOUT}]))
        self.assertEqual(ledger(self.db, pid, "COMPANY_SOURCES_RECONCILED"), [])
        self.assertEqual(len(rt.requests), 1)

    def test_an_unsupported_fact_is_excluded_and_sufficient_context_proceeds(self):
        fact_list = facts(("OFFERING", "SUPPORTED_FACT", [self.ABOUT]), ("OFFERING", "SUPPORTED_FACT", ["https://made-up.example/x"]),
                          ("AUDIENCE", "SUPPORTED_FACT", [self.ABOUT]), ("POSITIONING", "INFERENCE", [self.ABOUT]))
        pid, _, profile = self.run_lookup(fact_list)
        self.assertEqual(profile["status"], "RESOLVED")
        self.assertEqual(len(profile["facts"]), 3)
        self.assertNotIn("https://made-up.example/x", json.dumps(profile))
        event = ledger(self.db, pid, "COMPANY_SOURCES_RECONCILED")[0]
        self.assertEqual([(f["kind"], f["reason"]) for f in event["excluded_facts"]], [("OFFERING", "cites a source that was not retrieved")])
        self.assertEqual(CU.strategy_context(profile)["status"], "RESOLVED")

    def test_insufficient_verified_context_gives_the_actionable_confirmation_state(self):
        fact_list = facts(("OFFERING", "SUPPORTED_FACT", [self.ABOUT]), ("AUDIENCE", "SUPPORTED_FACT", ["https://made-up.example/x"]),
                          ("POSITIONING", "INFERENCE", [self.ABOUT]))
        pid, _, profile = self.run_lookup(fact_list)
        self.assertEqual((profile["status"], profile["facts"]), ("AMBIGUOUS", []))
        self.assertIn("check the company name and website and start a new project", profile["notice"])
        self.assertEqual(len(ledger(self.db, pid, "COMPANY_UNDERSTANDING_INCOMPLETE")), 1)
        notice = _state_notice({"status": "RUNNING", "company_understanding": profile})
        self.assertIn("Company context not confirmed", notice)
        self.assertIn("check the company name and website", notice)
        context = CU.strategy_context(profile)
        self.assertEqual((context["supported_facts"], context["sources"]), ([], ()))

    def test_a_resolved_answer_with_no_verified_source_is_not_trusted(self):
        fact_list = facts(("OFFERING", "SUPPORTED_FACT", [self.ABOUT]), ("AUDIENCE", "SUPPORTED_FACT", [self.ABOUT]),
                          ("POSITIONING", "SUPPORTED_FACT", [self.ABOUT]))
        _, _, profile = self.run_lookup(fact_list, retrieved=["https://unrelated.example/"])
        self.assertEqual((profile["status"], profile["facts"], profile["sources"]), ("AMBIGUOUS", [], []))

    def test_only_a_structural_mismatch_still_refuses_the_response(self):
        with self.assertRaisesRegex(SafetyError, "identity mismatch"):
            CU.validate({"output": []}, {**answer([self.ABOUT], []), "item_id": "other"})


class NoDuplicateWork(Store, unittest.TestCase):
    def test_reconciliation_makes_no_request_and_dispatches_no_job(self):
        site, about = "https://brand.com", "https://brand.com/about"
        pid = self.project(site)
        with self.db.connect() as c:
            jobs_before = [tuple(r) for r in c.execute("SELECT id, status FROM source_jobs WHERE project_id=?", (pid,))]
            attempts_before = c.execute("SELECT COUNT(*) FROM live_attempts").fetchone()[0]
        bad = facts(("OFFERING", "SUPPORTED_FACT", ["https://made-up.example/"]), ("AUDIENCE", "SUPPORTED_FACT", [about]),
                    ("POSITIONING", "INFERENCE", [about]))
        rt = ProviderFake(self.repo, [answer([about], bad)], [[about]])
        with patch.object(OpenAIResponsesTransport, "request", side_effect=AssertionError("no provider call")):
            profile = CU.resolve(rt, self.repo.project(pid))
            CU.resolve(rt, self.repo.project(pid))
        self.assertEqual(profile["status"], "AMBIGUOUS")
        self.assertEqual(len(rt.requests), 1, "one lookup; the fallback never repeats it")
        with self.db.connect() as c:
            self.assertEqual([tuple(r) for r in c.execute("SELECT id, status FROM source_jobs WHERE project_id=?", (pid,))], jobs_before)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM live_attempts").fetchone()[0], attempts_before)

    def test_retrieval_metadata_is_company_only(self):
        raw = {"output": [{"type": "web_search_call", "action": {"sources": [{"url": "https://a.example/", "title": "A"}]}}]}
        self.assertEqual(_retrieval_metadata(SimpleNamespace(stage="company_understanding"), raw),
                         {"retrieved_sources": {"https://a.example/": "A"}})
        self.assertEqual(_retrieval_metadata(SimpleNamespace(stage="shared_interpretation"), raw), {})


if __name__ == "__main__":
    unittest.main()
