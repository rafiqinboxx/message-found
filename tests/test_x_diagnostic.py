from __future__ import annotations

import csv
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request

from audience_intelligence.environment import require_credentials
from audience_intelligence.production.provider_common import StructuredResponse
from audience_intelligence.production.provider_common import ProviderSpendLimitError
from audience_intelligence.production.provider_contract import StructuredOutputError
from audience_intelligence.x_diagnostic.classifier import XEvidenceClassifier
from audience_intelligence.x_diagnostic.cleaning import clean_posts, select_balanced
from audience_intelligence.x_diagnostic.config import XDiagnosticConfig, ResearchConcept, load_config
from audience_intelligence.x_diagnostic.models import EvidenceUnit, XPost, stable_evidence_id
from audience_intelligence.x_diagnostic.pagination import SearchPage
from audience_intelligence.x_diagnostic.query_plan import (
    XQuery, build_conversation_expansion_queries, build_query_plan,
    lint_conversation_expansion_template, lint_query_plan, repair_x_query_syntax,
)
from audience_intelligence.x_diagnostic.runner import _discover, finalize_notebooklm_export, run_diagnostic
from audience_intelligence.x_diagnostic.transport import FullArchiveEntitlementError, XApiV2ReadGateway, _normalize_post
from audience_intelligence.x_diagnostic.transport import XReadError


FIXTURE = Path("tests/fixtures/x_diagnostic.json")


class FixtureGateway:
    def __init__(self, posts, context):
        self.posts, self.context = posts, context
        self.search_calls, self.lookup_calls = [], []
        self._telemetry = []

    def search_full_archive(self, query, *, start_time, end_time, max_results, query_id="", concept_id=""):
        page = self.search_full_archive_page(
            query, start_time=start_time, end_time=end_time, max_results=max_results,
            query_id=query_id, concept_id=concept_id,
        )
        return page.posts, page.included

    def search_full_archive_page(
        self, query, *, start_time, end_time, max_results,
        query_id="", concept_id="", next_token="",
    ):
        self.search_calls.append((query, start_time, end_time, max_results, query_id, concept_id, next_token))
        returned = self.posts if len(self.search_calls) == 1 else []
        self._telemetry.append({
            "stage": "full_archive_search", "method": "GET", "endpoint": "fixture",
            "api_attempts": 1, "retries": 0, "http_status": 200,
            "wait_seconds": 0.01, "search_result_post_resources": len(returned),
            "lookup_post_resources": 0, "included_post_resources": 0,
            "user_resources": 0, "total_post_resources_observed": len(returned),
            "total_user_resources_observed": 0,
        })
        return SearchPage(returned, {}, "")

    def lookup_posts(self, post_ids):
        self.lookup_calls.append(list(post_ids))
        returned = [self.context] if self.context.post_id in post_ids else []
        self._telemetry.append({
            "stage": "context_lookup", "method": "GET", "endpoint": "fixture",
            "api_attempts": 1, "retries": 0, "http_status": 200,
            "wait_seconds": 0.01, "search_result_post_resources": 0,
            "lookup_post_resources": len(returned), "included_post_resources": 0,
            "user_resources": 0, "total_post_resources_observed": len(returned),
            "total_user_resources_observed": 0,
        })
        return returned

    def telemetry(self):
        return list(self._telemetry)


class FixtureStructuredTransport:
    def __init__(self): self.requests = []

    def request(self, request):
        self.requests.append(request)
        rows = []
        for item in request.items:
            text = item["verbatim_evidence"]
            primary = any(word in text.casefold() for word in ("savings vanished", "emis", "saving hi nahi"))
            rows.append({
                "item_id": item["item_id"], "relevance": "PRIMARY" if primary else "LOW",
                "evidence_basis": "CONTEXT_SUPPORTED" if item["object_type"] == "REPLY" else "DIRECT",
                "richness": "MEDIUM" if primary else "LOW",
                "language": "Hindi/Romanized" if "nahi" in text else "English",
                "consequence_or_outcome": "YES" if primary else "NO",
                "reason_short": "Fixture classification",
            })
        return StructuredResponse(
            rows=rows, returned_model=request.model_id, input_tokens=100,
            output_tokens=40, reasoning_tokens=10, estimated_cost_usd=0.001,
        )


