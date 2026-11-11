# Experiment 3 — comment corpus validation

Experiment 3 selects 24 videos only from the Experiment 2B filtered ranked
universe. Selection uses 24 deterministic slots: six condition-specific, six
struggle/failure/regain, six personal journey/transformation, and six
podcast/interview/conversation. Unused channels are preferred before Experiment
2B rank is used as the tie-breaker, videos with at least 100 existing comments
are preferred, and no channel may contribute more than two selected videos.

Top-level comments are retrieved with the official YouTube Data API v3
`commentThreads.list` endpoint, `order=relevance`, `textFormat=plainText`, and a
cap of 200 comments per video. Replies are not retrieved. Comment text is stored
exactly as returned from `textOriginal`, falling back to `textDisplay` only when
the original field is absent. Stable evidence IDs are deterministic SHA-256
derivatives of YouTube comment IDs.

The raw CSV is not cleaned or filtered. The cleaned CSV preserves every raw row
and adds deterministic flags for empty text, exact duplicate text, URL-only
text, and text with no Unicode letters or numbers. Mixed-language, short, and
informal comments are retained. The 500-comment review sample uses a fixed seed
and round-robin video strata so videos with large comment sections cannot
dominate the human qualification set.
