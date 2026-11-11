# Experiment 2 discovery methodology

Experiment 2 tests video discovery only. It never retrieves comment text and does not use an LLM or language model to judge relevance.

## Search design

- The 18 PM-approved primary queries remain the core topic coverage.
- Each core query is run twice in the primary window: `videoDuration=medium` (4–20 minutes) and `videoDuration=long` (>20 minutes).
- Six additional `long` searches target Indian weight-loss podcasts, obesity podcasts, interviews, personal journeys, transformation stories, and long-form weight-struggle discussions. Their provenance is labelled `supplementary_long_form` rather than mixed into core-angle provenance.
- The primary window is 2025-08-15 through 2026-08-15 inclusive, represented by RFC 3339 API bounds through 2026-08-16T00:00:00Z.
- No `relevanceLanguage` filter is sent. `regionCode=IN` is retained as an availability/relevance hint, not treated as proof that a video or creator is Indian.
- If the primary window has fewer than 180 eligible candidates or fewer than 60 eligible candidates with explicit India evidence, the 18 core angles are backfilled in the same two duration bands from 13–24 months. Supplementary searches are not repeated during backfill.

## Eligibility

The complete candidate universe preserves every discovered video and all query origins. The ranked universe excludes videos when:

- duration is unavailable or under five minutes;
- public comment count is unavailable or zero; or
- title/description explicitly matches a configured specialised-topic exclusion such as bariatric surgery, gastric bypass, sleeve gastrectomy, loose-skin surgery, or chemotherapy-related weight gain.

The five-minute floor is applied after the API duration bands. Videos from five to eight minutes remain eligible; eight minutes is a preference, not a hard cutoff.

## Observable India evidence

India evidence is recorded, not guessed from names. Signals include:

- channel-declared country `IN`;
- India/Indian/Bharat and configured Indian city/state terms in video title, description, or tags;
- those terms in channel title/description; and
- India-focused query origin as a weak search-provenance signal.

Country missing from channel metadata is recorded as `unknown`. A video has an `explicit` India signal only when declared country or video/channel metadata provides direct evidence; query origin alone is labelled `search-origin-only`.

## Transparent ranking

Every eligible candidate receives an additive score out of 100:

- India relevance: 25
- recency: 20
- video duration and podcast/interview/journey format signals: 20
- public comment-count activity: 15
- public subscriber count: 10
- query provenance and best search rank: 10

The candidate and ranked outputs contain each component score, a compact score breakdown, and a human-readable `why_ranked` field. Views are retained but do not directly dominate the score.

## Review sample

The 60-video review sample first covers each core angle and supplementary search with the best-ranked available candidate, then fills by rank while limiting each channel to two videos until relaxation is required. The CSV contains a maximum 280-character description preview, canonical watch URL, ranking rationale, selection rationale, and blank `on_topic`, `india_relevant`, and `notes` fields.

## Outputs

All Experiment 2 artifacts are under `outputs/experiment_02/`:

- `candidate_universe.csv`
- `search_video_matches.csv`
- `channel_metadata.csv`
- `ranked_candidates.csv`
- `discovery_review_sample.csv`
- `query_search_config.json`
- `run_log.json`
