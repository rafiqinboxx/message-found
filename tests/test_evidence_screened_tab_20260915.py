"""All screened conversations tab (2026-09-15): Used in findings ⊆ Qualified experiences ⊆ All screened conversations."""
import csv
import io
import re
import unittest
import zipfile

from audience_intelligence.app.downstream import compact_evidence_pack
from audience_intelligence.app.workspace_views import _evidence_csv, _evidence_library, _evidence_xlsx
from tests.test_evidence_sets_20260915 import page_ids, project


def screened_project():
    p = project()
    labels = dict(topic_match="MATCH", lived_experience="CONCRETE", experience_basis="SPEAKER_EXPERIENCE", promotion="NONE",
                  experience_type="STRUGGLE", experience_source="STATED_IN_TEXT", relationship_quote="")
    for row in p["screened_evidence"]:
        row["classification"] = "PRIMARY" if row["qualified"] else "LOW"
        row["qualification"] = dict(labels, experience_quote=row["verbatim_text"]) if row["qualified"] else dict(
            labels, topic_match="EXCLUDED", lived_experience="NONE", experience_type="PRAISE_OR_ENCOURAGEMENT", experience_source="ABSENT", experience_quote="")
    p["findings"][1]["evidence"] = [{"evidence_id": "X-3"}]  # AI-2 is qualified but not used
    return p


def tabs(html):
    return re.findall(r'<a role="tab" aria-selected="(true|false)"[^>]*href="[^"]*scope=(\w+)[^"]*">([^<]+)</a>', html)


