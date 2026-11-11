"""Optional company website anchors company identity (2026-09-15). Fake network only; sockets are refused."""
import json
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from audience_intelligence.app import company_understanding as CU
from audience_intelligence.app import company_website as W
from audience_intelligence.app.database import Database
from audience_intelligence.app.domain import SourceAllocation
from audience_intelligence.app.downstream import DownstreamCoordinator, build_request, compact_evidence_pack
from audience_intelligence.app.live_integration import build_shared_request
from audience_intelligence.app.live_safety import SafetyError
from audience_intelligence.app.repository import Repository
from audience_intelligence.app.workspace_views import _new_research_page

PUBLIC = lambda host, port, type=None: [(2, 1, 6, "", ("93.184.216.34", port))]
PRIVATE = lambda host, port, type=None: [(2, 1, 6, "", ("10.0.0.7", port))]


def unresolvable(host, port, type=None):
    raise socket.gaierror("no such host")


class Normalization(unittest.TestCase):
    def test_bare_domains_and_full_urls(self):
        for raw, expected in (("amura.ai", "https://amura.ai"), (" https://amura.ai/ ", "https://amura.ai"),
                              ("www.Casagrand.co.in", "https://www.casagrand.co.in"), ("http://casagrand.com/en", "http://casagrand.com/en"),
                              ("HTTPS://Amura.AI/about?x=1#y", "https://amura.ai/about"), ("", "")):
            with self.subTest(raw):
                self.assertEqual(W.normalize(raw, resolver=PUBLIC), expected)

    def test_invalid_and_unsafe_addresses(self):
        for raw, resolver in (("not a website", PUBLIC), ("javascript:alert(1)", PUBLIC), ("mailto:a@b.com", PUBLIC),
                              ("ftp://amura.ai", PUBLIC), ("http://localhost", PUBLIC), ("http://127.0.0.1", PUBLIC),
                              ("https://169.254.169.254/latest", PUBLIC), ("https://user:pw@amura.ai", PUBLIC),
                              ("https://amura.ai:8443", PUBLIC), ("intranet", PUBLIC), ("https://printer.local", PUBLIC),
                              ("internal.company.test", PUBLIC), ("amura.ai", PRIVATE), ("amura.ai", unresolvable),
                              ("a" * 301 + ".com", PUBLIC)):
            with self.subTest(raw), self.assertRaises(W.WebsiteInputError):
                W.normalize(raw, resolver=resolver)

    def test_site_identity(self):
        self.assertEqual(W.site_key("https://www.casagrand.co.in/about"), "casagrand.co.in")
        self.assertTrue(W.same_site("https://blog.amura.ai", "https://www.amura.ai"))
        self.assertFalse(W.same_site("https://casagrand.com", "https://www.casagrand.co.in"))
        self.assertFalse(W.same_site("https://notamura.ai", "https://amura.ai"))


class Store:
    def setUp(self):
        self.net = patch.object(socket, "socket", side_effect=AssertionError("network forbidden"))
        self.net.start(); self.addCleanup(self.net.stop)
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.db = Database(Path(temp.name) / "app.sqlite3"); self.db.migrate(); self.repo = Repository(self.db)
        uid = self.repo.create_admin("qa@example.test", "QA", "unused", workspace_name="QA")
        with self.db.connect() as c:
            self.user = dict(c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone())
        self.temp = temp

    def project(self, website="", company="Casagrand", topic="Should I buy a flat or rent it?"):
        pid = self.repo.create_project_with_plan(user=self.user, topic=topic, target_market="Not country-specific", depth=1,
            interpretation={}, allocations=[SourceAllocation(platform="X", assigned_depth=1, eligible=True, active=True, reason="qa")],
            allocator_label="qa", company_name=company, sector_context="Company context: " + company,
            execution_mode="LIVE_VALIDATION", company_website=website)[0]
        with self.db.transaction() as c:
            c.execute("INSERT INTO live_runs VALUES (?,?,?,?,?,?,?)", (pid, "{}", "h", "{}", "{}", self.temp.name + "/run/" + pid, 9999999999))
            c.execute("INSERT INTO live_attempts(id,project_id,operation_key,kind,request_hash,exposure_json,status,response_json,usage_json,held_microusd,error,current_exposure_json) "
                      "VALUES (?,?,'company','SOL','h','{}','SUCCEEDED_RECONCILED','{}','{}',0,'','{}')", ("att_" + pid, pid))
        return pid


