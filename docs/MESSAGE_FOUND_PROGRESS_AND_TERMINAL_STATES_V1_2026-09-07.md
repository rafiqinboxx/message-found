# Message Found — Progress and Terminal States V1

**Status:** Approved V1 contract
**Date:** 2026-09-07
**Scope:** Research Progress screen, terminal outcomes, and Progress-versus-Findings routing
**Applies to:** the live product path and the deterministic demonstration path, which are distinguished throughout

This document is the authoritative source for which research outcomes reach Findings, which
remain on Progress, and what each state shows. It consolidates rules previously scattered across
`docs/STAGE1_WALKING_SKELETON.md`, the handovers, and `tests/test_walking_skeleton.py`.

Where this document and an older description disagree, this document controls. It does not
change the V1 downstream generation contract, which remains
`docs/Message_Found_V1_Downstream_Generation_Contract_v1.0_2026-09-07.md`.

## 1. Routing contract

| Outcome | Stored status | Destination |
|---|---|---|
| Requested depth reached and synthesis succeeded | `COMPLETED` | Findings, no warning |
| Genuine source exhaustion below target, evidence-quality threshold passed, synthesis succeeded | `COMPLETED_PARTIAL` | Findings with the approved limited-coverage warning |
| Provider failure, model failure, interruption, cancellation, unsafe/ambiguous state, or insufficient trustworthy evidence | `FAILED`, `CANCELLED`, `RESUMABLE` | Remain on Progress |
| Still running, or a request is merely slow | `QUEUED`, `RUNNING`, `SYNTHESIZING`, `CANCEL_REQUESTED` | Remain on Progress |

**Only a genuinely successful result — whole or partial — may reach Findings.**

Routing requires **both** conditions, never one alone:

1. the project holds usable findings, **and**
2. the project has reached an explicit trustworthy terminal outcome.

A project must never be routed to Findings merely because findings rows exist. Partial
synthesis output belonging to a failed, cancelled or interrupted run is not a product result.

Implemented by `TRUSTWORTHY_TERMINAL_STATES` and `_reached_trustworthy_outcome` in
`src/audience_intelligence/app/workspace_views.py`. `COMPLETED_LIMITED` is included for
forward compatibility; no current path emits it.

### Source-job status versus project status

`EXHAUSTED_PARTIAL` is a **source-job** status, not a project outcome. It means one source
committed all its durable work and ran out of eligible material before meeting its assigned
depth. It is not a failure: an exhausted source may still donate unused depth to the other
source, and a project whose sources are all `COMPLETED` or `EXHAUSTED_PARTIAL` is a successful
partial, not a failed run. Any other job-status mixture yields `FAILED`.

Derived in `Repository.save_findings`:

- combined evidence ≥ requested depth → `COMPLETED`
- otherwise, all jobs in {`COMPLETED`, `EXHAUSTED_PARTIAL`} with at least one `EXHAUSTED_PARTIAL` → `COMPLETED_PARTIAL`
- otherwise → `FAILED`

## 2. Permanent Progress status area

The existing left-column information box is the permanent dynamic status area.

- Its position and dimensions stay stable across every state.
- No new global banner is added above the research summary or the project tabs.
- The right-side stage list stays visible in every state.
- On interruption the stages, confirmed count and bar freeze at their last confirmed values.
- The ETA is removed as soon as it is no longer trustworthy.
- The confirmed count never moves backward and never exceeds the selected depth.

The count is clamped server-side in `Repository.update_approved_demo_progress`
(`min(depth, max(0, analyzed))`) and again in `_progress_payload`, so no client behaviour can
display a regressing or over-target count.

## 3. State-specific behaviour and copy

