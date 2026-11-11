"""Classification ID contract for new runs (2026-09-16, after prj_9fe97b17dd2f45f1a387).

A complete YouTube comment-analysis response returned `UgzclD4UUxp7wSEEEl4AaABAg` for the supplied
`UgzclD4UUxp7wWSEEEl4AaABAg`. New runs send each classification request a schema whose `item_id` is an enum of exactly
that request's IDs (strict structured output), and the unchanged exact-once validator still requires every expected ID
once, with no duplicates, missing or foreign IDs. Offline: real builders, codec and validator with fake transports. This
does not show how the live model or provider will behave.
"""
import hashlib
import json
import sqlite3
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from audience_intelligence.app import live_integration as LI, private_product as PP
from audience_intelligence.app.live_safety import MODEL, PROFILE, SafetyError
from audience_intelligence.production.models import CommentRecord, ResearchRequest, TopicInterpretation, VideoMetadata
from audience_intelligence.production.provider_common import StructuredProductionProvider, StructuredResponse
from audience_intelligence.production.provider_contract import (
    CLASSIFICATION_ITEM_ID_CONTRACT, COMMENT_ITEM, SOURCE_ITEM, StructuredOutputError, validate_rows_exactly_once, wrapper_schema,
)
from audience_intelligence.production.provider_http import OpenAIResponsesTransport
from audience_intelligence.qualification import VERSION_V7, item_schema
from audience_intelligence.x_diagnostic.classifier import XEvidenceClassifier, X_CLASSIFICATION_ITEM
from audience_intelligence.x_diagnostic.models import EvidenceUnit, XPost

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = json.loads((ROOT / "artifacts/live_validation/founder_company_market_20260913/journey.active.approved.json").read_text())
NEW = PP.profile(TEMPLATE, Path("/tmp/full_product_test/founder.sqlite3"), {"id": "u", "workspace_id": "w"}, 500, Decimal("100"))
OBSERVED_SUPPLIED, OBSERVED_RETURNED = "UgzclD4UUxp7wWSEEEl4AaABAg", "UgzclD4UUxp7wSEEEl4AaABAg"
IDS = [OBSERVED_SUPPLIED, "UgwDuI7Yrndj4N9m4SJ4AaABAg", "Ugx9dZ-0PRrcQlF8F3F4AaABAg", "UgyZ_tI_cp26J5GYi-V4AaABAg"]
REQ = ResearchRequest("Why is losing weight so hard?", "Not country-specific", 250, "PHASE2C_LIVE", "Amura Health", "")
INTERP = TopicInterpretation("PROCEED", "Why losing weight is hard")


class Provider(StructuredProductionProvider):
    provider_name = "openai"
    qualified_depth = True
    qualification_version = VERSION_V7

    def __init__(self, rows=None, enum=True):
        super().__init__(MODEL, SimpleNamespace(request=self._respond), operating_profile=PROFILE, maximum_retries=0)
        self.classification_item_id_enum, self.rows, self.requests = enum, rows, []

    def _respond(self, request):
        self.requests.append(request)
        return StructuredResponse(rows=self.rows(request) if callable(self.rows) else self.rows, returned_model=MODEL)


def comments(ids=IDS):
    return [CommentRecord(i, f"I tried for months to lose weight and it kept stalling ({i})", "video1", "ch", "Channel", "Title",
                          "https://www.youtube.com/watch?v=video1") for i in ids]


def qualification(text):
    return dict(topic_match="MATCH", lived_experience="CONCRETE", promotion="NONE", experience_basis="SPEAKER_EXPERIENCE",
                experience_quote=text, relationship_quote="", experience_type="STRUGGLE", experience_source="STATED_IN_TEXT")


def comment_row(item_id, text="x"):
    return dict(item_id=item_id, relevance="PRIMARY", evidence_basis="DIRECT", richness="MEDIUM", language="English",
                reason_short="lived struggle", qualification=qualification(text))