def resolved(url, identity="MATCHES_SUPPLIED_WEBSITE", name="Casagrand Premier Builder"):
    return dict(item_id="company", status="RESOLVED", canonical_name=name, notice="", identity=identity,
                sources=[{"title": "About", "url": url}],
                facts=[{"kind": k, "statement": s, "basis": "SUPPORTED_FACT", "source_urls": [url]} for k, s in (
                    ("OFFERING", "Builds residential apartments."), ("AUDIENCE", "Serves home buyers."), ("POSITIONING", "Says it delivers on time."))])


class Runtime:
    """Real company_understanding.resolve against a real temporary repository; the provider and page reader are fakes."""
    def __init__(self, repo, rows, pages=None):
        self.repository, self.rows, self.pages, self.requests, self.reads = repo, list(rows), pages or {}, [], []
        root = Path(__file__).resolve().parents[1]
        block = json.loads((root / "artifacts/live_validation/founder_company_market_20260913/journey.active.approved.json").read_text())["company_understanding"]
        self.config = {"company_understanding": {**block, "version": CU.VERSION_V2}, "limits": {"request_timeout": 30}}
        self.company_website_checker = self.read

    def read(self, url):
        self.reads.append(url)
        return self.pages.get(url, {"status": "NOT_CHECKED", "requested_url": url, "final_url": None, "items": [], "reason": "the website did not respond"})

    def guard_company(self, pid):
        runtime = self
        class Guard:
            def request(self, request):
                runtime.requests.append(request)
                row = runtime.rows.pop(0)
                raw = {"output": [{"type": "web_search_call", "action": {"sources": [{"url": s["url"]} for s in row["sources"]]}}]}
                CU.validate(raw, row, request.items[0])
                return SimpleNamespace(rows=[row], metadata={"attempt_id": "att_" + pid,
                                                              "retrieved_sources": CU.retrieved_sources(raw)})
        return Guard()