| State | Treatment | Message | Actions |
|---|---|---|---|
| Normal running | Neutral | "This takes a little while. Grab a coffee or watch something short. We'll keep working. Check back shortly." | Cancel research |
| Slow provider / long in-flight request | Restrained amber | **"A source is taking longer than expected. Research is still running."** | Cancel research |
| Browser disconnection | Amber | **"Connection lost. Research may still be running. We'll reconnect automatically."** | — |
| Recoverable interruption | Interrupted | "Research was interrupted. Your last confirmed progress is saved." | `Resume`/`Retry`, `Back to Your Research` |
| Analysis failed after collection | Interrupted | "Conversation collection is complete, but analysis could not finish." | `Retry analysis`, `Back to Your Research` |
| Cancelled | Neutral terminal | "Cancelled" | `Start again`, `Back to Your Research` |
| Terminal failure / insufficient evidence | Failed | "Research stopped because there was not enough reliable evidence to produce findings." | `Retry`, `Back to Your Research` |

Notes:

- The slow-provider message **must not claim the system is retrying automatically**, because
  V1 performs no automatic paid-provider retry. This corrects earlier copy that did.
- Browser disconnection is a **client** condition. Losing browser connectivity must never be
  interpreted as backend failure; the run may still be progressing. Only browser polling
  reconnects automatically — it is not a provider call.
- Analysis retry reuses the already-collected corpus and must not recollect conversations.
- Cancellation requires confirmation and never produces Findings.
- A terminal failure never produces weak Findings.

## 4. Genuine partial completion

`COMPLETED_PARTIAL` is permitted only when **all four** hold:

1. reasonable discovery routes were genuinely exhausted;
2. actual unique conversations remain below the requested depth;
3. the evidence-quality threshold passed;
4. synthesis completed successfully.

The approved pale-yellow warning then appears beneath the project tabs, stating the actual and
requested counts and never implying the requested depth was reached:

> **Available conversations exhausted** — This project analyzed N unique saved conversations
> against the requested M. Findings remain available without duplicating evidence.

Gated by `_has_persisted_coverage_gap`, which additionally requires a persisted
`exhaustion_reason` on at least one job, so the warning cannot be shown speculatively.

## 5. Retry policy — safety decision

**V1 has zero automatic paid-provider retries and zero automatic top-ups.**

- A `Retry` button starts a **new user-authorized attempt**. Before dispatch it must pass the
  applicable authorization, replay-prevention, request-count and spend checks again, exactly as
  a first attempt would. A retry is never a privileged path.
- A timeout, ambiguous attempt, or unknown provider state never authorizes another call.
- Automatic **browser polling** reconnection is permitted because it issues no provider call.
- No fail-closed behaviour may be weakened to make a retry succeed.

Enforced by `DispatchLedger` in `src/audience_intelligence/app/live_safety.py`: reservation is
atomic and precedes dispatch, and ambiguous attempts retain conservative exposure.

## 6. Live product versus deterministic demonstration

These two paths share every routing rule above and differ only in where their timing and
content come from.

| Aspect | Live / provider-backed | Deterministic demonstration |
|---|---|---|
| `execution_mode` | `LIVE_VALIDATION` | `DEMO` |
| Stage timing | Genuine runtime events only; **no artificial timing** | Persisted checkpoint schedule, ~36 s total |
| Evidence and findings | Real provider results | Curated approved fixture, ten findings |
| Depth behaviour | Real capacity governs; partial is a real possible outcome | Completes exactly at the selected depth |
| Provenance | Live provenance | Durable non-live `DEMO` provenance |
| Cost | Metered and capped | $0, no provider call |

Hard separations:

- Demonstration fixtures may never enter a live project. `SolFindingsProvider` rejects any
  corpus row whose `config_version` is not `live:`-prefixed, and
  `Repository.complete_approved_demo_project` refuses to run unless the project carries
  explicit `DEMO` provenance.
- The deterministic demonstration is **never** evidence that providers can obtain those live
  volumes at those speeds.
- Requested depth and actual analyzed count remain separate persisted fields in both paths.
- Counts are never fabricated in provider-backed execution.
- There is no visible demo/test switch. The customer form replays the approved demonstration;
  the raw frozen corpus and its exceptional states remain reachable only through the admin-only
  `/internal/fixture-replay` route and isolated tests.

### Deterministic demonstration stage schedule

Six approved stages always appear in order. Total ≈36 s (hard minimum 30 s).

