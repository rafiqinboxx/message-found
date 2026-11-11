ALTER TABLE research_projects ADD COLUMN execution_mode TEXT NOT NULL DEFAULT 'FROZEN'
    CHECK (execution_mode IN ('FROZEN','DEMO','LIVE_VALIDATION'));
UPDATE research_projects SET execution_mode = 'DEMO'
WHERE interpretation_json LIKE '%"fixture_version"%';
CREATE TRIGGER project_execution_mode_immutable BEFORE UPDATE OF execution_mode ON research_projects
WHEN NEW.execution_mode != OLD.execution_mode
BEGIN SELECT RAISE(ABORT, 'execution provenance is immutable'); END;
CREATE TABLE live_runs (
    project_id TEXT PRIMARY KEY REFERENCES research_projects(id),
    identity_json TEXT NOT NULL,
    identity_hash TEXT NOT NULL,
    limits_json TEXT NOT NULL,
    window_json TEXT NOT NULL,
    output_dir TEXT NOT NULL UNIQUE,
    deadline REAL NOT NULL
);
CREATE TRIGGER live_run_immutable BEFORE UPDATE ON live_runs
BEGIN SELECT RAISE(ABORT, 'live run identity is immutable'); END;
CREATE TABLE live_attempts (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES live_runs(project_id),
    operation_key TEXT NOT NULL,
    kind TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    exposure_json TEXT NOT NULL,
    status TEXT NOT NULL,
    response_json TEXT,
    usage_json TEXT,
    held_microusd INTEGER NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    UNIQUE(project_id, operation_key)
);
CREATE TRIGGER live_attempt_identity_immutable BEFORE UPDATE ON live_attempts
WHEN NEW.id != OLD.id OR NEW.project_id != OLD.project_id OR NEW.operation_key != OLD.operation_key
 OR NEW.kind != OLD.kind OR NEW.request_hash != OLD.request_hash OR NEW.exposure_json != OLD.exposure_json
BEGIN SELECT RAISE(ABORT, 'attempt identity is immutable'); END;
CREATE TABLE live_attempt_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id TEXT NOT NULL REFERENCES live_attempts(id),
    state TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TRIGGER live_attempt_events_no_update BEFORE UPDATE ON live_attempt_events
BEGIN SELECT RAISE(ABORT, 'attempt history is append-only'); END;
CREATE TRIGGER live_attempt_events_no_delete BEFORE DELETE ON live_attempt_events
BEGIN SELECT RAISE(ABORT, 'attempt history is append-only'); END;
CREATE TRIGGER live_evidence_guard BEFORE INSERT ON evidence
WHEN (SELECT execution_mode FROM research_projects WHERE id=NEW.project_id)='LIVE_VALIDATION'
AND (NEW.model_version != 'gpt-5.6-sol' OR NEW.config_version NOT LIKE 'live:%'
 OR NEW.source_url LIKE '%example.invalid%' OR NEW.market_eligibility != 'ELIGIBLE')
BEGIN SELECT RAISE(ABORT, 'fixture or ineligible evidence in live project'); END;
CREATE TRIGGER live_output_guard BEFORE INSERT ON demo_outputs
WHEN (SELECT execution_mode FROM research_projects WHERE id=NEW.project_id)='LIVE_VALIDATION'
BEGIN SELECT RAISE(ABORT, 'live downstream contract unavailable'); END;
CREATE TRIGGER live_synthesis_guard BEFORE INSERT ON synthesis_runs
WHEN (SELECT execution_mode FROM research_projects WHERE id=NEW.project_id)='LIVE_VALIDATION'
 AND (NEW.provider != 'openai' OR NEW.model != 'gpt-5.6-sol')
BEGIN SELECT RAISE(ABORT, 'live synthesis identity rejected'); END;
CREATE TRIGGER live_count_guard BEFORE UPDATE OF conversations_analyzed ON research_projects
WHEN NEW.execution_mode='LIVE_VALIDATION' AND NEW.conversations_analyzed !=
 (SELECT COUNT(*) FROM evidence WHERE project_id=NEW.id)
BEGIN SELECT RAISE(ABORT, 'synthetic live count rejected'); END;

CREATE TABLE live_evidence_admissions (
    project_id TEXT NOT NULL REFERENCES live_runs(project_id),
    evidence_id TEXT NOT NULL,
    row_hash TEXT NOT NULL,
    attempt_id TEXT NOT NULL REFERENCES live_attempts(id),
    PRIMARY KEY(project_id,evidence_id)
);
CREATE TRIGGER live_admission_immutable BEFORE UPDATE ON live_evidence_admissions
BEGIN SELECT RAISE(ABORT, 'qualified admission is immutable'); END;
CREATE TRIGGER live_evidence_immutable BEFORE UPDATE ON evidence
WHEN (SELECT execution_mode FROM research_projects WHERE id=OLD.project_id)='LIVE_VALIDATION'
BEGIN SELECT RAISE(ABORT, 'qualified live evidence is immutable'); END;
CREATE TRIGGER live_job_count_guard BEFORE UPDATE OF actual_depth ON source_jobs
WHEN (SELECT execution_mode FROM research_projects WHERE id=NEW.project_id)='LIVE_VALIDATION'
AND NEW.actual_depth != (SELECT COUNT(*) FROM evidence WHERE source_job_id=NEW.id)
BEGIN SELECT RAISE(ABORT, 'synthetic source count rejected'); END;