def schema_ids(request):
    return request.schema["properties"]["classifications"]["items"]["properties"]["item_id"].get("enum")


class RequestContract(unittest.TestCase):
    def test_new_runs_select_the_contract_and_historical_runs_do_not(self):
        self.assertEqual(NEW["classification_contract"], {"version": CLASSIFICATION_ITEM_ID_CONTRACT})
        self.assertTrue(LI.classification_item_ids_enabled(NEW))
        self.assertFalse(LI.classification_item_ids_enabled({k: v for k, v in NEW.items() if k != "classification_contract"}))
        with self.assertRaises(SafetyError):
            LI.classification_item_ids_enabled({"classification_contract": {"version": "unknown"}})

    def test_each_youtube_batch_allows_exactly_its_own_long_ids(self):
        provider = Provider()
        first, second = provider.build_comment_request(REQ, INTERP, comments(IDS[:2])), provider.build_comment_request(REQ, INTERP, comments(IDS[2:]))
        self.assertEqual((schema_ids(first), schema_ids(second)), (IDS[:2], IDS[2:]))
        self.assertIn(OBSERVED_SUPPLIED, schema_ids(first))
        videos = [VideoMetadata(v, "ch", "t", "d", "c", 1, 1, 60, "2026-01-01", f"https://www.youtube.com/watch?v={v}") for v in ("A6HC1Y-tWj4", "yRp2OOhxY6c")]
        self.assertEqual(schema_ids(provider.build_source_request(REQ, INTERP, videos)), ["A6HC1Y-tWj4", "yRp2OOhxY6c"])
        payload = OpenAIResponsesTransport("offline-codec-only").build_payload(first)
        self.assertIs(payload["text"]["format"]["strict"], True)
        self.assertEqual(payload["text"]["format"]["schema"]["properties"]["classifications"]["items"]["properties"]["item_id"]["enum"], IDS[:2])

    def test_each_x_batch_allows_exactly_its_own_ids(self):
        units = [EvidenceUnit(f"X-{i:020x}", XPost(str(900 + i), f"I kept regaining weight {i}", "2026-07-01T00:00:00Z", str(900 + i))) for i in range(3)]
        classifier = XEvidenceClassifier(SimpleNamespace(), provider="openai", model=MODEL, operating_profile=PROFILE, batch_size=8, maximum_retries=0,
                                         request_timeout_seconds=30, spend_ceiling_usd=100.0, qualification_context={"c": 1},
                                         qualification_version=VERSION_V7, item_id_enum=True)
        self.assertEqual(schema_ids(classifier.build_request(units, topic="t", market="m")), [u.evidence_id for u in units])
        legacy = XEvidenceClassifier(SimpleNamespace(), provider="openai", model=MODEL, operating_profile=PROFILE, batch_size=8, maximum_retries=0,
                                     request_timeout_seconds=30, spend_ceiling_usd=100.0, qualification_context={"c": 1}, qualification_version=VERSION_V7)
        self.assertIsNone(schema_ids(legacy.build_request(units, topic="t", market="m")))

    def test_historical_schemas_are_byte_identical(self):
        for schema, n in ((COMMENT_ITEM, 7), (SOURCE_ITEM, 12), (item_schema(X_CLASSIFICATION_ITEM, True, VERSION_V7), 8)):
            expected = {"type": "object", "properties": {"classifications": {"type": "array", "items": dict(schema), "minItems": n, "maxItems": n}},
                        "required": ["classifications"], "additionalProperties": False}
            self.assertEqual(json.dumps(wrapper_schema(schema, count=n), sort_keys=True), json.dumps(expected, sort_keys=True))
        legacy = Provider(enum=False).build_comment_request(REQ, INTERP, comments())
        self.assertIsNone(schema_ids(legacy))

    def test_request_size_checks_include_the_enum(self):
        estimate = LI.GuardedSol(SimpleNamespace(config=NEW), "prj_t", "youtube").estimate_input_tokens
        with_enum = estimate(Provider().build_comment_request(REQ, INTERP, comments()))
        without = estimate(Provider(enum=False).build_comment_request(REQ, INTERP, comments()))
        self.assertGreater(with_enum - without, sum(len(i) for i in IDS))
        ceiling = LI.GuardedSol._input_ceiling(NEW, "comment_analysis")
        eight = [f"Ugz{hashlib.sha256(str(i).encode()).hexdigest()[:23]}" for i in range(8)]
        self.assertLess(estimate(Provider().build_comment_request(REQ, INTERP, comments(eight))), ceiling)
        measured = []
        batches = LI.pack_youtube_comment_batches(comments(eight), Provider(), SimpleNamespace(estimate_input_tokens=lambda r: measured.append(schema_ids(r)) or estimate(r)),
                                                  research_request=REQ, interpretation=INTERP, context=None, maximum_input_tokens=ceiling, maximum_items=8)
        self.assertEqual([len(b) for b in batches], [8])
        self.assertTrue(measured and all(ids for ids in measured), "the packer measures the schema that is sent")