class CompanyUnderstandingV2(Store, unittest.TestCase):
    def test_same_name_different_websites_never_share_a_profile(self):
        india = "https://www.casagrand.co.in"; spain = "https://casagrand.com"
        page = {"status": "CHECKED", "requested_url": india, "final_url": india + "/", "items": [{"kind": "h1", "text": "Casagrand builders"}]}
        first = self.project(india)
        rt = Runtime(self.repo, [resolved(india + "/about-us/")], {india: page})
        profile = CU.resolve(rt, self.repo.project(first))
        self.assertEqual((profile["status"], profile["website_key"]), ("RESOLVED", "casagrand.co.in"))
        item = rt.requests[0].items[0]
        self.assertEqual((item["company_website"], item["website_page"]["status"], item["research_topic"]), (india, "CHECKED", "Should I buy a flat or rent it?"))
        # Same site again reuses without a request; a namesake's site never reuses it.
        again = self.project("https://casagrand.co.in")
        rt2 = Runtime(self.repo, [])
        self.assertEqual(CU.resolve(rt2, self.repo.project(again))["profile_id"], profile["profile_id"])
        self.assertEqual(rt2.requests, [])
        other = self.project(spain)
        rt3 = Runtime(self.repo, [resolved(spain + "/about/", name="Casagrand Apartments")])
        self.assertNotEqual(CU.resolve(rt3, self.repo.project(other))["profile_id"], profile["profile_id"])
        self.assertEqual(len(rt3.requests), 1)
        nameonly = self.project("")
        self.assertIsNone(self.repo.reusable_company_understanding(self.user["workspace_id"], "Casagrand", 30, website_key=""))
        self.assertEqual(self.repo.project(nameonly)["company_website"], "")

    def test_ambiguous_name_without_website_continues_with_notice(self):
        pid = self.project("")
        row = dict(item_id="company", status="AMBIGUOUS", canonical_name="Casagrand", facts=[], identity="NOT_ESTABLISHED",
                   notice="Ambiguous: two companies use this name.", sources=[{"title": "A", "url": "https://www.casagrand.co.in/"}, {"title": "B", "url": "https://www.casagrand.com/"}])
        rt = Runtime(self.repo, [row])
        profile = CU.resolve(rt, self.repo.project(pid))
        self.assertEqual(profile["status"], "AMBIGUOUS"); self.assertEqual(rt.reads, [])
        self.assertIsNone(rt.requests[0].items[0]["website_page"])
        context = CU.strategy_context(profile)
        self.assertEqual((context["supported_facts"], context["sources"]), ([], ()))
        self.assertNotIn("identity_website", context)

    def test_namesake_facts_are_flagged_not_merged(self):
        website = "https://www.casagrand.co.in"
        pid = self.project(website)
        rt = Runtime(self.repo, [resolved("https://www.casagrand.com/about/", identity="MATCHES_SUPPLIED_WEBSITE")])
        profile = CU.resolve(rt, self.repo.project(pid))
        self.assertEqual((profile["status"], profile["facts"]), ("AMBIGUOUS", []))
        self.assertIn("casagrand.co.in", profile["notice"])
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM execution_ledger WHERE project_id=? AND event_type='COMPANY_IDENTITY_NOT_CONFIRMED'", (pid,)).fetchone()[0], 1)
        conflict = self.project("https://amura.ai", company="Amura")
        rt2 = Runtime(self.repo, [resolved("https://amura.ai/", identity="CONFLICTS_WITH_SUPPLIED_WEBSITE", name="Other Amura")])
        self.assertEqual(CU.resolve(rt2, self.repo.project(conflict))["status"], "AMBIGUOUS")

    def test_positioning_inference_resolves_and_incomplete_answer_never_stops_research(self):
        # Shape of the saved prj_dbd2ffaa13694ad7a473 answer: POSITIONING labelled INFERENCE and citing the pages it
        # interprets. It used to raise "company understanding is incomplete" and stop the run.
        website = "https://www.casagrand.co.in"
        page = {"status": "CHECKED", "requested_url": website, "final_url": website, "items": [{"kind": "title", "text": "Casagrand"}]}
        row = resolved(website + "/about-us/")
        row["facts"][2] = {**row["facts"][2], "basis": "INFERENCE"}
        pid = self.project(website)
        profile = CU.resolve(Runtime(self.repo, [row], {website: page}), self.repo.project(pid))
        self.assertEqual(profile["status"], "RESOLVED")
        context = CU.strategy_context(profile)
        self.assertEqual(([f["kind"] for f in context["supported_facts"]], [f["kind"] for f in context["inferences"]]),
                         (["OFFERING", "AUDIENCE"], ["POSITIONING"]))
        # Still bound (2026-09-17: excluded by reconciliation instead of stopping research): an inference citing a page
        # search never returned is dropped; a supported fact needs a source.
        cited = {"website_page": {**page, "final_url": website + "/about-us/"}}
        kept, report = CU.reconcile({**row, "facts": [{**row["facts"][2], "source_urls": ["https://elsewhere.example/"]}]}, {}, cited)
        self.assertEqual((kept["facts"], report["excluded_facts"][0]["reason"]), ([], "cites a source that was not retrieved"))
        kept, report = CU.reconcile({**row, "facts": [{**row["facts"][0], "source_urls": []}]}, {}, cited)
        self.assertEqual((kept["facts"], report["excluded_facts"][0]["reason"]), ([], "supported fact cites no source"))
        # Missing a supported AUDIENCE fact: stored unconfirmed with no facts, recorded, research continues.
        thin = resolved(website + "/about-us/"); thin["facts"] = [thin["facts"][0], thin["facts"][2]]
        other = self.project(website, company="Casagrand Premier")
        profile = CU.resolve(Runtime(self.repo, [thin], {website: page}), self.repo.project(other))
        self.assertEqual((profile["status"], profile["facts"], profile["website"]["identity"]), ("AMBIGUOUS", [], "NOT_ESTABLISHED"))
        with self.db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM execution_ledger WHERE project_id=? AND event_type='COMPANY_UNDERSTANDING_INCOMPLETE'", (other,)).fetchone()[0], 1)

    def test_unreadable_website_is_never_claimed_as_checked(self):
        website = "https://www.casagrand.co.in"
        pid = self.project(website)
        rt = Runtime(self.repo, [resolved(website + "/about-us/")])  # page read fails; search found pages on that site
        profile = CU.resolve(rt, self.repo.project(pid))
        self.assertEqual(rt.requests[0].items[0]["website_page"]["status"], "NOT_CHECKED")
        self.assertEqual(profile["website"]["page_status"], "NOT_CHECKED")
        context = CU.strategy_context(profile)
        self.assertEqual((context["identity_website"], context["website_page_read"]), (website, False))
        # The unread page cannot be cited: only web-search results and a CHECKED page are allowed sources.
        kept, report = CU.reconcile(resolved(website + "/"), {}, rt.requests[0].items[0])
        self.assertEqual((kept["status"], kept["facts"], len(report["dropped_sources"])), ("AMBIGUOUS", [], 1))
        # The snapshot is reused on replay: no second read.
        CU.website_page(rt, self.repo.project(pid)); self.assertEqual(rt.reads, [website])

    def test_confirmed_context_reaches_planning_synthesis_and_all_downstream_requests(self):
        website = "https://amura.ai"
        pid = self.project(website, company="Amura Health", topic="Can diet help me lose weight?")
        page = {"status": "CHECKED", "requested_url": website, "final_url": website + "/", "items": [{"kind": "h1", "text": "Amura"}]}
        profile = CU.resolve(Runtime(self.repo, [resolved(website + "/about", name="Amura Health")], {website: page}), self.repo.project(pid))
        context = CU.strategy_context(profile)
        shared = build_shared_request(self.repo.project(pid), 30, context)
        self.assertEqual(shared.context["company_understanding"]["identity_website"], website)
        finding = dict(id="F1", ordinal=1, title="T", summary="S", tension="X", opportunity="", evidence=[dict(
            evidence_id="E1", platform="X", verbatim_text="I tried", source_url="https://x.com/a/status/1", richness="HIGH")])
        row = {**self.repo.project(pid), "status": "COMPLETED", "conversations_analyzed": 1, "company_understanding": context}
        for kind, inputs in (("LANGUAGE_GAP", {"messages": []}), ("HOOK", {"source": 1}), ("MARKETING_BRIEF", {"audience": "Team"})):
            pack = build_request(kind, dict(inputs), compact_evidence_pack(row, [finding], kind, inputs)).items[0]["evidence_pack"]
            company = pack["project"]["company_understanding"]
            self.assertEqual((company["status"], company["identity_website"], company["supported_facts"][0]["kind"]), ("RESOLVED", website, "OFFERING"))

    def test_messaging_gap_different_site_is_flagged_not_read(self):
        pid = self.project("https://www.casagrand.co.in")
        project = {**self.repo.project(pid), "status": "COMPLETED", "conversations_analyzed": 1}
        read = []
        captured = {}
        coordinator = DownstreamCoordinator(self.repo, lambda g, s: None, website_checker=lambda url: read.append(url) or {"status": "CHECKED", "final_url": url, "items": []})
        finding = dict(id="F1", ordinal=1, title="T", summary="S", tension="X", evidence=[dict(evidence_id="E1", platform="X", verbatim_text="I tried", source_url="https://x.com/a/status/1")])
        def begin(project_, output_type, clean, pack, **kw):
            captured["pack"] = pack; raise RuntimeError("stop before dispatch")
        with patch.object(self.repo, "begin_downstream_generation", begin):
            for site, conflict in (("https://casagrand.com", True), ("https://blog.casagrand.co.in", False)):
                with self.assertRaises(RuntimeError):
                    coordinator.start(project, [finding], "LANGUAGE_GAP", {"messages": [{"text": "Homes on time", "where": ""}], "website": site, "response": ""}, expected_version=1)
                website = captured["pack"]["website_messaging"]
                self.assertEqual(("identity_conflict" in website, website["status"]), (conflict, "NOT_CHECKED" if conflict else "CHECKED"))
        self.assertEqual(read, ["https://blog.casagrand.co.in"])


