"""Small quality regression set from reviewed Casagrand examples (prj_dbd2ffaa13694ad7a473), 2026-09-15.

Read-only against the local founder database; skipped when it is absent. The saved model labels and saved support-check
responses are replayed through the CURRENT deterministic code (qualification admission, support-check result rules).
This verifies code behaviour on selected examples only. It does not re-ask the model, does not show that a model will
label new records this way, and is not an accuracy estimate: the examples were selected, not sampled.
"""
import json
import sqlite3
import unittest
from pathlib import Path

from audience_intelligence import qualification as Q
from audience_intelligence.app import support_check as SC

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "var/live_validation/phase2c_20260908/full_product_founder/founder.sqlite3"
PID, CHECK = "prj_dbd2ffaa13694ad7a473", "fsc_ebeaee77df50b1164994"


@unittest.skipUnless(DB.exists(), "founder database not present")
class CasagrandRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)
        cls.c.row_factory = sqlite3.Row

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def screened(self, eid):
        r = self.c.execute("SELECT dimensions_json, row_json, qualified FROM screened_experiences WHERE project_id=? AND evidence_id=?",
                           (PID, eid)).fetchone()
        row = json.loads(r["row_json"])
        return json.loads(r["dimensions_json"]), row["classification"], row["verbatim_text"], r["qualified"]

    def admits(self, eid, version=Q.VERSION_V7):
        d, relevance, text, _ = self.screened(eid)
        return Q.qualifies(d, relevance, text, version=version)

    # ---- qualification: missed evidence and false admissions -------------------------------------------------------
    def test_genuine_short_experiences_are_admitted(self):
        for eid in ("AI-A1DA6D3C2C1B3D171BE0",   # "I have bought the same house in which I was a tenant."
                    "AI-18BD69BA7A744E1A34F3",   # "I also stayed on same apartment on rent before buying it."
                    "AI-F1F6F0600DC6EB285DFF"):  # payments around $1k; "I just live below my means."
            with self.subTest(eid):
                self.assertEqual(self.screened(eid)[3], 1)
                self.assertTrue(self.admits(eid))

    def test_advice_or_opinion_followed_by_a_personal_experience_is_admitted(self):
        # General claim about rent vs ownership costs, then "I bought a house. My payment was ..."
        self.assertTrue(self.admits("AI-74B58B7CB869291A36D2"))
        # Advice to get a specialist inspector, then the speaker's own inspection finding. Rejected under V6 only because the
        # quote differed by whitespace (double spaces); admitted under V7 from the same saved labels.
        self.assertFalse(self.admits("AI-02909375C9E4E836DE91", Q.VERSION_V6))
        self.assertTrue(self.admits("AI-02909375C9E4E836DE91"))
        self.assertEqual(self.screened("AI-02909375C9E4E836DE91")[3], 0)  # saved V6 decision unchanged

    def test_praise_and_intentions_are_not_admitted(self):
        for eid in ("AI-F5D9F0A07303FAD5B55A",   # "Sound advice Sonia.  Thank you."
                    "AI-02AF3CA8B1395AE17615",   # "A good analysis for the buyers. Thanks."
                    "AI-D7420285F04B497C63A8"):  # "If I can go back in 3 years, I will ..."
            with self.subTest(eid):
                self.assertFalse(self.admits(eid))
                self.assertFalse(self.admits(eid, Q.VERSION_V6))

    def test_known_false_admission_is_a_model_label_error_code_cannot_catch(self):
        # X-9eafe0415b23ebba65a8: "our kids can't afford to rent or buy" inside a political reply; reviewed No. The saved labels
        # claim PERSONAL_OBSERVATION with a quote present in the text, so deterministic admission accepts it.
        self.assertTrue(self.admits("X-9eafe0415b23ebba65a8"))

    # ---- support check: saved responses replayed through the current result rules -------------------------------
    def replay(self):
        from audience_intelligence.production.provider_http import responses_output_text
        rows = []
        for (raw,) in self.c.execute("SELECT response_json FROM live_attempts WHERE project_id=? AND operation_key LIKE 'support:%' "
                                     "AND status='SUCCEEDED_RECONCILED'", (PID,)):
            rows += json.loads(responses_output_text(json.loads(raw)))["classifications"]
        ids = [r["item_id"] for r in rows]
        records = [dict(r) for r in self.c.execute(
            f"SELECT id, evidence_id, verbatim_text FROM evidence WHERE project_id=? AND evidence_id IN ({','.join('?' * len(ids))})", (PID, *ids))]
        findings = [dict(r) for r in self.c.execute("SELECT id, ordinal FROM findings WHERE project_id=?", (PID,))]
        approved = {(r[0], r[1]) for r in self.c.execute(
            "SELECT finding_id, evidence_row_id FROM finding_support_proposals WHERE check_id=? AND decision='APPROVED'", (CHECK,))}
        originals = {(r[0], int(r[1])): True for r in self.c.execute(
            "SELECT fe.finding_id, fe.evidence_row_id FROM finding_evidence fe JOIN findings f ON f.id=fe.finding_id WHERE f.project_id=?", (PID,))
            if (r[0], r[1]) not in approved}
        return rows, SC.assess_rows(rows, findings, records, originals), {f["id"]: f["ordinal"] for f in findings}

    def test_replay_reproduces_every_stored_result(self):
        rows, results, _ = self.replay()
        self.assertEqual(len(rows), 75)  # every qualified record was checked, none omitted
        stored = {(r["finding_id"], r["evidence_id"], r["check_result"], r["quote"]) for r in self.c.execute(
            "SELECT * FROM finding_support_proposals WHERE check_id=?", (CHECK,))}
        self.assertEqual({(r["finding_id"], r["evidence_id"], r["check_result"], r["quote"]) for r in results}, stored)

    def test_topic_overlap_and_partial_support_never_become_full_support(self):
        _, results, ordinal = self.replay()
        by_pair = {(ordinal[r["finding_id"]], r["evidence_id"]): r["check_result"] for r in results}
        self.assertEqual(by_pair[(1, "X-af06acd31636f9728eb3")], "PARTIAL_SUPPORT")   # reviewed No
        self.assertEqual(by_pair[(5, "AI-612F0C29A2719FB361FA")], "PARTIAL_SUPPORT")  # #143, assessed partial
        self.assertNotIn((1, "X-9eafe0415b23ebba65a8"), by_pair)                        # original citation; check returned nothing
        # Reviewed-Partially insurance record proposed as FULL for F04 (#120): the model's judgement, not detectable by code.
        self.assertEqual(by_pair[(4, "AI-6D96BE9BCAF62B2843D4")], "PROPOSED")

    def test_one_record_can_support_several_findings_as_separate_pairs(self):
        _, results, ordinal = self.replay()
        pairs = sorted((ordinal[r["finding_id"]], r["check_result"]) for r in results if r["evidence_id"] == "AI-74B58B7CB869291A36D2")
        # The model judged FULL for all three; the reviewer rated F02 (#108) and F04 (#109) Partially and F05 (#110) Yes.
        self.assertEqual(pairs, [(2, "CONFIRMS_ORIGINAL"), (4, "PROPOSED"), (5, "PROPOSED")])


if __name__ == "__main__":
    unittest.main()
