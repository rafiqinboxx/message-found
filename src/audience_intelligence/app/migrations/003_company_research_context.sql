PRAGMA foreign_keys = ON;

-- Stage 1 is a fixed Financial Freedom / India demonstration. Existing projects
-- can therefore be backfilled deterministically without inventing user data.
ALTER TABLE research_projects ADD COLUMN company_name TEXT NOT NULL
    DEFAULT 'Demo Financial Services Company';
ALTER TABLE research_projects ADD COLUMN sector_context TEXT NOT NULL
    DEFAULT 'Financial services';

ALTER TABLE source_plans ADD COLUMN company_name TEXT NOT NULL
    DEFAULT 'Demo Financial Services Company';
ALTER TABLE source_plans ADD COLUMN sector_context TEXT NOT NULL
    DEFAULT 'Financial services';
