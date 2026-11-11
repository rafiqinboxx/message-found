from __future__ import annotations

from email.message import Message
import io
import json
from pathlib import Path
import socket
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from audience_intelligence.benchmark.fixtures import FixtureStructuredTransport
from audience_intelligence.benchmark.config import ArmConfig
from audience_intelligence.benchmark.providers import build_live_arm
from audience_intelligence.production.config import ProductionConfig
from audience_intelligence.production.fixtures import load_fixture
from audience_intelligence.production.models import (
    CommentRecord, ResearchRequest, TopicInterpretation, VideoMetadata,
)
from audience_intelligence.production.provider_anthropic import AnthropicProductionProvider
from audience_intelligence.production.provider_common import (
    ProviderBoundaryError, ProviderSpendLimitError, StructuredRequest, StructuredResponse,
)
from audience_intelligence.production.provider_contract import (
    COMMENT_INSTRUCTIONS, COMMENT_ITEM, CONTRACT_BY_STAGE, PLAN_ITEM, SOURCE_ITEM,
    TOPIC_ITEM, StructuredOutputError, validate_schema, wrapper_schema,
)
from audience_intelligence.production.provider_gemini import GeminiProductionProvider
from audience_intelligence.production.provider_http import (
    AnthropicMessagesTransport, GeminiGenerateContentTransport,
    OpenAIResponsesTransport, XAIResponsesTransport, _anthropic_schema_transform,
)
from audience_intelligence.production.provider_openai import OpenAIProductionProvider
from audience_intelligence.production.provider_xai import XAIProductionProvider


ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_FIXTURE = ROOT / "tests/fixtures/production_funnel.json"
MODELS = {
    "openai": "gpt-5.6-terra",
    "google_gemini": "gemini-3.6-flash",
    "anthropic": "claude-sonnet-5",
    "xai": "grok-4.6",
}
PROFILES = {
    "openai": {"profile_id": "fixture_openai", "parameters": {"reasoning_effort": "fixture_none"}},
    "google_gemini": {"profile_id": "fixture_gemini", "parameters": {"thinking_config": {"fixture": True}}},
    "anthropic": {"profile_id": "fixture_anthropic", "parameters": {"thinking": {"type": "adaptive"}, "effort": "fixture_medium"}},
    "xai": {"profile_id": "fixture_xai", "parameters": {"reasoning_effort": "fixture_explicit"}},
}
CLASSES = {
    "openai": OpenAIProductionProvider,
    "google_gemini": GeminiProductionProvider,
    "anthropic": AnthropicProductionProvider,
    "xai": XAIProductionProvider,
}


class ProductionProviderAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.temporary.name)
        self.payload = load_fixture(PRODUCTION_FIXTURE)
        self.socket_connect = patch.object(
            socket.socket, "connect", side_effect=AssertionError("network forbidden in adapter tests")
        )
        self.create_connection = patch.object(
            socket, "create_connection", side_effect=AssertionError("network forbidden in adapter tests")
        )
        self.socket_connect.start()
        self.create_connection.start()
        self.model_retry_sleep = patch(
            "audience_intelligence.production.provider_common.time.sleep",
            return_value=None,
        )
        self.model_retry_sleep.start()

    def tearDown(self) -> None:
        self.model_retry_sleep.stop()
        self.create_connection.stop()
        self.socket_connect.stop()
        self.temporary.cleanup()

    def test_all_four_adapters_execute_every_shared_production_contract(self) -> None:
        request = ResearchRequest(
            "Fixture household appliance ownership", "Fixture Market", 10,
            company_name="Fixture Appliance Company",
            sector_context="Household appliances",
        )
        video = VideoMetadata.from_mapping(self.payload["videos"][0])
        comment_row = self.payload["comment_pages"][video.video_id][0][0]
        comment = CommentRecord.from_mapping({
            **comment_row,
            "video_id": video.video_id,
            "channel_id": video.channel_id,
            "channel_name": video.channel_name,
            "video_title": video.title,
            "source_url": video.source_url,
        })
        for provider_id in MODELS:
            with self.subTest(provider=provider_id):
                provider, transport = self.provider(provider_id)
                provider.configure_spend_limit("TEST", 5.0)
                interpretation = provider.interpret_topic(request)
                families = provider.plan_searches(request, interpretation, 2)
                sources = provider.assess_sources(request, interpretation, [video])
                comments = provider.analyze_comments(request, interpretation, [comment])
                self.assertEqual(provider.provider_name, provider_id)
                self.assertEqual(provider.model_name, MODELS[provider_id])
                self.assertEqual(len(families), 2)
                self.assertEqual([row.video_id for row in sources], [video.video_id])
                self.assertEqual([row.comment_id for row in comments], [comment.comment_id])
                self.assertEqual(
                    [row.instructions for row in transport.requests],
                    [CONTRACT_BY_STAGE[row.stage][0] for row in transport.requests],
                )
                self.assertTrue(all(
                    item["company_name"] == "Fixture Appliance Company"
                    and item["sector_context"] == "Household appliances"
                    for structured_request in transport.requests
                    for item in structured_request.items
                ))
                telemetry = provider.telemetry()
                self.assertEqual(len(telemetry), 4)
                self.assertTrue(all(row["api_call_count"] == 1 for row in telemetry))
                self.assertTrue(all(row["wall_clock_seconds"] > 0 for row in telemetry))
                self.assertTrue(all(row["estimated_cost_usd"] == 0.002 for row in telemetry))
                self.assertEqual(
                    {row["operating_profile"]["profile_id"] for row in telemetry},
                    {PROFILES[provider_id]["profile_id"]},
                )

    def test_structured_item_integrity_and_malformed_output_fail_safely_for_every_adapter(self) -> None:
        interpretation = TopicInterpretation("PROCEED", "fixture")
        request = ResearchRequest("fixture", "fixture", 1)
        comment = CommentRecord("c1", "I am exhausted.", "v1", "ch1", "Channel", "Topic", "url")
        bad_rows = [
            [{"item_id": "wrong", "relevance": "PRIMARY", "evidence_basis": "DIRECT", "richness": "LOW", "language": "English", "reason_short": "x"}],
            [{"item_id": "c1", "relevance": "INVALID", "evidence_basis": "DIRECT", "richness": "LOW", "language": "English", "reason_short": "x"}],
            [{"item_id": "c1", "relevance": "PRIMARY", "evidence_basis": "DIRECT", "richness": "LOW", "language": "English", "reason_short": "x"},
             {"item_id": "c1", "relevance": "PRIMARY", "evidence_basis": "DIRECT", "richness": "LOW", "language": "English", "reason_short": "x"}],
        ]
        for provider_id in MODELS:
            for index, rows in enumerate(bad_rows):
                with self.subTest(provider=provider_id, malformed_case=index):
                    transport = StaticTransport(StructuredResponse(rows, MODELS[provider_id]))
                    provider = self.provider(provider_id, transport=transport)[0]
                    provider.configure_spend_limit("TEST", 5.0)
                    with self.assertRaises(StructuredOutputError):
                        provider.analyze_comments(request, interpretation, [comment])
                    self.assertEqual(provider.telemetry()[-1]["malformed_responses"], 1)
                    self.assertEqual(len(transport.requests), 3)

    def test_structured_output_retry_accepts_only_a_later_exact_response(self) -> None:
        request = ResearchRequest("fixture", "fixture", 1)
        interpretation = TopicInterpretation("PROCEED", "fixture")
        comment = CommentRecord("opaque-A7x9", "I am exhausted.", "v1", "ch1", "Channel", "Topic", "url")
        malformed = StructuredResponse(
            rows=[{
                "item_id": "opaque-A7x8", "relevance": "PRIMARY",
                "evidence_basis": "DIRECT", "richness": "LOW",
                "language": "English", "reason_short": "wrong opaque ID",
            }],
            returned_model=MODELS["openai"], api_call_count=1,
            input_tokens=20, output_tokens=10, estimated_cost_usd=0.01,
        )
        valid = StructuredResponse(
            rows=[{
                "item_id": "opaque-A7x9", "relevance": "PRIMARY",
                "evidence_basis": "DIRECT", "richness": "LOW",
                "language": "English", "reason_short": "exact opaque ID",
            }],
            returned_model=MODELS["openai"], api_call_count=1,
            input_tokens=20, output_tokens=10, estimated_cost_usd=0.02,
        )
        transport = SequenceTransport([malformed, valid])
        provider = self.provider("openai", transport=transport)[0]
        provider.configure_spend_limit("TEST", 5.0)

        rows = provider.analyze_comments(request, interpretation, [comment])

        self.assertEqual([row.comment_id for row in rows], ["opaque-A7x9"])
        self.assertEqual(len(transport.requests), 2)
        telemetry = provider.telemetry()
        self.assertEqual(len(telemetry), 2)
        self.assertTrue(telemetry[0]["failed"])
        self.assertEqual(telemetry[0]["malformed_responses"], 1)
        self.assertEqual(telemetry[0]["model_response_retries"], 1)
        self.assertEqual(telemetry[0]["retries"], 1)
        self.assertFalse(telemetry[1]["failed"])
        self.assertAlmostEqual(provider.estimated_spend_usd(), 0.03)

    def test_structured_output_retry_exhaustion_is_terminal_and_fully_metered(self) -> None:
        request = ResearchRequest("fixture", "fixture", 1)
        interpretation = TopicInterpretation("PROCEED", "fixture")
        comment = CommentRecord("opaque-Z9", "I feel trapped.", "v1", "ch1", "Channel", "Topic", "url")
        malformed = lambda suffix: StructuredResponse(
            rows=[{
                "item_id": "opaque-" + suffix, "relevance": "PRIMARY",
                "evidence_basis": "DIRECT", "richness": "LOW",
                "language": "English", "reason_short": "wrong opaque ID",
            }],
            returned_model=MODELS["openai"], api_call_count=1,
            input_tokens=10, output_tokens=5, estimated_cost_usd=0.01,
        )
        transport = SequenceTransport([malformed("Z8"), malformed("Z7"), malformed("Z6")])
        provider = self.provider("openai", transport=transport)[0]
        provider.configure_spend_limit("TEST", 5.0)

        with self.assertRaises(StructuredOutputError):
            provider.analyze_comments(request, interpretation, [comment])

        telemetry = provider.telemetry()
        self.assertEqual(len(transport.requests), 3)
        self.assertEqual(len(telemetry), 3)
        self.assertTrue(all(row["failed"] for row in telemetry))
        self.assertEqual(sum(row["malformed_responses"] for row in telemetry), 3)
        self.assertEqual(sum(row["api_call_count"] for row in telemetry), 3)
        self.assertEqual(sum(row["model_response_retries"] for row in telemetry), 2)
        self.assertAlmostEqual(provider.estimated_spend_usd(), 0.03)

    def test_model_identity_retry_cost_and_spend_ceiling_are_provider_neutral(self) -> None:
        request = ResearchRequest("fixture", "fixture", 1)
        for provider_id in MODELS:
            with self.subTest(provider=provider_id, check="identity"):
                response = StructuredResponse(
                    rows=[{"item_id": "topic", "status": "PROCEED", "interpreted_topic": "x", "ambiguity_reason": "", "clarification_question": ""}],
                    returned_model="wrong-model", api_call_count=3, retries=2,
                    retry_backoff_seconds=3.0, estimated_cost_usd=0.01,
                )
                provider = self.provider(provider_id, transport=StaticTransport(response))[0]
                provider.configure_spend_limit("TEST", 5.0)
                with self.assertRaises(ProviderBoundaryError):
                    provider.interpret_topic(request)
                row = provider.telemetry()[-1]
                self.assertEqual((row["api_call_count"], row["retries"]), (3, 2))
                self.assertEqual(row["retry_backoff_seconds"], 3.0)

            with self.subTest(provider=provider_id, check="spend"):
                provider, transport = self.provider(provider_id, cost_per_call=0.1)
                provider.configure_spend_limit("TEST", 0.15)
                provider.interpret_topic(request)
                provider.plan_searches(request, TopicInterpretation("PROCEED", "x"), 2)
                with self.assertRaises(ProviderSpendLimitError):
                    provider.interpret_topic(request)
                self.assertEqual(len(transport.requests), 2)
                self.assertAlmostEqual(provider.estimated_spend_usd(), 0.2)

    def test_measured_spend_guard_does_not_false_stop_source_relevance(self) -> None:
        request = ResearchRequest("fixture", "fixture", 1)
        interpretation = TopicInterpretation("PROCEED", "fixture")
        video = VideoMetadata.from_mapping(self.payload["videos"][0])
        provider, transport = self.provider("xai", cost_per_call=0.01)
        provider.configure_spend_limit("TEST", 3.0, spent_so_far_usd=0.12)

        result = provider.assess_sources(request, interpretation, [video])

        self.assertEqual(len(result), 1)
        self.assertEqual(len(transport.requests), 1)
        self.assertAlmostEqual(provider.estimated_spend_usd(), 0.13)

        blocked, blocked_transport = self.provider("xai", cost_per_call=0.01)
        blocked.configure_spend_limit("TEST", 3.0, spent_so_far_usd=3.0)
        with self.assertRaisesRegex(ProviderSpendLimitError, "already reached"):
            blocked.assess_sources(request, interpretation, [video])
        self.assertEqual(blocked_transport.requests, [])

    def test_gemini_cost_bills_candidate_and_thinking_tokens_separately(self) -> None:
        transport = GeminiGenerateContentTransport(
            "fixture-key",
            pricing_per_million_tokens_usd={
                "input": 0.75, "cached_input": 0.075, "output": 3.75,
            },
        )
        request = StructuredRequest(
            stage="comment_analysis", provider_id="google_gemini",
            model_id=MODELS["google_gemini"], instructions=COMMENT_INSTRUCTIONS,
            schema=wrapper_schema(COMMENT_ITEM, count=1),
            schema_name="production_comment_analysis", input_key="comments",
            items=[{"item_id": "c1", "comment_text": "I am exhausted."}],
            operating_profile=PROFILES["google_gemini"], maximum_retries=2,
            request_timeout_seconds=90,
        )
        raw = {
            "modelVersion": MODELS["google_gemini"],
            "candidates": [{"content": {"parts": [{"text": (
                '{"classifications":[{"item_id":"c1","relevance":"PRIMARY",'
                '"evidence_basis":"DIRECT","richness":"LOW","language":"English",'
                '"reason_short":"lived experience"}]}'
            )}]}}],
            "usageMetadata": {
                "promptTokenCount": 1000, "cachedContentTokenCount": 100,
                "candidatesTokenCount": 200, "thoughtsTokenCount": 300,
            },
        }

        response = transport.parse_response(request, raw, api_call_count=1)

        self.assertEqual(response.output_tokens, 200)
        self.assertEqual(response.reasoning_tokens, 300)
        self.assertEqual(response.billable_output_tokens, 500)
        self.assertAlmostEqual(response.estimated_cost_usd, 0.0025575)

    def test_terminal_http_error_preserves_sanitized_diagnostics(self) -> None:
        secret = "fixture-secret-never-persist"
        headers = Message()
        headers["x-request-id"] = "req_safe_123"
        body = json.dumps({
            "error": {
                "type": "invalid_request_error",
                "message": f"bad key={secret}; Authorization: Bearer {secret}",
            },
            "api_key": secret,
        }).encode()

        def fail_open(*args, **kwargs):
            raise urllib.error.HTTPError(
                "https://api.openai.com/v1/responses?key=" + secret,
                400, "Bad Request", headers, io.BytesIO(body),
            )

        transport = OpenAIResponsesTransport(secret, opener=fail_open, sleeper=lambda _: None)
        request = StructuredRequest(
            stage="comment_analysis", provider_id="openai", model_id=MODELS["openai"],
            instructions=COMMENT_INSTRUCTIONS, schema=wrapper_schema(COMMENT_ITEM, count=1),
            schema_name="production_comment_analysis", input_key="comments",
            items=[{"item_id": "c1", "comment_text": "I am exhausted."}],
            operating_profile=PROFILES["openai"], maximum_retries=2,
            request_timeout_seconds=90,
        )

        with self.assertRaises(ProviderBoundaryError) as captured:
            transport.request(request)

        error = captured.exception
        telemetry = error.telemetry
        serialized = str(error) + json.dumps(telemetry)
        self.assertEqual(telemetry["http_status_code"], 400)
        self.assertFalse(telemetry["http_retryable"])
        self.assertEqual(telemetry["provider_request_id"], "req_safe_123")
        self.assertEqual(telemetry["stage"], "comment_analysis")
        self.assertEqual(telemetry["model"], MODELS["openai"])
        self.assertEqual(telemetry["attempts"], 1)
        self.assertEqual(len(telemetry["attempt_timings"]), 1)
        self.assertEqual(telemetry["attempt_timings"][0]["outcome"], "failure")
        self.assertGreaterEqual(telemetry["failed_attempt_wait_seconds"], 0.0)
        self.assertNotIn(secret, serialized)
        self.assertNotIn("Bearer " + secret, serialized)
        self.assertIn("[REDACTED]", serialized)

    def test_http_attempt_timing_separates_failed_successful_and_backoff_wait(self) -> None:
        response_raw = {
            "model": MODELS["openai"],
            "output_text": json.dumps({"classifications": [{
                "item_id": "c1", "relevance": "LOW", "evidence_basis": "DIRECT",
                "richness": "LOW", "language": "English", "reason_short": "fixture",
            }]}),
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }

        class SuccessResponse:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return json.dumps(response_raw).encode()

        attempts = []
        def opener(*args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise urllib.error.HTTPError(
                    "https://api.openai.com/v1/responses", 503,
                    "Unavailable", Message(), io.BytesIO(b'{"error":"retry"}'),
                )
            return SuccessResponse()

        transport = OpenAIResponsesTransport(
            "fixture-secret", opener=opener, sleeper=lambda _: None
        )
        request = StructuredRequest(
            stage="comment_analysis", provider_id="openai", model_id=MODELS["openai"],
            instructions=COMMENT_INSTRUCTIONS, schema=wrapper_schema(COMMENT_ITEM, count=1),
            schema_name="production_comment_analysis", input_key="comments",
            items=[{"item_id": "c1", "comment_text": "Thanks"}],
            operating_profile=PROFILES["openai"], maximum_retries=2,
            request_timeout_seconds=90,
        )
        response = transport.request(request)
        self.assertEqual(response.retries, 1)
        self.assertEqual(response.retry_backoff_seconds, 1.0)
        self.assertEqual(
            [row["outcome"] for row in response.attempt_timings],
            ["failure", "success"],
        )
        self.assertGreaterEqual(response.failed_attempt_wait_seconds, 0.0)
        self.assertGreaterEqual(response.successful_attempt_wait_seconds, 0.0)

    def test_repeated_retryable_failures_recover_within_the_existing_retry_limit(self) -> None:
        response_raw = {
            "model": MODELS["openai"],
            "output_text": json.dumps({"classifications": [{
                "item_id": "c1", "relevance": "LOW", "evidence_basis": "DIRECT",
                "richness": "LOW", "language": "English", "reason_short": "fixture",
            }]}),
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }

        class SuccessResponse:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self): return json.dumps(response_raw).encode()

        attempts = []
        def opener(*args, **kwargs):
            attempts.append(1)
            if len(attempts) <= 2:
                raise urllib.error.HTTPError(
                    "https://api.openai.com/v1/responses", 503,
                    "Unavailable", Message(), io.BytesIO(b'{"error":"retry"}'),
                )
            return SuccessResponse()

        transport = OpenAIResponsesTransport(
            "fixture-secret", opener=opener, sleeper=lambda _: None
        )
        request = StructuredRequest(
            stage="comment_analysis", provider_id="openai", model_id=MODELS["openai"],
            instructions=COMMENT_INSTRUCTIONS, schema=wrapper_schema(COMMENT_ITEM, count=1),
            schema_name="production_comment_analysis", input_key="comments",
            items=[{"item_id": "c1", "comment_text": "Thanks"}],
            operating_profile=PROFILES["openai"], maximum_retries=2,
            request_timeout_seconds=90,
        )

        response = transport.request(request)
        self.assertEqual(len(attempts), 3)
        self.assertEqual(response.retries, 2)
        self.assertEqual(
            [row["outcome"] for row in response.attempt_timings],
            ["failure", "failure", "success"],
        )
        self.assertGreater(response.retry_backoff_seconds, 0.0)

    def test_native_payloads_keep_shared_instructions_schema_and_explicit_profiles(self) -> None:
        transports = {
            "openai": OpenAIResponsesTransport("fixture-key"),
            "google_gemini": GeminiGenerateContentTransport("fixture-key"),
            "anthropic": AnthropicMessagesTransport("fixture-key"),
            "xai": XAIResponsesTransport("fixture-key"),
        }
        for provider_id, transport in transports.items():
            with self.subTest(provider=provider_id):
                request = StructuredRequest(
                    stage="comment_analysis", provider_id=provider_id,
                    model_id=MODELS[provider_id], instructions=COMMENT_INSTRUCTIONS,
                    schema=wrapper_schema(COMMENT_ITEM, count=1),
                    schema_name="production_comment_analysis", input_key="comments",
                    items=[{"item_id": "c1", "comment_text": "I'm exhausted."}],
                    operating_profile=PROFILES[provider_id], maximum_retries=2,
                    request_timeout_seconds=90,
                )
                payload = transport.build_payload(request)
                supplied_instructions = {
                    "openai": lambda: payload["instructions"],
                    "google_gemini": lambda: payload["systemInstruction"]["parts"][0]["text"],
                    "anthropic": lambda: payload["system"],
                    "xai": lambda: payload["instructions"],
                }[provider_id]()
                serialized = str(payload)
                if provider_id == "anthropic":
                    self.assertTrue(supplied_instructions.startswith(COMMENT_INSTRUCTIONS))
                else:
                    self.assertEqual(COMMENT_INSTRUCTIONS, supplied_instructions)
                self.assertIn("classifications", serialized)
                self.assertIn("c1", serialized)
                self.assertNotIn("fallback", serialized.casefold())
                if provider_id == "anthropic":
                    self.assertEqual(
                        payload["thinking"], PROFILES["anthropic"]["parameters"]["thinking"]
                    )
                    self.assertEqual(
                        payload["output_config"]["effort"],
                        PROFILES["anthropic"]["parameters"]["effort"],
                    )
                    anthropic_schema = payload["output_config"]["format"]["schema"]
                    self.assertEqual(
                        payload["output_config"]["format"]["type"], "json_schema"
                    )
                    self.assertNotIn(
                        "maxItems", anthropic_schema["properties"]["classifications"]
                    )
                    self.assertEqual(
                        anthropic_schema["properties"]["classifications"]["minItems"], 1
                    )
                    self.assertIn(
                        "maxItems", request.schema["properties"]["classifications"]
                    )
                    self.assertIn(
                        "minItems", request.schema["properties"]["classifications"]
                    )
                    expected_schema = json.loads(json.dumps(request.schema))
                    expected_schema["properties"]["classifications"].pop("maxItems")
                    self.assertEqual(anthropic_schema, expected_schema)
                    self.assertIn(
                        "return at most 1 array item(s)", payload["system"]
                    )

    def test_anthropic_recursive_schema_transform_is_immutable_and_auditable(self) -> None:
        canonical = {
            "type": "object",
            "properties": {
                "outer": {
                    "type": "array", "minItems": 2, "maxItems": 4,
                    "items": {
                        "type": "object",
                        "properties": {
                            "inner": {
                                "type": "array", "minItems": 1, "maxItems": 3,
                                "items": {"type": "string"},
                            }
                        },
                    },
                }
            },
        }
        original = json.loads(json.dumps(canonical))
        transformed, changes = _anthropic_schema_transform(canonical)
        self.assertEqual(canonical, original)
        outer = transformed["properties"]["outer"]
        inner = outer["items"]["properties"]["inner"]
        self.assertNotIn("minItems", outer)
        self.assertNotIn("maxItems", outer)
        self.assertEqual(inner["minItems"], 1)
        self.assertNotIn("maxItems", inner)
        self.assertEqual(
            [(row["keyword"], row["value"]) for row in changes],
            [("minItems", 2), ("maxItems", 4), ("maxItems", 3)],
        )

    def test_anthropic_dropped_size_constraints_still_fail_canonical_validation(self) -> None:
        schema = wrapper_schema(COMMENT_ITEM, count=2)
        transformed, _ = _anthropic_schema_transform(schema)
        self.assertNotIn("minItems", transformed["properties"]["classifications"])
        self.assertNotIn("maxItems", transformed["properties"]["classifications"])
        rows = [{
            "item_id": "c1", "relevance": "LOW", "evidence_basis": "DIRECT",
            "richness": "LOW", "language": "English", "reason_short": "fixture",
        }]
        with self.assertRaisesRegex(StructuredOutputError, "returned too few items"):
            from audience_intelligence.production.provider_contract import validate_rows_exactly_once
            validate_rows_exactly_once(rows, ["c1", "c2"], COMMENT_ITEM)

    def test_every_anthropic_production_schema_transforms_locally_with_verbal_constraints(self) -> None:
        plan_item = json.loads(json.dumps(PLAN_ITEM))
        plan_item["properties"]["families"].update({"minItems": 12, "maxItems": 12})
        stage_schemas = {
            "topic_interpretation": wrapper_schema(TOPIC_ITEM, count=1),
            "semantic_search_planning": wrapper_schema(plan_item, count=1),
            "source_relevance": wrapper_schema(SOURCE_ITEM, count=5),
            "comment_analysis": wrapper_schema(COMMENT_ITEM, count=55),
        }
        transport = AnthropicMessagesTransport("fixture-secret")

        def unsupported(value) -> bool:
            if isinstance(value, dict):
                if "maxItems" in value or int(value.get("minItems", 0) or 0) > 1:
                    return True
                return any(unsupported(child) for child in value.values())
            if isinstance(value, list):
                return any(unsupported(child) for child in value)
            return False

        for stage, schema in stage_schemas.items():
            with self.subTest(stage=stage):
                canonical = json.loads(json.dumps(schema))
                request = StructuredRequest(
                    stage=stage, provider_id="anthropic", model_id="claude-sonnet-5",
                    instructions="canonical instructions", schema=schema,
                    schema_name=f"production_{stage}", input_key="items",
                    items=[{"item_id": "fixture"}],
                    operating_profile=PROFILES["anthropic"], maximum_retries=2,
                    request_timeout_seconds=180,
                )
                payload = transport.build_payload(request)
                transformed = payload["output_config"]["format"]["schema"]
                self.assertEqual(schema, canonical)
                self.assertFalse(unsupported(transformed))
                self.assertIn("TRANSPORT-SCHEMA CONSTRAINT RESTATEMENT", payload["system"])
                self.assertIn("strictly validated against the original canonical schema", payload["system"])

        invalid_plan = [{"item_id": "plan", "families": []}]
        with self.assertRaisesRegex(StructuredOutputError, "too few items"):
            validate_schema(invalid_plan[0], plan_item)

    def test_anthropic_success_telemetry_describes_schema_transform_and_canonical_validation(self) -> None:
        schema = wrapper_schema(COMMENT_ITEM, count=2)
        request = StructuredRequest(
            stage="comment_analysis", provider_id="anthropic", model_id="claude-sonnet-5",
            instructions="fixture", schema=schema, schema_name="production_comment_analysis",
            input_key="comments", items=[{"item_id": "c1"}, {"item_id": "c2"}],
            operating_profile=PROFILES["anthropic"], maximum_retries=2,
            request_timeout_seconds=180,
        )
        raw = {
            "model": "claude-sonnet-5",
            "content": [{"type": "text", "text": json.dumps({"classifications": []})}],
            "usage": {"input_tokens": 10, "output_tokens": 5},
        }
        response = AnthropicMessagesTransport("fixture-secret").parse_response(request, raw)
        self.assertTrue(response.metadata["transport_transformations"])
        self.assertTrue(response.metadata["verbal_constraint_preserved"])
        self.assertTrue(response.metadata["canonical_post_validation"])

    def test_anthropic_comment_stress_fixture_has_unique_opaque_ids(self) -> None:
        payload = json.loads(
            (ROOT / "tests/fixtures/anthropic_comment_analysis_stress.json").read_text()
        )
        rows = payload["comments"]
        identifiers = [row["comment_id"] for row in rows]
        self.assertGreaterEqual(len(rows), 50)
        self.assertLessEqual(len(rows), 60)
        self.assertEqual(len(identifiers), len(set(identifiers)))
        self.assertTrue(all(identifier.startswith("ACMT-") for identifier in identifiers))
        self.assertTrue(any("\n" in row["comment_text"] for row in rows))
        self.assertTrue(any(any(ord(ch) > 127 for ch in row["comment_text"]) for row in rows))

    def test_live_factory_constructs_exact_assigned_boundaries_without_network(self) -> None:
        credentials = {
            "OPENAI_API_KEY": "fixture-openai-key",
            "GEMINI_API_KEY": "fixture-gemini-key",
            "ANTHROPIC_API_KEY": "fixture-anthropic-key",
            "XAI_API_KEY": "fixture-xai-key",
            "YOUTUBE_API_KEY": "fixture-youtube-key",
        }
        credential_names = {
            "openai": "OPENAI_API_KEY", "google_gemini": "GEMINI_API_KEY",
            "anthropic": "ANTHROPIC_API_KEY", "xai": "XAI_API_KEY",
        }
        for provider_id, model in MODELS.items():
            with self.subTest(provider=provider_id):
                arm = ArmConfig(
                    arm_id=f"arm_{provider_id}", enabled=True,
                    provider_id=provider_id, model_id=model,
                    max_model_spend_usd=1.0, request_timeout_seconds=90.0,
                    stall_timeout_seconds=300.0,
                    operating_profile=PROFILES[provider_id],
                    pricing_per_million_tokens_usd={"input": 1.0, "output": 1.0},
                    pricing_basis="fixture construction only",
                )
                provider, gateway = build_live_arm(arm, ProductionConfig(), credentials)
                self.assertEqual((provider.provider_name, provider.model_name), (provider_id, model))
                self.assertEqual(gateway.platform_name, "youtube_data_api_v3")
                self.assertEqual(provider.transport._api_key, credentials[credential_names[provider_id]])

    def provider(
        self,
        provider_id: str,
        *,
        transport=None,
        cost_per_call: float = 0.002,
    ):
        model = MODELS[provider_id]
        if transport is None:
            transport = FixtureStructuredTransport(
                self.payload,
                {
                    "provider_id": provider_id, "model_id": model,
                    "model_latency_seconds": 0.0001,
                    "cost_per_call_usd": cost_per_call,
                },
                self.tmp_path / provider_id,
            )
        provider = CLASSES[provider_id](
            "fixture-secret-never-sent", model,
            operating_profile=PROFILES[provider_id], transport=transport,
            maximum_retries=2, request_timeout_seconds=1,
            pricing_per_million_tokens_usd={"input": 1.0, "output": 1.0},
            pricing_basis="fixture only",
        )
        return provider, transport


class StaticTransport:
    def __init__(self, response: StructuredResponse) -> None:
        self.response = response
        self.requests = []

    def request(self, request: StructuredRequest) -> StructuredResponse:
        self.requests.append(request)
        return self.response


class SequenceTransport:
    def __init__(self, responses) -> None:
        self.responses = list(responses)
        self.requests = []

    def request(self, request: StructuredRequest) -> StructuredResponse:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError("sequence transport exhausted")
        return self.responses.pop(0)


if __name__ == "__main__":
    unittest.main()
