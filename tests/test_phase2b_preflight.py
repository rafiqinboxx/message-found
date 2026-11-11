from __future__ import annotations

import copy
import io
import json
from pathlib import Path
import time
import unittest
import urllib.error
import urllib.parse
import uuid

from audience_intelligence.app.live_safety import KnownDispatchFailure, SafetyError
from audience_intelligence.app.live_integration import GuardedSol, GuardedX, pack_x_sol_batches
from audience_intelligence.app.x_sol_diagnostic import (
    DiagnosticSession, DiagnosticTransports, LIVE_AUTHORIZATION, OPENAI_ENDPOINT,
    OpenAIRawSender, XRawReadSender, X_FULL_ARCHIVE_MIN_START_INTERVAL_SECONDS,
    load_config, main, validate_diagnostic_config,
)
from audience_intelligence.x_diagnostic.transport import FULL_ARCHIVE_ENDPOINT, LOOKUP_ENDPOINT, POST_FIELDS
from audience_intelligence.x_diagnostic.classifier import XEvidenceClassifier
from audience_intelligence.x_diagnostic.models import EvidenceUnit, XPost

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/x_sol_diagnostic_phase2b.json"
QA_ROOT = ROOT / "var/live_validation/phase2b_20260906"


class FakeResponse:
    status = 200
    def __init__(self, payload): self.payload = payload
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self): return json.dumps(self.payload).encode()


class FakeDiagnosticProviders:
    def __init__(self): self.calls = []
    def x(self, endpoint, params):
        self.calls.append(("X", endpoint, dict(params)))
        if endpoint == LOOKUP_ENDPOINT:
            return {"data": [self._post(item, "India debt context for " + item)
                             for item in str(params["ids"]).split(",")], "meta": {}}
        query = str(params["query"])
        if "is:quote" in query:
            role, base = "quote", 3000
        elif "is:reply" in query:
            role, base = "reply", 2000 if "conversation_id:" not in query else 4000
        else:
            role, base = "original", 1000
        rows = []
        for offset in range(3):
            post_id = str(base + offset)
            reference = []
            conversation_id = post_id
            if role == "reply":
                conversation_id = str(9000 + offset)
                reference = [{"type": "replied_to", "id": conversation_id}]
            if role == "quote":
                reference = [{"type": "quoted", "id": str(8000 + offset)}]
            rows.append(self._post(post_id,
                f"In India my loan EMI changed my monthly choices, unique case {post_id}.",
                conversation_id=conversation_id, references=reference))
        return {"data": rows, "meta": {}}
    def _post(self, post_id, text, *, conversation_id=None, references=()):
        return {"id": str(post_id), "text": text, "created_at": "2026-07-01T00:00:00Z",
            "conversation_id": str(conversation_id or post_id), "author_id": "a" + str(post_id),
            "lang": "en", "referenced_tweets": list(references),
            "public_metrics": {"reply_count": 1}}
    def sol(self, payload):
        self.calls.append(("SOL", dict(payload)))
        items = json.loads(payload["input"])["evidence_units"]
        rows = [{"item_id": item["item_id"], "relevance": "PRIMARY", "evidence_basis": "DIRECT",
                 "richness": "MEDIUM", "language": "English", "consequence_or_outcome": "YES",
                 "reason_short": "bounded fake lived experience"} for item in items]
        return {"model": "gpt-5.6-sol", "status": "completed",
                "output_text": json.dumps({"classifications": rows}),
                "usage": {"input_tokens": 100, "output_tokens": 100}}


