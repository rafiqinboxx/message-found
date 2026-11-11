# Audience Intelligence — Product and Experiment Context Handover

This handover is derived from the repository as it exists on 2026-08-19. It separates recorded results from interpretation and explicitly calls out history that is not preserved in the repository. The current production implementation is newer than Experiments 1–7 and has not yet been run live.

## 1. Product in one paragraph

Audience Intelligence is a research product for marketers that turns a simple topic, target market, and requested evidence depth into a traceable corpus of public audience language. The current V1 searches YouTube semantically, qualifies source relevance from metadata, collects and conservatively cleans public top-level comments, classifies each substantive comment once for lived-experience relevance and expression richness, and exports verbatim evidence with source provenance for later NotebookLM synthesis. The intended downstream object is a Recurring Lived Experience (RLE): a repeated real-life situation, friction, barrier, consequence, or tension supported by multiple evidence items, with natural audience expressions attached. The repository names Amura Health as the historical brand context, describes the analysis as marketer-facing, and names Rajesh as the manual reviewer of a later NotebookLM output; it does **not** record Rajesh's job title.

## 2. Why the product exists

The repository's clearest problem statement is in [`config/experiment_06.json`](../config/experiment_06.json): understand pains, barriers, frustrations, contradictions, failed attempts, behavioral difficulties, emotional consequences, social consequences, and lived frictions for marketers. The product is therefore not conventional keyword-volume research. Its value is to find how people describe actual situations and tensions in their own words, retain evidence IDs and source context, and give a marketer a defensible corpus for synthesis.

The repository demonstrates why naïve automation is insufficient:

- Search results can be recent, popular, India-signalled, and long-form while still being off-topic; Experiment 2B rejected 282 of 986 previously ranked candidates.
- Many public comments are praise, generic questions, creator reactions, or journey updates rather than useful lived-experience evidence; Experiment 5 classified 1,016 of 1,144 comments as LOW_VALUE.
- Model interpretation materially changes the corpus boundary; Experiment 4 and 4B produced very different useful-comment counts under different specifications/models.
- Source yield is heterogeneous. Some sources remain productive when expanded; others fall sharply from shallow to deeper collection.
- A vivid quote is not proof of recurrence, and relevance-ordered YouTube comments are not a population sample.

What is **not** documented is a formal original business brief, a measured comparison with a specific manual-research workflow, time/cost baselines for manual research, or a competitive analysis. Those claims should not be invented in a new conversation.

## 3. Product evolution

### Experiment 1 — static, auditable topic discovery

The first harness accepted exactly 18 PM-approved weight-loss search angles, executed the queries unchanged through the official YouTube Data API, deduplicated videos while preserving every query origin, and generated a deterministic 60-video review sample. It intentionally used no LLM and collected no comments. This established auditable discovery and a modular planner boundary. See [`README.md`](../README.md), [`docs/methodology.md`](methodology.md), and [`outputs/run_log.json`](../outputs/run_log.json).

### Experiment 2 — better source environments

Discovery was rebuilt around recency, India evidence, longer videos, available comment activity, channel metadata, and supplementary podcast/interview/journey searches. Spoken language stopped being a hard filter. A transparent 100-point source-quality score was used, with conditional 13–24-month backfill. This improved the source environment but still allowed topic false positives because topic relevance remained one score component. See [`docs/experiment_02_methodology.md`](experiment_02_methodology.md) and [`outputs/experiment_02/run_log.json`](../outputs/experiment_02/run_log.json).

### Experiment 2B — relevance before quality

A deterministic hard topic gate was added before preserving Experiment 2's quality ranking. Broad provenance, popularity, or podcast format could no longer rescue a video without explicit weight-loss/obesity context. Intentional weight gain and bulking were explicitly separated from weight regain after loss. This was the first strong architectural lesson that relevance must be an eligibility condition, not a weighted bonus. See [`docs/experiment_02b_methodology.md`](experiment_02b_methodology.md).

### Experiment 3 — corpus feasibility and human QC

Twenty-four qualified videos were selected across four source types. Up to 200 top-level comments per video were collected, raw text was preserved, deterministic junk flags were added without deleting rows, and a stratified 500-comment human-review sample was created. This tested whether usable lived-experience language existed at all and established stable evidence IDs and conservative language handling. See [`docs/experiment_03_methodology.md`](experiment_03_methodology.md).

### Experiment 4 — first AI qualification and shallow source comparison

