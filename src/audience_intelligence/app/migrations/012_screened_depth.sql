-- Prospective only: absence means historical counting semantics.
CREATE TABLE research_depth_contracts (
 project_id TEXT PRIMARY KEY REFERENCES research_projects(id),
 version TEXT NOT NULL CHECK(version='screened-depth-v1'),
 reference_time TEXT NOT NULL
);
CREATE TRIGGER depth_contract_immutable BEFORE UPDATE ON research_depth_contracts
BEGIN SELECT RAISE(ABORT, 'depth contract is immutable'); END;
CREATE TRIGGER depth_contract_no_delete BEFORE DELETE ON research_depth_contracts
BEGIN SELECT RAISE(ABORT, 'depth contract is immutable'); END;
CREATE TRIGGER screened_target_bound BEFORE INSERT ON screened_experiences
WHEN EXISTS (SELECT 1 FROM research_depth_contracts WHERE project_id=NEW.project_id)
 AND NOT EXISTS (SELECT 1 FROM screened_experiences WHERE project_id=NEW.project_id AND evidence_id=NEW.evidence_id)
 AND (SELECT COUNT(*) FROM screened_experiences WHERE source_job_id=NEW.source_job_id)
 >= (SELECT assigned_depth FROM source_jobs WHERE id=NEW.source_job_id)
BEGIN SELECT RAISE(ABORT, 'screened source target reached'); END;
CREATE TABLE video_publication_observations (
 project_id TEXT NOT NULL REFERENCES research_depth_contracts(project_id),
 video_id TEXT NOT NULL,
 resource TEXT NOT NULL CHECK(resource IN ('search','videos')),
 attempt_id TEXT NOT NULL REFERENCES live_attempts(id),
 published_at TEXT NOT NULL,
 PRIMARY KEY(project_id,video_id,resource,attempt_id,published_at)
);
CREATE TRIGGER video_date_immutable BEFORE UPDATE ON video_publication_observations
BEGIN SELECT RAISE(ABORT, 'provider publication observation is immutable'); END;
CREATE TRIGGER video_date_no_delete BEFORE DELETE ON video_publication_observations
BEGIN SELECT RAISE(ABORT, 'provider publication observation is immutable'); END;
-- Keep the anti-inflation guards; choose their ledger by immutable run version.
DROP TRIGGER live_count_guard;
CREATE TRIGGER live_count_guard BEFORE UPDATE OF conversations_analyzed ON research_projects
WHEN NEW.execution_mode='LIVE_VALIDATION' AND NEW.conversations_analyzed !=
 CASE WHEN EXISTS(SELECT 1 FROM research_depth_contracts WHERE project_id=NEW.id)
 THEN (SELECT COUNT(*) FROM screened_experiences WHERE project_id=NEW.id)
 ELSE (SELECT COUNT(*) FROM evidence WHERE project_id=NEW.id) END
BEGIN SELECT RAISE(ABORT, 'synthetic live count rejected'); END;
DROP TRIGGER live_job_count_guard;
CREATE TRIGGER live_job_count_guard BEFORE UPDATE OF actual_depth ON source_jobs
WHEN (SELECT execution_mode FROM research_projects WHERE id=NEW.project_id)='LIVE_VALIDATION'
 AND NEW.actual_depth != CASE WHEN EXISTS(SELECT 1 FROM research_depth_contracts WHERE project_id=NEW.project_id)
 THEN (SELECT COUNT(*) FROM screened_experiences WHERE source_job_id=NEW.id)
 ELSE (SELECT COUNT(*) FROM evidence WHERE source_job_id=NEW.id) END
BEGIN SELECT RAISE(ABORT, 'synthetic source count rejected'); END;