class Phase2BPreflightTests(unittest.TestCase):
    def setUp(self):
        QA_ROOT.mkdir(parents=True, exist_ok=True)
        self.config = load_config(CONFIG)

    def path(self, suffix): return QA_ROOT / (uuid.uuid4().hex + suffix)

    def test_default_preflight_does_not_load_credentials_or_network(self):
        validate_diagnostic_config(self.config)
        with self.assertRaises(SafetyError):
            DiagnosticTransports.real_from_environment(self.config, self.path(".env"))
        result = main(["--config", str(CONFIG), "--database", str(self.path(".sqlite3")),
                       "--output-root", str(self.path("-runs"))])
        self.assertEqual(result, 0)

    def test_exact_model_endpoints_prices_cap_and_no_retry(self):
        self.assertEqual(self.config["model"], "gpt-5.6-sol")
        self.assertEqual(self.config["endpoints"]["openai"], OPENAI_ENDPOINT)
        self.assertEqual(self.config["endpoints"]["x_search"], FULL_ARCHIVE_ENDPOINT)
        self.assertEqual(self.config["endpoints"]["x_lookup"], LOOKUP_ENDPOINT)
        self.assertEqual(self.config["limits"]["microusd"], 2_000_000)
        self.assertEqual(self.config["limits"]["posts"], 50)
        self.assertEqual(self.config["maximum_retries"], 0)
        pricing, limits = self.config["pricing"], self.config["limits"]
        x_reserve = limits["posts"] * pricing["x_post_microusd"]
        sol_reserve = limits["requests"]["SOL"] * (
            limits["max_input_tokens"] * pricing["input_microusd_per_token"]
            + limits["max_output_tokens"] * pricing["output_microusd_per_token"])
        self.assertEqual(x_reserve, 250_000)
        self.assertEqual(sol_reserve, 640_000)
        self.assertEqual(x_reserve + sol_reserve, 890_000)
        self.assertLessEqual(x_reserve + sol_reserve, limits["microusd"])
        self.assertEqual(pricing["cached_input_microusd_per_token"], 0.4)
        self.assertEqual(pricing["cache_write_microusd_per_token"], 5)
        self.assertEqual(pricing["reasoning_billed_as"], "output_tokens")
        bad = copy.deepcopy(self.config); bad["limits"]["microusd"] += 1
        with self.assertRaises(SafetyError): validate_diagnostic_config(bad)

    def test_real_x_request_is_read_only_bounded_and_has_reference_fields(self):
        seen = []
        sender = XRawReadSender("test-only-token", timeout_seconds=30,
                                opener=lambda request, timeout: seen.append((request, timeout)) or FakeResponse({"data": []}))
        sender(FULL_ARCHIVE_ENDPOINT, {"query": "debt -is:retweet -is:reply -is:quote",
            "start_time": "2025-01-01T00:00:00Z", "end_time": "2026-01-01T00:00:00Z",
            "max_results": "10", "post.fields": POST_FIELDS})
        request, timeout = seen[0]
        parsed = urllib.parse.urlparse(request.full_url)
        params = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(request.method, "GET"); self.assertEqual(timeout, 30)
        self.assertEqual(parsed.scheme + "://" + parsed.netloc + parsed.path, FULL_ARCHIVE_ENDPOINT)
        self.assertEqual(params["max_results"], ["10"])
        self.assertIn("referenced_tweets", params["post.fields"][0])
        self.assertNotIn("expansions", params); self.assertNotIn("user.fields", params)

    def test_real_sol_request_payload_is_exact_and_one_attempt(self):
        seen = []
        sender = OpenAIRawSender("test-only-key", endpoint=OPENAI_ENDPOINT, timeout_seconds=30,
            opener=lambda request, timeout: seen.append((request, timeout)) or FakeResponse({"ok": True}))
        payload = {"model": "gpt-5.6-sol", "store": False, "reasoning": {"effort": "medium"},
                   "text": {"verbosity": "low", "format": {"type": "json_schema"}},
                   "input": "{}", "max_output_tokens": 12000}
        self.assertEqual(sender(payload), {"ok": True})
        request, timeout = seen[0]
        self.assertEqual(request.full_url, OPENAI_ENDPOINT); self.assertEqual(request.method, "POST")
        self.assertEqual(timeout, 30); self.assertEqual(json.loads(request.data), payload)
        self.assertEqual(len(seen), 1)

    def test_terminal_http_and_timeout_are_distinguishable(self):
        error = urllib.error.HTTPError(OPENAI_ENDPOINT, 403, "forbidden", {}, io.BytesIO(b"{}"))
        sender = OpenAIRawSender("test-only-key", endpoint=OPENAI_ENDPOINT, timeout_seconds=30,
                                 opener=lambda request, timeout: (_ for _ in ()).throw(error))
        payload = {"model": "gpt-5.6-sol", "store": False, "reasoning": {"effort": "medium"},
                   "text": {"verbosity": "low"}}
        with self.assertRaises(KnownDispatchFailure): sender(payload)
        timeout_sender = XRawReadSender("test-only-token", timeout_seconds=30,
            opener=lambda request, timeout: (_ for _ in ()).throw(TimeoutError("offline fake timeout")))
        with self.assertRaises(TimeoutError):
            timeout_sender(FULL_ARCHIVE_ENDPOINT, {"query": "debt -is:retweet", "max_results": "10",
                                                    "post.fields": POST_FIELDS})

    def test_sol_transport_timeout_and_sanitized_failure_diagnostics(self):
        self.assertEqual(self.config["limits"]["request_timeout"], 30)
        self.assertEqual(self.config["limits"]["sol_request_timeout"], 300)
        self.assertEqual(self.config["limits"]["duration_seconds"], 900)
        self.assertEqual(self.config["limits"]["requests"]["SOL"], 2)
        self.assertEqual(self.config["maximum_retries"], 0)
        payload = {
            "model": "gpt-5.6-sol", "store": False,
            "reasoning": {"effort": "medium"}, "text": {"verbosity": "low"},
        }
        secret = "RAW_SOL_TRANSPORT_SECRET"

        timeout_session = DiagnosticSession(
            self.config, self.path(".sqlite3"), self.path("-runs"),
            DiagnosticTransports(lambda request: {}, lambda endpoint, request: {}),
        )
        timeout_project = timeout_session.project_id()
        timeout_values = iter((100.0, 400.025))
        observed_timeouts = []

        def timeout_opener(request, timeout):
            observed_timeouts.append(timeout)
            raise TimeoutError(secret)

        timeout_sender = OpenAIRawSender(
            "test-only-key", endpoint=OPENAI_ENDPOINT, timeout_seconds=300,
            opener=timeout_opener, monotonic=lambda: next(timeout_values),
        )
        exposure = timeout_session.runtime.exposure(
            microusd=100, input_tokens=1, output_tokens=1, timeout=300,
        )
        with timeout_session.runtime.ledger(timeout_project).owner():
            with self.assertRaisesRegex(SafetyError, "unknown transport outcome; no retry"):
                timeout_session.runtime.ledger(timeout_project).execute(
                    "sol-timeout", "SOL", payload, exposure,
                    lambda: timeout_sender(payload), lambda raw: {}, lambda raw: None,
                )
        self.assertEqual(observed_timeouts, [300])
        with timeout_session.database.connect() as connection:
            timeout_attempt = dict(connection.execute(
                "SELECT status,error,response_json,usage_json,held_microusd FROM live_attempts"
            ).fetchone())
        self.assertEqual(json.loads(timeout_attempt["error"]), {
            "elapsed_ms": 300025,
            "failure": "AMBIGUOUS_TRANSPORT_OUTCOME",
            "transport_category": "TIMEOUT",
        })
        self.assertEqual(timeout_attempt["status"], "AMBIGUOUS")
        self.assertEqual(timeout_attempt["held_microusd"], 100)
        self.assertIsNone(timeout_attempt["response_json"])
        self.assertIsNone(timeout_attempt["usage_json"])

        http_session = DiagnosticSession(
            self.config, self.path(".sqlite3"), self.path("-runs"),
            DiagnosticTransports(lambda request: {}, lambda endpoint, request: {}),
        )
        http_project = http_session.project_id()
        http_values = iter((10.0, 10.125))
        http_error = urllib.error.HTTPError(
            OPENAI_ENDPOINT, 429, "rate limited",
            {"x-request-id": "safe-request-123", "authorization": "Bearer " + secret},
            io.BytesIO(secret.encode()),
        )
        http_sender = OpenAIRawSender(
            "test-only-key", endpoint=OPENAI_ENDPOINT, timeout_seconds=300,
            opener=lambda request, timeout: (_ for _ in ()).throw(http_error),
            monotonic=lambda: next(http_values),
        )
        with http_session.runtime.ledger(http_project).owner():
            with self.assertRaisesRegex(SafetyError, "known provider failure; no retry"):
                http_session.runtime.ledger(http_project).execute(
                    "sol-http", "SOL", payload, exposure,
                    lambda: http_sender(payload), lambda raw: {}, lambda raw: None,
                )
        with http_session.database.connect() as connection:
            http_attempt = dict(connection.execute(
                "SELECT status,error,response_json,usage_json FROM live_attempts"
            ).fetchone())
        self.assertEqual(json.loads(http_attempt["error"]), {
            "elapsed_ms": 125,
            "failure": "KNOWN_TERMINAL_PROVIDER_RESPONSE",
            "http_status": 429,
            "provider_request_id": "safe-request-123",
            "transport_category": "HTTP",
        })
        self.assertEqual(http_attempt["status"], "FAILED_KNOWN")
        self.assertIsNone(http_attempt["response_json"])
        self.assertIsNone(http_attempt["usage_json"])
        persisted = b"".join(
            path.read_bytes()
            for database in (timeout_session.database.path, http_session.database.path)
            for path in database.parent.glob(database.name + "*") if path.is_file()
        )
        self.assertNotIn(secret.encode(), persisted)

    def test_x_terminal_failure_metadata_is_sanitized_durable_and_not_replayed(self):
        database, outputs = self.path(".sqlite3"), self.path("-runs")
        fake = FakeDiagnosticProviders()
        dependencies = DiagnosticTransports(fake.sol, fake.x)
        session = DiagnosticSession(self.config, database, outputs, dependencies)
        project_id = session.project_id()
        token = "test-only-super-secret-token"
        raw_body_secret = "RAW_BODY_SECRET"
        raw_header_secret = "RAW_HEADER_SECRET"
        returned_post_content = "RETURNED_POST_CONTENT"
        response = {
            "title": f"Invalid Request for @private_user bearer {token}",
            "type": "https://api.x.com/2/problems/invalid-request",
            "category": "invalid_request",
            "parameter": f"query value {raw_body_secret}",
            "detail": raw_body_secret,
            "data": [{"text": returned_post_content}],
        }
        headers = {
            "x-transaction-id": "req-safe-123",
            "x-rate-limit-limit": "1",
            "x-rate-limit-remaining": "0",
            "x-rate-limit-reset": "1790000000",
            "x-secret": raw_header_secret,
            "authorization": "Bearer " + token,
        }
        dispatches = []
        sleeps = []
        fake_now = [100.0]

        def monotonic():
            return fake_now[0]

        def sleeper(seconds):
            sleeps.append(seconds)
            fake_now[0] += seconds

        def terminal_response(request, timeout):
            dispatches.append((request.method, timeout, monotonic()))
            if len(dispatches) == 1:
                return FakeResponse({"data": []})
            raise urllib.error.HTTPError(
                request.full_url, 400, "bad request", headers,
                io.BytesIO(json.dumps(response).encode("utf-8")),
            )

        sender = XRawReadSender(token, timeout_seconds=30, opener=terminal_response,
                                monotonic=monotonic, sleeper=sleeper)
        request = {
            "query": "debt is:reply -is:retweet",
            "start_time": "2025-01-01T00:00:00Z",
            "end_time": "2026-01-01T00:00:00Z",
            "max_results": "10",
            "post.fields": POST_FIELDS,
        }
        original_request = dict(request)
        original_request["query"] = "debt -is:retweet -is:reply -is:quote"
        sender(FULL_ARCHIVE_ENDPOINT, original_request)
        exposure = session.runtime.exposure(microusd=50_000, posts=10)
        ledger = session.runtime.ledger(project_id)
        with ledger.owner():
            with self.assertRaisesRegex(SafetyError, "known provider failure; no retry"):
                ledger.execute(
                    "x-observability", "X", request, exposure,
                    lambda: sender(FULL_ARCHIVE_ENDPOINT, request),
                    lambda raw: {}, lambda raw: None,
                )
        self.assertEqual(len(dispatches), 2)
        self.assertEqual(sleeps, [X_FULL_ARCHIVE_MIN_START_INTERVAL_SECONDS])
        self.assertEqual(dispatches[1][2] - dispatches[0][2],
                         X_FULL_ARCHIVE_MIN_START_INTERVAL_SECONDS)

        reopened = DiagnosticSession(self.config, database, outputs, dependencies)
        reopened_project_id = reopened.project_id()
        self.assertEqual(reopened_project_id, project_id)
        reopened_ledger = reopened.runtime.ledger(reopened_project_id)
        with reopened_ledger.owner():
            with self.assertRaisesRegex(SafetyError, "attempt is not safe to replay: FAILED_KNOWN"):
                reopened_ledger.execute(
                    "x-observability", "X", request, exposure,
                    lambda: dispatches.append(("SECOND", 0)),
                    lambda raw: {}, lambda raw: None,
                )
        self.assertEqual(len(dispatches), 2)

        with reopened.database.connect() as connection:
            attempt = dict(connection.execute(
                "SELECT status,error,response_json,held_microusd FROM live_attempts "
                "WHERE project_id=? AND operation_key='x-observability'", (project_id,),
            ).fetchone())
        details = json.loads(attempt["error"])
        self.assertEqual(details, {
            "category": "invalid_request",
            "failure": "KNOWN_TERMINAL_PROVIDER_RESPONSE",
            "http_status": 400,
            "parameter": "[REDACTED]",
            "provider_request_id": "req-safe-123",
            "title": "Invalid Request for [REDACTED] [REDACTED]",
            "type": "https://api.x.com/2/problems/invalid-request",
            "x-rate-limit-limit": "1",
            "x-rate-limit-remaining": "0",
            "x-rate-limit-reset": "1790000000",
        })
        self.assertEqual(attempt["status"], "FAILED_KNOWN")
        self.assertEqual(attempt["held_microusd"], 50_000)
        self.assertIsNone(attempt["response_json"])
        persisted_bytes = b"".join(
            path.read_bytes() for path in database.parent.glob(database.name + "*") if path.is_file()
        )
        for forbidden in (token, raw_body_secret, raw_header_secret,
                          returned_post_content, "private_user"):
            self.assertNotIn(forbidden.encode("utf-8"), persisted_bytes)

    def test_x_empty_success_reconciles_zero_and_malformed_stays_ambiguous(self):
        params = {
            "query": "fixed offline query",
            "start_time": "2025-01-01T00:00:00Z",
            "end_time": "2026-01-01T00:00:00Z",
            "max_results": "10",
            "post.fields": POST_FIELDS,
        }
        responses = iter([
            {"meta": {"result_count": 0}},
            {"data": [], "meta": {"result_count": 0}},
        ])
        dispatches = []

        def successful_x(endpoint, request):
            dispatches.append((endpoint, dict(request)))
            return next(responses)

        session = DiagnosticSession(
            self.config, self.path(".sqlite3"), self.path("-runs"),
            DiagnosticTransports(lambda payload: {}, successful_x),
        )
        project_id = session.project_id()
        gateway = GuardedX(session.runtime, project_id)
        with session.runtime.ledger(project_id).owner():
            gateway._get(FULL_ARCHIVE_ENDPOINT, params)
            next_params = dict(params); next_params["query"] = "fixed next-stage query"
            gateway._get(FULL_ARCHIVE_ENDPOINT, next_params)
        self.assertEqual(len(dispatches), 2)
        with session.database.connect() as connection:
            attempts = [dict(row) for row in connection.execute(
                "SELECT status,held_microusd,usage_json FROM live_attempts ORDER BY rowid"
            )]
        self.assertEqual([row["status"] for row in attempts],
                         ["SUCCEEDED_RECONCILED", "SUCCEEDED_RECONCILED"])
        self.assertEqual([row["held_microusd"] for row in attempts], [0, 0])
        self.assertTrue(all(json.loads(row["usage_json"])["posts"] == 0 for row in attempts))

        bad_responses = {
            "positive": {"meta": {"result_count": 1}},
            "missing": {"meta": {}},
            "malformed": {"meta": {"result_count": "0"}},
            "provider_error": {"meta": {"result_count": 0}, "errors": [{"title": "error"}]},
        }
        for label, response in bad_responses.items():
            with self.subTest(label=label):
                bad_session = DiagnosticSession(
                    self.config, self.path(".sqlite3"), self.path("-runs"),
                    DiagnosticTransports(lambda payload: {}, lambda endpoint, request: response),
                )
                bad_project = bad_session.project_id()
                bad_gateway = GuardedX(bad_session.runtime, bad_project)
                with bad_session.runtime.ledger(bad_project).owner():
                    with self.assertRaisesRegex(SafetyError, "unknown usage; reservation retained"):
                        bad_gateway._get(FULL_ARCHIVE_ENDPOINT, params)
                with bad_session.database.connect() as connection:
                    attempt = dict(connection.execute(
                        "SELECT status,held_microusd FROM live_attempts"
                    ).fetchone())
                self.assertEqual(attempt["status"], "AMBIGUOUS")
                self.assertEqual(attempt["held_microusd"], 50_000)

    def test_x_partial_lookup_accepts_only_fully_accounted_item_errors(self):
        params = {"ids": "101,102,103", "post.fields": POST_FIELDS}
        unsafe_detail = "RAW_ERROR_DETAIL_FOR_@private_user"
        valid = {
            "data": [{"id": "101"}, {"id": "102"}],
            "errors": [{
                "resource_id": "103", "resource_type": "tweet", "parameter": "id",
                "title": "Not Found Error", "type": "resource-not-found",
                "detail": unsafe_detail,
            }],
        }
        session = DiagnosticSession(
            self.config, self.path(".sqlite3"), self.path("-runs"),
            DiagnosticTransports(lambda payload: {}, lambda endpoint, request: valid),
        )
        project_id = session.project_id()
        gateway = GuardedX(session.runtime, project_id)
        with session.runtime.ledger(project_id).owner():
            posts = gateway.lookup_posts(["101", "102", "103"])
        self.assertEqual([post.post_id for post in posts], ["101", "102"])
        with session.database.connect() as connection:
            attempt = dict(connection.execute(
                "SELECT status,held_microusd,usage_json,response_json FROM live_attempts"
            ).fetchone())
        persisted = json.loads(attempt["response_json"])
        self.assertEqual(attempt["status"], "SUCCEEDED_RECONCILED")
        self.assertEqual(attempt["held_microusd"], 10_000)
        self.assertEqual(json.loads(attempt["usage_json"])["posts"], 2)
        self.assertEqual(set(persisted), {"data", "x_item_error_category_counts"})
        self.assertEqual(persisted["x_item_error_category_counts"], {"NOT_FOUND": 1})
        persisted_files = b"".join(
            path.read_bytes() for path in session.database.path.parent.glob(
                session.database.path.name + "*"
            ) if path.is_file()
        )
        self.assertNotIn(unsafe_detail.encode(), persisted_files)

        unsafe_cases = {
            "duplicate_data": {
                "data": [{"id": "101"}, {"id": "101"}],
                "errors": [{"resource_id": "102"}, {"resource_id": "103"}],
            },
            "unexpected_data": {
                "data": [{"id": "101"}, {"id": "999"}],
                "errors": [{"resource_id": "102"}, {"resource_id": "103"}],
            },
            "malformed_error": {
                "data": [{"id": "101"}, {"id": "102"}],
                "errors": [{"title": "Not Found Error", "detail": unsafe_detail}],
            },
            "unaccounted_id": {
                "data": [{"id": "101"}],
                "errors": [{"resource_id": "102", "detail": unsafe_detail}],
            },
            "global_error": {
                "data": [{"id": "101"}, {"id": "102"}],
                "errors": [{"resource_id": "103", "title": "Not Found Error"}],
                "title": "Global provider error", "detail": unsafe_detail,
            },
        }
        for label,response in unsafe_cases.items():
            with self.subTest(label=label):
                bad_session = DiagnosticSession(
                    self.config, self.path(".sqlite3"), self.path("-runs"),
                    DiagnosticTransports(lambda payload: {}, lambda endpoint, request: response),
                )
                bad_project = bad_session.project_id()
                bad_gateway = GuardedX(bad_session.runtime,bad_project)
                with bad_session.runtime.ledger(bad_project).owner():
                    with self.assertRaisesRegex(SafetyError,"unknown transport outcome; no retry"):
                        bad_gateway.lookup_posts(["101", "102", "103"])
                with bad_session.database.connect() as connection:
                    bad_attempt = dict(connection.execute(
                        "SELECT status,held_microusd,response_json FROM live_attempts"
                    ).fetchone())
                self.assertEqual(bad_attempt["status"],"AMBIGUOUS")
                self.assertEqual(bad_attempt["held_microusd"],15_000)
                self.assertIsNone(bad_attempt["response_json"])
                bad_files = b"".join(
                    path.read_bytes() for path in bad_session.database.path.parent.glob(
                        bad_session.database.path.name + "*"
                    ) if path.is_file()
                )
                self.assertNotIn(unsafe_detail.encode(),bad_files)

    def test_sol_token_aware_batches_are_complete_bounded_and_preflighted(self):
        def records(count, text_size):
            return [EvidenceUnit(
                evidence_id=f"item-{index}",
                post=XPost(
                    post_id=str(index), text=f"case {index} " + "x" * text_size,
                    created_at="2026-01-01T00:00:00Z", conversation_id=str(index),
                    query_ids=("fixed_query",), concept_ids=("fixed_concept",),
                ),
            ) for index in range(count)]

        fake = FakeDiagnosticProviders()
        session = DiagnosticSession(
            self.config, self.path(".sqlite3"), self.path("-runs"),
            DiagnosticTransports(fake.sol, fake.x),
        )
        project_id = session.project_id()
        transport = GuardedSol(session.runtime, project_id, "x")
        classifier = XEvidenceClassifier(
            transport, provider="openai", model="gpt-5.6-sol",
            operating_profile=self.config["profile"], batch_size=50,
            maximum_retries=0, request_timeout_seconds=30, spend_ceiling_usd=2.0,
        )
        admitted = records(25, 600)
        pack_args = dict(
            topic="Financial Freedom", market="India",
            company_name="Demo Financial Services Company", sector_context="Financial services",
            maximum_input_tokens=20_000, maximum_requests=2,
            maximum_total_input_tokens=40_000,
        )
        batches = pack_x_sol_batches(admitted, classifier, transport, **pack_args)
        self.assertEqual(len(batches), 2)
        self.assertTrue(all(tokens <= 20_000 for _, tokens in batches))
        self.assertLessEqual(sum(tokens for _, tokens in batches), 40_000)
        self.assertEqual(
            [item.evidence_id for batch, _ in batches for item in batch],
            [item.evidence_id for item in admitted],
        )
        results = []
        with session.runtime.ledger(project_id).owner():
            for batch, _tokens in batches:
                results.extend(classifier.classify(
                    batch, topic=pack_args["topic"], market=pack_args["market"],
                    company_name=pack_args["company_name"],
                    sector_context=pack_args["sector_context"],
                ))
        self.assertEqual([row.evidence_id for row in results],
                         [item.evidence_id for item in admitted])
        self.assertEqual(sum(call[0] == "SOL" for call in fake.calls), 2)

        dispatched = len(fake.calls)
        with self.assertRaisesRegex(SafetyError, "one admitted record exceeds"):
            pack_x_sol_batches(records(1, 30_000), classifier, transport, **pack_args)
        with self.assertRaisesRegex(SafetyError, "bounded Sol batch capacity"):
            pack_x_sol_batches(records(50, 600), classifier, transport, **pack_args)
        self.assertEqual(len(fake.calls), dispatched)

    def test_fake_diagnostic_persists_surfaces_attempts_and_resumes(self):
        fake = FakeDiagnosticProviders()
        dependencies = DiagnosticTransports(fake.sol, fake.x)
        database, outputs = self.path(".sqlite3"), self.path("-runs")
        session = DiagnosticSession(self.config, database, outputs, dependencies, clock=lambda: time.time())
        first = session.run()
        self.assertEqual(first["status"], "EXHAUSTED_PARTIAL")
        self.assertLessEqual(first["evidence_count"], 50)
        self.assertLessEqual(sum(call[0] == "X" for call in fake.calls), 5)
        self.assertLessEqual(sum(call[0] == "SOL" for call in fake.calls), 2)
        sol_payloads = [call[1] for call in fake.calls if call[0] == "SOL"]
        self.assertTrue(sol_payloads)
        self.assertTrue(all(payload["model"] == "gpt-5.6-sol" and payload["store"] is False
                            and payload["max_output_tokens"] == 12000
                            and payload["text"]["format"]["strict"] is True for payload in sol_payloads))
        evidence = session.repository.all_evidence(first["project_id"])
        surfaces = set()
        for row in evidence:
            provenance = json.loads(row["query_provenance_json"])
            if any(item.endswith("_anchor") for item in provenance): surfaces.add("ORIGINAL")
            if any(item.endswith(("_reply_supplement", "_conversation_replies")) for item in provenance): surfaces.add("REPLY")
            if any(item.endswith("_quote") for item in provenance): surfaces.add("QUOTE")
            self.assertNotIn("fixture", row["config_version"])
            self.assertEqual(row["model_version"], "gpt-5.6-sol")
        self.assertEqual(surfaces, {"ORIGINAL", "REPLY", "QUOTE"})
        calls = len(fake.calls)
        reopened = DiagnosticSession(self.config, database, outputs, dependencies, clock=lambda: time.time())
        self.assertEqual(reopened.run()["evidence_count"], first["evidence_count"])
        self.assertEqual(len(fake.calls), calls)
        with reopened.database.connect() as connection:
            attempts = [dict(row) for row in connection.execute("SELECT * FROM live_attempts")]
            run = dict(connection.execute("SELECT * FROM live_runs").fetchone())
        self.assertTrue(attempts and all(row["status"] == "SUCCEEDED_RECONCILED" for row in attempts))
        self.assertLessEqual(sum(json.loads(row["exposure_json"])["posts"] for row in attempts), 50)
        self.assertIn("start", json.loads(run["window_json"])); self.assertIn("end", json.loads(run["window_json"]))

    def test_ledger_records_known_failure_and_ambiguous_timeout_without_retry(self):
        fake = FakeDiagnosticProviders()
        dependencies = DiagnosticTransports(fake.sol, fake.x)
        session = DiagnosticSession(self.config, self.path(".sqlite3"), self.path("-runs"), dependencies)
        project_id = session.project_id(); ledger = session.runtime.ledger(project_id)
        exposure = session.runtime.exposure(microusd=100, input_tokens=1, output_tokens=1)
        with ledger.owner():
            with self.assertRaises(SafetyError):
                ledger.execute("known", "SOL", {}, exposure,
                    lambda: (_ for _ in ()).throw(KnownDispatchFailure("known")), lambda raw: {}, lambda raw: None)
        with session.database.connect() as connection:
            known = dict(connection.execute("SELECT * FROM live_attempts WHERE operation_key='known'").fetchone())
        self.assertEqual(known["status"], "FAILED_KNOWN"); self.assertEqual(known["held_microusd"], 100)

        # Use a fresh project: a known failure correctly blocks all later paid dispatch.
        session2 = DiagnosticSession(self.config, self.path(".sqlite3"), self.path("-runs"), dependencies)
        project2 = session2.project_id(); ledger2 = session2.runtime.ledger(project2)
        with ledger2.owner():
            with self.assertRaises(SafetyError):
                ledger2.execute("timeout", "SOL", {}, exposure,
                    lambda: (_ for _ in ()).throw(TimeoutError("fake timeout")), lambda raw: {}, lambda raw: None)
        with session2.database.connect() as connection:
            timeout = dict(connection.execute("SELECT * FROM live_attempts WHERE operation_key='timeout'").fetchone())
        self.assertEqual(timeout["status"], "AMBIGUOUS"); self.assertEqual(timeout["held_microusd"], 100)

    def test_two_dollar_cap_denies_before_dispatch(self):
        fake = FakeDiagnosticProviders()
        session = DiagnosticSession(self.config, self.path(".sqlite3"), self.path("-runs"),
                                    DiagnosticTransports(fake.sol, fake.x))
        project_id = session.project_id(); ledger = session.runtime.ledger(project_id)
        called = []
        exposure = session.runtime.exposure(microusd=2_000_001)
        with ledger.owner():
            with self.assertRaisesRegex(SafetyError, "monetary cap"):
                ledger.execute("over-cap", "X", {}, exposure, lambda: called.append(True),
                               lambda raw: {}, lambda raw: None)
        self.assertEqual(called, [])
        with session.database.connect() as connection:
            attempt = dict(connection.execute("SELECT * FROM live_attempts WHERE operation_key='over-cap'").fetchone())
        self.assertEqual(attempt["status"], "DENIED"); self.assertEqual(attempt["held_microusd"], 0)

    def test_verified_pricing_does_not_enable_live_factory(self):
        self.assertTrue(self.config["pricing"]["current_quote_verified"])
        self.assertFalse(self.config["live_execution_enabled"])
        self.assertEqual(self.config["authorization"], "DISABLED")
        with self.assertRaisesRegex(SafetyError, "disabled"):
            validate_diagnostic_config(self.config, require_live=True)
        enabled = copy.deepcopy(self.config)
        enabled["live_execution_enabled"] = True
        enabled["authorization"] = LIVE_AUTHORIZATION
        validate_diagnostic_config(enabled, require_live=True)


if __name__ == "__main__":
    unittest.main()
