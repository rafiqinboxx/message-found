"""Active-support policy L5g (approved 2026-09-15): Yes counts; Partially is context only; No is excluded; ratings apply
per record–finding pair; missing reviews change nothing; reviewed findings below recurrence are not used for new outputs."""
import csv
import io
import sqlite3
import unittest

from audience_intelligence.app import active_support as AS
from audience_intelligence.app import support_check as SC
from audience_intelligence.app.downstream import compact_evidence_pack
from audience_intelligence.app.live_safety import SafetyError
from audience_intelligence.app.workspace_views import _findings, _live_hooks
from tests.test_support_check import ADMIN
from tests.test_support_review_export_20260915 import FINDINGS, _EvidenceRepo


def rated_sheet(repo, ratings):
    rows = list(csv.DictReader(io.StringIO(SC.review_sheet(repo, "p", "fsc_x", FINDINGS))))
    for row in rows:
        row["Supported (Yes/No/Partially)"] = ratings.get(row["evidence_id"], "")
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]))
    writer.writeheader(); writer.writerows(rows)
    return SC.read_review_csv(out.getvalue())[1]


def ev(row_id, eid, origin, incident, platform="YOUTUBE", contributor="c"):
    return {"id": row_id, "evidence_id": eid, "platform": platform, "origin_unit_id": origin, "incident_group": incident,
            "contributor_id": contributor, "verbatim_text": f"text {eid}", "source_url": f"https://example.com/{eid}",
            "richness": "HIGH", "source_timestamp": "2026-08-01T00:00:00Z"}


class RecordReviewedSheet(unittest.TestCase):
    def test_records_linked_pairs_once_and_keeps_links_and_proposals(self):
        repo = _EvidenceRepo()
        rows = rated_sheet(repo, {"AI-proposed": "Partially", "X-orig-confirmed": "No", "X-orig-unmatched": "Partially"})
        with self.assertRaises(ValueError):  # not yet recorded by the support review workflow
            AS.record_reviewed_sheet(repo, "p", "fsc_x", ADMIN, "Apply fsc_x", rows, "sha1")
        SC.publish_reviewed(repo, "p", "fsc_x", ADMIN, "Publish fsc_x", rows, "sha1")
        c = repo.database.c
        links = sorted(tuple(r) for r in c.execute("SELECT * FROM finding_evidence"))
        proposals = [tuple(r) for r in c.execute("SELECT id, decision FROM finding_support_proposals ORDER BY id")]
        out = AS.record_reviewed_sheet(repo, "p", "fsc_x", ADMIN, "Apply fsc_x", rows, "sha1")
        self.assertEqual((out["recorded"], out["by_rating"]), (2, {"YES": 0, "PARTIAL": 1, "NO": 1}))
        self.assertEqual([i["evidence_id"] for i in out["not_linked_no_effect"]], ["AI-proposed"])  # unpublished: no support created
        self.assertEqual(sorted((r[0], r[1]) for r in c.execute("SELECT evidence_id, rating FROM finding_support_reviews")),
                         [("X-orig-confirmed", "NO"), ("X-orig-unmatched", "PARTIAL")])
        again = AS.record_reviewed_sheet(repo, "p", "fsc_x", ADMIN, "Apply fsc_x", rows, "sha1")
        self.assertTrue(again["already_applied"])
        self.assertEqual(sum(e == "FINDING_ACTIVE_SUPPORT_REVIEWS_RECORDED" for e, _ in repo.ledger), 1)
        self.assertEqual(sorted(tuple(r) for r in c.execute("SELECT * FROM finding_evidence")), links)
        self.assertEqual([tuple(r) for r in c.execute("SELECT id, decision FROM finding_support_proposals ORDER BY id")], proposals)
        with self.assertRaises(sqlite3.DatabaseError):
            c.execute("UPDATE finding_support_reviews SET rating='YES'")
        with self.assertRaises(sqlite3.DatabaseError):
            c.execute("DELETE FROM finding_support_reviews")

    def test_mismatched_or_conflicting_ratings_refuse_the_whole_sheet(self):
        repo = _EvidenceRepo()
        rows = rated_sheet(repo, {"X-orig-confirmed": "No", "X-orig-unmatched": "Yes"})
        SC.publish_reviewed(repo, "p", "fsc_x", ADMIN, "Publish fsc_x", rows, "sha1")
        tampered = [dict(r, review="Yes") if r["evidence_id"] == "X-orig-confirmed" else r for r in rows]
        with self.assertRaises(ValueError):  # differs from what the review workflow recorded
            AS.record_reviewed_sheet(repo, "p", "fsc_x", ADMIN, "Apply fsc_x", tampered, "sha1")
        AS.record_reviewed_sheet(repo, "p", "fsc_x", ADMIN, "Apply fsc_x", rows, "sha1")
        other = [dict(r, review="Partially") if r["evidence_id"] == "X-orig-unmatched" else dict(r, review="") for r in rows]
        SC.publish_reviewed(repo, "p", "fsc_x", ADMIN, "Publish fsc_x", other, "sha2")
        with self.assertRaises(ValueError):  # the pair is already rated Yes by another sheet
            AS.record_reviewed_sheet(repo, "p", "fsc_x", ADMIN, "Apply fsc_x", other, "sha2")
        self.assertEqual(repo.database.c.execute("SELECT COUNT(*) FROM finding_support_reviews").fetchone()[0], 2)