`gpt-5.6-luna` was calibrated against 149 completed PM-QC rows, then applied to a 60-video, 1,144-comment shallow corpus. The experiment demonstrated that inexpensive structured classification was operationally feasible, but disagreement analysis exposed over-inference around questions, adjacent health topics, and weakly supported context. The experiment also compared comment yield across content types. See [`docs/experiment_04_methodology.md`](experiment_04_methodology.md) and [`outputs/experiment_04/run_log.json`](../outputs/experiment_04/run_log.json).

### Experiment 4B — stricter qualification boundary

The qualification philosophy was rewritten and tested with 15 fixed anchors using `gpt-5.6-terra`. Comment text became primary evidence; a video title could resolve shorthand but could not invent an experience. Bare measurements, goals, and outcomes could be personal without being useful. The stricter run reduced the useful corpus substantially. Because both model and specification changed, the repository correctly warns that this was not a controlled Luna-versus-Terra comparison. See [`docs/experiment_04b_methodology.md`](experiment_04b_methodology.md).

### Rajesh Check-in #1 — user evidence pack

A blind, deterministic 30-comment pack was selected from the 96 Experiment 4B comments marked useful, covering 22 videos/channels and multiple content/language forms. The repository preserves the pack and selection method but **does not preserve Rajesh's feedback or decisions**. See [`outputs/rajesh_checkin_01/selection_log.json`](../outputs/rajesh_checkin_01/selection_log.json).

### Experiment 5 and 5A — creative pain versus generic experience

Experiment 5 introduced `PRIMARY_PAIN_SIGNAL`, `SECONDARY_JOURNEY_OUTCOME`, and `LOW_VALUE`, prioritizing struggles, failed attempts, contradictions, barriers, regain, and emotional/social consequences over success-only updates. Experiment 5A exposed 16 corpus-boundary disagreements between Experiment 4B and Experiment 5 for PM adjudication. The PM-decision columns remain blank, so the repository does not contain the final adjudications. See [`docs/experiment_05_methodology.md`](experiment_05_methodology.md), [`outputs/experiment_05/run_log.json`](../outputs/experiment_05/run_log.json), and [`outputs/experiment_05a/primary_boundary_review.csv`](../outputs/experiment_05a/primary_boundary_review.csv).

### Experiment 6 — fresh AI-assisted discovery and source-yield prediction

Experiment 6 used an AI-generated search strategy, AI metadata evaluation, a high-potential group, a low-potential control, and a 20-comment shallow probe. It found materially more PRIMARY evidence in the high-potential tier, but the directional Spearman correlation between predicted potential and actual PRIMARY rate was weak. Operationally, it also exposed an invalid paraphrased-anchor implementation, overly strict subtype gate semantics, a dependency-validation failure, and the loss of about 20 successful uncheckpointed batches. A checkpointed recovery completed the experiment without changing the prompt. This experiment directly motivated stronger checkpoint/resume discipline. See [`outputs/experiment_06/experiment_06_summary.json`](../outputs/experiment_06/experiment_06_summary.json).

### Experiment 7 — selective expansion and NotebookLM-ready corpus

Seven shallow winners were expanded to 100 comments each. All seven remained at least moderately productive, five remained strongly productive, and the final validation corpus reached 237 PRIMARY evidence items across 25 videos and 22 channels. A six-column verbatim NotebookLM handoff and a constrained synthesis brief were produced, but NotebookLM was not run by the pipeline. See [`outputs/experiment_07/experiment_07_summary.json`](../outputs/experiment_07/experiment_07_summary.json) and [`outputs/experiment_07/rajesh_checkin_02_instructions.md`](../outputs/experiment_07/rajesh_checkin_02_instructions.md).

### Provider/model benchmarks — provider dependence without a winner

A Gemini reclassification of 1,305 saved Experiment 6/7 comments agreed exactly with Terra on 78.1% of three-class labels and missed 20.3% of Terra PRIMARY rows as LOW_VALUE; Terra was explicitly a reference, not human ground truth. Fresh end-to-end weight-loss and diabetes benchmarks also produced materially different corpus sizes across providers. All benchmark reports withheld a winner pending blinded user-value review. This supports a provider adapter and shared evidence schema, but does not establish that one model is best. See [`outputs/gemini_benchmark_01/README.md`](../outputs/gemini_benchmark_01/README.md), [`outputs/final_end_to_end_benchmark/comparison/README.md`](../outputs/final_end_to_end_benchmark/comparison/README.md), and [`outputs/diabetes_end_to_end_benchmark_04_terra_vs_grok45/comparison/README.md`](../outputs/diabetes_end_to_end_benchmark_04_terra_vs_grok45/comparison/README.md).

### Simplified production funnel — retained evidence, one pass

