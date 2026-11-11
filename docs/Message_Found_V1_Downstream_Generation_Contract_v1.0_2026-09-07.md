# Message Found — V1 Downstream Generation Contract

**Status:** Approved MVP direction with screen-verified generation-state amendment  
**Date:** 2026-09-07  
**Scope:** Messaging Gap, Hooks and Marketing Brief only

## 1. Product decisions shared by all three features

1. Keep the approved input and output screens. Do not add new setup steps or redesign the UI.
2. Each feature runs only after an explicit **Generate** action and creates a saved, reopenable version.
3. Use the configured Sol model through one provider request per Generate action. Use strict structured output and `store=false`.
4. Never send the raw 1,000-conversation corpus into these feature calls. Use a compact evidence pack built from the completed research.
5. Live outputs may never use approved-demo fixtures, synthetic claims, synthetic counts or placeholder evidence.
6. Audience claims must be traceable internally to project-owned Finding IDs and Evidence IDs. Output screens expose readable Finding references and link back to the supporting Finding; raw Evidence IDs remain in saved provenance and the Evidence library/export rather than cluttering outputs.
7. Company/brand, topic and region provide project context. They do not substitute for evidence.
8. Do not expose private model reasoning. Return only the contracted output.

## 2. Shared compact evidence pack

The product prepares this pack deterministically from the completed project; it does not require another model call.

**Included**

- Company/brand, topic and region
- Up to 10 final Findings: title, summary, tension, opportunity and Finding ID
- Up to 2–3 strongest supporting audience excerpts per Finding
- Evidence ID, source type and canonical URL for every excerpt
- Approved audience-language phrases and relevant pattern counts
- The selected Finding for Hooks
- The selected saved Messaging Gap version for Marketing Brief when requested

**Excluded**

- Raw 1,000-conversation corpus
- Rejected, duplicate or ineligible records
- Usernames or unnecessary personal identifiers
- Search queries, rate-limit data, provider logs and spend ledgers
- Engagement metadata that does not support the requested output
- Unsupported company claims or external web information

## 3. Messaging Gap contract

### Role

Act as a **senior brand strategist and voice-of-customer analyst**. Compare what the brand says with how the researched audience describes the same need, tension or desired outcome. Do not act as a generic copywriter and do not manufacture a gap.

### Existing inputs and MVP limits

| Input | Contract |
|---|---|
| `message` | Required: 1–5 current messages or content themes; preserve verbatim; maximum 100 characters each. Recommend 3–5 for a stronger comparison, but do not block a one-message generation. |
| `where` | Optional placement/context for each message; maximum 80 characters. |
| `website` | Optional valid URL for brand provenance; store it but do not crawl it in V1. |
| `response` | Treat as the optional desired audience response/action; maximum 200 characters. It guides the opportunity and rewrite but is not audience evidence. |

No checklist, CSV, screenshot upload, autonomous crawling or priority questionnaire in V1.

### Comparison method

For each submitted message:

1. Identify its intended promise, framing and audience action.
2. Select only relevant Findings and evidence excerpts.
3. Compare meaning and framing, not keyword overlap.
4. Classify each of the project’s final Findings relative to that message as **Aligned**, **Framed differently**, or **Not addressed**.
5. Use **Language gap** only as a supporting tag/detail, not a fourth top-level category.
6. When evidence is insufficient, state **“Not mentioned in what you shared”**. Do not invent “coverage gaps.”

### Existing output card contract

| Output | Required content and limit |
|---|---|
| What you say | Exact submitted message. |
| What the audience says | One supported audience phrase, quote or close paraphrase; maximum 30 words. |
| The gap | Classification plus one precise comparison; maximum 35 words. |
| Why it matters | Business or communication consequence; maximum 35 words. |
| The opportunity | One actionable strategic direction; maximum 30 words. |
| Suggested rewrite | Clear audience-language rewrite; 8–25 words and maximum 160 characters. No invented benefit, proof or promise. |
| Support | 1–3 relevant Evidence IDs plus their linked Finding ID. |

For each brand message, render one synthesis card using the existing six output fields. The Overall Alignment banner counts the final Findings classified as Aligned, Framed differently and Not addressed. With the standard ten-Finding output, those three counts must total ten. For multiple brand messages, also show a one-sentence project-level summary based on unique Findings; the chips carry the numeric breakdown and the denominator is not multiplied by the number of messages. Comparisons must stay specific to the submitted messages and supplied Findings, with deterministic counts and verbatim user wording.

### Quality rules

- Every audience statement requires evidence.
- Preserve the brand’s intended proposition unless evidence shows that its framing is the problem.
- Prefer plain audience language over marketing jargon.
- Do not infer brand performance, sentiment or awareness from absence of evidence.
- All referenced evidence must belong to the same project.

