from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import threading
import unittest

from audience_intelligence.app.database import Database, utc_now
from audience_intelligence.app.domain import SourceAllocation
from audience_intelligence.app.downstream import (
    BRIEF_TITLES, BRIEF_TITLES_V3, DownstreamCoordinator, PROMPTS, SCHEMAS, STAGES, compact_evidence_pack,
    build_request, validate_inputs, validate_output,
)
from audience_intelligence.app.repository import Repository
from audience_intelligence.app.workspace_views import _project_page
from audience_intelligence.production.provider_common import StructuredResponse
from audience_intelligence.production.provider_http import OpenAIResponsesTransport


class FakeDelayedTransport:
    def __init__(self, response, entered=None, release=None):
        self.response, self.entered, self.release = response, entered, release
        self.calls = []

    def request(self, request):
        self.calls.append(request)
        if self.entered:
            self.entered.set()
        if self.release:
            self.release.wait(3)
        return StructuredResponse(rows=[self.response], returned_model="gpt-5.6-sol",
                                  input_tokens=321, output_tokens=123, reasoning_tokens=20,
                                  estimated_cost_usd=0.003744, pricing_basis="offline fake")


class Phase2CDownstreamOfflineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "qa.sqlite3")
        self.db.migrate()
        self.repo = Repository(self.db)
        self.repo.create_admin("qa@example.test", "QA", "hash", workspace_name="QA",
                               per_user_limit=2, global_limit=2, cost_ceiling_usd=15)
        self.user = self.repo.user_by_email("qa@example.test")
        allocations = [SourceAllocation("YOUTUBE", 3), SourceAllocation("X", 3)]
        self.pid, jobs = self.repo.create_project_with_plan(
            user=self.user, topic="Financial Freedom", target_market="India", depth=6,
            interpretation={"status":"PROCEED"}, allocations=allocations,
            allocator_label="qa", company_name="QA Financial", sector_context="Financial services",
            execution_mode="LIVE_VALIDATION",
        )
        now = utc_now()
        with self.db.transaction() as c:
            c.execute("INSERT INTO synthesis_runs(id,project_id,provider,model,profile_json,status,corpus_sha256,evidence_count,started_at,completed_at,error,attempt_count,outcome_ambiguous,updated_at) VALUES ('syn_qa',?,'openai','gpt-5.6-sol','{}','COMPLETED','sha',6,?,?,'',1,0,?)", (self.pid,now,now,now))
            for index in range(1, 7):
                platform = "YOUTUBE" if index <= 3 else "X"
                source_id = f"src_{index}"
                url = f"https://source.test/{index}"
                c.execute("INSERT INTO sources(id,project_id,platform,origin_unit_id,source_url,title,created_at) VALUES (?,?,?,?,?,?,?)",
                          (source_id,self.pid,platform,f"origin-{index}",url,f"Source {index}",now))
                c.execute("INSERT INTO evidence(project_id,source_job_id,source_id,platform,evidence_id,verbatim_text,source_url,classification,evidence_basis,richness,language,origin_unit_id,contributor_id,query_provenance_json,incident_group,market_eligibility,market_reason,source_timestamp,config_version,model_version,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                          (self.pid,jobs[platform],source_id,platform,f"EV-{index}",f"Audience evidence phrase {index} about monthly control.",url,"PRIMARY","DIRECT","HIGH","English",f"origin-{index}",f"person-{index}","[]",f"incident-{index}","ELIGIBLE","qa","2026-09-01","live:qa","gpt-5.6-sol",now))
            for ordinal in (1, 2):
                fid = f"fnd_{ordinal}"
                c.execute("INSERT INTO findings(id,synthesis_run_id,project_id,ordinal,title,summary,tension,created_at) VALUES (?,?,?,?,?,?,?,?)",
                          (fid,"syn_qa",self.pid,ordinal,f"Finding {ordinal}",f"Summary {ordinal}",f"Tension {ordinal}",now))
                for evidence_id in ((1,2,3) if ordinal == 1 else (4,5,6)):
                    row_id = c.execute("SELECT id FROM evidence WHERE project_id=? AND evidence_id=?",(self.pid,f"EV-{evidence_id}")).fetchone()[0]
                    c.execute("INSERT INTO finding_evidence VALUES (?,?)",(fid,row_id))
            c.execute("UPDATE research_projects SET status='COMPLETED_PARTIAL',conversations_analyzed=6,completed_at=?,updated_at=? WHERE id=?",(now,now,self.pid))
        self.project = self.repo.project(self.pid, self.user["workspace_id"])
        self.findings = self.repo.findings(self.pid)

    def tearDown(self):
        self.temp.cleanup()

    def gap_output(self):
        alignments = [{"finding_id":f"fnd_{n}","classification":"Aligned" if n == 1 else "Not addressed"} for n in (1,2)]
        return {"item_id":STAGES["LANGUAGE_GAP"],
                "overall_alignment":{"aligned":1,"framed_differently":0,"not_addressed":1},
                "overall_finding_classifications":alignments,"project_summary":"One supported project summary.",
                "cards":[{"message_index":1,"what_you_say":"Build calm monthly control.",
                          "audience_says":"Audience evidence phrase about monthly control.",
                          "gap":"Aligned: both emphasize control within the current month.",
                          "why_it_matters":"The framing starts from a constraint the audience already describes.",
                          "opportunity":"Show practical room for choice before discussing future growth.",
                          "suggested_rewrite":"Get more room to choose within every difficult month.",
                          "finding_classifications":alignments,"finding_ids":["fnd_1"],"evidence_ids":["EV-1"]}]}

    def hook_output(self):
        starts = [("What changes when your month finally gives you choices", "Audience questions make the lived tension immediate while staying grounded in monthly control evidence."),
                  ("Your salary arrived but your choices did not", "This tension reflects how committed income can remove practical choice before the month really begins."),
                  ("Room to breathe starts inside this difficult month", "The lived phrase centers present control and avoids promising an unsupported future financial outcome."),
                  ("More income does not always mean more control", "The counter intuitive opening follows the evidence that obligations can claim income before any choice."),
                  ("Build toward a month that feels like yours", "The desired outcome is greater agency within the month and remains within the selected Finding." )]
        return {"item_id":STAGES["HOOK"],"include_mode":"GUIDANCE","required_phrase":"","hooks":[{"text":t,"why":w,"finding_id":"fnd_1","evidence_ids":["EV-1"]} for t,w in starts]}

    def brief_output(self, audience, metrics):
        # Brief contract v3 (2026-09-15): 15 sections, no verbatim section, next actions as items.
        sections=[]
        for number,title in enumerate(BRIEF_TITLES_V3,1):
            if number == 4: body="Campaign audience inferred from the findings " + " ".join(["grounded"] * 30)
            elif number == 14: body=metrics + " is the target; record the current baseline before launch."
            elif number == 3: body="Research covered 6 conversations, 2 final Findings and 6 project-owned Evidence records across YouTube and X."
            elif number == 2: body="Q4 acquisition prepared for " + audience + ". The findings do not explain the business result; any cause is a hypothesis to check."
            elif number == 8: body="Concept: Room to choose. Example 1: a short video of a month planned around fixed bills. Example 2: a carousel of three choices people keep."
            elif number == 15: body="Do these in order."
            else: body=" ".join(["grounded"] * 55)
            sections.append({"number":number,"title":title,"body":body,
                             "items":["Draft the Example 1 script around monthly control; test clarity with five target users.",
                                      "Build a landing page that repeats the concept promise; measure starts per visit.",
                                      "Record the baseline of qualified starts before launch."] if number == 15 else [],
                             "finding_ids":["fnd_1"],"evidence_ids":["EV-1"]})
        return {"item_id":STAGES["MARKETING_BRIEF"],"sections":sections,
                "appendix_evidence_ids":["EV-1"]}

    def test_contract_limits_compact_pack_and_foreign_traceability(self):
        with self.assertRaises(ValueError):
            validate_inputs("LANGUAGE_GAP", {"messages":[]})
        with self.assertRaises(ValueError):
            validate_inputs("LANGUAGE_GAP", {"messages":[{"text":"x","where":""}]*6})
        with self.assertRaises(ValueError):
            validate_inputs("HOOK", {"source":1,"count":6,"include":"","avoid":""})
        with self.assertRaises(ValueError):
            validate_inputs("HOOK", {"source":1,"count":5,"include":"x"*151,"avoid":""})
        with self.assertRaises(ValueError):
            validate_inputs("MARKETING_BRIEF", {"purpose":"","audience":"audience","metrics":""})
        with self.assertRaises(ValueError):
            validate_inputs("MARKETING_BRIEF", {"purpose":"purpose","audience":"audience","metrics":"x"*301})
        preserved=validate_inputs("MARKETING_BRIEF",{"purpose":"  Q4 purpose  ","audience":"  supplied audience  ","metrics":"  400 starts at ₹900  ","use_gap":False})
        self.assertEqual(preserved["metrics"],"  400 starts at ₹900  ")
        inputs = validate_inputs("LANGUAGE_GAP", {"messages":[{"text":"Build calm monthly control.","where":"Homepage"}],"website":"https://brand.test","response":"Begin"})
        pack = compact_evidence_pack(self.project,self.findings,"LANGUAGE_GAP",inputs)
        encoded = json.dumps(pack)
        self.assertNotIn("person-", encoded)
        self.assertNotIn("query_provenance", encoded)
        self.assertLessEqual(len(pack["findings"]),10)
        self.assertTrue(all(len(row["evidence"]) <= 3 for row in pack["findings"]))
        request=build_request("LANGUAGE_GAP",inputs,pack)
        payload=OpenAIResponsesTransport("offline-codec-only").build_payload(request)
        self.assertEqual(request.request_timeout_seconds,300)
        self.assertEqual(request.maximum_retries,0)
        self.assertFalse(payload["store"])
        self.assertTrue(payload["text"]["format"]["strict"])
        bad=self.gap_output();bad["cards"][0]["evidence_ids"]=["FOREIGN"]
        with self.assertRaises(Exception):validate_output("LANGUAGE_GAP",bad,inputs,pack)
        hook_inputs=validate_inputs("HOOK",{"source":1,"count":5,"include":"calm","avoid":"guaranteed"})
        hook_pack=compact_evidence_pack(self.project,self.findings,"HOOK",hook_inputs)
        bad_hooks=self.hook_output();bad_hooks["hooks"][0]["text"]="Too short now"
        with self.assertRaises(Exception):validate_output("HOOK",bad_hooks,hook_inputs,hook_pack)

    def test_generate_persist_reopen_duplicate_and_elapsed(self):
        entered, release = threading.Event(), threading.Event()
        transport = FakeDelayedTransport(self.gap_output(), entered, release)
        ticks=iter((10.0,10.0,10.125))
        coordinator=DownstreamCoordinator(self.repo,lambda generation,stage:transport,monotonic=lambda:next(ticks))
        inputs={"messages":[{"text":"Build calm monthly control.","where":"Homepage"}],"website":"https://brand.test","response":"Begin","generation_version":1}
        first=coordinator.start(self.project,self.findings,"LANGUAGE_GAP",inputs,expected_version=1)
        self.assertTrue(entered.wait(1))
        reopened=Repository(Database(Path(self.temp.name)/"qa.sqlite3")).downstream_generation(first["id"],self.user["workspace_id"])
        self.assertEqual(reopened["status"],"GENERATING")
        second=coordinator.start(self.project,self.findings,"LANGUAGE_GAP",inputs,expected_version=1)
        self.assertEqual(second["id"],first["id"]);self.assertEqual(len(transport.calls),1)
        release.set();coordinator.wait(first["id"],2)
        saved=self.repo.latest_downstream_generation(self.pid,"LANGUAGE_GAP")
        self.assertEqual(saved["status"],"SUCCEEDED");self.assertEqual(saved["elapsed_ms"],125)
        self.assertEqual(saved["inputs"]["messages"][0]["text"],"Build calm monthly control.")
        self.assertEqual(saved["provider_usage"]["input_tokens"],321)
        self.assertEqual([row["evidence_id"] for row in saved["evidence"]],["EV-1"])

    def test_hooks_include_avoid_and_brief_gap_metrics_binding(self):
        gap=FakeDelayedTransport(self.gap_output())
        cg=DownstreamCoordinator(self.repo,lambda generation,stage:gap)
        g=cg.start(self.project,self.findings,"LANGUAGE_GAP",{"messages":[{"text":"Build calm monthly control.","where":""}],"website":"","response":""},expected_version=1)
        cg.wait(g["id"],2)
        hooks=FakeDelayedTransport(self.hook_output())
        ch=DownstreamCoordinator(self.repo,lambda generation,stage:hooks)
        h=ch.start(self.project,self.findings,"HOOK",{"source":1,"count":5,"include":"monthly control","avoid":"guaranteed"},expected_version=1)
        ch.wait(h["id"],2)
        sent=hooks.calls[0].items[0]["brand_inputs"]
        self.assertEqual((sent["include"],sent["avoid"]),("monthly control","guaranteed"))
        metrics="400 qualified starts; cost per start below ₹900"
        brief=FakeDelayedTransport(self.brief_output("Salaried adults in urban India",metrics))
        cb=DownstreamCoordinator(self.repo,lambda generation,stage:brief)
        b=cb.start(self.project,self.findings,"MARKETING_BRIEF",{"purpose":"Q4 acquisition","audience":"Salaried adults in urban India","metrics":metrics,"use_gap":True},expected_version=1)
        cb.wait(b["id"],2)
        saved=self.repo.latest_downstream_generation(self.pid,"MARKETING_BRIEF")
        self.assertEqual(saved["status"],"SUCCEEDED")
        self.assertEqual(saved["source_gap_generation_id"],g["id"])
        self.assertTrue(saved["output"]["sections"][13]["body"].startswith(metrics))
        self.assertEqual(len(saved["output"]["sections"][14]["items"]),3)
        self.assertEqual(len(hooks.calls),1);self.assertEqual(len(brief.calls),1)

    def test_three_generate_states_and_failure_input_recovery(self):
        detail={**self.project,"findings":self.findings,"outputs":{"LANGUAGE_GAP":[],"HOOK":[],"MARKETING_BRIEF":[]},
                "downstream_outputs":{"LANGUAGE_GAP":[],"HOOK":[],"MARKETING_BRIEF":[]}}
        # All three use the founder-approved loading card (2026-09-14).
        labels=(("LANGUAGE_GAP","messaging-gap","Reviewing your brand messages"),
                ("HOOK","hooks","Creating your hooks"),
                ("MARKETING_BRIEF","marketing-brief","Preparing your marketing brief"))
        for kind,section,text in labels:
            detail["downstream_outputs"]={"LANGUAGE_GAP":[],"HOOK":[],"MARKETING_BRIEF":[]}
            detail["downstream_outputs"][kind]=[{"id":"dsg_1","status":"GENERATING","started_at":utc_now(),"version":1}]
            page=_project_page(detail,"csrf",section=section)
            self.assertIn(text,page);self.assertIn('data-generation-state="generating"',page)
            state=page.split('data-generation-state="generating"',1)[1]
            self.assertNotIn("progress bar",state)
        old=(datetime.now(timezone.utc)-timedelta(seconds=61)).isoformat().replace("+00:00","Z")
        detail["downstream_outputs"]={"LANGUAGE_GAP":[{"id":"dsg_1","status":"GENERATING","started_at":old,"version":1}],"HOOK":[],"MARKETING_BRIEF":[]}
        # The card never swaps copy on elapsed time; a long wait keeps the same card.
        long_wait=_project_page(detail,"csrf",section="messaging-gap")
        self.assertIn("Reviewing your brand messages",long_wait);self.assertNotIn("Still generating",long_wait.split("<script>",1)[0])
        detail["downstream_outputs"]={"LANGUAGE_GAP":[],"HOOK":[{"id":"dsg_1","status":"GENERATING","started_at":old,"version":1}],"MARKETING_BRIEF":[]}
        long_hooks=_project_page(detail,"csrf",section="hooks")
        self.assertIn("Creating your hooks",long_hooks);self.assertNotIn("Still generating",long_hooks.split("<script>",1)[0])
        failed={"id":"dsg_2","status":"FAILED","started_at":utc_now(),"version":1,"inputs":{"source":1,"count":5,"include":"calm","avoid":"hype"}}
        detail["downstream_outputs"]={"LANGUAGE_GAP":[],"HOOK":[failed],"MARKETING_BRIEF":[]}
        page=_project_page(detail,"csrf",section="hooks")
        self.assertIn("Your inputs are preserved",page);self.assertIn('value="calm"',page)

    def test_contract_failure_is_saved_once_and_reopens_with_inputs(self):
        invalid=self.hook_output();invalid["hooks"][0]["text"]="Too short"
        transport=FakeDelayedTransport(invalid)
        coordinator=DownstreamCoordinator(self.repo,lambda generation,stage:transport)
        row=coordinator.start(self.project,self.findings,"HOOK",{"source":1,"count":5,"include":"calm","avoid":"hype"},expected_version=1)
        coordinator.wait(row["id"],2)
        reopened=Repository(Database(Path(self.temp.name)/"qa.sqlite3")).downstream_generation(row["id"],self.user["workspace_id"])
        self.assertEqual(reopened["status"],"FAILED")
        self.assertEqual(reopened["inputs"]["include"],"calm")
        self.assertEqual(len(transport.calls),1)

    def test_process_recovery_fails_closed_without_dispatch(self):
        inputs=validate_inputs("HOOK",{"source":1,"count":5,"include":"calm","avoid":"hype"})
        pack=compact_evidence_pack(self.project,self.findings,"HOOK",inputs)
        row,created=self.repo.begin_downstream_generation(self.project,"HOOK",inputs,pack,
            prompt=PROMPTS["HOOK"],schema=SCHEMAS["HOOK"],expected_version=1)
        self.assertTrue(created);self.assertEqual(self.repo.recover_downstream_generations(),1)
        reopened=self.repo.downstream_generation(row["id"],self.user["workspace_id"])
        self.assertEqual(reopened["status"],"FAILED")
        self.assertEqual(reopened["error_code"],"RECOVERED_INCOMPLETE")


if __name__ == "__main__":
    unittest.main()
