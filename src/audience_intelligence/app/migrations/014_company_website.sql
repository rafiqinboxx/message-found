-- Optional company website (2026-09-15). Existing projects and profiles keep '' and load unchanged.
ALTER TABLE research_projects ADD COLUMN company_website TEXT NOT NULL DEFAULT '';
-- Profiles are matched by name AND website identity, so namesakes never reuse each other's profile.
ALTER TABLE company_profiles ADD COLUMN website_key TEXT NOT NULL DEFAULT '';
ALTER TABLE company_profiles ADD COLUMN website_json TEXT NOT NULL DEFAULT '{}';
CREATE INDEX company_profiles_site_lookup ON company_profiles(workspace_id,normalized_name,website_key,created_at DESC);
