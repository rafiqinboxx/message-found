# Experiment 4 methodology

Experiment 4 is isolated in `outputs/experiment_04/` and does not modify earlier experiment outputs.

Part A classifies only rows in `Qualification QC.csv` whose `lived_experience_relevant` field is completed. It sends comments in fixed source order in batches of 25 to the OpenAI Responses API using `gpt-5.6-luna`, `reasoning.effort=none`, and a strict JSON schema. Raw comment text is copied unchanged into comparison outputs. The exact prompt, schema, source hash, model configuration, pricing assumptions, and determinism controls are captured in `classifier_config_snapshot.json`.

Part B is blocked unless Part A passes the documented calibration thresholds and the projected total OpenAI cost remains at or below $0.50. Before contacting YouTube, the pipeline estimates the maximum additional classification cost by scaling measured Part A cost per comment to 1,200 comments and records it. After retrieval it repeats the estimate using the actual corpus size before making Part B model calls.

The probe deterministically includes the 24 Experiment 3 videos and adds 36 Experiment 2B-qualified videos to reach 15 videos in each of four broad content types. It preserves a maximum of two videos per channel. The official YouTube Data API v3 `commentThreads.list` endpoint retrieves one page of at most 20 top-level comments per video using `order=relevance`; no replies or deeper pages are retrieved. API relevance ordering is not claimed to reproduce the website's Top comments view.

Per-video results are descriptive distributions, not a final richness score or product threshold. No theme clustering, synthesis, demographic inference, UI work, or downstream product feature is performed.