The experimental probe → winner → deep-collect → reclassify sequence was replaced by a simpler production-oriented flow: broad semantic discovery, one lightweight source-relevance decision, retained breadth collection, one comment-analysis pass, and observed-yield adaptive top-up. Every substantive comment is kept and classified once. Predictive source-yield scoring is not part of production. The latest correction also prevents views from filtering candidates before semantic relevance and forces breadth before depth. See the production section of [`README.md`](../README.md) and the current code under [`src/audience_intelligence/production/`](../src/audience_intelligence/production/).

## 4. Evidence learned so far

The following are observed repository results, not population claims.

| Experiment | Observed evidence | What it supports—and what it does not prove |
|---|---|---|
| 1 | 18 searches; 900 raw video records; 680 unique videos; 60-video review sample; no retries/errors. | Static, auditable discovery can produce a broad universe. It does not establish topic, India, or comment quality. |
| 2 | 42 searches; 2,100 raw results; 1,263 unique videos; 816 channels; 986 ranked candidates; 931 with explicit India signals; 1,043 with positive comment counts; 773 long-form/conversation candidates; 66 very short videos excluded; no backfill needed. | Metadata strategy materially broadened recent, substantial, India-signalled sources. It did not solve topic relevance. |
| 2B | 704/986 passed the hard relevance gate; 282/986 (28.6%) failed. The largest rejection groups were no substantive weight-loss/obesity evidence (145) and broad/supplementary provenance without explicit context (98). | Topic relevance needs a gate before quality ranking. The deterministic weight-loss gate is not a generic cross-topic solution. |
| 3 | 24 videos, 23 channels, 3,396 raw comments; 220 rows flagged; 3,176 review-eligible; 500-row human sample. | A substantial corpus existed and deterministic junk was a minority. It does not say how many comments were genuinely useful. |
| 4 | Human-QC agreement 85.9%; recall against 18 human-Yes rows 94.4%; precision against human labels 45.9%; 1,144 probe comments; 191 marked useful; median two useful comments/video. | Cheap structured classification was feasible, but the boundary was permissive and over-inference remained. Human QC was only partly completed (149/500). |
| 4B | 15/15 anchors passed; 90.6% agreement on 149 QC rows; 96/1,144 comments marked useful; median one useful comment/video. | A stricter evidence philosophy reduced overreach and corpus size. The Luna/Terra delta is confounded by a changed specification. |
| 5 | 77 PRIMARY pain comments (6.73%), 51 SECONDARY (4.46%), 1,016 LOW_VALUE (88.81%); 29/60 videos had ≥1 PRIMARY; median PRIMARY/video was 0. | High-value creative pain evidence existed but was sparse and uneven in that shallow corpus. The 6.73% rate is not a product-wide prior. |
| 5A | 16 Experiment 5 PRIMARY rows conflicted with the Experiment 4B boundary; 15 had been “No / Not evaluated.” | Context-supported and boundary cases need explicit adjudication. Final PM decisions are not stored. |
| 6 | 734 comments; 107 PRIMARY (14.58%). High-potential sources: 102/619 PRIMARY (16.48%); controls: 5/115 (4.35%). Tier difference: +12.13 percentage points. Directional Spearman: 0.119. | Broad high/low screening found pain-richer sources, but exact source-yield prediction was weak. It does not prove a predictive scoring stage is necessary in production. |
| 7 | 571 new comments classified; 130 new PRIMARY; five of seven sources stayed strongly productive and two moderately productive. Final corpus: 237 PRIMARY, 25 videos, 22 channels, 128 DIRECT and 109 CONTEXT_SUPPORTED. | Selective expansion can materially grow a pain corpus. Shallow yield is directional, not stable: expanded rates varied substantially. |
| Gemini benchmark | 1,305 comments; 78.1% exact agreement with Terra; 48/237 Terra PRIMARY became Gemini LOW_VALUE; Gemini estimated comment-classification cost was lower. | Provider choice changes corpus inclusion. Terra is not human ground truth, so disagreement is not model accuracy. |
| Fresh weight-loss benchmark | OpenAI final corpus 140 PRIMARY; Gemini 156 PRIMARY under a shared controlled method. | Multiple providers can complete the funnel and produce viable but different corpora. No user-value winner was declared. |
| Fresh diabetes benchmark | Terra final corpus 23 PRIMARY; Grok 4.5 final corpus 38 PRIMARY; shallow PRIMARY rates were 2.73% and 3.30%. | Yield varies by topic and provider. Weight-loss experiment rates must not be assumed for diabetes or other markets. |

### Observed qualitative lessons