## 4. Hooks contract

### Role

Act as a **senior social copywriter working under an evidence-led brand strategist**. Convert one selected Finding into immediately usable opening lines without turning the hook into a paragraph or inventing claims.

### Existing inputs and MVP limits

| Input | Contract |
|---|---|
| `source` | Exactly one project Finding. |
| `count` | Exactly 5 or 10; default generation is 5. |
| `include` | Optional creative direction; maximum 150 characters. It must affect generation when compatible with the evidence. |
| `avoid` | Optional hard exclusion; maximum 150 characters. |

Do not add channel, tone, audience or setup controls in V1. Hooks do not automatically consume Messaging Gap because the approved screen has no such active control.

The existing helper copy must say **“Choose one finding”**, because the approved V1 control accepts exactly one Finding. Credit copy must match the selected quantity everywhere: 5 hooks = 6 credits; 10 hooks = 12 credits.

### Output contract for every hook

- Hook text: **4–14 words**, maximum **90 characters**, one sentence or fragment, one line, no paragraph.
- Why this hook: 12–30 words explaining the audience tension or language used.
- Source: selected Finding ID plus 1–2 supporting Evidence IDs.
- No hashtags, emojis, fabricated statistics, unsupported promises or generic clickbait.
- Prefer concrete everyday situations from the selected Finding. Every hook must be distinct, its rationale must explain the link to the Finding, an isolated incident may not be framed as recurring, and no product capability, outcome or guarantee may be invented.

### Set-level quality rules

- Return exactly the requested 5 or 10 valid hooks.
- Hooks must be meaningfully distinct; no near-duplicates or repeated opening structure.
- Across a five-hook set, vary the creative approach where evidence permits: audience question, tension, lived-language phrase, counter-intuitive observation and desired outcome.
- `avoid` is always respected. `include` cannot override evidence or introduce an unsupported claim.
- A “Generate 5 more” action creates five new hooks and excludes the previously saved hooks from duplication.

## 5. Marketing Brief contract

### Role

Act as a **senior integrated brand strategist and creative planner**. Turn validated audience evidence and the user’s business intent into an actionable campaign brief. The brief guides creative work; it is not finished campaign copy and it must not invent business facts.

### Existing inputs and MVP limits

| Input | Contract |
|---|---|
| `purpose` | Required campaign/business purpose; maximum 300 characters. |
| `audience` | Required intended audience description; maximum 300 characters. |
| `metrics` | Optional success measures; maximum 300 characters. Preserve supplied numbers and wording exactly; never invent targets. |
| `use_gap` | When selected, require a completed Messaging Gap and bind the latest successful version at generation time. When unselected, use Findings and evidence only. |

Hooks do not feed the Marketing Brief in V1. This avoids circularity: the brief guides creative execution, while Hooks are a tactical execution output.

### Planning method

Move from **audience truth → business challenge → objective → insight → proposition → message hierarchy → proof → creative direction → execution constraints → measurement**. Do not display private reasoning.

### Approved 16-section output

| Section | Purpose and MVP limit |
|---|---|
| 1. Executive summary | The central audience reality and recommended direction in 2–3 sentences; editorial target 50–65 words, maximum 100 words. |
| 2. Business context | Company context plus the user-supplied purpose; maximum 80 words. Treat this as brand context, not audience evidence. |
| 3. Research basis | Actual conversation, Finding and Evidence counts, source coverage and genuine limitations; maximum 80 words. Never use fixture counts. |
| 4. Audience definition | Reproduce the user-supplied audience exactly; add no unsupported demographic. |
| 5. The audience problem | The evidence-backed situation, barrier and consequence; maximum 80 words. |
| 6. What people say, verbatim | Up to three short project-owned quotations with Evidence IDs; maximum 100 quoted words total. |
| 7. Recurring tensions | 3–5 concise evidence-backed tensions; maximum 70 words. |
| 8. Where current messaging misses | Use the selected Messaging Gap version when included; otherwise state that Messaging Gap was not included. Maximum 70 words. |
| 9. Recommended messaging direction | One focused strategic direction; maximum 70 words. |
| 10. Proof points to lead with | 3–5 evidence-backed points. Do not convert audience wishes into product facts. |
| 11. Language to use | 5–8 audience-grounded words or phrases. |
| 12. Language to avoid | 3–5 items with a short evidence-based reason. |
| 13. Channel implications | 2–4 evidence-grounded implications; do not claim one channel or voice “outperforms” unless the research genuinely proves performance. |
| 14. Risks and sensitivities | 3–5 messaging risks, exclusions or ethical sensitivities supported by evidence or supplied brand constraints. |
| 15. Success metrics | Reproduce supplied metrics exactly. If none were supplied, state “Not supplied” and invent no number. |
| 16. Recommended next actions | 3–5 practical next actions linked to the brief; maximum 100 words. |

