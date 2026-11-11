"""Hooks writing contract (v3 introduced, v4 current): mechanical checks only; fake outputs do not verify writing quality."""
import json, unittest
from audience_intelligence.app.downstream import validate_output, build_request, HOOKS_PROMPT, HOOKS_PROMPT_VERSION

HEALTH_PACK = {"findings": [{"finding_id": "fnd_h", "evidence": [
    {"evidence_id": "X-1", "excerpt": "I dropped to 1,200 calories. Lost weight fast. Felt awful."},
    {"evidence_id": "X-2", "excerpt": "I'm down 40 lbs but eating less is making my hair fall out"}]}]}
INVOICE_PACK = {"findings": [{"finding_id": "fnd_inv", "title": "Freelancers wait months for invoices", "evidence": [
    {"evidence_id": "Y-1", "excerpt": "Sent the invoice in March and I am still chasing the client every week."},
    {"evidence_id": "Y-2", "excerpt": "Half my month goes on reminding people to pay me."}]}]}


def hooks(texts, fid, eid):
    return [{"text": t, "why": "Reflects the supplied experience described in this selected finding.", "finding_id": fid, "evidence_ids": [eid]} for t in texts]


class HooksV3(unittest.TestCase):
    def result(self, texts, mode, phrase, fid="fnd_h", eid="X-1"):
        return {"item_id": "live_hooks", "include_mode": mode, "required_phrase": phrase, "hooks": hooks(texts, fid, eid)}

    def test_required_cta_in_every_hook_and_repetition_is_not_duplication(self):
        inputs = {"source": 4, "count": 5, "include": "register now", "avoid": "", "previous_hooks": []}
        texts = ["Losing weight but still feeling awful? Register now.", "Eating less and losing hair? Register now.",
                 "Scale dropping but energy gone? Register now.", "Tired of diets that end in bingeing? Register now.",
                 "Register now if quick loss left you drained."]
        validate_output("HOOK", self.result(texts, "REQUIRED_IN_EVERY_HOOK", "register now"), inputs, HEALTH_PACK)
        missing = texts[:4] + ["Quick loss left you drained?"]
        with self.assertRaisesRegex(Exception, "required hook phrase missing or reworded"):
            validate_output("HOOK", self.result(missing, "REQUIRED_IN_EVERY_HOOK", "register now"), inputs, HEALTH_PACK)
        with self.assertRaisesRegex(Exception, "not taken from include"):
            validate_output("HOOK", self.result(texts, "REQUIRED_IN_EVERY_HOOK", "sign up today"), inputs, HEALTH_PACK)

    def test_cta_wording_must_be_exact_not_padded(self):
        inputs = {"source": 4, "count": 5, "include": "Register now", "avoid": "", "previous_hooks": []}
        base = ["Losing weight but still feeling awful?", "Eating less but not losing weight?", "Tired of starting another diet?",
                "Lost a little weight, then nothing?", "Scared to eat your favourite food?"]
        validate_output("HOOK", self.result([b + " Register now." for b in base], "REQUIRED_IN_EVERY_HOOK", "Register now"), inputs, HEALTH_PACK)
        validate_output("HOOK", self.result([b + " register now" for b in base], "REQUIRED_IN_EVERY_HOOK", "Register now"), inputs, HEALTH_PACK)
        for padding in ("You can register now.", "Just register now.", "Why not register now?"):
            with self.assertRaisesRegex(Exception, "missing or reworded"):
                validate_output("HOOK", self.result([b + " " + padding for b in base], "REQUIRED_IN_EVERY_HOOK", "Register now"), inputs, HEALTH_PACK)

    def test_no_include_means_no_invented_cta_requirement(self):
        inputs = {"source": 4, "count": 5, "include": "", "avoid": "", "previous_hooks": []}
        texts = ["Losing weight but still feeling awful?", "Eating less and losing hair?", "Scale dropping but energy gone?",
                 "Tired of diets that end in bingeing?", "Did quick loss leave you drained?"]
        validate_output("HOOK", self.result(texts, "NONE", ""), inputs, HEALTH_PACK)
        with self.assertRaisesRegex(Exception, "invented a requirement"):
            validate_output("HOOK", self.result([t + " Join today." for t in texts], "REQUIRED_IN_EVERY_HOOK", "join today"), inputs, HEALTH_PACK)

    def test_citations_count_quotes_and_openings(self):
        inputs = {"source": 4, "count": 5, "include": "", "avoid": "", "previous_hooks": []}
        texts = ["Tired of counting every calorie?", "Tired of feeling awful after dieting?", "Losing weight but losing energy too?",
                 "Does eating less leave you drained?", "Is your hair paying for the weight loss?"]
        result = self.result(texts, "NONE", "")
        validate_output("HOOK", result, inputs, HEALTH_PACK)  # an opening may repeat once ("Tired of")
        # Repeated openings are prompt guidance now, not a whole-batch rejection.
        validate_output("HOOK", self.result(["Tired of " + w + " again?" for w in ("dieting", "counting", "regaining", "restarting", "feeling awful")], "NONE", ""), inputs, HEALTH_PACK)
        with self.assertRaisesRegex(Exception, "duplicate"):
            validate_output("HOOK", self.result(texts[:4] + [texts[0]], "NONE", ""), inputs, HEALTH_PACK)
        with self.assertRaisesRegex(Exception, "count mismatch"):
            validate_output("HOOK", self.result(texts[:4], "NONE", ""), inputs, HEALTH_PACK)
        bad = json.loads(json.dumps(result)); bad["hooks"][0]["evidence_ids"] = ["X-1", "X-2", "X-3", "X-4"]
        with self.assertRaises(Exception):
            validate_output("HOOK", bad, inputs, HEALTH_PACK)
        with self.assertRaisesRegex(Exception, "copies an audience quotation"):
            validate_output("HOOK", self.result(texts[:4] + ["Lost weight fast. Felt awful."], "NONE", ""), inputs, HEALTH_PACK)

    def test_non_health_topic_is_not_steered_by_style_references(self):
        inputs = {"source": 1, "count": 5, "include": "Book a free call", "avoid": "", "previous_hooks": []}
        texts = ["Still chasing a client for March's invoice? Book a free call.", "Spending half your month on payment reminders? Book a free call.",
                 "Tired of asking to be paid? Book a free call.", "Did the work, still waiting for the money? Book a free call.",
                 "Book a free call if late payments run your week."]
        validate_output("HOOK", self.result(texts, "REQUIRED_IN_EVERY_HOOK", "book a free call", "fnd_inv", "Y-1"), inputs, INVOICE_PACK)
        item = build_request("HOOK", inputs, INVOICE_PACK).items[0]
        self.assertNotIn("weight", json.dumps(item).casefold())  # style references live only in instructions
        self.assertIn("never a topic, fact, template or list to copy", HOOKS_PROMPT)
        self.assertIn("the product serves any industry", HOOKS_PROMPT)
        self.assertEqual(HOOKS_PROMPT_VERSION, "hooks-v5-2026-09-15")
        self.assertNotIn("—", HOOKS_PROMPT)


if __name__ == "__main__":
    unittest.main()