- Popularity, recency, India signals, and long-form format cannot substitute for semantic topic relevance.
- Missing channel country is unknown, not foreign; nationality must not be inferred from names, language, appearance, or style.
- Hindi, Hinglish, Indic script, romanized language, imperfect grammar, and short comments can carry real evidence and must survive deterministic cleanup.
- Questions alone are not lived experience, but a comment containing a question can still be PRIMARY when it also reports a real situation.
- Video context can resolve meaningful shorthand but must not manufacture an experience absent from the comment.
- Journey outcomes and success stories may be useful, but they are distinct from pain/barrier evidence and should not automatically dominate marketer synthesis.
- Source yield is uneven, and deep yield may be lower than shallow yield.
- Checkpointing after every paid batch is necessary; Experiment 6 lost completed work when it only committed at full-corpus completion.

### Hypotheses, not established facts

- A 12-family search plan and a 300-candidate ceiling are sufficient for broad-topic production research.
- Forty breadth sources at 15 substantive comments each is the right breadth/depth trade-off.
- An 8% PRIMARY threshold and 20-comment observation minimum are useful adaptation parameters.
- A soft 25% per-video concentration preference adequately protects corpus diversity.
- A 1,000-substantive-comment corpus is enough for useful RLE synthesis.
- `gpt-5.6-terra` is the best production classifier.
- NotebookLM will produce materially better marketer outputs from the new production corpus than from prior experimental corpora.

## 5. Current production architecture

The authoritative current flow is implemented by [`runner.py`](../src/audience_intelligence/production/runner.py), [`collector.py`](../src/audience_intelligence/production/collector.py), [`provider_openai.py`](../src/audience_intelligence/production/provider_openai.py), and [`config/production_funnel_test.json`](../config/production_funnel_test.json):

1. **Input:** keyword/topic, target market, requested substantive-comment depth, and cost purpose.
2. **Ambiguity gate:** semantic interpretation returns `PROCEED` or a clarification question. Clear inputs proceed without confirmation.
3. **Semantic planning:** the provider creates multiple conceptually different search families and source-format intents; planning is not exact-keyword expansion.
4. **Official YouTube discovery:** video-only searches retrieve public metadata. The current live gateway uses YouTube Data API v3.
5. **Deduplication and candidate ceiling:** duplicate video IDs merge all search-family provenance. If necessary, the metadata-relevance pool is capped provisionally at 300 using family-balanced round-robin, not view ranking.
6. **One source-relevance decision:** metadata is classified `RELEVANT`, `ADJACENT`, or `IRRELEVANT`. Popularity cannot rescue irrelevance, and predictive comment-yield scoring is forbidden in this stage.
7. **Eligible source state:** only RELEVANT videos with nonzero reported comment counts enter collection. Actual comment accessibility is discovered when a retained page is requested. Explicit disabled/deleted source errors are excluded; systemic quota/auth/rate/backend errors propagate.
8. **Phase A — retained breadth sweep:** select up to 40 RELEVANT sources across search families, channels, and high/middle/lower reach strata; target 15 substantive comments per source. Fewer sources are allowed when the landscape is sparse.
9. **Deterministic cleanup:** empty, emoji/symbol-only, URL-only, exact-duplicate, obvious promotion/spam, and narrow boilerplate cases are removed conservatively. Short or non-English/Indian-language comments are not removed merely for language or length.
10. **Single AI comment-analysis pass:** every retained substantive comment receives exactly one relevance class (`PRIMARY`, `SECONDARY`, `LOW`), evidence basis (`DIRECT`, `CONTEXT_SUPPORTED`), richness (`HIGH`, `MEDIUM`, `LOW`), language label, and short reason. Verbatim text remains unchanged.
11. **Phase B — adaptive top-up:** remaining Depth is allocated with a simple deterministic priority using already-observed PRIMARY yield, current source concentration, and reach. The system does not predict yield with another model and does not reclassify comments.
12. **Soft concentration:** the provisional 25% analyzed-comment preference is protected when alternatives exist and automatically relaxes toward `1 / active_sources` in sparse landscapes.
13. **Checkpoint/resume and cost safety:** preparation, pending batches, partial analyses, completed rounds, and cumulative spend are checkpointed. A committed comment must never be paid for twice. TEST spend is capped at $5, and live mode requires both `--mode live` and `--confirm-live`.
14. **Outputs:** analyzed comments, PRIMARY evidence corpus, source metadata, deterministic-junk audit, search/config snapshots, corpus metrics, telemetry, and a six-column NotebookLM evidence handoff.
15. **Outcome telemetry:** the runner distinguishes no relevant sources, insufficient substantive comments, Depth reached with thin evidence at the provisional threshold, and a healthy corpus at that same provisional threshold. These are experimental labels, not permanent product policy.

