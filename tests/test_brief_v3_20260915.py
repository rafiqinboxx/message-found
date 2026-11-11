"""Marketing Brief contract v3 (2026-09-15): schema, validator and renderer agree; older contracts still validate/render.
These tests establish contract compatibility only, not creative quality."""
import copy
import re
import unittest

from audience_intelligence.app import downstream as DS
from audience_intelligence.app.workspace_views import _project_page
from audience_intelligence.production.provider_contract import validate_schema

INPUTS = {"purpose": "Monthly leads are declining; plan a registration campaign.", "audience": "Marketing Team",
          "metrics": "40% more monthly registrations in 3 months.", "use_gap": True}
PACK = {"project_id": "prj_x", "brief_contract": DS.BRIEF_CONTRACT_VERSION,
        "findings": [{"finding_id": "fnd_1", "audience_phrases": ["I keep restarting after busy weeks."],
                      "evidence": [{"evidence_id": "X-1"}, {"evidence_id": "AI-2"}]}],
        "project": {"research_basis": {"conversation_count": 500, "finding_count": 1, "evidence_count": 2,
                                       "synthesis_record_count": 88}}}
ACTIONS = ["Script Example 1 around restarting after a busy week; test clarity with five target users.",
           "Build one landing page that repeats the concept promise; measure registration starts per visit.",
           "Record the current monthly registration baseline before launch."]


def brief():
    bodies = {2: INPUTS["purpose"] + " Prepared for the Marketing Team. The findings do not explain why leads fell; "
                 "a seasonal dip is only a hypothesis to check in your own data.",
              3: "500 screened, 88 in synthesis, 1 finding, 2 cited records.",
              4: "Adults restarting routines after busy weeks (inference).",
              8: "Concept: Start again this week. Example 1: a short video of a Monday restart. Example 2: a carousel of three small restart steps.",
              14: INPUTS["metrics"] + " Record the baseline first; review weekly.", 15: "Do these in order."}
    sections = [{"number": n, "title": t, "body": bodies.get(n, "Concrete point."),
                 "items": list(ACTIONS) if n == 15 else [],
                 "finding_ids": ["fnd_1"] if n in (1, 8) else [], "evidence_ids": ["X-1"] if n in (1, 8) else []}
                for n, t in enumerate(DS.BRIEF_TITLES_V3, 1)]
    return {"item_id": "live_marketing_brief", "sections": sections, "appendix_evidence_ids": ["X-1"]}


class BriefV3Contract(unittest.TestCase):
    def test_new_generations_use_v3_prompt_schema_and_pack(self):
        self.assertEqual(DS.PROMPTS["MARKETING_BRIEF"], DS.BRIEF_PROMPT)
        self.assertEqual(DS.BRIEF_CONTRACT_VERSION, "marketing-brief-v3-2026-09-15")
        self.assertNotIn("What people say, verbatim", DS.BRIEF_TITLES_V3)
        self.assertEqual(len(DS.BRIEF_TITLES_V3), 15)
        self.assertIn("items", DS.SCHEMAS["MARKETING_BRIEF"]["properties"]["classifications"]["items"]["properties"]["sections"]["items"]["properties"])
        for rule in ("ONE concrete campaign concept", '"Example 1:" and "Example 2:"', "landing page",
                     "unverified hypothesis", "Never invent business metrics", "Never promise results",
                     "measurement plan"):
            self.assertIn(rule, DS.BRIEF_PROMPT)
        self.assertNotIn("verbatim:", DS.BRIEF_PROMPT.lower())
        request = DS.build_request("MARKETING_BRIEF", INPUTS, PACK)
        self.assertEqual(request.items[0]["brand_inputs"]["brief_recipient"], "Marketing Team")

    def test_valid_v3_brief_passes_schema_and_validator(self):
        result = brief()
        validate_schema({"classifications": [result]}, DS.SCHEMAS["MARKETING_BRIEF"])
        self.assertEqual(DS.validate_output("MARKETING_BRIEF", result, INPUTS, PACK), (["fnd_1"], ["X-1"]))

    def test_v3_rejections(self):
        def broken(change):
            result = brief(); change(result["sections"]); return result
        cases = {
            "missing second example": lambda s: s[7].update(body="Concept only. Example 1: a video."),
            "items outside next actions": lambda s: s[4].update(items=["stray"]),
            "too few actions": lambda s: s[14].update(items=ACTIONS[:2]),
            "blank action": lambda s: s[14].update(items=ACTIONS[:2] + [" "]),
            "old verbatim section title": lambda s: s[5].update(title="What people say, verbatim"),
            "metrics not first": lambda s: s[13].update(body="Grow registrations."),
            "direction cites nothing": lambda s: s[7].update(finding_ids=[], evidence_ids=[]),
            "sixteen sections": lambda s: s.append(dict(s[-1], number=16)),
        }
        for label, change in cases.items():
            with self.subTest(label), self.assertRaises(Exception):
                DS.validate_output("MARKETING_BRIEF", broken(change), INPUTS, PACK)
        with self.assertRaises(Exception):  # a v2-shaped output cannot satisfy the v3 contract
            legacy = brief(); [row.pop("items") for row in legacy["sections"]]
            DS.validate_output("MARKETING_BRIEF", legacy, INPUTS, PACK)

    def test_derived_appendix_ignores_items_and_keeps_citations(self):
        result, change = DS.derive_brief_appendix(dict(brief(), appendix_evidence_ids=["X-1", "AI-2"]), PACK)
        self.assertEqual((result["appendix_evidence_ids"], change["dropped_uncited"]), (["X-1"], ["AI-2"]))

    def test_v2_output_still_validates_under_its_own_contract(self):
        pack = dict(PACK, brief_contract=DS.BRIEF_CONTRACT_VERSION_V2)
        sections = [{"number": n, "title": t, "body": "Concrete point.", "finding_ids": ["fnd_1"] if n in (6, 9) else [],
                     "evidence_ids": ["X-1"] if n == 6 else []} for n, t in enumerate(DS.BRIEF_TITLES, 1)]
        sections[1]["body"] = INPUTS["purpose"] + " For the Marketing Team."
        sections[2]["body"] = "500 screened, 88 in synthesis, 1 finding, 2 cited."
        sections[5]["body"] = "I keep restarting after busy weeks."
        sections[14]["body"] = INPUTS["metrics"]
        DS.validate_output("MARKETING_BRIEF", {"item_id": "live_marketing_brief", "sections": sections, "appendix_evidence_ids": ["X-1"]}, INPUTS, pack)


