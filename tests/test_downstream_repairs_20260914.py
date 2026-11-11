"""Hooks citation repair, server-side duplicate guard, stale-generation recovery, Brief v2 guards."""
import unittest
from datetime import datetime, timedelta, timezone
import tests.test_phase2c_downstream_offline as T
from audience_intelligence.app.downstream import validate_output, HOOKS_PROMPT, BRIEF_PROMPT_V2 as BRIEF_PROMPT, BRIEF_CONTRACT_VERSION_V2 as BRIEF_CONTRACT_VERSION


class DownstreamRepairs(unittest.TestCase):
    def setUp(self):
        self.case = T.Phase2CDownstreamOfflineTests("test_hooks_include_avoid_and_brief_gap_metrics_binding")
        self.case.setUp()
        self.repo = self.case.repo

    def pack(self):
        return {"findings": [{"finding_id": "fnd_1", "audience_phrases": ["Phrase one about control.", "Phrase two.", "Phrase three."],
                              "evidence": [{"evidence_id": "EV-1"}, {"evidence_id": "EV-2"}, {"evidence_id": "EV-3"}]}],
                "project": {"research_basis": {"conversation_count": 666, "finding_count": 1, "evidence_count": 3, "synthesis_record_count": 176}}}

    def test_hook_may_cite_all_three_supplied_records_but_not_foreign_ones(self):
        openings = ["Lost weight", "The scale", "Eating less", "Down forty", "Skipping meals"]
        hooks = [{"text": f"{o} but still felt awful today", "why": "Reflects the supplied experience of feeling awful.",
                  "finding_id": "fnd_1", "evidence_ids": ["EV-1", "EV-2", "EV-3"] if i == 4 else ["EV-1"]} for i, o in enumerate(openings)]
        inputs = {"source": 1, "count": 5, "include": "register now", "avoid": "", "previous_hooks": []}
        self.assertEqual(validate_output("HOOK", {"item_id": "live_hooks", "include_mode": "GUIDANCE", "required_phrase": "", "hooks": hooks}, inputs, self.pack())[1], ["EV-1", "EV-2", "EV-3"])
        hooks[4]["evidence_ids"] = ["EV-1", "EV-2", "EV-3", "EV-9"]
        with self.assertRaises(Exception):
            validate_output("HOOK", {"item_id": "live_hooks", "include_mode": "GUIDANCE", "required_phrase": "", "hooks": hooks}, inputs, self.pack())
        self.assertIn("1 to 3 `evidence_ids`", HOOKS_PROMPT)
        self.assertIn("A CTA is an\n    invitation, not a factual claim", HOOKS_PROMPT)

    def test_server_refuses_a_second_generation_while_one_is_running(self):
        first, created = self.repo.begin_downstream_generation(self.case.project, "HOOK", {"source": 1, "count": 5, "include": "", "avoid": ""}, {"findings": []}, prompt="p", schema={}, expected_version=1)
        again, created_again = self.repo.begin_downstream_generation(self.case.project, "HOOK", {"source": 1, "count": 10, "include": "x", "avoid": ""}, {"findings": []}, prompt="p", schema={}, expected_version=2)
        self.assertTrue(created); self.assertFalse(created_again); self.assertEqual(again["id"], first["id"])

    def test_startup_recovery_only_touches_stale_generations(self):
        old, _ = self.repo.begin_downstream_generation(self.case.project, "LANGUAGE_GAP", {"messages": [{"text": "a", "where": ""}], "website": "", "response": ""}, {"findings": []}, prompt="p", schema={}, expected_version=1)
        with self.repo.database.transaction() as c:
            c.execute("UPDATE downstream_generations SET started_at=? WHERE id=?", ((datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat(), old["id"]))
        fresh, _ = self.repo.begin_downstream_generation(self.case.project, "HOOK", {"source": 1, "count": 5, "include": "", "avoid": ""}, {"findings": []}, prompt="p", schema={}, expected_version=1)
        self.assertEqual(self.repo.recover_downstream_generations(older_than_seconds=900), 1)
        ws = self.case.user["workspace_id"]
        self.assertEqual((self.repo.downstream_generation(old["id"], ws)["status"], self.repo.downstream_generation(fresh["id"], ws)["status"]), ("FAILED", "GENERATING"))

    def test_brief_v2_recipient_quote_and_metric_rules(self):
        from audience_intelligence.app.downstream import BRIEF_TITLES
        pack = dict(self.pack(), brief_contract=BRIEF_CONTRACT_VERSION)
        inputs = {"purpose": "Campaign ideation", "audience": "Creative team", "metrics": "50% increase in monthly registrations", "use_gap": True}
        bodies = {2: "Campaign ideation, prepared for the Creative team.", 3: "666 screened, 176 in synthesis, 1 finding, 3 cited.",
                  4: "People repeating diets (inference).", 6: "Phrase one about control.",
                  15: "50% increase in monthly registrations is the target; no baseline supplied."}
        sections = [{"number": n, "title": t, "body": bodies.get(n, "Concrete point."), "finding_ids": ["fnd_1"] if n in (6, 9) else [],
                     "evidence_ids": ["EV-1"] if n == 6 else []} for n, t in enumerate(BRIEF_TITLES, 1)]
        result = {"item_id": "live_marketing_brief", "sections": sections, "appendix_evidence_ids": ["EV-1"]}
        validate_output("MARKETING_BRIEF", result, inputs, pack)
        for index, value, key in ((3, "Creative team", "body"), (5, "Paraphrase.", "body"), (14, "Registrations up.", "body"), (8, [], "finding_ids")):
            broken = {"item_id": "live_marketing_brief", "sections": [dict(s) for s in sections], "appendix_evidence_ids": ["EV-1"]}
            broken["sections"][index][key] = value
            with self.assertRaises(Exception):
                validate_output("MARKETING_BRIEF", broken, inputs, pack)
        self.assertIn("Never the brief recipient.", BRIEF_PROMPT)
        self.assertIn("not evidence that they are the best marketing channels", BRIEF_PROMPT)


if __name__ == "__main__":
    unittest.main()