NotebookLM itself is outside the production runner.

## 6. Key terminology

| Term | Project meaning |
|---|---|
| **Recurring Lived Experience (RLE)** | A repeated situation, friction, barrier, contradiction, consequence, or tension supported across evidence items. It is a downstream synthesis object, not a label attached to one comment. The Experiment 7 brief asks NotebookLM for 8–10 RLEs with exact quotes and evidence IDs. |
| **Natural expression** | A verbatim audience phrase showing how a person describes an experience. A natural expression can illustrate an RLE but is not itself proof that the pattern recurs. |
| **PRIMARY (current production)** | Genuine lived or directly reported experience relevant to the topic: a real situation, friction, barrier, consequence, emotion, attempt, observation, or conflict. A prospective question alone is not PRIMARY. |
| **PRIMARY_PAIN_SIGNAL (historical Experiments 5–7)** | A narrower creative class for meaningful pain, struggle, failed attempt, effort/result contradiction, barrier, regain/maintenance problem, or emotional/social/identity consequence. Do not silently treat this historical label as identical to current production PRIMARY. |
| **SECONDARY** | Relevant surrounding context, attitudes, concerns, or audience thinking that does not meet the full lived-experience bar. Historical `SECONDARY_JOURNEY_OUTCOME` specifically covered genuine attempts, methods, progress, or outcomes without meaningful pain. |
| **LOW** | Relevant-to-source conversation with little useful evidence for the research objective. LOW is not the same as deterministic junk. |
| **DIRECT** | The lived experience or meaning is understandable from the comment itself. |
| **CONTEXT_SUPPORTED** | The comment already contains substantive evidence, while the video title/topic resolves genuine ambiguity. Context cannot invent an experience. |
| **Richness** | Expression specificity/texture, separate from validity and recurrence. HIGH tends to combine a concrete person/situation, friction, conflict, emotion, consequence, social/family context, or vivid natural language. LOW-richness PRIMARY is valid. |
| **Substantive comment** | A comment remaining after conservative deterministic junk cleanup. It counts toward requested Depth and reaches the one AI-analysis stage. It is not necessarily PRIMARY. |
| **RELEVANT / ADJACENT / IRRELEVANT** | Lightweight semantic source-metadata decisions. RELEVANT means meaningfully about the interpreted topic; ADJACENT is related but not sufficiently about it; IRRELEVANT is outside it. This is not a numeric quality score. |
| **Breadth sweep** | Phase A retained sampling across many relevant source environments before deeper allocation. Every substantive breadth comment remains in the final analyzed corpus. |
| **Adaptive top-up** | Phase B collection of the remaining Depth, directed by PRIMARY yield already observed in retained comments, not by a separate prediction model. |
| **PRIMARY yield** | PRIMARY count divided by substantive comments analyzed for a source or corpus. It is a directional research metric, not population prevalence. |
| **Depth** | Requested number of post-cleanup substantive comments that actually reach AI analysis. Raw fetched comments and deterministic junk do not count. |
| **Evidence ID** | Stable identifier linking verbatim comment text to video/comment provenance and downstream synthesis. |

## 7. Locked product decisions

These are encoded in current documentation/code and should be treated as intentional unless the PM explicitly changes them:

- **Broad, simple input:** keyword/topic + market + Depth, with clarification only for genuine ambiguity.
- **Semantic discovery:** concept and synonym relevance rather than exact keyword matching.
- **YouTube-only V1:** the current live gateway uses the official YouTube Data API; no other platform is implemented in production.
- **Relevance before popularity:** views cannot remove a candidate before semantic relevance or rescue an irrelevant source.
- **Breadth before adaptive depth:** research the relevant landscape before concentrating collection.
- **One retained comment-analysis pass:** no disposable probes, repeated paid classification, or second verification stage.
- **Conservative cleanup and language inclusion:** do not discard short, mixed-language, Hinglish, Indic-script, or informal comments merely for form.
- **Verbatim, traceable evidence:** preserve source URL, video/channel IDs, comment ID, exact public text, and stable evidence ID.
- **No demographic inference:** do not infer nationality, age, gender, or other identity from names, language, appearance, or style.
- **Richness is not recurrence:** richness helps quote surfacing, not corpus eligibility or claims of repetition.
- **NotebookLM remains downstream/manual:** the runner produces a clean handoff; it does not automate synthesis or declare RLEs.
- **Checkpoint and provider integrity:** resume completed work, record telemetry, enforce TEST spend limits, and never silently switch providers/models.

## 8. Explicitly rejected or deferred decisions

### Rejected from the current production architecture