The screen and PDF contain the 16 sections only. Each section shows concise, human-readable Finding references; raw Evidence IDs and the Evidence Appendix are not displayed. The saved generation retains its full Evidence ID provenance unchanged.

For future generations, target 25–45 words for most prose sections unless exact user-supplied text, verbatim quotations, lists or the section's genuine job require a different length. Keep each section's job distinct, avoid repeated points, preserve exact supplied values and verbatim quotations, and distinguish user-supplied business facts from audience research and strategic recommendations. These are editorial targets: small deviations do not authorize a second provider call, billed repair/retry or validator failure.

### Findings editorial target used by downstream outputs

For future research synthesis, Finding descriptions target 25–35 words in one or two sentences. Each description states the recurring experience and the qualification/context that keeps it accurate; it does not enumerate every example or repeat the strategic implication. This is an editorial target, not a paid repair loop.

## 6. Fast-generation and UI contract

### How generation stays fast

- Reuse the saved compact evidence pack; never reprocess the raw corpus.
- Use one Sol request per explicit Generate action.
- Pass only feature-relevant evidence: selected Finding for Hooks; relevant Findings for each Messaging Gap comparison; all final Findings plus compact evidence for Marketing Brief.
- Enforce strict schemas so the response can render immediately without another model call.
- Validate locally after response; do not ask the model for a second “polish” pass.

### MVP performance targets

| Feature | Typical target | Provider timeout |
|---|---:|---:|
| Messaging Gap | ≤45 seconds | 300 seconds |
| Hooks | ≤30 seconds | 300 seconds |
| Marketing Brief | ≤90 seconds | 300 seconds |

The targets are acceptance measurements, not fake user promises. Record actual elapsed time and token/cost usage.

### Screen-verified Generate state

Use one deliberately minimal generation state for all three features.

1. Keep the existing application shell, project summary and feature tabs visible so the user retains context.
2. Replace only the feature content area with a clean blank state containing one centred text line:
   - **Generating your Messaging Gap…**
   - **Generating your hooks…**
   - **Generating your Marketing Brief…**
3. Show no button, percentage, progress bar, artificial stages, animation-heavy element or estimated completion time.
4. For the first 60 seconds, do not change the message.
5. If generation exceeds 60 seconds, change the line to **“Still generating — this is taking a little longer than usual.”** Do not introduce a progress component until live timing evidence shows that more than one of the three features routinely exceeds 60 seconds.
6. Persist a `GENERATING` version before provider dispatch and poll its real status. Refreshing/reopening must restore the same generation state.
7. On success, replace the blank state with the saved output and record elapsed time from accepted click to rendered completion.
8. On failure, restore the completed input screen with every value preserved, show one contained error and Retry action, and record the operational failure. Do not automatically spend on a provider retry.

### Versioning and duplicate protection

- One explicit Generate action creates one immutable version tied to input values and source Finding/Messaging Gap versions.
- Disable double-submit and use a deterministic request fingerprint to prevent duplicate dispatch.
- Reopening a project shows the last completed version and permits explicit regeneration.

## 7. Validation contract

Before any paid Phase 2C run, offline tests must prove:

- Exact input preservation and required/minimum/maximum limits
- Strict schema validation for all three outputs
- Hook word, character, count and uniqueness limits
- Marketing metrics preserved exactly and never invented
- Every referenced Finding/Evidence ID belongs to the same project
- Messaging Gap insufficient-evidence wording
- `include`, `avoid` and `use_gap` affect the correct generation inputs
- Fixtures and synthetic content cannot enter live projects
- Generating/completed/failed state survives page reload
- Duplicate clicks cannot create duplicate provider requests

## 8. Phase 2C acceptance after offline implementation passes

Run exactly one paid Depth-1,000 research through the real product. Then, through their real screens:

1. Generate one Messaging Gap using 3–5 brand messages.
2. Generate one five-hook set from a selected Finding.
3. Generate one Marketing Brief with `use_gap` selected and supplied purpose, audience and metrics.
4. Confirm every output renders, persists, reopens and traces to genuine project evidence.
5. Record elapsed time and actual provider cost for each Generate action.

All research and downstream calls remain inside the previously approved combined **$15 hard cap**. No automatic rerun, repair, top-up, deployment or Git operation is included.

## 9. Explicitly postponed beyond V1

- Website crawling
- Uploading screenshots, CSVs or documents
- Channel/tone/persona setup controls for Hooks
- Multi-Finding Hook generation
- Hooks feeding Marketing Brief
- Automatic prioritisation questionnaires
- Autonomous regeneration or provider retries
- Fine-tuning a model
