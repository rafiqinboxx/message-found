-- Per-run positive/negative metadata cache, separate from verbatim evidence.
CREATE TABLE market_metadata_cache (
 project_id TEXT NOT NULL REFERENCES qualification_runs(project_id),
 platform TEXT NOT NULL CHECK(platform IN ('X','YOUTUBE')),
 resource_id TEXT NOT NULL,
 payload_json TEXT NOT NULL,
 attempt_id TEXT NOT NULL REFERENCES live_attempts(id),
 observed_at TEXT NOT NULL,
 PRIMARY KEY(project_id,platform,resource_id)
);
CREATE TRIGGER market_metadata_provenance BEFORE INSERT ON market_metadata_cache
BEGIN
 SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM live_attempts a WHERE a.id=NEW.attempt_id
  AND a.project_id=NEW.project_id AND a.kind=NEW.platform AND a.status='SUCCEEDED_RECONCILED')
 THEN RAISE(ABORT,'metadata requires owned reconciled provider response') END;
END;
CREATE TRIGGER market_metadata_no_update BEFORE UPDATE ON market_metadata_cache
BEGIN SELECT RAISE(ABORT,'immutable market metadata'); END;
CREATE TRIGGER market_metadata_no_delete BEFORE DELETE ON market_metadata_cache
BEGIN SELECT RAISE(ABORT,'immutable market metadata'); END;