| Stage | Label | Duration |
|---|---|---|
| 1 | Understanding your topic | 3.5 s |
| 2 | Finding relevant conversations | 3.5 s |
| 3 | Reading audience conversations | 11.0 s |
| 4 | Spotting real experiences | 6.5 s |
| 5 | Going deeper where it is working | 6.0 s |
| 6 | Finding what repeats | 5.5 s |

Stages 1 and 2 are visibly present and legitimately show zero analyzed conversations. Stage 6
appears briefly before navigation to Findings. Checkpoints are **persisted**, not browser-only,
so a refresh recovers the current stage and count. The client interpolates the displayed number
and bar only between confirmed checkpoints, and respects `prefers-reduced-motion`.

Configured in `demo_preview.approved_demo_stage_durations_seconds` in
`config/walking_skeleton_stage1.json`; replayed by `ResearchCoordinator._run_approved_demo`.

### The 1,156-record frozen corpus

The raw frozen replay corpus holds 1,156 unique saved conversations — 1,000 YouTube records and
156 market-eligible, conversation-balanced X records. **This is fixture capacity, not the
product's research capacity, and it must never be presented as a live provider limit.** Because
it is below 2,000 and 3,000, the raw frozen path necessarily ends in `COMPLETED_PARTIAL` at
those depths. That is correct behaviour for a fixture and is exactly why the customer-facing
demonstration uses the approved deterministic path instead.

## 7. Status payload

Progress polls one uncached payload from `GET /api/research/<project_id>/progress`
(`Cache-Control: no-store`), returning the main count, header count, depth, percentage, stage,
stage label, "Now" message, ETA, status, state kind, status message and terminal flag together,
so the screen can never show internally inconsistent values.

---

## Addendum — live stage driver and the status-box illustration (2026-09-09)

This addendum supersedes the parts of the contract above that describe how the
active stage is chosen during a **live** run. The deterministic demonstration
schedule (§ "Deterministic demonstration stage schedule") is unchanged.

### The defect this replaces

The active stage was `min(stage_seq)` across active source jobs, refreshed only
inside `_refresh_project`, which runs only when evidence commits. Both live
adapters reported stage 3 and only after classification, so on the Depth-1,000 run
(`prj_a93ff18f66c84c399ab8`) the observed stage sequence for the entire 28-minute
retrieval phase was **1 → 3 → 5**: stages 2, 4 and 6 never appeared, and Stage 1
stayed highlighted for **7 min 53 s** because the slower source held the minimum.
"No admitted evidence yet" had become a proxy for "still understanding the topic".

### Live stage driver

The stage a user watches is read back from the append-only `execution_ledger`, so
it survives refresh, restart and resume without any additional state, and a stage
cannot advance without an event that actually fired.

| Stage | Label | Advances on | Meaning |
|---|---|---|---|
| 1 | Understanding your topic | `SOURCE_PLAN_CREATED` | interpretation underway |
| 2 | Finding relevant conversations | `LIVE_SHARED_INTERPRETATION` | interpretation done; searches running |
| 3 | Reading audience conversations | `LIVE_AUDIENCE_TEXT_RETRIEVED` | real posts/comments retrieved |
| 4 | Spotting real experiences | `LIVE_EXPERIENCE_CLASSIFICATION_STARTED` | lived-experience classification dispatched |
| 5 | Finding what repeats | `COMBINED_CORPUS_FROZEN` | corpus frozen; synthesis begins |

Five stages, all of which occur on every run and complete in order. Adaptive top-up
("going deeper where it's working") is **not** a user-visible stage: it is a
background optimisation that does not run every time, and a stage that is sometimes
legitimately absent made the sequence read as broken. It still runs, still writes
`LIVE_ADAPTIVE_TOPUP_STARTED`, and still counts toward depth.

Rules that hold:

- **Furthest reached, not minimum.** `Repository.execution_stage` is a high-water
  mark. A source still in discovery never pulls the display back, and stages never
  move backwards — the client also clamps forward-only against out-of-order polls.
- **Never elapsed time.** No stage advances on a timer.
- **Search planning is not Stage 3.** A plan says where to look; `LIVE_STAGE_TIMING`
  for `semantic_search_planning` is deliberately not a stage event.
