"""Focused regressions for the saved-live presentation and export repair."""

from __future__ import annotations

import csv
from io import BytesIO, StringIO
from types import SimpleNamespace
import unittest
import zipfile

from audience_intelligence.app.workspace_views import (
    _evidence_csv, _evidence_library, _evidence_xlsx, _findings, _live_hooks,
    _live_language_gap, _live_marketing_brief, _progress_view,
)
from qa.replay_saved_run import ReplayService


class PresentationRepairTests(unittest.TestCase):
    def project(self) -> dict:
        evidence = [
            {
                "evidence_id": "AI-1234567890ABCDEF1234",
                "verbatim_text": "पहली पंक्ति\nSecond line 😢",
                "platform": "YOUTUBE",
                "source_timestamp": "2026-08-25T15:29:29.000Z",
                "source_url": "https://www.youtube.com/watch?v=one",
                "evidence_basis": "DIRECT",
            },
            {
                "evidence_id": "X-ABCDEF0123456789ABCD",
                "verbatim_text": "A complete multiline\ncomment remains complete.",
                "platform": "X",
                "source_timestamp": "2026-08-26T12:00:00.000Z",
                "source_url": "https://x.com/i/web/status/2",
                "evidence_basis": "CONTEXT_SUPPORTED",
            },
        ]
        findings = [
            {
                "id": "fnd_alpha", "ordinal": 1, "title": "A long real title",
                "summary": "A complete stored summary " * 20, "tension": "Implication",
                "evidence": [{**evidence[0], "origin_unit_id": "one", "incident_group": "one"}],
            },
            {
                "id": "fnd_beta", "ordinal": 5, "title": "Another title",
                "summary": "Another summary", "tension": "Another implication",
                "evidence": [{**evidence[1], "origin_unit_id": "two", "incident_group": "two"}],
            },
        ]
        gap = {
            "id": "dsg_gap", "version": 4, "status": "SUCCEEDED",
            "completed_at": "2026-09-10T10:00:00Z",
            "inputs": {"messages": [{"text": "Brand promise", "where": "Website hero"}]},
            "output": {
                "overall_alignment": {"aligned": 1, "framed_differently": 0, "not_addressed": 1},
                "project_summary": "One finding aligns and one is not addressed.",
                "cards": [{
                    "message_index": 1, "what_you_say": "Brand promise",
                    "audience_says": "Audience language", "gap": "The gap",
                    "why_it_matters": "Why", "opportunity": "Opportunity",
                    "suggested_rewrite": "A clearer promise",
                    "finding_ids": ["fnd_alpha", "fnd_beta"],
                    "evidence_ids": [row["evidence_id"] for row in evidence],
                    "finding_classifications": [
                        {"finding_id": "fnd_alpha", "classification": "Aligned"},
                        {"finding_id": "fnd_beta", "classification": "Not addressed"},
                    ],
                }],
            },
        }
        hooks = {
            "id": "dsg_hooks", "version": 1, "status": "SUCCEEDED",
            "completed_at": "2026-09-10T10:00:00Z", "inputs": {"source": 1},
            "output": {"hooks": [{
                "text": "A real hook", "why": "A real rationale",
                "finding_id": "fnd_alpha",
                "evidence_ids": [row["evidence_id"] for row in evidence],
            }]},
        }
        sections = []
        for number in range(1, 17):
            title = "Success metrics" if number == 15 else f"Section {number}"
            sections.append({
                "number": number, "title": title,
                "body": "Generated metrics" if number == 15 else f"Body {number}",
                "finding_ids": ["fnd_alpha", "fnd_beta"] if number == 1 else [],
                "evidence_ids": [evidence[0]["evidence_id"]] if number == 1 else [],
            })
        brief = {
            "id": "dsg_brief", "version": 2, "status": "SUCCEEDED",
            "completed_at": "2026-09-10T10:00:00Z",
            "inputs": {
                "purpose": "Q4 acquisition campaign", "audience": "Adults in India",
                "metrics": "Qualified consultation bookings", "use_gap": True,
            },
            "output": {
                "sections": sections,
                "appendix_evidence_ids": [row["evidence_id"] for row in evidence],
            },
            "evidence": evidence,
        }
        return {
            "id": "prj_real", "status": "COMPLETED", "execution_mode": "LIVE_VALIDATION",
            "interpretation_json": "{}", "company_name": "Amura Health",
            "topic": "weight loss", "target_market": "India", "requested_depth": 1000,
            "conversations_analyzed": 1000, "useful_experiences": 235,
            "eta_seconds": 0, "current_stage": 6, "jobs": [], "synthesis": {},
            "findings": findings, "evidence": evidence,
            "downstream_outputs": {
                "LANGUAGE_GAP": [gap], "HOOK": [hooks], "MARKETING_BRIEF": [brief],
            },
        }

    def test_saved_live_outputs_use_readable_real_provenance(self) -> None:
        project = self.project()
        gap = _live_language_gap(project, "csrf", None)
        self.assertIn("gap-alignment", gap)
        self.assertIn("Brand message 1", gap)
        self.assertIn("View supporting findings", gap)
        self.assertNotIn("fnd_alpha", gap)
        self.assertIn("what-we-found?finding=01#finding-01", gap)
        self.assertIn("what-we-found?finding=05#finding-05", gap)
        self.assertNotIn("Evidence AI-", gap)

        hooks = _live_hooks(project, "csrf", None)
        self.assertLess(hooks.index("Hook 01"), hooks.index(">Copy</button>"))
        self.assertIn("Why this hook", hooks)
        self.assertIn("Copy all", hooks)
        self.assertIn("Finding 01", hooks)
        self.assertIn("View finding", hooks)
        self.assertIn("what-we-found?finding=01#finding-01", hooks)
        self.assertNotIn("View evidence", hooks)
        self.assertNotIn("fnd_alpha", hooks)

        exact_query = {
            "scope": ["all"],
            "q": ["AI-1234567890ABCDEF1234, X-ABCDEF0123456789ABCD"],
        }
        evidence = _evidence_library(project, exact_query)
        self.assertEqual(evidence.count('class="ev-row"'), 2)
        self.assertIn(
            'value="AI-1234567890ABCDEF1234, X-ABCDEF0123456789ABCD"',
            evidence,
        )

        brief = _live_marketing_brief(project, "csrf", None)
        self.assertIn("Q4 acquisition campaign", brief)
        self.assertIn("Qualified consultation bookings", brief)
        self.assertIn("print-cover", brief)
        self.assertIn("Amura Health · weight loss · India", brief)
        self.assertEqual(brief.count('class="bsec"'), 16)
        self.assertNotIn("Evidence appendix", brief)
        self.assertNotIn('class="print-evidence"', brief)
        self.assertIn("Findings", brief)
        self.assertIn("what-we-found?finding=01#finding-01", brief)
        self.assertIn('viewBox="0 0 285 48"', brief)
        self.assertIn("font-family=\"'Instrument Sans'", brief)
        self.assertNotIn("fnd_alpha", brief)

    def test_summary_cancel_and_csv_preserve_complete_values(self) -> None:
        project = self.project()
        findings = _findings(project, project["findings"])
        self.assertNotIn("data-summary-clamp", findings)
        self.assertNotIn("data-summary-toggle", findings)
        self.assertIn("A complete stored summary A complete stored summary", findings)
        targeted = _findings(project, project["findings"], {"finding": ["05"]})
        self.assertRegex(targeted, r'id="finding-05" class="finding(?: alt)?" open')
        self.assertNotRegex(targeted, r'id="finding-01" class="finding(?: alt)?" open')

        cancelled = {**project, "status": "CANCELLED", "conversations_analyzed": 37,
                     "execution_stages": [1, 2, 3]}
        progress = _progress_view(cancelled, "csrf")
        self.assertIn("Research cancelled", progress)
        self.assertIn("37 saved conversations remain available", progress)
        self.assertIn("Stopped at reading audience conversations", progress)
        self.assertNotIn("Estimated ", progress)
        self.assertNotIn("data-progress-dots", progress)

        stopping = {**project, "status": "CANCEL_REQUESTED", "conversations_analyzed": 37,
                    "execution_stages": [1, 2, 3]}
        pending = _progress_view(stopping, "csrf")
        self.assertIn("Stopping research", pending)
        self.assertIn("confirmed progress will remain saved", pending)
        self.assertIn('class="progress-kicker">Stopping</div>', pending)
        self.assertIn("Finishing the current safe batch", pending)
        self.assertNotIn("Research cancelled", pending)
        self.assertNotIn("Estimated ", pending)

        all_rows = list(csv.DictReader(StringIO(_evidence_csv(project, "all"))))
        used_rows = list(csv.DictReader(StringIO(_evidence_csv(project, "used"))))
        self.assertEqual(len(all_rows), 2)
        self.assertEqual(len(used_rows), 2)
        self.assertEqual(all_rows[0]["date"], "25 Aug 2026")
        self.assertEqual(all_rows[0]["evidence_basis"], "Direct audience statement")
        self.assertEqual(all_rows[0]["verbatim_text"], "पहली पंक्ति\nSecond line 😢")
        self.assertEqual(all_rows[0]["evidence_id"], "AI-1234567890ABCDEF1234")
        self.assertEqual(all_rows[0]["source_url"], "https://www.youtube.com/watch?v=one")

    def test_real_pagination_and_xlsx_export(self) -> None:
        project = self.project()
        seed = project["evidence"][0]
        project["evidence"] = [
            {
                **seed,
                "evidence_id": f"AI-{index:020d}",
                "verbatim_text": "=SUM(1,2)" if index == 37 else f"Evidence row {index}",
                "source_url": f"https://example.com/source/{index}",
            }
            for index in range(1, 38)
        ]
        page_one = _evidence_library(project, {"scope": ["all"], "page": ["1"]})
        page_two = _evidence_library(project, {"scope": ["all"], "page": ["2"]})
        final_page = _evidence_library(project, {"scope": ["all"], "page": ["999"]})
        self.assertEqual(page_one.count('class="ev-row"'), 25)
        self.assertEqual(page_two.count('class="ev-row"'), 12)
        self.assertIn("Results 26–37 of 37 analysed conversations", page_two)
        self.assertIn("AI-00000000000000000026", page_two)
        self.assertNotIn("AI-00000000000000000001", page_two)
        self.assertIn("Results 26–37 of 37 analysed conversations", final_page)
        self.assertIn("scope=all&amp;page=2", page_one)

        payload = _evidence_xlsx(project, "all")
        with zipfile.ZipFile(BytesIO(payload)) as archive:
            sheet = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
            styles = archive.read("xl/styles.xml").decode("utf-8")
            rels = archive.read("xl/worksheets/_rels/sheet1.xml.rels").decode("utf-8")
        self.assertEqual(sheet.count("<row "), 38)
        self.assertIn('ySplit="1"', sheet)
        self.assertIn('autoFilter ref="A1:G38"', sheet)
        self.assertIn("=SUM(1,2)", sheet)
        self.assertNotIn("<f>", sheet)
        self.assertIn('formatCode="d mmm yyyy"', styles)
        self.assertEqual(rels.count('TargetMode="External"'), 37)

    def test_evidence_scope_survives_search_and_pagination_without_dropdown(self) -> None:
        from html.parser import HTMLParser
        from urllib.parse import parse_qs, urlsplit

        class Controls(HTMLParser):
            def __init__(self):
                super().__init__()
                self.inputs, self.links = {}, []
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "input" and attrs.get("name"):
                    self.inputs[attrs["name"]] = attrs.get("value", "")
                if tag == "a":
                    self.links.append(attrs.get("href", ""))

        project = self.project()
        seed = project["evidence"][0]
        support = [{**seed, "evidence_id": f"AI-{i:020d}",
                    "verbatim_text": f"Scoped evidence {i}"} for i in range(30)]
        project["evidence"] = support + [project["evidence"][1]]
        project["findings"][0]["evidence"] = support
        scoped = _evidence_library(project, {"scope": ["all"], "finding": ["Finding 01"]})
        self.assertNotIn('<select name="finding"', scoped)
        self.assertNotIn("evidence.csv?", scoped)
        self.assertEqual(scoped.count('role="menuitem"'), 2)
        self.assertIn("Supporting evidence for", scoped)
        controls = Controls()
        controls.feed(scoped)
        self.assertEqual(controls.inputs["finding"], "Finding 01")
        query = {k: [v] for k, v in controls.inputs.items()}
        query["q"] = ["Scoped evidence 29"]
        searched = _evidence_library(project, query)
        self.assertEqual(searched.count('class="ev-row"'), 1)
        next_url = next(link for link in controls.links if "page=2" in link)
        second = _evidence_library(project, parse_qs(urlsplit(next_url).query))
        self.assertEqual(second.count('class="ev-row"'), 5)
        used_url = next(link for link in controls.links if "scope=used&finding=" in link)
        self.assertEqual(_evidence_library(project, parse_qs(urlsplit(used_url).query)).count('class="ev-row"'), 25)
        general = _evidence_library(project, {"scope": ["all"]})
        self.assertNotIn('name="finding"', general)
        self.assertNotIn("Supporting evidence for", general)
        self.assertIn("of 31 analysed conversations", general)
        unknown = _evidence_library(project, {"finding": ["Finding 99"]})
        self.assertEqual(unknown.count('class="ev-row"'), 0)

    def test_saved_replay_rejects_unsupported_depth_before_persistence(self) -> None:
        service = ReplayService.__new__(ReplayService)
        service.plan = SimpleNamespace(saved=SimpleNamespace(project={"requested_depth": 1000}))
        with self.assertRaisesRegex(ValueError, "supports the 1,000-conversation Amura run only"):
            service.create_research(
                {}, company_name="Amura Health", topic="weight loss",
                target_market="India", depth=2000,
            )


if __name__ == "__main__":
    unittest.main()
