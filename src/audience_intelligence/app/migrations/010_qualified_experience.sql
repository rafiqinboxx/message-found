-- Additive and prospective: no historical evidence/count/label rewrites.
CREATE TABLE qualification_runs (
 project_id TEXT PRIMARY KEY REFERENCES research_projects(id),
 policy_json TEXT NOT NULL,
 created_at TEXT NOT NULL
);
CREATE TABLE screened_experiences (
 project_id TEXT NOT NULL REFERENCES qualification_runs(project_id),
 evidence_id TEXT NOT NULL,
 source_job_id TEXT NOT NULL REFERENCES source_jobs(id),
 platform TEXT NOT NULL CHECK(platform IN ('X','YOUTUBE')),
 row_json TEXT NOT NULL,
 dimensions_json TEXT NOT NULL,
 qualified INTEGER NOT NULL CHECK(qualified IN (0,1)),
 attempt_id TEXT NOT NULL REFERENCES live_attempts(id),
 created_at TEXT NOT NULL,
 PRIMARY KEY(project_id,evidence_id)
);
CREATE TRIGGER qualification_policy_immutable BEFORE UPDATE ON qualification_runs
BEGIN SELECT RAISE(ABORT, 'qualification policy is immutable'); END;
CREATE TRIGGER screened_experience_immutable BEFORE UPDATE ON screened_experiences
BEGIN SELECT RAISE(ABORT, 'screened verdict is immutable'); END;
CREATE TRIGGER screened_experience_no_delete BEFORE DELETE ON screened_experiences
BEGIN SELECT RAISE(ABORT, 'screened audit is append-only'); END;
CREATE TRIGGER screened_experience_ownership BEFORE INSERT ON screened_experiences
WHEN NOT EXISTS (SELECT 1 FROM source_jobs j WHERE j.id=NEW.source_job_id
 AND j.project_id=NEW.project_id AND j.platform=NEW.platform)
 OR NOT EXISTS (SELECT 1 FROM live_attempts a WHERE a.id=NEW.attempt_id
 AND a.project_id=NEW.project_id AND a.kind='SOL' AND a.status='SUCCEEDED_RECONCILED')
BEGIN SELECT RAISE(ABORT, 'screened provenance mismatch'); END;
CREATE TRIGGER qualified_depth_admission BEFORE INSERT ON evidence
WHEN EXISTS (SELECT 1 FROM qualification_runs q WHERE q.project_id=NEW.project_id)
 AND NOT EXISTS (SELECT 1 FROM screened_experiences s WHERE s.project_id=NEW.project_id
 AND s.evidence_id=NEW.evidence_id AND s.source_job_id=NEW.source_job_id
 AND s.platform=NEW.platform AND s.qualified=1)
BEGIN SELECT RAISE(ABORT, 'unqualified evidence cannot fill depth'); END;
CREATE VIEW qualified_experience_measures AS
 SELECT q.project_id, q.policy_json,
 ((SELECT COUNT(DISTINCT json_extract(j.value,'$.id')) FROM live_attempts a,
 json_each(a.response_json,'$.data') j WHERE a.project_id=q.project_id AND a.kind='X'
 AND a.operation_key LIKE 'x:%' AND a.status='SUCCEEDED_RECONCILED'
 AND json_type(a.response_json,'$.meta')='object') +
 (SELECT COUNT(DISTINCT json_extract(j.value,'$.snippet.topLevelComment.id')) FROM live_attempts a,
 json_each(a.response_json,'$.items') j WHERE a.project_id=q.project_id AND a.kind='YOUTUBE'
 AND a.status='SUCCEEDED_RECONCILED')) retrieved_records,
 (SELECT COUNT(*) FROM screened_experiences s WHERE s.project_id=q.project_id) screened_records,
 (SELECT COUNT(*) FROM evidence e WHERE e.project_id=q.project_id) qualified_experiences,
 (SELECT COUNT(*) FROM evidence e WHERE e.project_id=q.project_id AND e.classification='PRIMARY'
 AND e.market_eligibility='ELIGIBLE' AND NOT EXISTS
 (SELECT 1 FROM incident_relations i WHERE i.project_id=e.project_id AND i.evidence_id=e.evidence_id)) synthesis_records,
 (SELECT COUNT(DISTINCT f.evidence_row_id) FROM finding_evidence f JOIN findings n ON n.id=f.finding_id
 WHERE n.project_id=q.project_id) cited_records
 FROM qualification_runs q;