def detail(output, contract):
    return {"id": "prj_x", "topic": "Returning to routines", "company_name": "Co", "target_market": "Not country-specific",
            "status": "COMPLETED", "execution_mode": "LIVE_VALIDATION", "conversations_analyzed": 500, "requested_depth": 500,
            "useful_experiences": 88, "findings": [{"id": "fnd_1", "ordinal": 1, "title": "F", "summary": "S", "evidence": []}],
            "evidence": [], "outputs": {}, "downstream_outputs": {"LANGUAGE_GAP": [], "HOOK": [], "MARKETING_BRIEF": [
                {"id": "dsg_1", "status": "SUCCEEDED", "version": 3, "output": output, "inputs": INPUTS,
                 "evidence_pack": {"brief_contract": contract} if contract else {}, "completed_at": "2026-09-15T00:00:00Z"}]}}


class BriefRendering(unittest.TestCase):
    def test_v3_renders_numbered_actions_and_no_quote_section(self):
        page = _project_page(detail(brief(), DS.BRIEF_CONTRACT_VERSION), "csrf", section="marketing-brief")
        self.assertEqual(len(re.findall(r'class="bsec"', page)), 15)
        self.assertIn('id="b-15"', page); self.assertNotIn('id="b-16"', page)
        lists = re.findall(r'<ol class="brief-actions">(.*?)</ol>', page)
        self.assertEqual(len(lists), 1)
        self.assertEqual(re.findall(r"<li>(.*?)</li>", lists[0]), [a.replace("'", "&#x27;") for a in ACTIONS])
        self.assertNotIn("What people say, verbatim", page); self.assertNotIn("brief-quotes", page)
        self.assertIn('class="support-refs"', page)  # finding references remain on sections that cite them
        self.assertIn("approved-v22-progress-target-reached", page)

    def test_v2_and_v1_outputs_keep_their_rendering(self):
        sections = [{"number": n, "title": t, "body": "I keep restarting after busy weeks." if n == 6 else "Point.",
                     "finding_ids": [], "evidence_ids": []} for n, t in enumerate(DS.BRIEF_TITLES, 1)]
        output = {"item_id": "live_marketing_brief", "sections": sections, "appendix_evidence_ids": []}
        for contract in (DS.BRIEF_CONTRACT_VERSION_V2, None):
            page = _project_page(detail(copy.deepcopy(output), contract), "csrf", section="marketing-brief")
            self.assertIn("What people say, verbatim", page)
            self.assertIn("<blockquote>I keep restarting after busy weeks.</blockquote>", page)
            self.assertEqual(len(re.findall(r'class="bsec"', page)), 16)
            self.assertNotIn("brief-actions", page.split("<script>")[0].split("</head>")[1])


if __name__ == "__main__":
    unittest.main()