class Partition(unittest.TestCase):
    def setUp(self):
        self.c = sqlite3.connect(":memory:")
        AS.ensure_tables(self.c)
        self.rows = [ev(1, "A", "o1", "i1"), ev(2, "B", "o2", "i2"), ev(3, "C", "o3", "i3"), ev(4, "D", "o4", "i4")]

    def rate(self, finding, row_id, rating, sha="s"):
        self.c.execute("INSERT INTO finding_support_reviews(project_id,finding_id,evidence_row_id,evidence_id,rating,check_id,review_sha256,"
                       "row_kind,policy_version,recorded_by,recorded_at,statement) VALUES ('p',?,?,?,?,'fsc','" + sha + "','PROPOSAL','v','u','t','s')",
                       (finding, row_id, str(row_id), rating))

    def test_unreviewed_links_are_unchanged(self):
        part = AS.partition(self.c, "f1", self.rows[:2])  # below recurrence, but never reviewed: status unchanged
        self.assertEqual((len(part["evidence"]), part["support_reviewed"], part["support_status"]), (2, False, AS.SUPPORTED))
        empty = AS.partition(sqlite3.connect(":memory:"), "f1", self.rows)  # database without the table
        self.assertEqual((len(empty["evidence"]), empty["support_status"]), (4, AS.SUPPORTED))

    def test_yes_active_partial_context_no_excluded_per_pair(self):
        self.rate("f1", 1, "YES"); self.rate("f1", 2, "PARTIAL"); self.rate("f1", 3, "NO"); self.rate("f2", 3, "YES")
        part = AS.partition(self.c, "f1", self.rows)
        self.assertEqual([r["evidence_id"] for r in part["evidence"]], ["A", "D"])  # D unrated stays active
        self.assertEqual(([r["evidence_id"] for r in part["context_evidence"]], [r["evidence_id"] for r in part["excluded_evidence"]]), (["B"], ["C"]))
        self.assertEqual((part["linked_evidence_count"], part["support_status"]), (4, AS.INSUFFICIENT))
        other = AS.partition(self.c, "f2", self.rows[:3])  # the same record rated Yes for another finding
        self.assertEqual(([r["evidence_id"] for r in other["evidence"]], other["support_status"]), (["A", "B", "C"], AS.SUPPORTED))


def project():
    good = {"id": "fnd_1", "ordinal": 1, "title": "Supported finding", "summary": "S1", "tension": "T1", "project_id": "prj_a",
            "evidence": [ev(1, "A", "o1", "i1"), ev(2, "B", "o2", "i2"), ev(3, "C", "o3", "i3")], "support_status": AS.SUPPORTED}
    weak = {"id": "fnd_2", "ordinal": 2, "title": "Reviewed weak finding", "summary": "S2", "tension": "T2", "project_id": "prj_a",
            "evidence": [ev(4, "D", "o4", "i4")], "context_evidence": [ev(5, "E", "o5", "i5")], "support_status": AS.INSUFFICIENT}
    return {"id": "prj_a", "company_name": "Co", "topic": "Topic", "target_market": "Not country-specific", "status": "COMPLETED",
            "conversations_analyzed": 500, "execution_mode": "LIVE_VALIDATION", "findings": [good, weak], "downstream_outputs": {}}


class DownstreamAndViews(unittest.TestCase):
    def test_packs_use_only_eligible_findings_and_active_links(self):
        p = project()
        for kind, inputs in (("LANGUAGE_GAP", {}), ("MARKETING_BRIEF", {"purpose": "x", "audience": "y", "metrics": ""})):
            pack = compact_evidence_pack(p, p["findings"], kind, inputs)
            self.assertEqual([f["finding_id"] for f in pack["findings"]], ["fnd_1"])
            self.assertEqual((pack["project"]["research_basis"]["finding_count"], pack["project"]["research_basis"]["evidence_count"]), (1, 3))
            self.assertNotIn("text E", str(pack)); self.assertNotIn("text D", str(pack))
        with self.assertRaisesRegex(ValueError, "insufficient support after review"):
            compact_evidence_pack(p, p["findings"], "HOOK", {"source": 2})
        self.assertEqual(compact_evidence_pack(p, p["findings"], "HOOK", {"source": 1})["findings"][0]["pattern_count"], 3)
        with self.assertRaises(SafetyError):
            compact_evidence_pack(p, p["findings"][1:], "LANGUAGE_GAP", {})

    def test_findings_page_status_wording_and_hook_options(self):
        p = project()
        page = _findings(p, p["findings"])
        self.assertEqual(page.count(AS.INSUFFICIENT_LABEL), 1)
        weak_card = page.split('id="finding-02"')[1]
        self.assertIn("Reviewed weak finding", weak_card); self.assertIn("S2", weak_card)
        self.assertNotIn("Create Hook", weak_card)
        self.assertIn("Create Hook", page.split('id="finding-02"')[0])
        self.assertIn("2 audience insights", page)
        hooks = _live_hooks(p, "csrf", {"state": ["input"]})
        self.assertIn("Finding 01 · Supported finding", hooks)
        self.assertNotIn("Finding 02", hooks)


if __name__ == "__main__":
    unittest.main()