class ScreenedTab(unittest.TestCase):
    def test_three_nested_sets_with_qualified_default(self):
        p = screened_project()
        page = _evidence_library(p, query={})
        self.assertEqual(tabs(page), [("false", "used", "Used in findings · 2"), ("true", "all", "Qualified experiences · 3"),
                                      ("false", "screened", "All screened conversations · 6")])
        used = set(page_ids(_evidence_library(p, query={"scope": ["used"]})))
        qualified = set(page_ids(page))
        screened = set(page_ids(_evidence_library(p, query={"scope": ["screened"]})))
        self.assertEqual((used, qualified, screened), ({"AI-1", "X-3"}, {"AI-1", "AI-2", "X-3"}, {"AI-1", "AI-2", "X-3", "AI-4", "AI-5", "X-6"}))
        self.assertTrue(used < qualified < screened)
        self.assertIn("Results 1–6 of 6 screened conversations", _evidence_library(p, query={"scope": ["screened"]}))

    def test_screened_rows_show_status_and_stored_labels_only(self):
        page = _evidence_library(screened_project(), query={"scope": ["screened"], "q": ["Great video"]})
        self.assertEqual(page_ids(page), ["AI-5"])
        self.assertIn("Not qualified as supporting evidence", page)
        self.assertIn("Stored screening labels: relevance LOW; topic match EXCLUDED; lived experience NONE", page)
        self.assertIn("experience type PRAISE_OR_ENCOURAGEMENT", page)
        qualified = _evidence_library(screened_project(), query={"scope": ["screened"], "q": ["AI-1"]})
        self.assertIn("Qualified audience experience", qualified)
        self.assertIn('experience quote &quot;Missed the last bus again', qualified)
        self.assertIn("Finding 01", qualified)

    def test_filters_and_explicit_links_are_preserved(self):
        p = screened_project()
        self.assertEqual(sorted(page_ids(_evidence_library(p, query={"scope": ["screened"], "platform": ["X"]}))), ["X-3", "X-6"])
        finding = _evidence_library(p, query={"scope": ["used"], "finding": ["Finding 01"]})
        self.assertEqual(sorted(page_ids(finding)), ["AI-1", "X-3"])
        self.assertIn('href="/research/prj_q/evidence?scope=screened&amp;finding=Finding+01"', finding)
        self.assertEqual(page_ids(_evidence_library(p, query={"scope": ["screened"], "finding": ["Finding 02"]})), ["X-3"])

    def test_exports_identify_scope_and_match_views(self):
        p = screened_project()
        rows = list(csv.DictReader(io.StringIO(_evidence_csv(p, "screened"))))
        self.assertEqual(len(rows), 6)
        self.assertEqual({r["export_scope"] for r in rows}, {"All screened conversations"})
        self.assertEqual({r["evidence_id"]: r["qualification_status"] for r in rows}["X-6"], "Not qualified as supporting evidence")
        self.assertIn("relevance LOW", {r["evidence_id"]: r["screening_labels"] for r in rows}["AI-4"])
        book = zipfile.ZipFile(io.BytesIO(_evidence_xlsx(p, "screened")))
        self.assertIn('name="All screened conversations"', book.read("xl/workbook.xml").decode())
        sheet = book.read("xl/worksheets/sheet1.xml").decode()
        self.assertEqual(set(re.findall(r"<t xml:space=\"preserve\">((?:AI|X)-\d)</t>", sheet)), {"AI-1", "AI-2", "X-3", "AI-4", "AI-5", "X-6"})
        self.assertIn("Stored screening labels", sheet)
        self.assertEqual(len(list(csv.DictReader(io.StringIO(_evidence_csv(p, "all"))))), 3)
        self.assertEqual(len(list(csv.DictReader(io.StringIO(_evidence_csv(p, "used"))))), 2)
        self.assertIn('name="Evidence"', zipfile.ZipFile(io.BytesIO(_evidence_xlsx(p, "all"))).read("xl/workbook.xml").decode())

    def test_screened_order_uses_stored_labels_before_pagination(self):
        from audience_intelligence.app.workspace_views import _screened_evidence
        p = screened_project()
        extra = [("AI-7", "PRIMARY", "MATCH", "Primary but not qualified"), ("X-8", "SECONDARY", "MATCH", "Secondary match"),
                 ("AI-9", "SECONDARY", "EXCLUDED", "Secondary but off-topic"), ("X-0", "LOW", "MATCH", "Low relevance"),
                 ("AI-00", "SECONDARY", "UNCERTAIN", "Secondary uncertain topic")]
        for eid, relevance, topic, text in extra:
            row = dict(p["screened_evidence"][3], evidence_id=eid, verbatim_text=text, classification=relevance,
                       platform="X" if eid.startswith("X-") else "YOUTUBE")
            row["qualification"] = dict(row["qualification"], topic_match=topic)
            p["screened_evidence"].append(row)
        order = [r["id"] for r in _screened_evidence(p)]
        self.assertEqual(order[:3], ["AI-1", "AI-2", "X-3"])            # qualified first, by evidence ID
        self.assertEqual(order[3], "AI-7")                               # primary, not qualified
        self.assertEqual(order[4:6], ["AI-00", "X-8"])                   # secondary on a matching/uncertain topic
        self.assertEqual(order[6:], ["AI-4", "AI-5", "AI-9", "X-0", "X-6"])  # low relevance or off-topic last
        page = _evidence_library(p, query={"scope": ["screened"]})
        self.assertIn("Qualified experiences appear first", page); self.assertIn("remain included", page)
        self.assertEqual(page_ids(page), order)
        self.assertNotIn("Qualified experiences appear first", _evidence_library(p, query={"scope": ["all"]}))
        self.assertEqual([r["evidence_id"] for r in csv.DictReader(io.StringIO(_evidence_csv(p, "screened")))], order)
        self.assertEqual(page_ids(_evidence_library(p, query={"scope": ["screened"], "platform": ["X"]})), ["X-3", "X-8", "X-0", "X-6"])

    def test_projects_without_screening_records_keep_two_tabs_and_used_default(self):
        p = screened_project(); p.pop("screened_evidence"); p["qualification_measures"] = None; p["depth_contract"] = None
        page = _evidence_library(p, query={})
        self.assertEqual([t[1] for t in tabs(page)], ["used", "all"])
        self.assertEqual(tabs(page)[0][0], "true")
        self.assertNotIn("All screened conversations", page)
        self.assertEqual(tabs(_evidence_library(p, query={"scope": ["screened"]}))[0][0], "true")  # unknown scope -> used

    def test_rejected_records_never_reach_downstream_packs(self):
        p = screened_project()
        by_id = {r["evidence_id"]: r for r in p["screened_evidence"]}
        for f in p["findings"]:  # real finding links carry the evidence row
            f["evidence"] = [dict(by_id[e["evidence_id"]], richness="HIGH") for e in f["evidence"]]
        pack = compact_evidence_pack({**p, "status": "COMPLETED"}, p["findings"], "LANGUAGE_GAP", {"messages": [{"text": "m", "where": ""}], "website": "", "response": ""})
        ids = {e["evidence_id"] for f in pack["findings"] for e in f["evidence"]}
        self.assertEqual(ids, {"AI-1", "X-3"})
        self.assertEqual(pack["project"]["research_basis"]["evidence_count"], 2)


if __name__ == "__main__":
    unittest.main()
