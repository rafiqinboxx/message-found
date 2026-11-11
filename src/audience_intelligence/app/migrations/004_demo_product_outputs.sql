PRAGMA foreign_keys = ON;

-- Persist deterministic preview outputs behind the same project/workspace
-- boundary as findings. The JSON payload is presentation-neutral; normalized
-- links preserve auditable grounding in findings and evidence.
CREATE TABLE demo_outputs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    output_type TEXT NOT NULL CHECK (
        output_type IN ('LANGUAGE_GAP', 'HOOK', 'MARKETING_BRIEF')
    ),
    ordinal INTEGER NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    fixture_version TEXT NOT NULL,
    content_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (project_id, output_type, ordinal)
);

CREATE TABLE demo_output_findings (
    output_id TEXT NOT NULL REFERENCES demo_outputs(id) ON DELETE CASCADE,
    finding_id TEXT NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
    PRIMARY KEY (output_id, finding_id)
);

CREATE TABLE demo_output_evidence (
    output_id TEXT NOT NULL REFERENCES demo_outputs(id) ON DELETE CASCADE,
    evidence_row_id INTEGER NOT NULL REFERENCES evidence(id) ON DELETE CASCADE,
    PRIMARY KEY (output_id, evidence_row_id)
);

CREATE INDEX demo_outputs_project_type
    ON demo_outputs(project_id, output_type, ordinal);