def fixture_objects():
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return [_normalize_post(item) for item in raw["posts"]], _normalize_post(raw["context"])


def make_config(output_dir: Path, target: int = 4) -> XDiagnosticConfig:
    config = XDiagnosticConfig(
        diagnostic_id="fixture", company_name="Demo Financial Services Company",
        sector_context="Financial services", topic="Financial Freedom",
        target_market="India",
        output_dir=output_dir, lookback_days=365, target_substantive_units=target,
        anchor_results_per_query=10, direct_reply_results_per_query=10,
        quote_results_per_query=10, anchors_per_concept=2,
        conversation_results_per_query=10,
        pagination_pages_by_role={
            "TOPICAL_ANCHOR": 2, "DIRECT_REPLY_SUPPLEMENT": 1,
            "QUOTE_CONTRIBUTION": 1, "ANCHOR_CONVERSATION_EXPANSION": 2,
        },
        pagination_posts_by_role={
            "TOPICAL_ANCHOR": 20, "DIRECT_REPLY_SUPPLEMENT": 10,
            "QUOTE_CONTRIBUTION": 10, "ANCHOR_CONVERSATION_EXPANSION": 20,
        },
        max_context_reads=20, max_units_per_conversation=2,
        non_primary_review_sample=20,
        review_seed="fixture", classifier_batch_size=2,
        provider="google_gemini", model="gemini-3.6-flash",
        operating_profile={"profile_id": "fixture", "parameters": {"thinking_config": {"thinkingLevel": "medium"}}},
        maximum_retries=0, request_timeout_seconds=10, max_model_spend_usd=1,
        max_total_spend_usd=5,
        pricing_per_million_tokens_usd={"input": 0.75, "output": 3.75},
        pricing_basis="fixture",
        concepts=(ResearchConcept("FF01", "Debt", "(debt OR EMI) (India OR Indian)"),),
    )
    config.validate()
    return config


def make_classifier(transport=None, batch_size=10):
    return XEvidenceClassifier(
        transport or FixtureStructuredTransport(), provider="google_gemini",
        model="gemini-3.6-flash",
        operating_profile={"profile_id": "fixture", "parameters": {"thinking_config": {"thinkingLevel": "medium"}}},
        batch_size=batch_size, maximum_retries=0, request_timeout_seconds=10,
        spend_ceiling_usd=1,
    )


