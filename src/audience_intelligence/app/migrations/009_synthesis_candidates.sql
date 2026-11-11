-- Decision record for every synthesis candidate, accepted or rejected.
--
-- Partial acceptance means a synthesis can publish some findings and reject others.
-- The rejected ones must remain auditable without ever becoming product content, so
-- they live here and NOT in `findings`. Downstream generation reads `findings` only,
-- so a rejected candidate is unreachable from Messaging Gap, Hooks and Marketing
-- Brief by construction rather than by a filter someone could forget.
--
-- This is a decision ledger, not a second evidence store: it records the candidate's
-- proposed evidence IDs, never evidence text. Verbatim text stays solely in
-- `evidence` under its existing retention rules.
CREATE TABLE synthesis_candidates (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    synthesis_run_id TEXT NOT NULL REFERENCES synthesis_runs(id),
    corpus_sha256 TEXT NOT NULL,
    candidate_ordinal INTEGER NOT NULL,
    title TEXT NOT NULL,
    proposed_evidence_ids TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('ACCEPTED', 'REJECTED')),
    reason TEXT NOT NULL,
    evidence_count INTEGER NOT NULL,
    independent_origin_count INTEGER NOT NULL,
    incident_group_count INTEGER NOT NULL,
    platforms TEXT NOT NULL,
    candidate_count INTEGER NOT NULL,
    accepted_count INTEGER NOT NULL,
    prompt_version TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    validator_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(project_id, synthesis_run_id, candidate_ordinal)
);
CREATE INDEX synthesis_candidates_project ON synthesis_candidates(project_id, decision);

-- The decision record is written once and never edited.
CREATE TRIGGER synthesis_candidates_no_update BEFORE UPDATE ON synthesis_candidates
BEGIN SELECT RAISE(ABORT, 'a synthesis decision record is immutable'); END;
