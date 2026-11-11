CREATE TABLE downstream_generations (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    output_type TEXT NOT NULL CHECK (output_type IN ('LANGUAGE_GAP','HOOK','MARKETING_BRIEF')),
    version INTEGER NOT NULL CHECK (version > 0),
    request_fingerprint TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('GENERATING','SUCCEEDED','FAILED')),
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    prompt_sha256 TEXT NOT NULL,
    schema_sha256 TEXT NOT NULL,
    input_json TEXT NOT NULL,
    evidence_pack_json TEXT NOT NULL,
    output_json TEXT,
    provider_usage_json TEXT,
    source_gap_generation_id TEXT REFERENCES downstream_generations(id),
    elapsed_ms INTEGER,
    error_code TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    completed_at TEXT,
    UNIQUE(project_id, output_type, version),
    UNIQUE(project_id, request_fingerprint)
);

CREATE TABLE downstream_generation_findings (
    generation_id TEXT NOT NULL REFERENCES downstream_generations(id) ON DELETE CASCADE,
    finding_id TEXT NOT NULL REFERENCES findings(id),
    PRIMARY KEY(generation_id, finding_id)
);

CREATE TABLE downstream_generation_evidence (
    generation_id TEXT NOT NULL REFERENCES downstream_generations(id) ON DELETE CASCADE,
    evidence_row_id INTEGER NOT NULL REFERENCES evidence(id),
    PRIMARY KEY(generation_id, evidence_row_id)
);

CREATE INDEX downstream_generations_project_type
    ON downstream_generations(project_id, output_type, version);

CREATE TRIGGER downstream_live_only BEFORE INSERT ON downstream_generations
WHEN (SELECT execution_mode FROM research_projects WHERE id=NEW.project_id) != 'LIVE_VALIDATION'
 OR NEW.provider != 'openai' OR NEW.model != 'gpt-5.6-sol'
BEGIN SELECT RAISE(ABORT, 'live downstream identity rejected'); END;

CREATE TRIGGER downstream_identity_immutable BEFORE UPDATE ON downstream_generations
WHEN NEW.id != OLD.id OR NEW.project_id != OLD.project_id OR NEW.workspace_id != OLD.workspace_id
 OR NEW.output_type != OLD.output_type OR NEW.version != OLD.version
 OR NEW.request_fingerprint != OLD.request_fingerprint OR NEW.provider != OLD.provider
 OR NEW.model != OLD.model OR NEW.profile_json != OLD.profile_json
 OR NEW.prompt_sha256 != OLD.prompt_sha256 OR NEW.schema_sha256 != OLD.schema_sha256
 OR NEW.input_json != OLD.input_json OR NEW.evidence_pack_json != OLD.evidence_pack_json
 OR COALESCE(NEW.source_gap_generation_id,'') != COALESCE(OLD.source_gap_generation_id,'')
BEGIN SELECT RAISE(ABORT, 'downstream generation identity is immutable'); END;

CREATE TRIGGER downstream_success_immutable BEFORE UPDATE ON downstream_generations
WHEN OLD.status = 'SUCCEEDED'
BEGIN SELECT RAISE(ABORT, 'completed downstream generation is immutable'); END;