- **Exact-keyword-only relevance.** Semantically related terminology must qualify even when the user's exact phrase is absent.
- **Views-first metadata filtering.** Lower-reach specialist sources must reach semantic relevance evaluation.
- **Topic relevance as one weighted score component.** Experiment 2B showed that relevance must gate source eligibility.
- **Predictive source-yield scores and 0–100 source scoring.** These existed experimentally but are explicitly absent from current source assessment.
- **Disposable shallow probe → winner → deep collection → reclassification.** Production retains every substantive comment and classifies it once.
- **Hard English-language filtering.** Language is observed, not used to discard potentially useful Indian audience evidence.
- **Hard minimum-view thresholds or a hard 25% source cap.** Reach is relative to topic size; sparse landscapes must be allowed to go deeper.
- **Treating every YouTube 403/404 as comments disabled.** Only explicit source-specific reasons are excluded; systemic failures stop safely.
- **Treating questions as lived experience by default.** Prospective-only questions are not PRIMARY.

### Deferred or outside the current runner

- NotebookLM execution, automated RLE generation, campaign hooks, creative briefs, personas, and campaign strategy.
- UI/dashboard/chatbot work.
- Translation as a separate pipeline.
- Final multi-provider production selection; the adapter boundary exists, but the live CLI currently implements OpenAI only.
- Permanent quality thresholds, commercial pricing, or 2,000/3,000-comment production depths.
- Population prevalence estimates or demographic segmentation from YouTube comments.

The repository does **not** contain authoritative decision records for Creator Fit, Reddit/multi-platform expansion, or a portfolio feature roadmap. Their status cannot be recovered reliably from repository evidence alone.

## 9. Corpus-validity philosophy

The product may legitimately claim that it found and preserved public comments from a documented YouTube search/selection process; that specific comments were classified under a recorded rubric; that repeated patterns appear within the collected corpus; and that exact evidence IDs and quotes support a downstream synthesis.

It must never claim that:

- the corpus represents the Indian population, all customers, or all people with the topic/problem;
- a PRIMARY yield is prevalence in the market;
- a high-richness quote is common because it is vivid;
- YouTube `regionCode=IN`, language, a name, or appearance proves commenter nationality or demographics;
- a comment says more than its text and legitimate source context support;
- a model label is human truth;
- provider disagreement has been adjudicated when it has not;
- NotebookLM output is automatically validated merely because evidence was supplied.

The Experiment 7 summary states the core limitation precisely: the corpus consists of relevance-ordered top-level comments from selected India-relevant YouTube sources and is **not a population sample**. Recurrence therefore means recurrence within the evidence corpus, subject to search, source, ordering, platform, availability, and classification biases. The safest output form is “this pattern recurred in the collected evidence,” accompanied by evidence IDs—not “most people experience this.”

## 10. Current production experiment

The proposed first live production test is documented in [`README.md`](../README.md) but has not been executed:

- **Topic:** Type 2 diabetes
- **Market:** India
- **Depth:** approximately 1,000 post-cleanup substantive comments
- **Provider/model:** OpenAI Responses API, `gpt-5.6-terra`
- **Source API:** official YouTube Data API v3
- **Cost purpose:** TEST
- **Model-spend ceiling:** $5

Provisional settings from [`config/production_funnel_test.json`](../config/production_funnel_test.json):

- 12 semantic search families
- up to 50 search results per family
- 300 family-balanced unique metadata candidates
- breadth target of 40 sources
- 15 substantive comments per breadth source
- 200-comment adaptive top-up rounds
- 20-comment bounded adaptive source allocations
- 8% PRIMARY-yield threshold
- 20 observations before treating yield as observed
- 25% soft single-video concentration preference
- 50-comment pages
- 25-item source and comment model batches

These parameters are experiment controls, not permanent product truths.

The live test is intended to teach whether the simplified funnel can, in one controlled run:

1. interpret a clear topic and generate sufficiently varied semantic discovery routes;
2. find a broad, relevant India-market YouTube source landscape without views-first bias;
3. reach about 1,000 substantive comments after conservative cleanup;
4. sample dozens of sources before concentrating collection;
5. use observed PRIMARY yield to improve later allocation without destroying diversity;
6. produce enough PRIMARY and high-richness PRIMARY evidence for useful downstream synthesis;
7. expose thin-corpus, source-concentration, channel-concentration, language, cost, retry, and accessibility behavior honestly;
8. complete or resume safely without duplicate classification; and
9. stay within the $5 TEST model ceiling.

It does **not** by itself validate RLE quality, market representativeness, commercial pricing, a user interface, or the best provider. NotebookLM/user review remains a subsequent value test.

