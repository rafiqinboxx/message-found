ALTER TABLE research_projects ADD COLUMN deleted_at TEXT;

CREATE INDEX research_projects_workspace_visible_idx
ON research_projects(workspace_id, deleted_at, created_at);