class XDiagnosticTests(unittest.TestCase):
    def test_live_config_and_three_surfaces_per_concept(self):
        config = load_config(Path("config/x_diagnostic_financial_freedom_india.json"))
        plan = build_query_plan(
            config.concepts, anchor_results=config.anchor_results_per_query,
            direct_reply_results=config.direct_reply_results_per_query,
            quote_results=config.quote_results_per_query,
        )
        self.assertEqual(len(plan), 18)
        self.assertEqual(
            {item.discovery_role for item in plan},
            {"TOPICAL_ANCHOR", "DIRECT_REPLY_SUPPLEMENT", "QUOTE_CONTRIBUTION"},
        )
        self.assertTrue(all("India" in item.query or "Indian" in item.query for item in plan))
        self.assertTrue(all("₹" not in item.query for item in plan))
        self.assertTrue(all(not item.query.startswith("((") for item in plan))
        lint_query_plan(plan)
        lint_conversation_expansion_template()

    def test_query_repair_is_bounded_and_semantically_equivalent(self):
        legacy = (
            '(("financial freedom" OR "financial independence") '
            '(India OR Indian OR INR OR ₹ OR rupee OR lakh)) -is:retweet'
        )
        repaired, reason = repair_x_query_syntax(legacy)
        self.assertNotIn("₹", repaired)
        self.assertFalse(repaired.startswith("(("))
        self.assertIn("INR", repaired)
        self.assertIn("rupee", repaired)
        self.assertIn("lakh", repaired)
        self.assertIn("REMOVED_UNSUPPORTED_RUPEE_SYMBOL_TOKEN", reason)
        self.assertIn("REMOVED_REDUNDANT_OUTER_GROUP", reason)

    def test_discovery_records_safe_bounded_query_repair(self):
        class RepairGateway:
            def __init__(self):
                self.calls = []
                self.rows = []
            def search_full_archive_page(self, query, **kwargs):
                self.calls.append(query)
                if len(self.calls) == 1:
                    self.rows.append({
                        "http_status": 400,
                        "x_error": {"errors": [{"message": "mismatched input; no viable alternative at ₹"}]},
                    })
                    raise XReadError("fixture parser error")
                self.rows.append({"http_status": 200})
                return SearchPage([], {}, "")
            def search_full_archive(self, query, **kwargs):
                page = self.search_full_archive_page(query, **kwargs)
                return page.posts, page.included
            def lookup_posts(self, post_ids): return []
            def telemetry(self): return list(self.rows)
        legacy = XQuery(
            "FF01_anchor", "FF01", "TOPICAL_ANCHOR",
            '((debt OR EMI) (India OR INR OR ₹ OR rupee)) -is:retweet', 10,
        )
        repairs = []
        gateway = RepairGateway()
        _discover(
            [legacy], gateway, start_time="2025-01-01T00:00:00Z",
            end_time="2026-01-01T00:00:00Z",
            concepts=[ResearchConcept("FF01", "Debt", "(debt OR EMI) (India OR INR)")],
            anchors_per_concept=1, conversation_results_per_query=10,
            query_repairs=repairs,
        )
        self.assertEqual(len(gateway.calls), 2)
        self.assertEqual(len(repairs), 1)
        self.assertEqual(repairs[0]["query_id"], "FF01_anchor")
        self.assertFalse(repairs[0]["semantic_research_intent_changed"])
        self.assertNotIn("₹", repairs[0]["repaired_query"])
        self.assertEqual(repairs[0]["syntax_retry_count"], 1)

    def test_executable_discovery_paginates_all_surfaces_and_resumes_from_checkpoint(self):
        concepts = tuple(
            ResearchConcept(f"C{index}", f"Concept {index}", f"topic{index} India")
            for index in range(1, 7)
        )
        plan = build_query_plan(
            concepts, anchor_results=10, direct_reply_results=10, quote_results=10,
        )

        class PagedGateway:
            def __init__(self): self.calls = []
            def search_full_archive_page(self, query, **kwargs):
                query_id = kwargs["query_id"]
                token = kwargs.get("next_token", "")
                self.calls.append((query_id, token))
                month = "01" if not token else "06"
                suffix = "p1" if not token else "p2"
                numeric_id = str(10_000 + len(self.calls))
                post = XPost(
                    numeric_id, f"lived experience {query_id} {suffix}",
                    f"2026-{month}-15T00:00:00Z", numeric_id,
                )
                if query_id.endswith("_anchor"):
                    next_token = "page-2" if not token else "bounded-page-3"
                else:
                    next_token = ""
                return SearchPage([post], {}, next_token)
            def search_full_archive(self, query, **kwargs):
                page = self.search_full_archive_page(query, **kwargs)
                return page.posts, page.included
            def lookup_posts(self, post_ids): return []
            def telemetry(self): return []

        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "discovery_checkpoint.json"
            gateway = PagedGateway()
            posts, _, raw_hits, _, telemetry = _discover(
                plan, gateway, start_time="2025-08-01T00:00:00Z",
                end_time="2026-08-01T00:00:00Z", concepts=concepts,
                anchors_per_concept=1, conversation_results_per_query=10,
                query_repairs=[],
                pagination_pages_by_role={
                    "TOPICAL_ANCHOR": 2, "DIRECT_REPLY_SUPPLEMENT": 1,
                    "QUOTE_CONTRIBUTION": 1, "ANCHOR_CONVERSATION_EXPANSION": 2,
                },
                pagination_posts_by_role={
                    "TOPICAL_ANCHOR": 20, "DIRECT_REPLY_SUPPLEMENT": 10,
                    "QUOTE_CONTRIBUTION": 10, "ANCHOR_CONVERSATION_EXPANSION": 20,
                },
                checkpoint_path=checkpoint,
            )
            self.assertGreaterEqual(raw_hits, 24)
            self.assertEqual({concept for post in posts for concept in post.concept_ids}, {f"C{i}" for i in range(1, 7)})
            self.assertEqual({post.object_type for post in posts}, {"ORIGINAL", "REPLY", "QUOTE"})
            self.assertEqual(telemetry["temporal_months"], ["2026-01", "2026-06"])
            self.assertTrue(all(
                row["bounded_stop"] for key, row in telemetry["query_state"].items()
                if key.endswith("_anchor")
            ))
            self.assertTrue(checkpoint.exists())

            resumed_gateway = PagedGateway()
            resumed, _, resumed_hits, _, resumed_telemetry = _discover(
                plan, resumed_gateway, start_time="2025-08-01T00:00:00Z",
                end_time="2026-08-01T00:00:00Z", concepts=concepts,
                anchors_per_concept=1, conversation_results_per_query=10,
                query_repairs=[],
                pagination_pages_by_role={
                    "TOPICAL_ANCHOR": 2, "DIRECT_REPLY_SUPPLEMENT": 1,
                    "QUOTE_CONTRIBUTION": 1, "ANCHOR_CONVERSATION_EXPANSION": 2,
                },
                pagination_posts_by_role={
                    "TOPICAL_ANCHOR": 20, "DIRECT_REPLY_SUPPLEMENT": 10,
                    "QUOTE_CONTRIBUTION": 10, "ANCHOR_CONVERSATION_EXPANSION": 20,
                },
                checkpoint_path=checkpoint,
            )
            self.assertEqual(resumed_gateway.calls, [])
            self.assertEqual({post.post_id for post in resumed}, {post.post_id for post in posts})
            self.assertEqual(resumed_hits, raw_hits)
            self.assertEqual(resumed_telemetry["temporal_months"], telemetry["temporal_months"])

    def test_x_qualification_boundary_supports_approved_sol_profile_with_mock_only(self):
        stage1 = json.loads(Path("config/walking_skeleton_stage1.json").read_text())
        configured = stage1["x"]["model_snapshot"]
        profile = {
            "profile_id": configured["profile_id"],
            "parameters": configured["parameters"],
        }

        class SolMockTransport:
            def __init__(self, mode="valid"):
                self.mode = mode
                self.requests = []
            def request(self, request):
                self.requests.append(request)
                rows = [{
                    "item_id": item["item_id"], "relevance": "PRIMARY",
                    "evidence_basis": "DIRECT", "richness": "MEDIUM",
                    "language": "English", "consequence_or_outcome": "YES",
                    "reason_short": "Mock lived experience",
                } for item in request.items]
                if self.mode == "missing": rows = rows[:-1]
                if self.mode == "duplicate": rows.append(dict(rows[0]))
                if self.mode == "malformed": rows[0]["relevance"] = "NOT_AN_ENUM"
                return StructuredResponse(rows=rows, returned_model="gpt-5.6-sol")

        evidence = [
            EvidenceUnit(stable_evidence_id(str(index)), XPost(
                str(index), f"my financial experience {index}",
                "2026-01-01T00:00:00Z", str(index),
            )) for index in range(3)
        ]
        transport = SolMockTransport()
        classifier = XEvidenceClassifier(
            transport, provider=configured["provider"], model=configured["model"],
            operating_profile=profile, batch_size=10, maximum_retries=0,
            request_timeout_seconds=10, spend_ceiling_usd=1,
        )
        result = classifier.classify(
            evidence, topic="Financial Freedom", market="India",
            company_name="Demo Financial Services Company",
            sector_context="Financial services",
        )
        self.assertEqual(len(result), 3)
        request = transport.requests[0]
        self.assertEqual((request.provider_id, request.model_id), (configured["provider"], configured["model"]))
        self.assertEqual(request.operating_profile, profile)
        self.assertTrue(all(
            item["company_name"] == "Demo Financial Services Company"
            and item["sector_context"] == "Financial services"
            for item in request.items
        ))
        self.assertEqual(len({row.evidence_id for row in result}), 3)
        for mode in ("missing", "duplicate", "malformed"):
            with self.assertRaises(StructuredOutputError):
                XEvidenceClassifier(
                    SolMockTransport(mode), provider=configured["provider"], model=configured["model"],
                    operating_profile=profile, batch_size=10, maximum_retries=0,
                    request_timeout_seconds=10, spend_ceiling_usd=1,
                ).classify(
                    evidence, topic="Financial Freedom", market="India",
                    company_name="Demo Financial Services Company",
                    sector_context="Financial services",
                )

    def test_normalization_and_stable_evidence_id(self):
        posts, _ = fixture_objects()
        reply = next(post for post in posts if post.post_id == "102")
        self.assertEqual(reply.object_type, "REPLY")
        self.assertEqual(reply.source_url, "https://x.com/i/web/status/102")
        self.assertEqual(stable_evidence_id("102"), stable_evidence_id("102"))
        self.assertNotEqual(stable_evidence_id("102"), stable_evidence_id("103"))

    def test_expansion_free_object_type_uses_query_provenance(self):
        reply = XPost(
            "910", "lived reply", "2026-01-01T00:00:00Z", "900",
            query_ids=("FF01_reply_supplement",),
        )
        quote = replace(reply, post_id="911", conversation_id="911", query_ids=("FF01_quote",))
        self.assertEqual(reply.object_type, "REPLY")
        self.assertEqual(quote.object_type, "QUOTE")

    def test_anchor_led_conversation_expansion_does_not_require_reply_topic_terms(self):
        anchor = XPost(
            "700", "Financial freedom in India", "2026-01-01T00:00:00Z", "700",
            public_metrics={"reply_count": 3}, query_ids=("FF01_anchor",), concept_ids=("FF01",),
        )
        concept = ResearchConcept("FF01", "Independence", "financial freedom India")
        queries = build_conversation_expansion_queries(
            [anchor], [concept], anchors_per_concept=5, results_per_query=10,
        )
        self.assertEqual(len(queries), 1)
        self.assertIn("conversation_id:700", queries[0].query)
        self.assertNotIn("financial freedom", queries[0].query)
        self.assertEqual(queries[0].discovery_role, "ANCHOR_CONVERSATION_EXPANSION")

    def test_debt_and_investing_queries_do_not_require_negative_sentiment(self):
        config = load_config(Path("config/x_diagnostic_financial_freedom_india.json"))
        by_id = {concept.concept_id: concept.base_query.casefold() for concept in config.concepts}
        forced_negative = {"struggle", "burden", "stress", "regret", "loss", "scared", "mistake"}
        self.assertTrue(forced_negative.isdisjoint(by_id["FF03_DEBT_EMI"].split()))
        self.assertTrue(forced_negative.isdisjoint(by_id["FF06_SAVING_INVESTING"].split()))
        self.assertIn("inr", by_id["FF03_DEBT_EMI"])
        self.assertIn("lac", by_id["FF06_SAVING_INVESTING"])

    def test_live_plan_has_two_to_one_raw_headroom_and_bounded_requests(self):
        config = load_config(Path("config/x_diagnostic_financial_freedom_india.json"))
        concept_count = len(config.concepts)
        raw_ceiling = concept_count * sum(config.pagination_posts_by_role.values())
        logical_request_ceiling = concept_count * sum(config.pagination_pages_by_role.values()) + 2
        self.assertEqual(raw_ceiling, 360)
        self.assertGreaterEqual(raw_ceiling, 2 * config.target_substantive_units)
        self.assertEqual(logical_request_ceiling, 38)

    def test_runner_uses_buffered_rfc3339_full_archive_window(self):
        posts, context = fixture_objects()
        supplied_now = datetime(2026, 8, 26, 12, 34, 56, 987654, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            config = make_config(Path(directory) / "run")
            gateway = FixtureGateway(posts, context)
            run_diagnostic(
                config, gateway, make_classifier(), now=supplied_now,
            )
        start_text, end_text = gateway.search_calls[0][1:3]
        start = datetime.fromisoformat(start_text.replace("Z", "+00:00"))
        end = datetime.fromisoformat(end_text.replace("Z", "+00:00"))
        self.assertTrue(start_text.endswith("Z"))
        self.assertTrue(end_text.endswith("Z"))
        self.assertEqual(end.tzinfo, timezone.utc)
        self.assertGreaterEqual(supplied_now - end, timedelta(seconds=30))
        self.assertEqual(end - start, timedelta(days=config.lookback_days))
        self.assertEqual(start, end - timedelta(days=config.lookback_days))

    def test_cleanup_removes_noise_duplicates_but_preserves_short_indic(self):
        posts, _ = fixture_objects()
        duplicate = XPost(**{**posts[2].__dict__, "post_id": "999"})
        kept, rejected = clean_posts([*posts, duplicate])
        self.assertTrue(any(post.post_id == "103" for post in kept))
        reasons = {row["reason"] for row in rejected}
        self.assertTrue({"EMOJI_OR_SYMBOL_ONLY", "OBVIOUS_FINANCE_OR_COURSE_PROMOTION", "DUPLICATE_OR_COPIED_CONTENT"} <= reasons)

    def test_balanced_selection_caps_relax_for_sparse_topics(self):
        posts = [XPost(str(i), f"experience {i}", "2026-01-01T00:00:00Z", "thread") for i in range(5)]
        selected = select_balanced(posts, target=4, max_per_conversation=1)
        self.assertEqual(len(selected), 4)

    def test_read_gateway_exposes_get_only_and_no_write_endpoint(self):
        calls = []
        class Response:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): return None
            def read(self): return b'{"data": []}'
        def opener(request, timeout): calls.append(request); return Response()
        gateway = XApiV2ReadGateway("fixture-secret", opener=opener, sleeper=lambda _: None)
        gateway.search_full_archive("India -is:retweet", start_time="2025-01-01T00:00:00Z", end_time="2026-01-01T00:00:00Z", max_results=10)
        gateway.lookup_posts(["100"])
        self.assertEqual(calls[0].method, "GET")
        self.assertIn("/2/tweets/search/all", calls[0].full_url)
        parameters = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0].full_url).query)
        self.assertIn("post.fields", parameters)
        self.assertNotIn("tweet.fields", parameters)
        self.assertNotIn("expansions", parameters)
        lookup_parameters = urllib.parse.parse_qs(urllib.parse.urlparse(calls[1].full_url).query)
        self.assertNotIn("expansions", lookup_parameters)
        self.assertFalse(any(hasattr(gateway, name) for name in ("create_post", "delete_post", "write_post")))

    def test_gateway_telemetry_counts_every_returned_resource_type(self):
        payloads = [
            {
                "data": [{"id": "1", "text": "one"}, {"id": "2", "text": "two"}],
                "includes": {
                    "posts": [{"id": "3", "text": "included"}],
                    "users": [{"id": "u1"}, {"id": "u2"}],
                },
            },
            {
                "data": [{"id": "4", "text": "lookup"}],
                "includes": {
                    "posts": [{"id": "5", "text": "included lookup"}],
                    "users": [{"id": "u3"}],
                },
            },
        ]
        class Response:
            status = 200
            def __init__(self, payload): self.payload = payload
            def __enter__(self): return self
            def __exit__(self, *args): return None
            def read(self): return json.dumps(self.payload).encode()
        def opener(request, timeout): return Response(payloads.pop(0))
        gateway = XApiV2ReadGateway("fixture-secret", opener=opener, sleeper=lambda _: None)
        gateway.search_full_archive(
            "India", start_time="2025-01-01T00:00:00Z",
            end_time="2026-01-01T00:00:00Z", max_results=10,
        )
        gateway.lookup_posts(["4"])
        search, lookup = gateway.telemetry()
        self.assertEqual(search["search_result_post_resources"], 2)
        self.assertEqual(search["included_post_resources"], 1)
        self.assertEqual(search["user_resources"], 2)
        self.assertEqual(search["total_post_resources_observed"], 3)
        self.assertEqual(lookup["lookup_post_resources"], 1)
        self.assertEqual(lookup["included_post_resources"], 1)
        self.assertEqual(lookup["user_resources"], 1)

    def test_current_post_reference_names_normalize(self):
        post = _normalize_post({
            "id": "900", "text": "reply", "author_id": "a",
            "conversation_id": "800", "referenced_posts": [
                {"type": "replied_to", "id": "850"}
            ],
        })
        self.assertEqual(post.references[0].post_id, "850")
        self.assertEqual(post.references[0].reference_type, "replied_to")

    def test_full_archive_rejection_stops_without_recent_search_fallback(self):
        calls = []
        def opener(request, timeout):
            calls.append(request.full_url)
            raise urllib.error.HTTPError(request.full_url, 403, "forbidden", {}, io.BytesIO(b"{}"))
        gateway = XApiV2ReadGateway("fixture-secret", opener=opener, sleeper=lambda _: None)
        with self.assertRaises(FullArchiveEntitlementError):
            gateway.search_full_archive("India", start_time="2025-01-01T00:00:00Z", end_time="2026-01-01T00:00:00Z", max_results=10)
        self.assertEqual(len(calls), 1)
        self.assertTrue(all("/2/tweets/search/all" in url for url in calls))

    def test_http_error_preserves_safe_x_body_parameters_and_query_provenance(self):
        body = json.dumps({
            "title": "Invalid Request", "type": "https://api.x.com/problems/invalid-request",
            "detail": "One or more parameters are invalid.",
            "errors": [{"parameter": "tweet.fields", "message": "Unknown parameter"}],
        }).encode()
        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 400, "bad request", {}, io.BytesIO(body))
        gateway = XApiV2ReadGateway("fixture-secret", opener=opener, sleeper=lambda _: None)
        with self.assertRaises(Exception):
            gateway.search_full_archive(
                "india", start_time="2025-01-01T00:00:00Z",
                end_time="2025-02-01T00:00:00Z", max_results=10,
                query_id="Q1", concept_id="C1",
            )
        record = gateway.telemetry()[0]
        self.assertEqual(record["http_status"], 400)
        self.assertEqual(record["query_id"], "Q1")
        self.assertEqual(record["concept_id"], "C1")
        self.assertEqual(record["x_error"]["title"], "Invalid Request")
        self.assertEqual(record["x_error"]["errors"][0]["parameter"], "tweet.fields")
        self.assertNotIn("fixture-secret", json.dumps(record))
        self.assertNotIn("Authorization", json.dumps(record))

    def test_credentials_load_without_printing_secret(self):
        stream = io.StringIO()
        with mock.patch.dict(os.environ, {"X_BEARER_TOKEN": "fixture-x-secret", "GEMINI_API_KEY": "fixture-gemini-secret"}, clear=False):
            with redirect_stdout(stream), redirect_stderr(stream):
                values = require_credentials(("X_BEARER_TOKEN", "GEMINI_API_KEY"))
        self.assertTrue(values["X_BEARER_TOKEN"])
        self.assertNotIn("fixture-x-secret", stream.getvalue())
        self.assertNotIn("fixture-gemini-secret", stream.getvalue())

    def test_end_to_end_preserves_provenance_context_exact_once_and_metrics(self):
        posts, context = fixture_objects()
        gateway, transport = FixtureGateway(posts, context), FixtureStructuredTransport()
        with tempfile.TemporaryDirectory() as directory:
            config = make_config(Path(directory) / "run")
            with mock.patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")):
                result = run_diagnostic(config, gateway, make_classifier(transport, batch_size=2), now=datetime(2026, 8, 26, tzinfo=timezone.utc))
            self.assertEqual(result["status"], "COMPLETED")
            with (config.output_dir / "evidence_candidates.csv").open(encoding="utf-8", newline="") as handle:
                evidence = list(csv.DictReader(handle))
            self.assertEqual(len(evidence), 4)
            self.assertEqual(len({row["evidence_id"] for row in evidence}), 4)
            self.assertEqual(sum(len(request.items) for request in transport.requests), 4)
            self.assertTrue(all(row["query_ids"] == "FF01_anchor" for row in evidence))
            reply = next(row for row in evidence if row["post_id"] == "102")
            context_rows = json.loads(reply["context_json"])
            self.assertTrue(any(row["text"] == context.text for row in context_rows))
            self.assertNotIn(context.text, reply["verbatim_evidence"])
            metrics = json.loads((config.output_dir / "metrics.json").read_text())
            self.assertEqual(metrics["substantive_units_classified"], 4)
            self.assertLessEqual(metrics["largest_conversation_concentration_percent"], 25)
            self.assertEqual(metrics["conversation_count"], 4)
            self.assertFalse(any("author" in key for key in metrics))
            telemetry = json.loads((config.output_dir / "telemetry.json").read_text())
            self.assertEqual(telemetry["x"]["search_result_post_resources"], len(posts))
            self.assertEqual(telemetry["x"]["lookup_post_resources"], 1)
            self.assertEqual(telemetry["x"]["user_resources"], 0)
            self.assertAlmostEqual(telemetry["x"]["estimated_x_cost_usd"], 0.035)
            self.assertEqual((config.output_dir / "notebooklm_verified_primary.csv").read_text().count("\n"), 1)

    def test_x_resource_spend_guard_stops_before_gemini(self):
        posts, context = fixture_objects()
        class ExpensiveGateway(FixtureGateway):
            def telemetry(self):
                rows = list(super().telemetry())
                if rows:
                    rows[0] = {
                        **rows[0], "search_result_post_resources": 1000,
                        "total_post_resources_observed": 1000,
                    }
                return rows
        transport = FixtureStructuredTransport()
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ProviderSpendLimitError):
                run_diagnostic(
                    make_config(Path(directory) / "run"),
                    ExpensiveGateway(posts, context), make_classifier(transport),
                )
        self.assertEqual(transport.requests, [])

    def test_classification_payload_keeps_context_structured(self):
        posts, context = fixture_objects(); transport = FixtureStructuredTransport()
        with tempfile.TemporaryDirectory() as directory:
            run_diagnostic(make_config(Path(directory) / "run"), FixtureGateway(posts, context), make_classifier(transport))
        reply_item = next(item for request in transport.requests for item in request.items if item["object_type"] == "REPLY")
        self.assertTrue(reply_item["verbatim_evidence"].startswith("Same here"))
        self.assertIn(reply_item["context_objects"][0]["role"], {"PARENT", "ROOT"})
        self.assertNotIn(reply_item["context_objects"][0]["text"], reply_item["verbatim_evidence"])

    def test_human_review_and_verified_primary_notebook_export(self):
        posts, context = fixture_objects()
        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            run_diagnostic(make_config(run_dir), FixtureGateway(posts, context), make_classifier())
            review_path = run_dir / "human_review.csv"
            with review_path.open(encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle)); columns = list(rows[0])
            self.assertTrue(all(row["relevance"] == "PRIMARY" for row in rows if row["review_sample_reason"] == "ALL_MODEL_PRIMARY"))
            rows[0]["human_verified_primary"] = "YES"
            with review_path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=columns); writer.writeheader(); writer.writerows(rows)
            output = run_dir / "notebooklm_verified_primary.csv"
            self.assertEqual(finalize_notebooklm_export(review_path, output), 1)
            with output.open(encoding="utf-8", newline="") as handle:
                notebook_rows = list(csv.DictReader(handle))
            self.assertEqual(notebook_rows[0]["VERBATIM_EVIDENCE"], rows[0]["verbatim_evidence"])
            self.assertNotIn("relevance", notebook_rows[0])
            self.assertNotIn("author_reference", notebook_rows[0])
            self.assertEqual(
                notebook_rows[0]["independence_unit_id"],
                f"X-CONVERSATION:{notebook_rows[0]['conversation_id']}",
            )

    def test_complete_fixture_run_never_uses_urlopen(self):
        posts, context = fixture_objects()
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(urllib.request, "urlopen", side_effect=AssertionError("network forbidden")):
                result = run_diagnostic(make_config(Path(directory) / "run"), FixtureGateway(posts, context), make_classifier())
        self.assertEqual(result["status"], "COMPLETED")


if __name__ == "__main__":
    unittest.main()
