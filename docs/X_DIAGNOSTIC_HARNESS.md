# Lean X diagnostic harness

This is an experimental, read-only source diagnostic beside the validated YouTube production
runner. It is not a generalized multi-source engine and does not change YouTube behavior.

## Diagnostic flow

1. Expand six source-neutral Financial Freedom concepts into topical-anchor, supplemental direct-
   reply, and substantive quote-post X queries (18 initial Full-Archive searches).
2. Select up to five topical anchors per concept with observable reply capacity and run one
   bounded, non-lexical `conversation_id` reply search per concept. These searches can find replies
   whose lived-experience language depends on the root post and contains no topic keyword itself.
3. Search a configurable 365-day window without a Recent Search fallback.
   A local query compiler removes unsupported executable symbols, avoids redundant outer grouping,
   and lints every initial query plus the conversation-query template before network execution.
4. Broad discovery requests only scalar Post fields (`id`, text, timestamp, language,
   `conversation_id`, and public metrics), with no expansions. This avoids returning billable User
   or referenced-Post resources for every raw hit. Deduplicate and conservatively remove observable
   noise. Engagement metrics are recorded but do
   not control evidence selection.
5. Select up to 180 evidence units with a soft conversation cap. Author identity is outside this
   first diagnostic; no author field, User expansion, or author-concentration claim is used.
6. Read conversation-root context only for retained replies, capped at 180 Posts and two lookup
   requests, again without expansions. Quote posts must contribute substantive quote text; quoted-
   Post context is intentionally unavailable because relationship IDs are not returned without a
   referenced-Post expansion. This is flagged on affected evidence rows.
7. Classify each evidence unit exactly once with Gemini 3.6 Flash using the existing PRIMARY /
   SECONDARY / LOW, evidence-basis, richness, and language framework.
8. Export every model PRIMARY plus a seeded sample of up to 20 non-PRIMARY rows for human review.
9. A separate local finalize step exports only rows explicitly marked `human_verified_primary=YES`
   to the NotebookLM file.

Evidence and context are separate fields throughout. Context never receives an evidence ID and
never increases the evidence count unless that X post was independently discovered and retained
as its own evidence unit.

`conversation_id` is the diagnostic independence boundary. Multiple evidence IDs may occur in one
conversation, but they are not independent conversation support. Standalone original Posts
naturally use their own Post ID as their conversation ID. The NotebookLM handoff includes Evidence
IDs and conversation IDs, uses a conversation-based independence-unit label, and makes no claim
about independent people or authors. Audience Intelligence can later recompute support from its
own Evidence-ID/conversation-ID store.

## Safety

The X boundary implements only `GET /2/tweets/search/all` and `GET /2/tweets`; there is no write
method. Full-Archive entitlement failures stop the run and never fall back to Recent Search. The
CLI requires `--confirm-live`, loads credentials from `.env` without printing them, and the local
tests replace all provider/X transports with fixtures.

Mechanical X query-parser HTTP 400s may receive at most two semantics-preserving syntax repairs
per logical query. Each repair preserves the safe X error plus original/repaired query, reason,
query/concept IDs, retry count, and a `semantic_research_intent_changed=false` assertion in
`query_repairs.json` and telemetry. Unknown or non-mechanical HTTP 400s stop the run.

## Planned live footprint

- Up to 360 raw search-result post reads: 150 topical anchors, 60 supplemental direct replies,
  90 quote posts, and 60 non-lexical conversation replies.
- Up to 180 context post reads (two lookup batches of at most 100 IDs).
- Zero planned included/referenced Post resources and zero planned User resources.
- 18 initial search requests, up to 6 bounded conversation searches, and up to 2 context lookups:
  26 logical X requests; retries remain separately metered.
- Eight Gemini classification batches for 180 retained evidence units at batch size 25.
- At the confirmed rates of $0.005 per returned Post and $0.010 per returned User, the maximum
  planned X resource estimate is 540 Posts, zero Users, or $2.70. A pre-model guard uses observed
  resource counts and stops before Gemini if observed X cost plus the $2.00 model ceiling would
  exceed the $5.00 total ceiling.
- Gemini TEST spend ceiling: $2.00; maximum planned combined envelope: $4.70; total diagnostic
  configuration ceiling: $5.00.

Telemetry separately counts search-result Posts, lookup Posts, included Posts, and Users. The cost
estimate conservatively counts every observed resource. X's documented 24-hour UTC resource
deduplication may lower billing for repeated resources, but the harness does not assume it.

## Commands (do not run without approval)

Live diagnostic:

```sh
PYTHONPATH=src python3 -m audience_intelligence.x_diagnostic.cli \
  --mode live --confirm-live \
  --config config/x_diagnostic_financial_freedom_india.json
```

After human review:

```sh
PYTHONPATH=src python3 -m audience_intelligence.x_diagnostic.cli \
  --mode finalize-review \
  --review-file outputs/x_financial_freedom_india_01/human_review.csv \
  --notebooklm-output outputs/x_financial_freedom_india_01/notebooklm_verified_primary.csv
```