## 11. Current open questions

- Will the live Type 2 diabetes run find enough RELEVANT, accessible sources and 1,000 substantive comments?
- How many raw and unique videos will 12 semantic search families produce, and will the 300-candidate ceiling preserve important specialist sources?
- Is 40 × 15 an effective breadth sweep, or does it over/under-sample the landscape?
- Does observed-yield adaptive collection materially improve PRIMARY yield after the breadth sweep?
- Are 8%, 20 observations, 200-comment top-ups, and the 25% soft cap useful settings for broad and sparse topics?
- How concentrated will analyzed comments and PRIMARY evidence be by video and channel?
- How much PRIMARY evidence will be DIRECT versus CONTEXT_SUPPORTED, and where will context create review risk?
- Will current PRIMARY and richness definitions behave consistently on diabetes, Indian-language, terse, and question-bearing comments?
- Is the resulting corpus rich enough for NotebookLM to produce useful, evidence-grounded RLEs for the intended marketer reviewer?
- What are actual model cost, YouTube request volume, latency, retries, and failure modes at 1,000 substantive comments?
- How should “thin corpus” versus “healthy corpus” eventually be decided? Current threshold-based outcome labels are explicitly provisional.
- Which provider/model gives the best user value, not merely the largest corpus or lowest cost? Existing benchmarks deliberately did not declare a winner.
- How should ambiguous PM boundary cases from Experiment 5A be resolved? Repository PM columns remain blank.

## 12. Product/PM rationale

The current architecture is deliberately simpler because the experiments accumulated too many coupled assumptions: static versus AI planning, source-quality scores, hard topic gates, predicted yield, shallow probes, winner selection, deep collection, reclassification, anchor gates, subtype gates, and provider comparisons. That complexity created confounded comparisons and real operational failure modes, including lost paid classifications and repeated gate reinterpretation.

The simplified funnel keeps only the decisions necessary to test the core value proposition:

- **Semantic planning** because exact keywords miss related lived-experience environments.
- **A hard source-relevance boundary** because high-quality metadata cannot compensate for being off-topic.
- **Breadth first** because a research product should inspect the landscape rather than satisfy a quota from a few viral videos.
- **Observed-yield adaptation** because evidence shows source yield differs, while exact prediction was weak.
- **One retained classification pass** because repeated/probe classification adds cost, complexity, and reconciliation risk without adding evidence.
- **Soft diversity controls** because broad topics permit variety while niche topics may legitimately require depth in a few sources.
- **Richness separate from validity/recurrence** because quote quality and pattern frequency answer different questions.
- **Traceability and manual NotebookLM review** because synthesis claims must remain inspectable and user value has not yet been proven end to end.
- **Checkpointing and hard TEST cost controls** because previous experiments demonstrated the cost of losing completed batches.

This is a falsifiable PM test rather than an attempt to build the final commercial product. If the live run reaches Depth but produces little PRIMARY evidence, heavy concentration, weak source breadth, or poor NotebookLM value, that is a meaningful product result—not merely an engineering failure.

The repository does not explicitly document a portfolio or PM-case-study objective. It contains unusually detailed audit trails, reversals, failed runs, cost gates, and decision boundaries that could support a case study, but presenting portfolio intent as an original product objective would be unsupported.

## 13. Important repository files

