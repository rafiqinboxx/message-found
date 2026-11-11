# Four-provider production-funnel benchmark harness

## Purpose and boundary

This harness compares the user experience produced when one assigned model powers every
model-controlled stage of the same frozen Audience Intelligence production funnel. It launches
provider arms concurrently, preserves their independent search plans and evidence corpora, and
reports quality/corpus behavior, reliability, speed and cost without calculating a winner score.

The harness wraps `audience_intelligence.production.ProductionRunner`; it does not copy or fork
the funnel. Search planning, source relevance, breadth, cleanup, one-pass comment analysis,
observation bootstrap, adaptive collection, concentration and evidence semantics remain production
code. Every arm records the same SHA-256 production-code/config fingerprint.

## Provider inventory discovered in this repository

| Provider ID | Repository model ID | Current boundary | Live readiness |
|---|---|---|---|
| `openai` | `gpt-5.6-terra` | Production `SemanticProvider` | Ready at code level |
| `google_gemini` | `gemini-3.6-flash` | Production shared-contract adapter | Ready at code level |
| `anthropic` | `claude-sonnet-5` | Production shared-contract adapter | Ready at code level |
| `xai` | `grok-4.6` | Production shared-contract adapter | Ready at code level |

The PM-approved exact model identifiers are pinned in the provider registry and live template.
Each adapter translates the same production instructions and strict schema into its native API
request; topic interpretation, planning, source relevance and comment-analysis logic are not
provider-specific.

## Shared production provider contract

`production/provider_contract.py` is the single authority for the four V3 instructions and JSON
schemas. `StructuredProductionProvider` builds each operation once, validates strict fields/enums,
and requires every requested `item_id` exactly once with no missing, duplicate or unexpected IDs.
Provider-specific modules only select a native HTTP transport. Malformed output or returned-model
mismatch fails that arm; no item is silently dropped and no fallback exists.

Operating profiles are provider-specific mappings recorded verbatim in manifests and summaries.
They are deliberately not normalized into a false cross-provider “equivalent reasoning” scale.

## Concurrency and isolation

The orchestrator creates one spawned OS process per enabled arm by default. Every process receives one immutable arm
assignment and has its own provider object, YouTube gateway, output directory, checkpoints, timing,
cost ledger, retry/error telemetry and evidence exports. There is no fallback lookup: a builder must
construct the assigned provider/model exactly or that arm receives a DNF.

Arm processes launch in one session and record real launch timestamps and offsets. The parent
monitors independent filesystem progress. A configured no-progress watchdog terminates only the
stalled worker, preserves its checkpoints, and marks `DNF_TIMEOUT_OR_STALL`; siblings continue.

Statuses are deliberately small:

- `COMPLETED`
- `DNF_PROVIDER_FAILURE`
- `DNF_TIMEOUT_OR_STALL`
- `DNF_COST_LIMIT`
- `DNF_SYSTEM_FAILURE`
- `STOPPED_BY_OPERATOR`

## Timing and reliability

Monotonic timing records total arm wall time, logical model-call latencies, YouTube-operation
latencies, major production-stage wall time and optional 100/500/Depth milestones. Reports include
total/average/p50/max model latency and p95 only with at least 20 calls. Model and YouTube waits are
separate, including per-stage wait totals. Retry/backoff, timeout, malformed-response, rate-limit,
provider-error, YouTube retry/error and checkpoint/resume fields remain explicit.

Throughput is calculated from actual arm wall time:

- substantive comments / elapsed minutes
- PRIMARY items / elapsed minutes
- HIGH-richness PRIMARY items / elapsed minutes

Instrumentation is passive: it does not alter batching, decisions, ordering, retries or within-arm
concurrency.

## Cost

Every arm must receive its own explicitly approved benchmark spend ceiling. The old single-provider
$5 validation ceiling is not reused. ProductionRunner accepts the benchmark-approved per-arm TEST
override while keeping the standalone production safety policy intact. Partial spend is retained
for DNF arms and included in overall benchmark R&D spend. No DEMO or COMMERCIAL economics are
inferred.

## Blinded review

After a session, evidence corpora are deterministically assigned `Corpus A` through `Corpus D`.
Blinded CSVs retain verbatim evidence and source provenance but contain no benchmark provider/model
metadata. `benchmark_admin_mapping.json`, stored outside the blinded directory, preserves the real
attribution. NotebookLM is not called by the harness.

## Live safety and unresolved approvals

Fixture mode is the default and never reads credentials. Live mode requires both:

```text
--confirm-live
--confirm-four-provider-benchmark
```

The live template intentionally contains blockers. Before a live benchmark, PM/review must approve:

1. a completely new benchmark topic, target market and Depth;
2. an independent maximum model spend for every arm;
3. request timeout and arm stall/no-progress policy for every arm;
4. a provider-specific reasoning/thinking operating profile for every arm;
5. reviewed per-provider pricing telemetry inputs/basis needed to enforce spend caps;
6. benchmark ID/output directory and administrator blinding seed.

Only after those decisions and a separate execution approval would the command shape be:

```bash
audience-benchmark \
  --mode live \
  --confirm-live \
  --confirm-four-provider-benchmark \
  --config config/four_provider_benchmark.live-approved.json
```

The checked-in template is not live-runnable by design.

## Local integration evidence

The complete fixture benchmark instantiates the real OpenAI, Gemini, Anthropic and xAI production
adapter classes with deterministic local transports. It uses the same `ProductionRunner`, shared
contracts, checkpoints, timing, cost ledgers and exports as live mode. Sockets are blocked in the
adapter/benchmark tests; no connectivity preflight or model-list request is performed.
