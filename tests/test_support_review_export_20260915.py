"""Review export includes every original citation, marking ones the support check returned nothing for (2026-09-15)."""
import csv
import io
import unittest

from audience_intelligence.app import support_check as SC
from tests.test_support_check import ADMIN, _Db


class _EvidenceRepo:
    def __init__(self):
        self.database, self.ledger = _Db(), []
        c = self.database.c
        c.execute("CREATE TABLE findings(id TEXT, project_id TEXT, ordinal INTEGER)")
        c.execute("CREATE TABLE evidence(id INTEGER PRIMARY KEY, project_id TEXT, evidence_id TEXT, verbatim_text TEXT, platform TEXT, source_url TEXT)")
        c.execute("CREATE TABLE finding_evidence(finding_id TEXT, evidence_row_id INTEGER, UNIQUE(finding_id, evidence_row_id))")
        c.execute("CREATE TABLE execution_ledger(project_id TEXT, event_type TEXT, payload_json TEXT)")
        SC.ensure_tables(c)
        c.executemany("INSERT INTO findings VALUES (?,?,?)", [("fnd_a", "p", 1), ("fnd_b", "p", 2)])
        c.executemany("INSERT INTO evidence VALUES (?,?,?,?,?,?)", [
            (1, "p", "X-orig-confirmed", "Record one, confirmed original.\nSecond line.", "X", "https://x.com/1"),
            (2, "p", "X-orig-unmatched", "Record two: an original the check returned nothing for.", "X", "https://x.com/2"),
            (3, "p", "AI-proposed", "Record three proposed for finding B with enough words.", "YOUTUBE", "https://youtube.com/3"),
            (4, "p", "AI-published-earlier", "Record four published by an earlier check.", "YOUTUBE", "https://youtube.com/4")])
        c.executemany("INSERT INTO finding_evidence VALUES (?,?)", [("fnd_a", 1), ("fnd_a", 2), ("fnd_b", 4)])
        SC.store(self, "p", "fsc_old", [{"finding_id": "fnd_b", "evidence_row_id": 4, "evidence_id": "AI-published-earlier", "quote": "q" * 20,
                                         "reason": "r", "check_result": "PROPOSED", "quote_match": "EXACT"}], "att0", "corpus")
        c.execute("UPDATE finding_support_proposals SET decision='APPROVED' WHERE check_id='fsc_old'")
        SC.store(self, "p", "fsc_x", [
            {"finding_id": "fnd_a", "evidence_row_id": 1, "evidence_id": "X-orig-confirmed", "quote": "Record one, confirmed original.", "reason": "r", "check_result": "CONFIRMS_ORIGINAL", "quote_match": "EXACT"},
            {"finding_id": "fnd_b", "evidence_row_id": 3, "evidence_id": "AI-proposed", "quote": "Record three proposed for finding B", "reason": "r", "check_result": "PROPOSED", "quote_match": "EXACT"},
        ], "att1", "corpus")

    def _append_ledger(self, c, project_id, job, event, payload):
        import json
        self.ledger.append((event, payload))
        c.execute("INSERT INTO execution_ledger VALUES (?,?,?)", (project_id, event, json.dumps(payload)))


FINDINGS = [{"id": "fnd_a", "ordinal": 1, "title": "Title A", "summary": "Full summary A.", "tension": "Implication A."},
            {"id": "fnd_b", "ordinal": 2, "title": "Title B", "summary": "Full summary B.", "tension": "Implication B."}]


class ReviewExport(unittest.TestCase):
    def rows(self, repo):
        return list(csv.DictReader(io.StringIO(SC.review_sheet(repo, "p", "fsc_x", FINDINGS))))

    def test_every_original_appears_and_unmatched_rows_invent_nothing(self):
        rows = self.rows(_EvidenceRepo())
        self.assertEqual([(r["evidence_id"], r["finding"], r["check_result"]) for r in rows],
                         [("AI-proposed", "Finding 02", "PROPOSED"), ("X-orig-confirmed", "Finding 01", "CONFIRMS_ORIGINAL"),
                          ("X-orig-unmatched", "Finding 01", SC.UNMATCHED_ORIGINAL)])
        unmatched = rows[-1]
        self.assertEqual((unmatched["proposal_id"], unmatched["supporting_quote"], unmatched["reason"], unmatched["quote_match"],
                          unmatched["decision"], unmatched["Supported (Yes/No/Partially)"]), ("", "", "", "NOT_ASSESSED", "ORIGINAL_LINK", ""))
        self.assertEqual(unmatched["full_record_text"], "Record two: an original the check returned nothing for.")
        self.assertEqual((unmatched["finding_summary"], unmatched["strategic_implication_interpretation"]), ("Full summary A.", "Implication A."))
        self.assertNotIn("AI-published-earlier", {r["evidence_id"] for r in rows})  # published by a check, not an original

    def test_publication_records_unmatched_original_reviews_without_changing_links(self):
        repo = _EvidenceRepo()
        text = SC.review_sheet(repo, "p", "fsc_x", FINDINGS)
        text = text.replace(",ORIGINAL_LINK,\r\n", ",ORIGINAL_LINK,No\r\n").replace(",PENDING,\r\n", ",PENDING,Yes\r\n", 1)
        column, rows = SC.read_review_csv(text)
        out = SC.publish_reviewed(repo, "p", "fsc_x", ADMIN, "Publish fsc_x", rows, "sha")
        self.assertEqual(out["original_links_reviewed_without_effect"],
                         [{"evidence_id": "X-orig-unmatched", "finding": "Finding 01", "check_result": SC.UNMATCHED_ORIGINAL, "review": "No", "effect": "none"}])
        self.assertIn(("fnd_a", 2), {tuple(r) for r in repo.database.c.execute("SELECT * FROM finding_evidence")})
        again = SC.publish_reviewed(repo, "p", "fsc_x", ADMIN, "Publish fsc_x", rows, "sha")
        self.assertTrue(again["already_applied"]); self.assertIn("original_links_reviewed_without_effect", again)

    def test_unmatched_rows_that_are_not_real_originals_refuse_publication(self):
        base = SC.review_sheet(_EvidenceRepo(), "p", "fsc_x", FINDINGS)
        for bad in (base.replace("\r\n,Finding 01,Title A", "\r\n99,Finding 01,Title A"),           # carries a proposal id
                    base.replace("X-orig-unmatched", "X-invented"),                                   # not an original link
                    base + base.splitlines()[-1] + "\r\n"):                                           # duplicate
            repo = _EvidenceRepo()
            with self.assertRaises(ValueError):
                SC.publish_reviewed(repo, "p", "fsc_x", ADMIN, "Publish fsc_x", SC.read_review_csv(bad.replace(",PENDING,\r\n", ",PENDING,Yes\r\n", 1))[1], "sha")
            self.assertEqual({r[0] for r in repo.database.c.execute("SELECT decision FROM finding_support_proposals WHERE check_id='fsc_x'")}, {"PENDING"})


if __name__ == "__main__":
    unittest.main()