class ResponseValidation(unittest.TestCase):
    def call(self, rows):
        provider = Provider(rows=rows)
        return provider.analyze_comments(REQ, INTERP, comments())

    def test_valid_response_passes(self):
        result = self.call([comment_row(i) for i in IDS])
        self.assertEqual([r.comment_id for r in result], IDS)

    def test_observed_mistyped_missing_duplicate_and_foreign_ids_are_rejected(self):
        cases = {
            "mistyped": [comment_row(OBSERVED_RETURNED)] + [comment_row(i) for i in IDS[1:]],
            "missing": [comment_row(i) for i in IDS[:-1]],
            "duplicate": [comment_row(IDS[0])] + [comment_row(i) for i in IDS[:-1]],
            "foreign": [comment_row("Ugforeign000000000000000000")] + [comment_row(i) for i in IDS[1:]],
        }
        for name, rows in cases.items():
            with self.subTest(name):
                with self.assertRaises(StructuredOutputError):
                    self.call(rows)

    def test_enum_alone_is_not_trusted_for_completeness(self):
        schema = wrapper_schema(COMMENT_ITEM, count=4, item_ids=IDS)["properties"]["classifications"]["items"]
        with self.assertRaises(StructuredOutputError):  # all IDs allowed by the enum, but one is repeated and one is absent
            validate_rows_exactly_once([comment_row(IDS[0]), comment_row(IDS[0]), comment_row(IDS[1]), comment_row(IDS[2])], IDS, schema)
        with self.assertRaises(StructuredOutputError):
            wrapper_schema(COMMENT_ITEM, count=2, item_ids=[IDS[0], IDS[0]])

    def test_saved_rejected_response_is_still_rejected_unmodified(self):
        sidecar = ROOT / "var/live_validation/phase2c_20260908/runs/prj_9fe97b17dd2f45f1a387/accounting-v1.shadow.sqlite3"
        if not sidecar.exists():
            self.skipTest("run D sidecar not present")
        with sqlite3.connect(sidecar.as_uri() + "?mode=ro", uri=True) as c:
            raw = json.loads(c.execute("SELECT raw FROM counted_responses WHERE key LIKE 'gen:comment_analysis:96c39992%'").fetchone()[0])
        text = next(part["text"] for item in raw["output"] if item.get("type") == "message" for part in item["content"] if part.get("type") == "output_text")
        rows = json.loads(text)["classifications"]
        returned = [row["item_id"] for row in rows]
        self.assertIn(OBSERVED_RETURNED, returned)
        supplied = [OBSERVED_SUPPLIED if i == OBSERVED_RETURNED else i for i in returned]
        request = Provider().build_comment_request(REQ, INTERP, comments(supplied))
        with self.assertRaisesRegex(StructuredOutputError, "enum"):
            validate_rows_exactly_once(rows, supplied, request.schema["properties"]["classifications"]["items"])


if __name__ == "__main__":
    unittest.main()
