"""X partial field-hydration warning (run E prj_45ba305408ba4cf4b9da, 2026-09-16).

X answered a full-archive search page with ten posts plus `errors: [Field Hydration Error, field referenced_tweets]`.
`GuardedX.validate` rejected any `errors`, the attempt was held AMBIGUOUS, X failed and the hold refused every later
YouTube generation, so nothing was screened. Only that documented warning, for the relationship field, on a page that still
returned posts, is now tolerated; every other error still stops the request. The owner-path reproduction is
`artifacts/live_validation/run_e_prj_45ba_20260916/reproduce_x_field_hydration.py`. Offline only.
"""
import copy
import json
import sqlite3
import unittest
from pathlib import Path

from audience_intelligence.app.live_integration import GuardedX, X_FIELD_HYDRATION_FAILURE
from audience_intelligence.app.live_safety import SafetyError
from audience_intelligence.x_diagnostic.transport import _normalize_post

ROOT = Path(__file__).resolve().parents[1]
SIDECAR = ROOT / "var/live_validation/phase2c_20260908/runs/prj_45ba305408ba4cf4b9da/accounting-v1.shadow.sqlite3"
WARNING = {"detail": "The 'referenced_tweets' field could not be fully resolved for this request and may be missing or incomplete on returned posts. Retrying the request may resolve the data.",
           "field": "referenced_tweets", "resource_type": "post", "section": "data", "title": "Field Hydration Error", "type": X_FIELD_HYDRATION_FAILURE}
POSTS = [{"id": "1", "text": "I kept regaining the weight", "conversation_id": "0", "referenced_tweets": [{"id": "0", "type": "replied_to"}]},
         {"id": "2", "text": "Plateau again after three months", "conversation_id": "0"}]


def page(errors, data=POSTS):
    return {"data": copy.deepcopy(data), "errors": copy.deepcopy(errors), "meta": {"result_count": len(data)}}


class FieldHydrationWarning(unittest.TestCase):
    def test_saved_run_e_response_is_tolerated_unmodified(self):
        if not SIDECAR.exists():
            self.skipTest("run E sidecar not present")
        with sqlite3.connect(SIDECAR.as_uri() + "?mode=ro", uri=True) as c:
            raw = json.loads(c.execute("SELECT raw FROM counted_responses WHERE key LIKE 'resource:x:6cae69d8%'").fetchone()[0])
            state = c.execute("SELECT state FROM shadow_attempts WHERE key LIKE 'resource:x:6cae69d8%'").fetchone()[0]
        self.assertEqual(state, "AMBIGUOUS")                      # preserved hold, only read here
        self.assertEqual([e["type"] for e in raw["errors"]], [X_FIELD_HYDRATION_FAILURE])
        self.assertTrue(GuardedX._field_hydration_warnings_only(raw))
        posts = [_normalize_post(item) for item in raw["data"]]
        self.assertEqual(len(posts), 10)
        self.assertEqual(sum(not p.references for p in posts), 1)  # the post whose field was not hydrated keeps no references

    def test_only_the_documented_relationship_warning_on_a_page_with_posts_is_tolerated(self):
        self.assertTrue(GuardedX._field_hydration_warnings_only(page([WARNING])))
        self.assertTrue(GuardedX._field_hydration_warnings_only(page([WARNING, dict(WARNING)])))
        rejected = {
            "other problem type": [dict(WARNING, type="https://api.x.com/2/problems/resource-not-found")],
            "text not hydrated": [dict(WARNING, field="text")],
            "author not hydrated": [dict(WARNING, field="author_id")],
            "created_at not hydrated": [dict(WARNING, field="created_at")],
            "includes section": [dict(WARNING, section="includes")],
            "user resource": [dict(WARNING, resource_type="user")],
            "mixed with another error": [WARNING, {"title": "Authorization Error", "type": "https://api.x.com/2/problems/not-authorized-for-resource"}],
            "not a list": WARNING,
            "not an object": ["Field Hydration Error"],
        }
        for name, errors in rejected.items():
            with self.subTest(name):
                self.assertFalse(GuardedX._field_hydration_warnings_only(page(errors)))
        with self.subTest("no posts returned"):
            self.assertFalse(GuardedX._field_hydration_warnings_only(page([WARNING], data=[])))
        with self.subTest("usage error"):
            self.assertFalse(GuardedX._field_hydration_warnings_only({"errors": [WARNING], "title": "UsageCapExceeded"}))

    def test_partial_lookup_keeps_warning_and_still_rejects_unsafe_errors(self):
        raw = page([WARNING])
        self.assertIs(GuardedX._sanitize_partial_lookup(raw, {"ids": "1,2"}), raw)
        with self.assertRaises(SafetyError):
            GuardedX._sanitize_partial_lookup(page([dict(WARNING, field="text")]), {"ids": "1,2"})


if __name__ == "__main__":
    unittest.main()
