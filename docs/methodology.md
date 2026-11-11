# Handoff 01 methodology

The harness takes a topic-agnostic structured brief and a PM-supplied static file containing 18 YouTube search families. Each family has one exact executable query, an angle, and a rationale. Handoff 01 validates this file but does not generate, rewrite, rank, or complete the research strategy. The file's SHA-256 hash and top-level provenance metadata are retained for auditability.

Each query is sent unchanged to the official YouTube Data API v3 `search.list` endpoint with video-only results, relevance ordering, the configured region and language, and at most 50 results. A batched `videos.list` request then obtains duration and available public statistics. Language and region parameters improve relevance but are not hard guarantees, which is why those dimensions remain part of human review.

The candidate table is deduplicated only by YouTube video ID. Every query-to-video match remains in a separate provenance table, and aggregate origin fields are carried into the candidate table. No popularity score or hidden relevance score is created.

The review sample is deterministic for a given candidate universe and seed. It first seeks coverage of search families, then greedily balances channels, rank bands, publication-year bands, and comment-count bands. It does not label or silently remove candidates.

Planning is represented by a small interface. The active implementation reads a local JSON file and makes no external call; a different planner can implement the same interface in a future handoff without changing discovery or output behavior.
