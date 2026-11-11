PRAGMA foreign_keys = ON;

-- Eligibility is a stable state used by corpus selection. The detailed reason
-- remains separately inspectable and must never be overloaded as that state.
ALTER TABLE evidence RENAME COLUMN market_fidelity TO market_eligibility;
ALTER TABLE evidence ADD COLUMN market_reason TEXT NOT NULL DEFAULT '';

-- Synthesis attempts are persisted independently from project/source state so
-- restarts cannot silently replay an operation with an ambiguous outcome.
ALTER TABLE synthesis_runs ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE synthesis_runs ADD COLUMN outcome_ambiguous INTEGER NOT NULL DEFAULT 0
    CHECK (outcome_ambiguous IN (0, 1));
ALTER TABLE synthesis_runs ADD COLUMN updated_at TEXT NOT NULL DEFAULT '';

CREATE INDEX evidence_project_market_eligibility
    ON evidence(project_id, market_eligibility, classification);
