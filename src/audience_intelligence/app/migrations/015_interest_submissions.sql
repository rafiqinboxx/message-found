-- Early-access enquiries from the public homepage (2026-09-16). Personal data: readable only by the founder
-- through the authenticated /leads view and its export, never rendered on a public page and never indexed.
CREATE TABLE interest_submissions (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    email TEXT NOT NULL,
    email_key TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
-- One person is one enquiry per kind: a repeated submission updates the existing row instead of duplicating it.
CREATE UNIQUE INDEX interest_submissions_identity ON interest_submissions(kind, email_key);
CREATE INDEX interest_submissions_recent ON interest_submissions(created_at DESC);
