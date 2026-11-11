-- Prospective company context. Profiles and project links are immutable; no history is rewritten.
CREATE TABLE company_profiles (
 id TEXT PRIMARY KEY,
 workspace_id TEXT NOT NULL REFERENCES workspaces(id),
 normalized_name TEXT NOT NULL,
 submitted_name TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('RESOLVED','AMBIGUOUS','UNAVAILABLE')),
 canonical_name TEXT NOT NULL,
 facts_json TEXT NOT NULL,
 sources_json TEXT NOT NULL,
 retrieval_date TEXT NOT NULL,
 notice TEXT NOT NULL,
 attempt_id TEXT NOT NULL REFERENCES live_attempts(id),
 policy_version TEXT NOT NULL,
 created_at TEXT NOT NULL
);
CREATE INDEX company_profiles_lookup ON company_profiles(workspace_id,normalized_name,created_at DESC);
CREATE TABLE project_company_context (
 project_id TEXT PRIMARY KEY REFERENCES research_projects(id),
 profile_id TEXT NOT NULL REFERENCES company_profiles(id),
 reused INTEGER NOT NULL CHECK(reused IN (0,1)),
 created_at TEXT NOT NULL
);
CREATE TRIGGER company_profile_no_update BEFORE UPDATE ON company_profiles
BEGIN SELECT RAISE(ABORT,'company profile is immutable'); END;
CREATE TRIGGER company_profile_no_delete BEFORE DELETE ON company_profiles
BEGIN SELECT RAISE(ABORT,'company profile is immutable'); END;
CREATE TRIGGER project_company_context_no_update BEFORE UPDATE ON project_company_context
BEGIN SELECT RAISE(ABORT,'project company context is immutable'); END;
CREATE TRIGGER project_company_context_no_delete BEFORE DELETE ON project_company_context
BEGIN SELECT RAISE(ABORT,'project company context is immutable'); END;

DROP TRIGGER live_evidence_guard;
CREATE TRIGGER live_evidence_guard BEFORE INSERT ON evidence
WHEN (SELECT execution_mode FROM research_projects WHERE id=NEW.project_id)='LIVE_VALIDATION'
AND (NEW.model_version != 'gpt-5.6-sol' OR NEW.config_version NOT LIKE 'live:%'
 OR NEW.source_url LIKE '%example.invalid%'
 OR (NEW.market_eligibility != 'ELIGIBLE' AND NOT
  (NEW.market_eligibility='CONTEXTUAL_UNVERIFIED' AND EXISTS
   (SELECT 1 FROM qualification_runs q WHERE q.project_id=NEW.project_id
    AND json_extract(q.policy_json,'$.version')='qualified-experience-v4'))))
BEGIN SELECT RAISE(ABORT, 'fixture or ineligible evidence in live project'); END;

-- V4 synthesis includes both strictly attributed and contextual/unverified records.
DROP VIEW qualified_experience_measures;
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
 AND (e.market_eligibility='ELIGIBLE' OR
  (json_extract(q.policy_json,'$.version')='qualified-experience-v4' AND e.market_eligibility='CONTEXTUAL_UNVERIFIED'))
 AND NOT EXISTS (SELECT 1 FROM incident_relations i WHERE i.project_id=e.project_id AND i.evidence_id=e.evidence_id)) synthesis_records,
 (SELECT COUNT(DISTINCT f.evidence_row_id) FROM finding_evidence f JOIN findings n ON n.id=f.finding_id
 WHERE n.project_id=q.project_id) cited_records
 FROM qualification_runs q;