class RequestSize(unittest.TestCase):
    def test_worst_case_company_request_fits_its_byte_guard(self):
        from decimal import Decimal
        from audience_intelligence.app import live_integration as LI, private_product
        root = Path(__file__).resolve().parents[1]
        template = json.loads((root / "artifacts/live_validation/founder_company_market_20260913/journey.active.approved.json").read_text())
        cfg = private_product.profile(template, Path("/tmp/full_product_test/founder.sqlite3"), {"id": "u", "workspace_id": "w"}, 500, Decimal("100"))
        estimate = LI.GuardedSol(SimpleNamespace(config=cfg), "p", "company").estimate_input_tokens
        ceiling = cfg["limits"]["stage_input_ceilings"].get("company_understanding", 20000)
        page = {"status": "CHECKED", "final_url": "https://www.example.com/" + "x" * 200, "items": [{"kind": "p", "text": "ക" * 400}] * 25}
        request = CU.request_v2("C" * 200, "https://www.example.com/" + "y" * 250, page, "t" * 500, 30)
        self.assertLess(estimate(request), ceiling)
        self.assertTrue(request.items[0]["website_page"]["excerpt_limited"])
        self.assertLessEqual(sum(len(i["text"]) for i in request.items[0]["website_page"]["items"]), CU.COMPANY_PAGE_CHARS)