- **Market filtering is not Stage 4.** `LIVE_X_ADMISSION_GATES` decides what is
  eligible to read, which is not reading it for lived experience.
- **No visible stage is optional.** `execution_stages` still returns the visited set
  as well as the maximum, and only visited stages render as done — but with the
  top-up removed from the list, every stage shown occurs on every run.
- **A demonstration or frozen replay writes no execution events.** It advances
  `current_stage` directly, so the display falls back to that. The demonstration
  keeps its own approved six-stage schedule (`DEMO_SCHEDULE_STAGES`) and its two
  trailing stages collapse onto the five shown.
- **`current_stage` and `source_jobs.stage_seq` are untouched.** They keep their
  existing meaning for resume; the display no longer depends on them.
- Conversation counts remain tied to confirmed admitted evidence. No source
  counters, no extra percentages, no invented ETAs: the estimate stays null until
  the first confirmed admission gives throughput to compute from.

### Status box

Two lines, switched by the first confirmed admission — the same trigger everything
else in this section uses.

**Before the first admission** the box shows one short line with three dots cycling
like a typing indicator:

> Warming up the engine. / .. / ...

The dots convey activity without the words claiming that any step finished. The
first dot is always painted and only dots two and three change opacity, so the line
never changes width and nothing reflows. All three share one 1.5 s cycle so they
reset together. No illustration, no shimmer, no rotating copy.

This line is set at **23px**, the existing heading step in the scale, so it reads as
a banner that owns the box — at body size the cycling dots were barely visible. The
dots sit inside the line and inherit from it, so they scale with it. The size
difference from the post-admission copy is deliberate: one is a single banner line,
the other is three lines of guidance.

**From the first confirmed admission** the approved copy takes over and stays for
the rest of the run:

> This takes a little while. Grab a coffee or watch something short. We'll keep
> working. Check back shortly.

- The box reserves **91px** so its height is identical in both states and the switch
  cannot jolt. 91px is the taller of the two natural heights: the approved copy sets
  three 20.25px lines plus 28px padding and 2px border = 90.75px, while the banner
  needs 58.75px. The previous 86px floor meant the box grew 4.75px on the switch —
  a pre-existing jolt, not introduced by the banner.
- A refresh mid-run renders whichever state is currently correct; the server emits
  the dots only while warming up.
- `prefers-reduced-motion` shows the line with static dots — no cycling.
- Operational messages (connection loss, session ended, failure, cancellation,
  slowdown) override this entirely and own the box.

**Superseded.** An earlier pass placed a bounded "mark field" illustration here,
drawn from the Message Found logo. It read as a loading skeleton — grey placeholder
dashes — making the screen look unfinished rather than busy. It was removed
entirely, along with its CSS, JS and the fixed evidence line that accompanied it.

### QA replay is not execution

`qa/replay_saved_run.py` replays a completed saved run through the real screens on
an explicit schedule, for demonstration and inspection. It is not an execution
path: no provider transport is constructed, no adapter or coordinator runs, and the
source database is opened read-only. Replay projects carry `qa_replay` provenance
in their interpretation JSON and cost purpose `QA_REPLAY_NO_SPEND`. The displayed
duration is demonstration timing and never a live-performance estimate.

**Known limitation.** The purpose-built Stage 3 and Stage 4 events postdate the
saved Depth-1,000 run, so replaying that project proves those stages from events
that were recorded and that entail the same work (`LIVE_X_ADMISSION_GATES` for
Stage 3, `EVIDENCE_BATCH_COMMITTED` for Stage 4). The saved run contains no
adaptive-top-up event, so **Stage 5 is not replayed at all** rather than fabricated.
Runs recorded from now on are proved directly by the new events.

### Separately recorded known issue

`research_projects.interpretation_json` and `source_plans.interpretation_json` still
read `PENDING_SHARED_SOL_INTERPRETATION` on a COMPLETED project: the shared
interpretation is held in memory and only `result_hash` is written to the ledger
(`live_integration.py`, `LIVE_SHARED_INTERPRETATION`). The interpreted topic and
concept labels therefore survive only inside the raw provider response on the
attempt row. Not repaired here, and no interpretation text is surfaced in the UI.