| File | What it contains | Why ChatGPT should care | Authority/currentness |
|---|---|---|---|
| [`README.md`](../README.md) | Experiment 1 baseline plus the current simplified production-funnel overview and proposed live command. | Best single orientation file; distinguishes old discovery validation from current production. | Current overview, but not a complete product brief. |
| [`docs/experiment_02_methodology.md`](experiment_02_methodology.md) + [`outputs/experiment_02/run_log.json`](../outputs/experiment_02/run_log.json) | India/recency/length/source strategy and actual discovery counts. | Explains why metadata and source-format logic evolved. | Historical method + observed completed run. |
| [`docs/experiment_02b_methodology.md`](experiment_02b_methodology.md) + [`outputs/experiment_02b/run_log.json`](../outputs/experiment_02b/run_log.json) | Hard relevance gate and 986-pass/fail comparison. | Core evidence for relevance-before-quality. | Historical, highly authoritative for Experiment 2B. |
| [`docs/experiment_03_methodology.md`](experiment_03_methodology.md) + [`outputs/experiment_03/run_log.json`](../outputs/experiment_03/run_log.json) | Comment collection, evidence IDs, deterministic flags, and 500-comment QC sample. | Establishes raw-corpus preservation and cleanup philosophy. | Historical completed run. |
| [`outputs/experiment_04/run_log.json`](../outputs/experiment_04/run_log.json) + [`outputs/experiment_04b/run_log.json`](../outputs/experiment_04b/run_log.json) | Human calibration, disagreement patterns, shallow yield, and stricter reclassification. | Shows that classifier philosophy/model materially changes corpus boundaries. | Historical observed results; comparison is confounded as recorded. |
| [`outputs/experiment_05/run_log.json`](../outputs/experiment_05/run_log.json) + [`outputs/experiment_05a/boundary_review_log.json`](../outputs/experiment_05a/boundary_review_log.json) | Pain-signal distribution and 16 manual boundary-review cases. | Explains the creative-pain focus and remaining adjudication uncertainty. | Historical; Experiment 5A remains unadjudicated in repo. |
| [`outputs/experiment_06/experiment_06_summary.json`](../outputs/experiment_06/experiment_06_summary.json) | Fresh discovery, high/control yield comparison, weak rank correlation, anchor failures, lost batches, and recovery. | Most important record of both product evidence and engineering reversals. | Completed historical summary with audit history. |
| [`outputs/experiment_07/experiment_07_summary.json`](../outputs/experiment_07/experiment_07_summary.json) | Deep expansion results and final 237-item PRIMARY validation corpus. | Strongest evidence that selected sources can produce a useful corpus. | Latest completed weight-loss validation experiment. |
| [`outputs/experiment_07/rajesh_checkin_02_instructions.md`](../outputs/experiment_07/rajesh_checkin_02_instructions.md) | Constrained NotebookLM/RLE synthesis brief and validity warnings. | Best repository definition of the intended downstream synthesis and claims boundary. | Current conceptual handoff; NotebookLM was not run by the pipeline. |
| [`src/audience_intelligence/production/`](../src/audience_intelligence/production/) + [`config/production_funnel_test.json`](../config/production_funnel_test.json) | Current runner, classifier contract, two-phase collector, cleanup, adapters, checkpointing, telemetry, and provisional settings. | Authoritative source for what the production funnel actually does now. | Most current implementation; locally tested only, not live-tested. |

## 14. Current state

### What has been built

- A production-oriented runner with simple keyword/market/Depth input and ambiguity handling.
- Provider and conversation-gateway interfaces, with OpenAI and official YouTube live implementations plus offline fixtures.
- Semantic planning, balanced discovery, lightweight source relevance, retained breadth sweep, observed-yield top-up, conservative cleanup, and one comment-analysis pass.
- Stable evidence/provenance exports, NotebookLM handoff, corpus-quality metrics, cost telemetry, live-mode safety gate, and checkpoint/resume logic.

### What has been locally validated

- The production correction suite passes 20/20 local tests; 68 unittest-compatible repository tests pass.
- Full offline 1,000-comment broad and sparse landscapes reach Depth, preserve one classification per comment, adapt toward productive sources, protect/relax concentration appropriately, and emit breadth/concentration metrics.
- Network access is blocked in the production tests; fixture mode does not load credentials.
- YouTube source-level versus systemic error handling, exact-depth trimming, language preservation, deterministic cleanup, spend ceilings, and crash-window resume behavior are tested locally.

### What has not yet been run live

- The current simplified production funnel has not executed the proposed Type 2 diabetes / India / Depth 1,000 run.
- No production `corpus_metrics.json`, evidence corpus, cost, latency, or live failure telemetry exists for that run.
- The current production NotebookLM handoff has not been synthesized or reviewed for RLE user value.

### Immediate decision being pursued

The immediate product decision is whether the current simple architecture is ready for one controlled live 1,000-substantive-comment test—or needs another correction first. That test is meant to determine whether breadth-first semantic YouTube research plus one retained adaptive classification pass can create a sufficiently broad, pain-rich, traceable corpus within the $5 TEST model ceiling. It is not approval to launch a final product, automate NotebookLM, or generalize the provisional thresholds.

## Repository context that cannot be recovered reliably

The following important history is absent or incomplete and should be supplied separately if it matters in the next conversation:

- the original business brief, commercial motivation, and manual-research baseline;
- Rajesh's role/job title and the actual feedback from Check-in #1;
- final PM adjudications for the 16 Experiment 5A boundary cases;
- the human/blinded NotebookLM decisions that would select a provider winner;
- the exact product-decision memo that replaced the experimental probe/deep architecture with the simplified funnel;
- explicit portfolio/PM-case-study goals;
- authoritative roadmap decisions for Creator Fit, Reddit/multi-platform research, and other non-V1 surfaces;
- the human-QC findings that directly motivated Experiment 2, beyond what can be inferred from Experiment 2's implemented changes.