class CompatibilityAndForm(Store, unittest.TestCase):
    def test_historical_contracts_and_profiles_unchanged(self):
        self.assertIs(CU.contract_for({"company_understanding": {"version": CU.VERSION}})[0], CU.PROMPT)
        self.assertIs(CU.contract_for({})[0], CU.PROMPT)
        self.assertNotIn("identity", CU.ITEM["properties"])
        historical = dict(status="RESOLVED", canonical_name="Amura", facts=[], sources=[{"title": "a", "url": "https://amura.ai"}], retrieval_date="2026-09-13", notice="", website_key="", website={})
        self.assertEqual(set(CU.strategy_context(historical)), {"status", "canonical_name", "supported_facts", "inferences", "sources", "retrieval_date", "notice", "rule"})
        pid = self.project("")
        self.assertEqual(self.repo.project(pid)["company_website"], "")
        with self.db.connect() as c:
            self.assertIn("014_company_website", {r[0] for r in c.execute("SELECT version FROM schema_migrations")})

    def test_owner_product_selects_v2_and_old_journeys_keep_v1(self):
        from decimal import Decimal
        from audience_intelligence.app import private_product
        root = Path(__file__).resolve().parents[1]
        template = json.loads((root / "artifacts/live_validation/founder_company_market_20260913/journey.active.approved.json").read_text())
        cfg = private_product.profile(template, Path("/tmp/full_product_test/founder.sqlite3"), {"id": "u", "workspace_id": "w"}, 500, Decimal("100"))
        self.assertEqual((template["company_understanding"]["version"], cfg["company_understanding"]["version"]), (CU.VERSION, CU.VERSION_V2))
        self.assertTrue(CU.selected(cfg))

    def test_form_field_helper_inline_error_and_no_region(self):
        page = _new_research_page("csrf", "", user={"role": "ADMIN", "id": "u"}, founder={"version": "private-owner-v1"})
        form = page.split("data-depth-form", 1)[1].split("</form>")[0]
        self.assertIn('<label for="f-website">Company website <span style="font-weight:400;color:var(--muted)">(optional)</span></label>', form)
        self.assertIn('<div class="help" id="f-website-help">E.g. amura.ai or https://amura.ai</div>', form)
        self.assertIn('<div class="request-fields-row"><div class="field"><label for="f-company">', form)
        self.assertNotIn("required", form.split('id="f-website"', 1)[1].split(">", 1)[0])
        self.assertNotIn("target_market", form); self.assertIn("40 credits · 45 min", form)
        error = _new_research_page("csrf", W.ERROR, user={"role": "ADMIN", "id": "u"}, founder={"version": "private-owner-v1"},
                                   values={"company_name": "Casagrand", "company_website": "http://localhost", "topic": "Should I buy a flat or rent it?"})
        self.assertIn('aria-invalid="true"', error); self.assertIn(f'role="alert" style="color:var(--err)">{W.ERROR}</div>', error)
        self.assertIn('value="Casagrand"', error); self.assertIn('value="http://localhost"', error); self.assertNotIn("notice-err", error)

    def test_invalid_website_stops_before_any_journey_or_project(self):
        from audience_intelligence.app import private_product
        root = Path(self.temp.name) / "journeys"; root.mkdir()
        fake = SimpleNamespace(config={"founder_journey": {"default_budget_usd": "100"}}, website_resolver=PUBLIC, root=root)
        with self.assertRaises(W.WebsiteInputError):
            private_product.ProductService.create_research(fake, {"role": "ADMIN", "id": "u"}, company_name="Casagrand", topic="t",
                target_market="", depth=500, submission_id="a" * 32, company_website="http://localhost")
        self.assertEqual(list(root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
