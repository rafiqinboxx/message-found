# Experiment 2B — deterministic relevance gate

Experiment 2B is a local-only post-processing step over the 986 rows in
`outputs/experiment_02/ranked_candidates.csv`. It makes no YouTube, comment,
LLM, or other network request.

Eligibility is decided before ranking. Query provenance is retained for audit
and sampling, but it cannot make a candidate eligible. The gate first rejects
intentional weight gain, bulking, and muscle-gain content unless the title
explicitly describes regain after loss. It then accepts explicit title evidence
for weight loss, obesity, loss difficulty, maintenance/regain, or a downward
weight change. Approved conditions and weight-management medications can rescue
an ambiguous title only when the leading description or tags explicitly connect
the subject to weight loss or obesity.

Candidates that pass retain their Experiment 2 score and relative ordering.
Experiment 2B assigns a gap-free rank after filtering and creates a fresh,
channel-diverse 60-video review sample.
