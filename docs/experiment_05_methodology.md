# Experiment 5 — Creative Signal Qualification

Experiment 5 classifies the 1,144 existing Experiment 4B probe comments into one mutually exclusive creative-signal class using `gpt-5.6-terra`, the OpenAI Responses API, strict structured output, and reasoning effort `none`.

No YouTube calls or comment retrieval occur. Raw comment text and source provenance remain unchanged. The classifier assigns `PRIMARY_PAIN_SIGNAL`, `SECONDARY_JOURNEY_OUTCOME`, or `LOW_VALUE`. PRIMARY rows also receive one or more types from the fixed PM-approved pain-signal taxonomy.

The fixed 15-case anchor gate must pass exactly before the full run. The observed anchor cost is scaled to the 1,144-comment corpus and recorded before full calls; processing stops if projected or actual spend could exceed $1.50. Comments are processed in source order in batches of 25.

Per-video results rank the existing 60-video probe universe by PRIMARY count, then PRIMARY rate, then video ID. This experiment qualifies evidence only; it does not retrieve, cluster, synthesize, or convert comments into creative outputs.
