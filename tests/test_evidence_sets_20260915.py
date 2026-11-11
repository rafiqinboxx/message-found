"""Evidence view/export semantics (2026-09-15): Qualified experiences = the qualified set; Used in findings = linked
subset; screened totals stay separate; rejected records are not deleted (they stay in the project detail/database)."""
import csv
import io
import re
import unittest
import zipfile

from audience_intelligence.app.workspace_views import _approved_evidence, _evidence_csv, _evidence_library, _evidence_xlsx


def screened(eid, text, qualified, platform="YOUTUBE"):
    return {"evidence_id": eid, "platform": platform, "verbatim_text": text, "source_url": f"https://example.com/{eid}",
            "source_timestamp": "2026-08-01T00:00:00Z", "evidence_basis": "DIRECT", "qualified": qualified,
            "qualification": {"experience_quote": text}}


QUALIFIED = [screened("AI-1", "Missed the last bus again and walked home in the rain", True),
             screened("AI-2", "Three months into night shifts and I barely see my kids", True),
             screened("X-3", "I switched jobs and my commute doubled", True, "X")]
REJECTED = [screened("AI-4", "I am going to follow 😊", False), screened("AI-5", "Great video!", False),
            screened("X-6", "Thinking about switching careers", False, "X")]


def project():
    return {"id": "prj_q", "topic": "Shift work", "company_name": "Co", "target_market": "Not country-specific",
            "status": "COMPLETED", "conversations_analyzed": 6, "requested_depth": 6,
            "screened_evidence": QUALIFIED + REJECTED,
            "evidence": [{k: v for k, v in row.items() if k not in {"qualified", "qualification"}} for row in QUALIFIED],
            "findings": [{"id": "fnd_1", "ordinal": 1, "title": "F1", "summary": "S", "evidence": [{"evidence_id": "AI-1"}, {"evidence_id": "X-3"}]},
                         {"id": "fnd_2", "ordinal": 2, "title": "F2", "summary": "S", "evidence": [{"evidence_id": "AI-2"}, {"evidence_id": "X-3"}]}],
            "depth_contract": {"version": "screened-depth-v1"}, "qualification_measures": {}}


def page_ids(html):
    return re.findall(r'<span class="ev-tag mono">([^<]+)</span>', html)


class EvidenceSets(unittest.TestCase):
    def test_all_and_used_sets_counts_and_note(self):
        p = project()
        all_page = _evidence_library(p, query={"scope": ["all"]})
        used_page = _evidence_library(p, query={"scope": ["used"]})
        self.assertIn("Qualified experiences · 3", all_page); self.assertIn("Used in findings · 3", all_page)
        self.assertEqual(sorted(page_ids(all_page)), ["AI-1", "AI-2", "X-3"])
        self.assertEqual(sorted(page_ids(used_page)), ["AI-1", "AI-2", "X-3"])
        self.assertIn("3 qualified first-person experiences from 6 screened conversations.", all_page)
        for rejected in ("AI-4", "AI-5", "X-6", "I am going to follow"):
            self.assertNotIn(rejected, all_page)
        self.assertEqual(len(p["screened_evidence"]), 6)  # nothing deleted from the project data

    def test_used_subset_of_all_and_finding_filter(self):
        p = project()
        p["findings"][1]["evidence"] = [{"evidence_id": "AI-2"}]
        p["findings"][0]["evidence"] = [{"evidence_id": "AI-1"}]
        rows = {r["id"]: r for r in _approved_evidence(p)}
        self.assertEqual(set(rows), {"AI-1", "AI-2", "X-3"})
        self.assertEqual(sorted(r["id"] for r in rows.values() if r["finding"]), ["AI-1", "AI-2"])
        filtered = _evidence_library(p, query={"scope": ["used"], "finding": ["Finding 02"]})
        self.assertEqual(page_ids(filtered), ["AI-2"])
        self.assertIn("Used in findings · 2", filtered)

    def test_exports_match_the_views(self):
        p = project()
        for scope, expected in (("all", {"AI-1", "AI-2", "X-3"}), ("used", {"AI-1", "AI-2", "X-3"})):
            with self.subTest(scope):
                csv_ids = {row["evidence_id"] for row in csv.DictReader(io.StringIO(_evidence_csv(p, scope)))}
                sheet = zipfile.ZipFile(io.BytesIO(_evidence_xlsx(p, scope))).read("xl/worksheets/sheet1.xml").decode()
                xlsx_ids = set(re.findall(r"<t xml:space=\"preserve\">((?:AI|X)-\d)</t>", sheet))
                self.assertEqual(csv_ids, expected); self.assertEqual(xlsx_ids, expected)
        csv_rows = list(csv.DictReader(io.StringIO(_evidence_csv(p, "all"))))
        self.assertEqual({r["evidence_id"]: r["linked_finding"] for r in csv_rows}["X-3"], "Finding 01; Finding 02")

    def test_legacy_project_without_qualification_records_keeps_every_analysed_row(self):
        p = project(); p.pop("screened_evidence"); p["qualification_measures"] = None; p["depth_contract"] = None
        p["evidence"] = [{k: v for k, v in row.items() if k not in {"qualified", "qualification"}} for row in QUALIFIED + REJECTED]
        page = _evidence_library(p, query={"scope": ["all"]})
        self.assertIn("All analysed conversations · 6", page)
        self.assertNotIn("screened conversations.", page)


if __name__ == "__main__":
    unittest.main()
