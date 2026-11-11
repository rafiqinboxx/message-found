PRAGMA foreign_keys = ON;

CREATE TABLE workspaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE users (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    email TEXT NOT NULL COLLATE NOCASE,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('ADMIN', 'MEMBER')),
    password_hash TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL,
    UNIQUE (email)
);

CREATE TABLE sessions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    csrf_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE leads (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('WAITLIST', 'DEMO')),
    email TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE workspace_governance (
    workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
    per_user_active_run_limit INTEGER NOT NULL,
    global_active_run_limit INTEGER NOT NULL,
    per_run_cost_ceiling_usd REAL NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE research_projects (
    id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    created_by TEXT NOT NULL REFERENCES users(id),
    topic TEXT NOT NULL,
    target_market TEXT NOT NULL,
    requested_depth INTEGER NOT NULL CHECK (requested_depth > 0),
    cost_purpose TEXT NOT NULL,
    status TEXT NOT NULL,
    current_stage INTEGER NOT NULL DEFAULT 1 CHECK (current_stage BETWEEN 1 AND 6),
    interpretation_json TEXT NOT NULL,
    conversations_analyzed INTEGER NOT NULL DEFAULT 0,
    useful_experiences INTEGER NOT NULL DEFAULT 0,
    eta_seconds INTEGER,
    corpus_frozen_at TEXT,
    synthesis_started_at TEXT,
    started_at TEXT,
    completed_at TEXT,
    cancelled_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE source_plans (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL UNIQUE REFERENCES research_projects(id) ON DELETE CASCADE,
    global_depth INTEGER NOT NULL CHECK (global_depth > 0),
    status TEXT NOT NULL,
    interpretation_json TEXT NOT NULL,
    allocator_label TEXT NOT NULL,
    created_at TEXT NOT NULL,
    frozen_at TEXT
);

CREATE TABLE source_plan_entries (
    id TEXT PRIMARY KEY,
    source_plan_id TEXT NOT NULL REFERENCES source_plans(id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    eligible INTEGER NOT NULL CHECK (eligible IN (0, 1)),
    active INTEGER NOT NULL CHECK (active IN (0, 1)),
    reason TEXT NOT NULL,
    assigned_depth INTEGER NOT NULL CHECK (assigned_depth >= 0),
    initial_assigned_depth INTEGER NOT NULL CHECK (initial_assigned_depth >= 0),
    maximum_topup INTEGER NOT NULL DEFAULT 0 CHECK (maximum_topup >= 0),
    config_snapshot_json TEXT NOT NULL,
    model_snapshot_json TEXT NOT NULL,
    spend_snapshot_json TEXT NOT NULL,
    budget_revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE (source_plan_id, platform)
);

CREATE TABLE source_jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    plan_entry_id TEXT NOT NULL UNIQUE REFERENCES source_plan_entries(id),
    platform TEXT NOT NULL,
    status TEXT NOT NULL,
    stage_seq INTEGER NOT NULL DEFAULT 1 CHECK (stage_seq BETWEEN 1 AND 5),
    assigned_depth INTEGER NOT NULL,
    actual_depth INTEGER NOT NULL DEFAULT 0,
    primary_count INTEGER NOT NULL DEFAULT 0,
    checkpoint_json TEXT NOT NULL DEFAULT '{}',
    exhaustion_reason TEXT NOT NULL DEFAULT '',
    terminal_error TEXT NOT NULL DEFAULT '',
    retryable INTEGER NOT NULL DEFAULT 0 CHECK (retryable IN (0, 1)),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
    completed_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TRIGGER source_job_stage_monotonic
BEFORE UPDATE OF stage_seq ON source_jobs
WHEN NEW.stage_seq < OLD.stage_seq
BEGIN
    SELECT RAISE(ABORT, 'source job stage cannot move backwards');
END;

CREATE TABLE execution_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    source_job_id TEXT REFERENCES source_jobs(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TRIGGER execution_ledger_no_update
BEFORE UPDATE ON execution_ledger
BEGIN
    SELECT RAISE(ABORT, 'execution ledger is append-only');
END;

CREATE TRIGGER execution_ledger_no_delete
BEFORE DELETE ON execution_ledger
BEGIN
    SELECT RAISE(ABORT, 'execution ledger is append-only');
END;

CREATE TABLE sources (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    platform TEXT NOT NULL,
    origin_unit_id TEXT NOT NULL,
    source_url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    channel_id TEXT NOT NULL DEFAULT '',
    channel_name TEXT NOT NULL DEFAULT '',
    contributor_id TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE (project_id, platform, origin_unit_id)
);

CREATE TABLE evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    source_job_id TEXT NOT NULL REFERENCES source_jobs(id) ON DELETE CASCADE,
    source_id TEXT NOT NULL REFERENCES sources(id),
    platform TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    verbatim_text TEXT NOT NULL,
    source_url TEXT NOT NULL,
    classification TEXT NOT NULL CHECK (classification IN ('PRIMARY', 'SECONDARY', 'LOW')),
    evidence_basis TEXT NOT NULL CHECK (evidence_basis IN ('DIRECT', 'CONTEXT_SUPPORTED')),
    richness TEXT NOT NULL CHECK (richness IN ('HIGH', 'MEDIUM', 'LOW')),
    language TEXT NOT NULL DEFAULT '',
    origin_unit_id TEXT NOT NULL,
    contributor_id TEXT NOT NULL DEFAULT '',
    query_provenance_json TEXT NOT NULL DEFAULT '[]',
    incident_group TEXT NOT NULL,
    market_fidelity TEXT NOT NULL DEFAULT 'ELIGIBLE',
    source_timestamp TEXT NOT NULL DEFAULT '',
    config_version TEXT NOT NULL,
    model_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (project_id, evidence_id)
);

CREATE INDEX evidence_project_classification ON evidence(project_id, classification);
CREATE INDEX evidence_project_origin ON evidence(project_id, platform, origin_unit_id);

CREATE TABLE evidence_context (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    evidence_row_id INTEGER NOT NULL REFERENCES evidence(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    context_external_id TEXT NOT NULL,
    verbatim_text TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    available INTEGER NOT NULL CHECK (available IN (0, 1)),
    UNIQUE (evidence_row_id, role, context_external_id)
);

CREATE TABLE incident_relations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    evidence_id TEXT NOT NULL,
    canonical_evidence_id TEXT NOT NULL,
    incident_group TEXT NOT NULL,
    relation_type TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (project_id, evidence_id, canonical_evidence_id, relation_type)
);

CREATE TABLE progress_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    source_job_id TEXT REFERENCES source_jobs(id) ON DELETE CASCADE,
    stage_seq INTEGER NOT NULL,
    conversations_analyzed INTEGER NOT NULL,
    useful_experiences INTEGER NOT NULL,
    elapsed_seconds REAL NOT NULL,
    throughput_per_second REAL,
    eta_seconds INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE synthesis_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    status TEXT NOT NULL,
    corpus_sha256 TEXT NOT NULL,
    evidence_count INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE findings (
    id TEXT PRIMARY KEY,
    synthesis_run_id TEXT NOT NULL REFERENCES synthesis_runs(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL REFERENCES research_projects(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    tension TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (project_id, ordinal)
);

CREATE TABLE finding_evidence (
    finding_id TEXT NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
    evidence_row_id INTEGER NOT NULL REFERENCES evidence(id) ON DELETE CASCADE,
    PRIMARY KEY (finding_id, evidence_row_id)
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);
