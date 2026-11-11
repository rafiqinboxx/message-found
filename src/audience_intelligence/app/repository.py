from __future__ import annotations
from audience_intelligence.depth import count as depth_count, is_screened

from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
import sqlite3
import uuid
from typing import Any, Iterable, Mapping, Sequence

from . import active_support
from .auth import SessionTokens, token_hash
from .database import Database, utc_now
from .domain import (
    DEMO_SCHEDULE_STAGES, EvidenceWrite, SourceAllocation, STAGES,
    TERMINAL_SOURCE_STATES,
)
from .demo_outputs import DemoOutputWrite


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Repository:
    def __init__(self, database: Database) -> None:
        self.database = database

    #: Early-access enquiries from the public homepage. Founder-only: nothing here is ever shown publicly.
    def save_interest(self, *, kind: str, email: str, company: str = "", note: str = "", source: str = "") -> str:
        """Record one enquiry. A repeat from the same address updates that row rather than adding another."""
        identifier, now = new_id("int"), utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT INTO interest_submissions(id, kind, email, email_key, company, note, source, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(kind, email_key) DO UPDATE SET email=excluded.email, company=excluded.company, "
                "note=excluded.note, source=excluded.source, created_at=excluded.created_at",
                (identifier, kind, email, email.strip().lower(), company, note, source, now),
            )
            row = connection.execute(
                "SELECT id FROM interest_submissions WHERE kind=? AND email_key=?", (kind, email.strip().lower()),
            ).fetchone()
        return str(row["id"]) if row else identifier

    def interest_submissions(self) -> list[Mapping[str, Any]]:
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT id, kind, email, company, note, source, created_at FROM interest_submissions "
                "ORDER BY created_at DESC")]

    def create_admin(
        self, email: str, display_name: str, password_hash: str, *, workspace_name: str,
        per_user_limit: int = 1, global_limit: int = 2, cost_ceiling_usd: float = 5.0,
    ) -> str:
        workspace_id, user_id, now = new_id("ws"), new_id("usr"), utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT INTO workspaces VALUES (?, ?, ?)",
                (workspace_id, workspace_name, now),
            )
            connection.execute(
                "INSERT INTO users(id, workspace_id, email, display_name, role, password_hash, created_at) "
                "VALUES (?, ?, ?, ?, 'ADMIN', ?, ?)",
                (user_id, workspace_id, email.strip().casefold(), display_name, password_hash, now),
            )
            connection.execute(
                "INSERT INTO workspace_governance VALUES (?, ?, ?, ?, ?)",
                (workspace_id, per_user_limit, global_limit, cost_ceiling_usd, now),
            )
        return user_id

    def user_by_email(self, email: str) -> Mapping[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM users WHERE email = ? AND is_active = 1",
                (email.strip().casefold(),),
            ).fetchone()
            return dict(row) if row else None

    @staticmethod
    def _company_key(name: str) -> str:
        return " ".join(str(name).strip().casefold().split())

    def company_understanding(self, project_id: str) -> Mapping[str, Any] | None:
        with self.database.connect() as connection:
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_company_context'"
            ).fetchone()
            if not exists:return None
            row = connection.execute(
                "SELECT p.*,l.reused FROM project_company_context l JOIN company_profiles p "
                "ON p.id=l.profile_id WHERE l.project_id=?", (project_id,)).fetchone()
        if not row:return None
        result=dict(row);result['profile_id']=result.pop('id')
        result['facts']=json.loads(result.pop('facts_json'))
        result['sources']=json.loads(result.pop('sources_json'))
        result['website']=json.loads(result.pop('website_json','{}') or '{}')
        result['reused']=bool(result['reused'])
        return result

    def reusable_company_understanding(self, workspace_id: str, name: str, max_age_days: int,
                                       website_key: str = "") -> Mapping[str, Any] | None:
        """Reuse only a profile for the same name AND the same website identity ('' = no website supplied)."""
        from datetime import datetime, timezone, timedelta
        cutoff=(datetime.now(timezone.utc)-timedelta(days=max_age_days)).isoformat().replace('+00:00','Z')
        with self.database.connect() as connection:
            row=connection.execute(
                "SELECT id FROM company_profiles WHERE workspace_id=? AND normalized_name=? AND website_key=? "
                "AND created_at>=? ORDER BY created_at DESC LIMIT 1",
                (workspace_id,self._company_key(name),str(website_key or ''),cutoff)).fetchone()
        return {'profile_id':str(row['id'])} if row else None

    def link_company_understanding(self, project_id: str, profile_id: str, *, reused: bool) -> None:
        with self.database.transaction() as connection:
            connection.execute('INSERT INTO project_company_context VALUES (?,?,?,?)',
                               (project_id,profile_id,int(reused),utc_now()))

    def save_company_understanding(self, project: Mapping[str,Any], result: Mapping[str,Any],
                                   attempt_id: str, policy_version: str, *, website_key: str = '',
                                   website: Mapping[str,Any] | None = None) -> str:
        profile_id=new_id('cmp');now=utc_now();retrieval_date=now[:10]
        with self.database.transaction() as connection:
            attempt=connection.execute(
                "SELECT 1 FROM live_attempts WHERE id=? AND project_id=? AND kind='SOL' "
                "AND status='SUCCEEDED_RECONCILED'",(attempt_id,project['id'])).fetchone()
            if not attempt:raise ValueError('company profile requires reconciled project attempt')
            connection.execute('INSERT INTO company_profiles(id,workspace_id,normalized_name,submitted_name,status,'
                'canonical_name,facts_json,sources_json,retrieval_date,notice,attempt_id,policy_version,created_at,'
                'website_key,website_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(
                profile_id,project['workspace_id'],self._company_key(project['company_name']),project['company_name'],
                result['status'],result['canonical_name'],_json(result['facts']),_json(result['sources']),
                retrieval_date,result['notice'],attempt_id,policy_version,now,str(website_key or ''),_json(dict(website or {}))))
            connection.execute('INSERT INTO project_company_context VALUES (?,?,0,?)',(project['id'],profile_id,now))
        return profile_id

    def reset_admin_password(self, email: str, password_hash: str) -> str:
        """Replace one active admin's password and revoke every existing session."""
        with self.database.transaction() as connection:
            user = connection.execute(
                "SELECT id, role FROM users WHERE email = ? AND is_active = 1",
                (email.strip().casefold(),),
            ).fetchone()
            if not user or user["role"] != "ADMIN":
                raise ValueError("active admin account not found")
            connection.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (password_hash, user["id"]),
            )
            connection.execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],))
            return str(user["id"])

    def create_session(self, user_id: str, tokens: SessionTokens) -> None:
        now = utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    tokens.session_id, user_id, token_hash(tokens.session_token),
                    token_hash(tokens.csrf_token), now, tokens.expires_at, now,
                ),
            )

    def session_user(self, session_token: str) -> Mapping[str, Any] | None:
        if not session_token:
            return None
        now = utc_now()
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT u.*, w.name AS workspace_name, s.id AS session_id, "
                "s.csrf_hash, s.expires_at "
                "FROM sessions s JOIN users u ON u.id = s.user_id "
                "JOIN workspaces w ON w.id = u.workspace_id "
                "WHERE s.token_hash = ? AND s.expires_at > ? AND u.is_active = 1",
                (token_hash(session_token), now),
            ).fetchone()
            if row:
                connection.execute(
                    "UPDATE sessions SET last_seen_at = ? WHERE id = ?", (now, row["session_id"])
                )
            return dict(row) if row else None

    def csrf_valid(self, session_id: str, csrf_token: str) -> bool:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT csrf_hash FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return bool(row and hmac.compare_digest(
            hashlib.sha256(csrf_token.encode("utf-8")).hexdigest(), str(row[0])
        ))

    def delete_session(self, session_token: str) -> None:
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(session_token),))

    def add_lead(self, kind: str, email: str, company: str = "", message: str = "") -> str:
        lead_id = new_id("lead")
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT INTO leads VALUES (?, ?, ?, ?, ?, ?)",
                (lead_id, kind, email.strip(), company.strip(), message.strip(), utc_now()),
            )
        return lead_id

    def ensure_approved_demo_project(
        self, user: Mapping[str, Any], fixture: Mapping[str, Any],
    ) -> str:
        """Idempotently persist the approved Message Found demonstration.

        The project key is stable per workspace, so this never replaces or
        mutates research created through the normal product flow.
        """
        workspace_id, user_id = str(user["workspace_id"]), str(user["id"])
        digest = hashlib.sha256(f"{workspace_id}\0message-found-approved-demo-v1".encode()).hexdigest()
        project_id = f"prj_{digest[:20]}"
        now = utc_now()
        with self.database.transaction() as connection:
            existing = connection.execute(
                "SELECT id FROM research_projects WHERE id = ?", (project_id,),
            ).fetchone()
            if existing:
                return project_id

            interpretation = {
                "status": "PROCEED",
                "interpreted_topic": "Financial freedom",
                "target_market": "India",
                "mode": "approved saved demonstration",
                "fixture_version": fixture["fixture_version"],
            }
            connection.execute(
                "INSERT INTO research_projects("
                "id, workspace_id, created_by, topic, target_market, requested_depth, cost_purpose, "
                "status, current_stage, interpretation_json, conversations_analyzed, useful_experiences, "
                "eta_seconds, corpus_frozen_at, synthesis_started_at, started_at, completed_at, "
                "created_at, updated_at, company_name, sector_context, execution_mode) "
                "VALUES (?, ?, ?, 'Financial freedom', 'India', 1000, 'DEMO', 'COMPLETED', 6, ?, "
                "1000, 51, 0, ?, ?, ?, ?, ?, ?, 'Demo Financial Services Company', 'Financial services', 'DEMO')",
                (project_id, workspace_id, user_id, _json(interpretation), now, now, now, now, now, now),
            )

            plan_id = f"plan_{digest[:20]}"
            connection.execute(
                "INSERT INTO source_plans(id, project_id, global_depth, status, interpretation_json, "
                "allocator_label, created_at, frozen_at, company_name, sector_context) "
                "VALUES (?, ?, 1000, 'COMPLETED', ?, 'approved saved demonstration', ?, ?, "
                "'Demo Financial Services Company', 'Financial services')",
                (plan_id, project_id, _json(interpretation), now, now),
            )
            jobs: dict[str, str] = {}
            for platform, assigned in (("X", 500), ("YOUTUBE", 500)):
                suffix = hashlib.sha256(f"{project_id}\0{platform}".encode()).hexdigest()[:20]
                entry_id, job_id = f"spe_{suffix}", f"job_{suffix}"
                jobs[platform] = job_id
                connection.execute(
                    "INSERT INTO source_plan_entries(id, source_plan_id, platform, eligible, active, "
                    "reason, assigned_depth, initial_assigned_depth, maximum_topup, config_snapshot_json, "
                    "model_snapshot_json, spend_snapshot_json, budget_revision, created_at) "
                    "VALUES (?, ?, ?, 1, 1, 'Approved saved demonstration', ?, ?, 0, '{}', '{}', '{}', 1, ?)",
                    (entry_id, plan_id, platform, assigned, assigned, now),
                )
                connection.execute(
                    "INSERT INTO source_jobs(id, project_id, plan_entry_id, platform, status, stage_seq, "
                    "assigned_depth, actual_depth, primary_count, checkpoint_json, exhaustion_reason, "
                    "terminal_error, retryable, attempt_count, started_at, completed_at, updated_at) "
                    "VALUES (?, ?, ?, ?, 'COMPLETED', 5, ?, ?, ?, '{}', '', '', 0, 1, ?, ?, ?)",
                    (job_id, project_id, entry_id, platform, assigned, assigned,
                     sum(1 for row in fixture["evidence"] if row["platform"].upper() == platform and row.get("finding")),
                     now, now, now),
                )

            evidence_rows: dict[str, int] = {}
            for ordinal, item in enumerate(fixture["evidence"], 1):
                platform = str(item["platform"]).upper()
                evidence_id = str(item["id"])
                origin_unit_id = evidence_id
                source_key = "\0".join((project_id, evidence_id))
                source_id = f"src_{hashlib.sha256(source_key.encode()).hexdigest()[:20]}"
                source_url = f"https://example.invalid/{evidence_id}"
                connection.execute(
                    "INSERT INTO sources(id, project_id, platform, origin_unit_id, source_url, title, "
                    "channel_id, channel_name, contributor_id, metadata_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 'Approved demonstration source', '', '', '', '{}', ?)",
                    (source_id, project_id, platform, origin_unit_id, source_url, now),
                )
                classification = "PRIMARY" if item.get("finding") else "LOW"
                cursor = connection.execute(
                    "INSERT INTO evidence(project_id, source_job_id, source_id, platform, evidence_id, "
                    "verbatim_text, source_url, classification, evidence_basis, richness, language, "
                    "origin_unit_id, contributor_id, query_provenance_json, incident_group, "
                    "market_eligibility, market_reason, source_timestamp, config_version, model_version, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'DIRECT', ?, 'English', ?, '', '[]', ?, "
                    "'ELIGIBLE', 'Approved canonical demonstration evidence', ?, ?, ?, ?)",
                    (project_id, jobs[platform], source_id, platform, evidence_id, str(item["text"]),
                     source_url, classification, "HIGH" if classification == "PRIMARY" else "LOW",
                     origin_unit_id, evidence_id, str(item.get("date", "")),
                     str(fixture["fixture_version"]), "approved-canonical-fixture", now),
                )
                evidence_rows[evidence_id] = int(cursor.lastrowid)

            synthesis_id = f"syn_{digest[:20]}"
            connection.execute(
                "INSERT INTO synthesis_runs(id, project_id, provider, model, profile_json, status, "
                "corpus_sha256, evidence_count, started_at, completed_at, error, attempt_count, "
                "outcome_ambiguous, updated_at) VALUES (?, ?, 'fixture', 'approved-canonical-fixture', "
                "'{}', 'COMPLETED', ?, 51, ?, ?, '', 1, 0, ?)",
                (synthesis_id, project_id, hashlib.sha256(_json(fixture["evidence"]).encode()).hexdigest(), now, now, now),
            )
            finding_ids: dict[int, str] = {}
            for ordinal, item in enumerate(fixture["findings"], 1):
                finding_key = "\0".join((project_id, str(ordinal), str(item["t"])))
                finding_id = f"fnd_{hashlib.sha256(finding_key.encode()).hexdigest()[:20]}"
                finding_ids[ordinal] = finding_id
                connection.execute(
                    "INSERT INTO findings(id, synthesis_run_id, project_id, ordinal, title, summary, tension, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (finding_id, synthesis_id, project_id, ordinal, item["t"], item["d"], item["implication"], now),
                )
                label = f"Finding {ordinal:02d}"
                for evidence in fixture["evidence"]:
                    if evidence.get("finding") == label:
                        connection.execute(
                            "INSERT INTO finding_evidence(finding_id, evidence_row_id) VALUES (?, ?)",
                            (finding_id, evidence_rows[str(evidence["id"])]),
                        )

            output_specs = (
                ("LANGUAGE_GAP", fixture["gap_analysis"]),
                ("HOOK", fixture["hooks"][:10]),
                ("MARKETING_BRIEF", fixture["brief"]),
            )
            for output_type, items in output_specs:
                for ordinal, content in enumerate(items, 1):
                    output_key = "\0".join((project_id, output_type, str(ordinal)))
                    output_id = f"out_{hashlib.sha256(output_key.encode()).hexdigest()[:20]}"
                    payload = dict(content)
                    payload["fixture_version"] = fixture["fixture_version"]
                    connection.execute(
                        "INSERT INTO demo_outputs(id, project_id, workspace_id, output_type, ordinal, "
                        "provider, model, fixture_version, content_json, created_at) "
                        "VALUES (?, ?, ?, ?, ?, 'fixture', 'approved-canonical-fixture', ?, ?, ?)",
                        (output_id, project_id, workspace_id, output_type, ordinal,
                         fixture["fixture_version"], _json(payload), now),
                    )
                    linked_ordinals = range(1, 11) if output_type == "MARKETING_BRIEF" else (
                        [((ordinal - 1) % 10) + 1]
                    )
                    for finding_ordinal in linked_ordinals:
                        connection.execute(
                            "INSERT INTO demo_output_findings(output_id, finding_id) VALUES (?, ?)",
                            (output_id, finding_ids[finding_ordinal]),
                        )
            self._append_ledger(connection, project_id, None, "APPROVED_DEMO_IMPORTED", {
                "fixture_version": fixture["fixture_version"], "evidence_count": 67,
                "finding_count": 10, "output_sections": {"gap": 2, "hooks": 10, "brief": 16},
            })
        return project_id

    def update_approved_demo_progress(
        self, project_id: str, *, stage: int, analyzed: int, now_message: str,
        eta_seconds: int | None = None,
    ) -> None:
        """Persist one observable deterministic-demo milestone."""
        # Validated against the demonstration's own schedule, not the user-visible
        # stage list: the two are deliberately different lengths.
        if stage not in DEMO_SCHEDULE_STAGES:
            raise ValueError("unknown demonstration stage")
        now = utc_now()
        with self.database.transaction() as connection:
            project = connection.execute(
                "SELECT requested_depth FROM research_projects WHERE id = ?", (project_id,),
            ).fetchone()
            if not project:
                raise KeyError(project_id)
            depth = int(project["requested_depth"])
            count = min(depth, max(0, int(analyzed)))
            remaining = max(0, depth - count)
            eta = 0 if not remaining else max(1, int(eta_seconds or 1))
            connection.execute(
                "UPDATE research_projects SET status = 'RUNNING', current_stage = ?, "
                "conversations_analyzed = ?, useful_experiences = ?, eta_seconds = ?, "
                "started_at = COALESCE(started_at, ?), updated_at = ? WHERE id = ?",
                (stage, count, round(51 * count / depth), eta, now, now, project_id),
            )
            connection.execute(
                "INSERT INTO progress_samples(project_id, source_job_id, stage_seq, "
                "conversations_analyzed, useful_experiences, elapsed_seconds, "
                "throughput_per_second, eta_seconds, created_at) "
                "VALUES (?, NULL, ?, ?, ?, 0, NULL, ?, ?)",
                (project_id, stage, count, round(51 * count / depth), eta, now),
            )
            self._append_ledger(connection, project_id, None, "DEMO_STAGE_PROGRESS", {
                "stage": stage, "analyzed": count, "now_message": now_message,
            })

    def complete_approved_demo_project(
        self, project_id: str, fixture: Mapping[str, Any],
    ) -> None:
        """Complete an existing deterministic run from the canonical approved fixture.

        This is deliberately separate from the normal branch/join coordinator and
        is selected only for the exact approved Financial Freedom demo identity.
        """
        project_guard = self.project(project_id)
        if project_guard and project_guard.get("execution_mode") != "DEMO":
            raise ValueError("canonical completion requires explicit DEMO provenance")
        now = utc_now()
        with self.database.transaction() as connection:
            project = connection.execute(
                "SELECT * FROM research_projects WHERE id = ?", (project_id,),
            ).fetchone()
            if not project:
                raise KeyError(project_id)
            if connection.execute(
                "SELECT COUNT(*) FROM findings WHERE project_id = ?", (project_id,),
            ).fetchone()[0]:
                return
            jobs = {
                str(row["platform"]): str(row["id"])
                for row in connection.execute(
                    "SELECT id, platform FROM source_jobs WHERE project_id = ?", (project_id,),
                )
            }
            if set(jobs) != {"X", "YOUTUBE"}:
                raise RuntimeError("approved demonstration requires X and YouTube fixture jobs")

            evidence_rows: dict[str, int] = {}
            primary_by_platform = {"X": 0, "YOUTUBE": 0}
            for item in fixture["evidence"]:
                platform = str(item["platform"]).upper()
                evidence_id = str(item["id"])
                source_key = "\0".join((project_id, evidence_id))
                source_id = f"src_{hashlib.sha256(source_key.encode()).hexdigest()[:20]}"
                source_url = f"https://example.invalid/{evidence_id}"
                connection.execute(
                    "INSERT INTO sources(id, project_id, platform, origin_unit_id, source_url, title, "
                    "channel_id, channel_name, contributor_id, metadata_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 'Approved demonstration source', '', '', '', '{}', ?)",
                    (source_id, project_id, platform, evidence_id, source_url, now),
                )
                classification = "PRIMARY" if item.get("finding") else "LOW"
                primary_by_platform[platform] += int(classification == "PRIMARY")
                cursor = connection.execute(
                    "INSERT INTO evidence(project_id, source_job_id, source_id, platform, evidence_id, "
                    "verbatim_text, source_url, classification, evidence_basis, richness, language, "
                    "origin_unit_id, contributor_id, query_provenance_json, incident_group, "
                    "market_eligibility, market_reason, source_timestamp, config_version, model_version, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'DIRECT', ?, 'English', ?, '', '[]', ?, "
                    "'ELIGIBLE', 'Approved canonical demonstration evidence', ?, ?, ?, ?)",
                    (
                        project_id, jobs[platform], source_id, platform, evidence_id,
                        str(item["text"]), source_url, classification,
                        "HIGH" if classification == "PRIMARY" else "LOW", evidence_id,
                        evidence_id, str(item.get("date", "")), str(fixture["fixture_version"]),
                        "approved-canonical-fixture", now,
                    ),
                )
                evidence_rows[evidence_id] = int(cursor.lastrowid)

            for platform, job_id in jobs.items():
                assigned = connection.execute(
                    "SELECT assigned_depth FROM source_jobs WHERE id = ?", (job_id,),
                ).fetchone()[0]
                connection.execute(
                    "UPDATE source_jobs SET status = 'COMPLETED', stage_seq = 5, actual_depth = ?, "
                    "primary_count = ?, checkpoint_json = ?, exhaustion_reason = '', terminal_error = '', "
                    "retryable = 0, attempt_count = MAX(attempt_count, 1), "
                    "started_at = COALESCE(started_at, ?), completed_at = ?, updated_at = ? WHERE id = ?",
                    (
                        assigned, primary_by_platform[platform],
                        _json({"fixture_version": fixture["fixture_version"], "completed": True}),
                        now, now, now, job_id,
                    ),
                )
            connection.execute(
                "UPDATE source_plans SET status = 'FROZEN', frozen_at = COALESCE(frozen_at, ?) "
                "WHERE project_id = ?", (now, project_id),
            )

            digest = hashlib.sha256(f"{project_id}\0{fixture['fixture_version']}".encode()).hexdigest()
            synthesis_id = f"syn_{digest[:20]}"
            connection.execute(
                "INSERT INTO synthesis_runs(id, project_id, provider, model, profile_json, status, "
                "corpus_sha256, evidence_count, started_at, completed_at, error, attempt_count, "
                "outcome_ambiguous, updated_at) VALUES (?, ?, 'fixture', 'approved-canonical-fixture', "
                "'{}', 'COMPLETED', ?, 51, ?, ?, '', 1, 0, ?)",
                (
                    synthesis_id, project_id,
                    hashlib.sha256(_json(fixture["evidence"]).encode()).hexdigest(), now, now, now,
                ),
            )
            finding_ids: dict[int, str] = {}
            for ordinal, item in enumerate(fixture["findings"], 1):
                finding_key = "\0".join((project_id, str(ordinal), str(item["t"])))
                finding_id = f"fnd_{hashlib.sha256(finding_key.encode()).hexdigest()[:20]}"
                finding_ids[ordinal] = finding_id
                connection.execute(
                    "INSERT INTO findings(id, synthesis_run_id, project_id, ordinal, title, summary, tension, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        finding_id, synthesis_id, project_id, ordinal,
                        item["t"], item["d"], item["implication"], now,
                    ),
                )
                label = f"Finding {ordinal:02d}"
                for evidence in fixture["evidence"]:
                    if evidence.get("finding") == label:
                        connection.execute(
                            "INSERT INTO finding_evidence(finding_id, evidence_row_id) VALUES (?, ?)",
                            (finding_id, evidence_rows[str(evidence["id"])]),
                        )

            connection.execute(
                "UPDATE research_projects SET status = 'COMPLETED', current_stage = 6, "
                "conversations_analyzed = requested_depth, useful_experiences = 51, eta_seconds = 0, "
                "corpus_frozen_at = COALESCE(corpus_frozen_at, ?), "
                "synthesis_started_at = COALESCE(synthesis_started_at, ?), completed_at = ?, updated_at = ? "
                "WHERE id = ?",
                (now, now, now, now, project_id),
            )
            self._append_ledger(connection, project_id, None, "APPROVED_DEMO_COMPLETED", {
                "fixture_version": fixture["fixture_version"], "evidence_count": len(evidence_rows),
                "finding_count": len(finding_ids), "status": "COMPLETED",
            })

    def enforce_governance(self, user: Mapping[str, Any], max_cost_usd: float) -> None:
        with self.database.connect() as connection:
            governance = connection.execute(
                "SELECT * FROM workspace_governance WHERE workspace_id = ?", (user["workspace_id"],)
            ).fetchone()
            user_active = connection.execute(
                "SELECT COUNT(*) FROM research_projects WHERE created_by = ? "
                "AND status IN ('QUEUED', 'RUNNING', 'SYNTHESIZING')", (user["id"],)
            ).fetchone()[0]
            global_active = connection.execute(
                "SELECT COUNT(*) FROM research_projects "
                "WHERE status IN ('QUEUED', 'RUNNING', 'SYNTHESIZING')"
            ).fetchone()[0]
        if not governance:
            raise ValueError("workspace governance is not configured")
        if user_active >= governance["per_user_active_run_limit"]:
            raise RuntimeError("your active research allowance has been reached")
        if global_active >= governance["global_active_run_limit"]:
            raise RuntimeError("the research worker is currently at capacity")
        if max_cost_usd > float(governance["per_run_cost_ceiling_usd"]):
            raise RuntimeError("run cost guard exceeds the workspace ceiling")

    def create_project_with_plan(
        self, *, user: Mapping[str, Any], topic: str, target_market: str, depth: int,
        interpretation: Mapping[str, Any], allocations: Sequence[SourceAllocation],
        allocator_label: str, cost_purpose: str = "TEST",
        company_name: str = "Demo Financial Services Company",
        sector_context: str = "Financial services",
        execution_mode: str = "FROZEN",
        company_website: str = "",
    ) -> tuple[str, dict[str, str]]:
        company_name, sector_context = company_name.strip(), sector_context.strip()
        if not company_name:
            raise ValueError("company is required")
        if not sector_context:
            raise ValueError("sector context is required")
        active_total = sum(item.assigned_depth for item in allocations if item.active)
        if active_total != depth:
            raise ValueError(f"active source budgets must sum to global depth ({active_total} != {depth})")
        project_id, plan_id, now = new_id("prj"), new_id("plan"), utc_now()
        jobs: dict[str, str] = {}
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT INTO research_projects("
                "id, workspace_id, created_by, topic, target_market, requested_depth, cost_purpose, "
                "status, current_stage, interpretation_json, created_at, updated_at, company_name, "
                "sector_context, execution_mode, company_website) VALUES (?, ?, ?, ?, ?, ?, ?, 'QUEUED', 1, ?, ?, ?, ?, ?, ?, ?)",
                (
                    project_id, user["workspace_id"], user["id"], topic.strip(),
                    target_market.strip(), depth, cost_purpose, _json(interpretation), now, now,
                    company_name, sector_context, execution_mode, str(company_website or ""),
                ),
            )
            connection.execute(
                "INSERT INTO source_plans(id, project_id, global_depth, status, interpretation_json, "
                "allocator_label, created_at, frozen_at, company_name, sector_context) "
                "VALUES (?, ?, ?, 'ACTIVE', ?, ?, ?, NULL, ?, ?)",
                (
                    plan_id, project_id, depth, _json(interpretation), allocator_label, now,
                    company_name, sector_context,
                ),
            )
            for allocation in allocations:
                entry_id, job_id = new_id("spe"), new_id("job")
                connection.execute(
                    "INSERT INTO source_plan_entries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                    (
                        entry_id, plan_id, allocation.platform, int(allocation.eligible),
                        int(allocation.active), allocation.reason, allocation.assigned_depth,
                        allocation.assigned_depth, allocation.maximum_topup,
                        _json(allocation.config_snapshot), _json(allocation.model_snapshot),
                        _json(allocation.spend_snapshot), now,
                    ),
                )
                if allocation.active:
                    connection.execute(
                        "INSERT INTO source_jobs(id, project_id, plan_entry_id, platform, status, "
                        "assigned_depth, updated_at) VALUES (?, ?, ?, ?, 'QUEUED', ?, ?)",
                        (job_id, project_id, entry_id, allocation.platform, allocation.assigned_depth, now),
                    )
                    jobs[allocation.platform] = job_id
            self._append_ledger(connection, project_id, None, "SOURCE_PLAN_CREATED", {
                "global_depth": depth,
                "allocator_label": allocator_label,
                "research_context": {
                    "company_name": company_name,
                    "sector_context": sector_context,
                    "topic": topic.strip(),
                    "region": target_market.strip(),
                },
                "allocations": [
                    {"platform": item.platform, "assigned_depth": item.assigned_depth,
                     "active": item.active, "reason": item.reason}
                    for item in allocations
                ],
            })
        return project_id, jobs

    def source_plan(self, project_id: str) -> Mapping[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM source_plans WHERE project_id = ?", (project_id,)
            ).fetchone()
            return dict(row) if row else None

    def project(self, project_id: str, workspace_id: str | None = None) -> Mapping[str, Any] | None:
        query, params = "SELECT * FROM research_projects WHERE id = ? AND deleted_at IS NULL", [project_id]
        if workspace_id:
            query += " AND workspace_id = ?"
            params.append(workspace_id)
        with self.database.connect() as connection:
            row = connection.execute(query, params).fetchone()
            return dict(row) if row else None

    def projects(self, workspace_id: str) -> list[Mapping[str, Any]]:
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT p.*, COUNT(DISTINCT f.id) AS finding_count, "
                "EXISTS(SELECT 1 FROM qualification_runs q WHERE q.project_id=p.id) AS qualified_depth, "
                "EXISTS(SELECT 1 FROM research_depth_contracts d WHERE d.project_id=p.id) AS screened_depth, "
                "CASE WHEN EXISTS(SELECT 1 FROM qualification_runs q WHERE q.project_id=p.id) THEN "
                "(SELECT CASE WHEN COUNT(*) = COUNT(a.id) THEN COUNT(DISTINCT s.evidence_id) END "
                "FROM screened_experiences s LEFT JOIN live_attempts a ON a.id=s.attempt_id "
                "AND a.project_id=s.project_id AND a.kind='SOL' AND a.status='SUCCEEDED_RECONCILED' "
                "WHERE s.project_id=p.id) "
                "WHEN p.conversations_analyzed=(SELECT COUNT(DISTINCT e.evidence_id) FROM evidence e WHERE e.project_id=p.id) "
                "THEN p.conversations_analyzed ELSE NULL END AS library_analyzed_count "
                "FROM research_projects p LEFT JOIN findings f ON f.project_id = p.id "
                "WHERE p.workspace_id = ? AND p.deleted_at IS NULL GROUP BY p.id "
                "ORDER BY CASE WHEN p.status IN ('RUNNING','QUEUED','SYNTHESIZING') THEN 0 ELSE 1 END, "
                "p.created_at DESC", (workspace_id,),
            )]

    def workspace_summary(self, workspace_id: str) -> Mapping[str, Any] | None:
        """Return persisted workspace/account usage facts without inventing billing data."""
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT w.id, w.name, w.created_at, "
                "COUNT(DISTINCT p.id) AS project_count, "
                "COALESCE(SUM(p.conversations_analyzed), 0) AS conversations_analyzed, "
                "COALESCE(SUM(p.useful_experiences), 0) AS useful_experiences "
                "FROM workspaces w "
                "LEFT JOIN research_projects p ON p.workspace_id = w.id AND p.deleted_at IS NULL "
                "WHERE w.id = ? GROUP BY w.id",
                (workspace_id,),
            ).fetchone()
            return dict(row) if row else None

    def all_evidence_with_sources(self, project_id: str) -> list[Mapping[str, Any]]:
        """Return the complete persisted evidence library with source provenance."""
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT e.*, s.title AS source_title, s.channel_id, s.channel_name "
                "FROM evidence e JOIN sources s ON s.id = e.source_id "
                "WHERE e.project_id = ? ORDER BY e.id",
                (project_id,),
            )]

    def jobs(self, project_id: str) -> list[Mapping[str, Any]]:
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT j.*, e.maximum_topup, e.initial_assigned_depth, e.budget_revision, "
                "e.config_snapshot_json "
                "FROM source_jobs j JOIN source_plan_entries e ON e.id = j.plan_entry_id "
                "WHERE j.project_id = ? ORDER BY j.platform", (project_id,),
            )]

    def job(self, job_id: str) -> Mapping[str, Any]:
        with self.database.connect() as connection:
            row = connection.execute("SELECT * FROM source_jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            raise KeyError(job_id)
        return dict(row)

    def start_job(self, job_id: str) -> bool:
        now = utc_now()
        with self.database.transaction() as connection:
            row = connection.execute("SELECT project_id FROM source_jobs WHERE id = ?", (job_id,)).fetchone()
            project = connection.execute("SELECT execution_mode,status FROM research_projects WHERE id=?", (row["project_id"],)).fetchone()
            if project["execution_mode"] == "LIVE_VALIDATION" and project["status"] in {
                "FAILED", "CANCEL_REQUESTED", "CANCELLED", "COMPLETED", "COMPLETED_PARTIAL",
            }:
                return False
            connection.execute(
                "UPDATE source_jobs SET status = 'RUNNING', attempt_count = attempt_count + 1, "
                "started_at = COALESCE(started_at, ?), updated_at = ? WHERE id = ?",
                (now, now, job_id),
            )
            connection.execute(
                "UPDATE research_projects SET status = 'RUNNING', started_at = COALESCE(started_at, ?), "
                "updated_at = ? WHERE id = ?", (now, now, row["project_id"]),
            )
            self._append_ledger(connection, row["project_id"], job_id, "SOURCE_JOB_STARTED", {})
        return True

    def update_job_progress(
        self, job_id: str, *, stage_seq: int, checkpoint: Mapping[str, Any],
        elapsed_seconds: float,
    ) -> None:
        now = utc_now()
        with self.database.transaction() as connection:
            job = connection.execute("SELECT * FROM source_jobs WHERE id = ?", (job_id,)).fetchone()
            counts = connection.execute(
                "SELECT COUNT(*) total, SUM(classification='PRIMARY') primary_count "
                "FROM evidence WHERE source_job_id = ?", (job_id,),
            ).fetchone()
            actual, primary = depth_count(connection, job["project_id"], job_id), int(counts["primary_count"] or 0)
            connection.execute(
                "UPDATE source_jobs SET stage_seq = MAX(stage_seq, ?), actual_depth = ?, primary_count = ?, "
                "checkpoint_json = ?, updated_at = ? WHERE id = ?",
                (stage_seq, actual, primary, _json(checkpoint), now, job_id),
            )
            self._refresh_project(connection, job["project_id"], elapsed_seconds, job_id)

    def complete_job(self, job_id: str, *, status: str, reason: str = "", error: str = "", retryable: bool = False) -> None:
        if status not in TERMINAL_SOURCE_STATES:
            raise ValueError(f"invalid terminal source status: {status}")
        now = utc_now()
        with self.database.transaction() as connection:
            job = connection.execute("SELECT * FROM source_jobs WHERE id = ?", (job_id,)).fetchone()
            counts = connection.execute(
                "SELECT COUNT(*) total, SUM(classification='PRIMARY') primary_count "
                "FROM evidence WHERE source_job_id = ?", (job_id,),
            ).fetchone()
            connection.execute(
                "UPDATE source_jobs SET status = ?, stage_seq = 5, actual_depth = ?, primary_count = ?, "
                "exhaustion_reason = ?, terminal_error = ?, retryable = ?, completed_at = ?, updated_at = ? "
                "WHERE id = ?",
                (
                    status, depth_count(connection, job["project_id"], job_id), int(counts["primary_count"] or 0),
                    reason, error[:2000], int(retryable), now, now, job_id,
                ),
            )
            self._append_ledger(connection, job["project_id"], job_id, "SOURCE_JOB_TERMINAL", {
                "status": status, "reason": reason, "error": error[:500], "retryable": retryable,
            })
            self._refresh_project(connection, job["project_id"], 0.0, job_id)

    def append_evidence_batch(self, project_id: str, job_id: str, rows: Iterable[EvidenceWrite]) -> int:
        rows = list(rows)
        project = self.project(project_id)
        if project and project.get("execution_mode") == "LIVE_VALIDATION":
            from .live_integration import safe_evidence
            try:
                from .live_safety import digest, SafetyError
                with self.database.connect() as connection:
                    job = connection.execute("SELECT project_id,assigned_depth FROM source_jobs WHERE id=?", (job_id,)).fetchone()
                    if not job or job['project_id'] != project_id:
                        raise SafetyError("evidence job provenance mismatch")
                    existing = {r['evidence_id'] for r in connection.execute("SELECT evidence_id FROM evidence WHERE source_job_id=?",(job_id,))}
                    if len(existing | {r.evidence_id for r in rows}) > job['assigned_depth']:
                        raise SafetyError("source evidence exceeds assigned depth")
                    prospective = connection.execute('SELECT 1 FROM qualification_runs WHERE project_id=?',(project_id,)).fetchone()
                    for row in rows:
                        if prospective:
                            screened = connection.execute('SELECT qualified,source_job_id,row_json FROM screened_experiences WHERE project_id=? AND evidence_id=?',(project_id,row.evidence_id)).fetchone()
                            from .live_safety import encoded
                            if not screened or not screened['qualified'] or screened['source_job_id'] != job_id or screened['row_json'] != encoded(row.to_dict()):
                                raise SafetyError('qualified depth requires an unchanged screened verdict')
                        safe_evidence(row)
                        proof = connection.execute("SELECT row_hash FROM live_evidence_admissions WHERE project_id=? AND evidence_id=?",(project_id,row.evidence_id)).fetchone()
                        if not proof or proof['row_hash'] != digest(row.to_dict()):
                            raise SafetyError("live qualification provenance is missing or changed")
            except Exception:
                with self.database.transaction() as connection:
                    connection.execute("UPDATE research_projects SET status='FAILED' WHERE id=?", (project_id,))
                raise
        inserted = 0
        now = utc_now()
        with self.database.transaction() as connection:
            for item in rows:
                source_key = "\0".join((project_id, item.platform, item.origin_unit_id))
                source_id = f"src_{hashlib.sha256(source_key.encode()).hexdigest()[:20]}"
                connection.execute(
                    "INSERT OR IGNORE INTO sources(id, project_id, platform, origin_unit_id, source_url, title, "
                    "channel_id, channel_name, contributor_id, metadata_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        source_id, project_id, item.platform, item.origin_unit_id, item.source_url,
                        item.source_title, item.channel_id, item.channel_name, item.contributor_id,
                        _json({k:v for k,v in item.source_metadata.items() if k not in {'market_metadata','market_record_id'}}), now,
                    ),
                )
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO evidence(project_id, source_job_id, source_id, platform, evidence_id, "
                    "verbatim_text, source_url, classification, evidence_basis, richness, language, origin_unit_id, "
                    "contributor_id, query_provenance_json, incident_group, market_eligibility, market_reason, "
                    "source_timestamp, config_version, model_version, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        project_id, job_id, source_id, item.platform, item.evidence_id,
                        item.verbatim_text, item.source_url, item.classification, item.evidence_basis,
                        item.richness, item.language, item.origin_unit_id, item.contributor_id,
                        _json(list(item.query_provenance)), item.incident_group or item.evidence_id,
                        item.market_eligibility, item.market_reason, item.source_timestamp, item.config_version,
                        item.model_version, now,
                    ),
                )
                if cursor.rowcount != 1:
                    continue
                inserted += 1
                evidence_row_id = int(cursor.lastrowid)
                for context in item.contexts:
                    connection.execute(
                        "INSERT OR IGNORE INTO evidence_context(evidence_row_id, role, context_external_id, "
                        "verbatim_text, source_url, available) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            evidence_row_id, str(context.get("role", "CONTEXT")),
                            str(context.get("context_post_id", context.get("id", ""))),
                            str(context.get("text", "")), str(context.get("source_url", "")),
                            int(bool(context.get("available", True))),
                        ),
                    )
                if item.incident_group and item.incident_group != item.evidence_id:
                    canonical = connection.execute(
                        "SELECT evidence_id FROM evidence WHERE project_id = ? AND incident_group = ? "
                        "ORDER BY id LIMIT 1", (project_id, item.incident_group),
                    ).fetchone()
                    if canonical and canonical["evidence_id"] != item.evidence_id:
                        connection.execute(
                            "INSERT OR IGNORE INTO incident_relations(project_id, evidence_id, canonical_evidence_id, "
                            "incident_group, relation_type, created_at) VALUES (?, ?, ?, ?, 'SAME_INCIDENT', ?)",
                            (project_id, item.evidence_id, canonical["evidence_id"], item.incident_group, now),
                        )
            if inserted:
                self._append_ledger(connection, project_id, job_id, "EVIDENCE_BATCH_COMMITTED", {
                    "inserted": inserted,
                })
        return inserted

    def reallocate(self, project_id: str, *, from_job_id: str, to_job_id: str, units: int, reason: str) -> None:
        if units <= 0:
            return
        now = utc_now()
        with self.database.transaction() as connection:
            donor = connection.execute(
                "SELECT j.*, e.id entry_id FROM source_jobs j "
                "JOIN source_plan_entries e ON e.id = j.plan_entry_id WHERE j.id = ?",
                (from_job_id,),
            ).fetchone()
            target = connection.execute(
                "SELECT j.*, e.maximum_topup, e.initial_assigned_depth, e.id entry_id "
                "FROM source_jobs j JOIN source_plan_entries e ON e.id = j.plan_entry_id WHERE j.id = ?",
                (to_job_id,),
            ).fetchone()
            if not donor or not target:
                raise KeyError(to_job_id)
            if (donor['project_id'] != project_id or target['project_id'] != project_id
                    or from_job_id == to_job_id):
                raise ValueError('reallocation requires two sources belonging to this project')
            if donor["assigned_depth"] - units < donor["actual_depth"]:
                raise RuntimeError("reallocation cannot reduce a source below realized depth")
            if target["assigned_depth"] + units > target["initial_assigned_depth"] + target["maximum_topup"]:
                raise RuntimeError("bounded top-up limit would be exceeded")
            connection.execute(
                "UPDATE source_plan_entries SET assigned_depth = assigned_depth - ?, budget_revision = budget_revision + 1 "
                "WHERE id = ?", (units, donor["entry_id"]),
            )
            connection.execute(
                "UPDATE source_jobs SET assigned_depth = assigned_depth - ?, updated_at = ? WHERE id = ?",
                (units, now, from_job_id),
            )
            connection.execute(
                "UPDATE source_plan_entries SET assigned_depth = assigned_depth + ?, budget_revision = budget_revision + 1 "
                "WHERE id = ?", (units, target["entry_id"]),
            )
            connection.execute(
                "UPDATE source_jobs SET assigned_depth = assigned_depth + ?, status = 'RUNNING', "
                "completed_at = NULL, updated_at = ? WHERE id = ?", (units, now, to_job_id),
            )
            self._append_ledger(connection, project_id, to_job_id, "DEPTH_REALLOCATED", {
                "from_source_job_id": from_job_id, "to_source_job_id": to_job_id,
                "units": units, "reason": reason,
            })
            revised_total = connection.execute(
                "SELECT SUM(e.assigned_depth) FROM source_plan_entries e "
                "JOIN source_plans p ON p.id = e.source_plan_id "
                "WHERE p.project_id = ? AND e.active = 1", (project_id,),
            ).fetchone()[0]
            global_depth = connection.execute(
                "SELECT global_depth FROM source_plans WHERE project_id = ?", (project_id,),
            ).fetchone()[0]
            if int(revised_total or 0) != int(global_depth):
                raise RuntimeError("active source budgets no longer sum to global depth")

    def primary_corpus(self, project_id: str, *, canonical_incidents_only: bool = True) -> list[Mapping[str, Any]]:
        exclusion = ""
        if canonical_incidents_only:
            exclusion = (
                "AND NOT EXISTS (SELECT 1 FROM incident_relations ir "
                "WHERE ir.project_id = e.project_id AND ir.evidence_id = e.evidence_id)"
            )
        with self.database.connect() as connection:
            policy = connection.execute(
                "SELECT json_extract(policy_json,'$.version') FROM qualification_runs WHERE project_id=?",
                (project_id,),).fetchone()
            eligibility = ("AND e.market_eligibility IN ('ELIGIBLE','CONTEXTUAL_UNVERIFIED') "
                           if policy and policy[0] == 'qualified-experience-v4'
                           else "AND e.market_eligibility = 'ELIGIBLE' ")
            return [dict(row) for row in connection.execute(
                "SELECT e.*, s.title source_title, s.channel_id, s.channel_name FROM evidence e "
                "JOIN sources s ON s.id = e.source_id WHERE e.project_id = ? "
                "AND e.classification = 'PRIMARY' " + eligibility + exclusion + " ORDER BY e.id",
                (project_id,),
            )]

    def qualification_measures(self, project_id):
        # Historical projects deliberately have no prospective qualification count.
        with self.database.connect() as connection:
            row = connection.execute('SELECT * FROM qualified_experience_measures WHERE project_id=?',(project_id,)).fetchone()
            if not row: return None
            result = dict(row)
            result['validated_findings'] = connection.execute('SELECT COUNT(*) FROM findings WHERE project_id=?',(project_id,)).fetchone()[0]
            result['eligible_synthesis_records'] = result['synthesis_records']
            result['supplied_to_synthesis'] = connection.execute("SELECT COALESCE(MAX(evidence_count),0) FROM synthesis_runs WHERE project_id=? AND status IN ('RUNNING','COMPLETED','FAILED') AND EXISTS (SELECT 1 FROM live_attempts a WHERE a.project_id=synthesis_runs.project_id AND a.operation_key LIKE 'findings:live_findings:%' AND a.status NOT IN ('DENIED','RESERVED','CANCELLED_BEFORE_DISPATCH'))",(project_id,)).fetchone()[0]
            return result

    def depth_contract(self, project_id):
        with self.database.connect() as c:
            row = c.execute('SELECT * FROM research_depth_contracts WHERE project_id=?',(project_id,)).fetchone()
            return dict(row) if row else None

    def depth_count(self, project_id, job_id=None):
        with self.database.connect() as c: return depth_count(c, project_id, job_id)

    def all_evidence(self, project_id: str) -> list[Mapping[str, Any]]:
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT e.*, s.title source_title, s.channel_id, s.channel_name FROM evidence e "
                "JOIN sources s ON s.id = e.source_id WHERE e.project_id = ? ORDER BY e.id",
                (project_id,),
            )]

    def freeze_corpus(self, project_id: str) -> str:
        now = utc_now()
        with self.database.transaction() as connection:
            project = connection.execute(
                "SELECT corpus_frozen_at FROM research_projects WHERE id = ?", (project_id,),
            ).fetchone()
            if not project:
                raise KeyError(project_id)
            if project["corpus_frozen_at"]:
                connection.execute(
                    "UPDATE research_projects SET status = 'SYNTHESIZING', current_stage = 6, "
                    "updated_at = ? WHERE id = ?", (now, project_id),
                )
                return str(project["corpus_frozen_at"])
            connection.execute(
                "UPDATE research_projects SET corpus_frozen_at = COALESCE(corpus_frozen_at, ?), "
                "status = 'SYNTHESIZING', current_stage = 6, synthesis_started_at = COALESCE(synthesis_started_at, ?), "
                "updated_at = ? WHERE id = ?", (now, now, now, project_id),
            )
            connection.execute(
                "UPDATE source_plans SET status = 'FROZEN', frozen_at = COALESCE(frozen_at, ?) "
                "WHERE project_id = ?", (now, project_id),
            )
            self._append_ledger(connection, project_id, None, "COMBINED_CORPUS_FROZEN", {})
        return now

    def ensure_synthesis(
        self, project_id: str, provider: str, model: str, profile: Mapping[str, Any],
        corpus_sha: str, evidence_count: int,
    ) -> Mapping[str, Any]:
        run_id, now = new_id("syn"), utc_now()
        with self.database.transaction() as connection:
            existing = connection.execute(
                "SELECT * FROM synthesis_runs WHERE project_id = ? ORDER BY started_at DESC LIMIT 1",
                (project_id,),
            ).fetchone()
            if existing:
                expected = (provider, model, _json(profile), corpus_sha, evidence_count)
                actual = (
                    existing["provider"], existing["model"], existing["profile_json"],
                    existing["corpus_sha256"], existing["evidence_count"],
                )
                if actual != expected:
                    raise RuntimeError("persisted synthesis identity does not match the frozen corpus/provider")
                return dict(existing)
            connection.execute(
                "INSERT INTO synthesis_runs(id, project_id, provider, model, profile_json, status, "
                "corpus_sha256, evidence_count, started_at, completed_at, error, attempt_count, "
                "outcome_ambiguous, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'QUEUED', ?, ?, ?, NULL, '', 0, 0, ?)",
                (run_id, project_id, provider, model, _json(profile), corpus_sha, evidence_count, now, now),
            )
            return dict(connection.execute(
                "SELECT * FROM synthesis_runs WHERE id = ?", (run_id,),
            ).fetchone())

    def latest_synthesis(self, project_id: str) -> Mapping[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM synthesis_runs WHERE project_id = ? ORDER BY started_at DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        return dict(row) if row else None

    def start_synthesis(self, synthesis_run_id: str) -> bool:
        now = utc_now()
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM synthesis_runs WHERE id = ?", (synthesis_run_id,),
            ).fetchone()
            if not row:
                raise KeyError(synthesis_run_id)
            if row["status"] == "COMPLETED":
                return False
            if row["status"] not in {"QUEUED", "RESUMABLE"}:
                raise RuntimeError(f"synthesis cannot start from {row['status']}")
            connection.execute(
                "UPDATE synthesis_runs SET status = 'RUNNING', attempt_count = attempt_count + 1, "
                "error = '', outcome_ambiguous = 0, updated_at = ? WHERE id = ?",
                (now, synthesis_run_id),
            )
            return True

    def stop_synthesis(
        self, project_id: str, synthesis_run_id: str, *, error: str,
        retryable: bool, outcome_ambiguous: bool,
    ) -> str:
        now = utc_now()
        status = "RESUMABLE" if retryable and not outcome_ambiguous else "FAILED"
        with self.database.transaction() as connection:
            connection.execute(
                "UPDATE synthesis_runs SET status = ?, error = ?, outcome_ambiguous = ?, updated_at = ? "
                "WHERE id = ? AND status != 'COMPLETED'",
                (status, error[:2000], int(outcome_ambiguous), now, synthesis_run_id),
            )
            connection.execute(
                "UPDATE research_projects SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, project_id),
            )
            self._append_ledger(connection, project_id, None, "SYNTHESIS_STOPPED", {
                "synthesis_run_id": synthesis_run_id, "status": status,
                "retryable": retryable, "outcome_ambiguous": outcome_ambiguous,
                "error": error[:500],
            })
        return status

    def queue_synthesis_retry(self, synthesis_run_id: str) -> None:
        now = utc_now()
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT project_id, status, outcome_ambiguous FROM synthesis_runs WHERE id = ?",
                (synthesis_run_id,),
            ).fetchone()
            if not row:
                raise KeyError(synthesis_run_id)
            if row["status"] != "RESUMABLE" or row["outcome_ambiguous"]:
                raise RuntimeError("synthesis outcome is not safe for automatic retry")
            connection.execute(
                "UPDATE synthesis_runs SET status = 'QUEUED', updated_at = ? WHERE id = ?",
                (now, synthesis_run_id),
            )
            connection.execute(
                "UPDATE research_projects SET status = 'QUEUED', updated_at = ? WHERE id = ?",
                (now, row["project_id"]),
            )

    def save_findings(self, project_id: str, synthesis_run_id: str, findings: Sequence[Mapping[str, Any]]) -> None:
        project = self.project(project_id)
        if project and project.get("execution_mode") == "LIVE_VALIDATION":
            from .live_safety import SafetyError
            from audience_intelligence.production.provider_http import responses_output_text
            with self.database.connect() as connection:
                attempts = connection.execute("SELECT response_json FROM live_attempts WHERE project_id=? AND operation_key LIKE 'findings:live_findings:%' AND status='SUCCEEDED_RECONCILED'", (project_id,)).fetchall()
            if len(attempts) != 1:
                raise SafetyError("one reconciled live synthesis is required")
            expected = json.loads(responses_output_text(json.loads(attempts[0]['response_json'])))['classifications']
            shape = lambda row: {key: row[key] for key in ('title','summary','tension','evidence_ids')}
            # Partial acceptance: the persisted set is a SUBSET of the model's
            # candidates. Every persisted finding must be an unmodified candidate, so
            # canned or edited Findings are still refused; what is allowed is that
            # some candidates were rejected AND that the survivors are reordered.
            #
            # Order-independent by necessity: findings are now sorted by evidential
            # support before persistence, so the persisted list is a permutation of a
            # subset, not a prefix-ordered one. An earlier cursor-based check assumed
            # the model's order and rejected the whole set — that is what failed the
            # first full Depth-1,000 synthesis. Multiplicity is still enforced, so a
            # candidate cannot be persisted twice.
            offered = [shape(row) for row in expected]
            remaining = list(offered)
            for row in [shape(item) for item in findings]:
                if row not in remaining:
                    raise SafetyError("canned or modified live Findings rejected")
                remaining.remove(row)
        now = utc_now()
        with self.database.transaction() as connection:
            synthesis = connection.execute(
                "SELECT status FROM synthesis_runs WHERE id = ?", (synthesis_run_id,),
            ).fetchone()
            if not synthesis:
                raise KeyError(synthesis_run_id)
            if synthesis["status"] == "COMPLETED":
                return
            for ordinal, item in enumerate(findings, 1):
                title = str(item["title"])
                finding_key = f"{project_id}\0{ordinal}\0{title}"
                finding_id = f"fnd_{hashlib.sha256(finding_key.encode()).hexdigest()[:20]}"
                connection.execute(
                    "INSERT OR IGNORE INTO findings VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        finding_id, synthesis_run_id, project_id, ordinal, item["title"],
                        item["summary"], item.get("tension", ""), now,
                    ),
                )
                for evidence_id in item["evidence_ids"]:
                    row = connection.execute(
                        "SELECT id FROM evidence WHERE project_id = ? AND evidence_id = ?", (project_id, evidence_id),
                    ).fetchone()
                    if row:
                        connection.execute(
                            "INSERT OR IGNORE INTO finding_evidence VALUES (?, ?)", (finding_id, row["id"]),
                        )
            connection.execute(
                "UPDATE synthesis_runs SET status = 'COMPLETED', completed_at = ?, updated_at = ? WHERE id = ?",
                (now, now, synthesis_run_id),
            )
            jobs = list(connection.execute("SELECT status FROM source_jobs WHERE project_id = ?", (project_id,)))
            total = depth_count(connection, project_id)
            project_row = connection.execute(
                "SELECT status, requested_depth FROM research_projects WHERE id = ?", (project_id,),
            ).fetchone()
            requested = project_row["requested_depth"]
            statuses = {str(row["status"]) for row in jobs}
            if project_row["status"] in {"CANCEL_REQUESTED", "CANCELLED"}:
                project_status = "CANCELLED"
            elif is_screened(connection, project_id) and (not findings or 'CANCELLED' in statuses):
                project_status = "FAILED"
            elif is_screened(connection, project_id) and 'FAILED' in statuses:
                # Supported findings from saved evidence after a source failure: partial,
                # never complete. The source failure stays recorded on its job.
                project_status = "COMPLETED_PARTIAL"
            elif total >= requested:
                project_status = "COMPLETED"
            elif statuses and statuses <= {"COMPLETED", "EXHAUSTED_PARTIAL"} and "EXHAUSTED_PARTIAL" in statuses:
                project_status = "COMPLETED_PARTIAL"
            else:
                project_status = "FAILED"
            if project_status == "CANCELLED":
                connection.execute(
                    "UPDATE research_projects SET status = ?, eta_seconds = 0, updated_at = ? "
                    "WHERE id = ?", (project_status, now, project_id),
                )
            else:
                connection.execute(
                    "UPDATE research_projects SET status = ?, current_stage = 6, completed_at = ?, "
                    "eta_seconds = 0, updated_at = ? WHERE id = ?",
                    (project_status, now, now, project_id),
                )
            self._append_ledger(connection, project_id, None, "FINDINGS_SAVED", {
                "finding_count": len(findings), "project_status": project_status,
                "note": "finding_count is the number that MET THE EVIDENCE STANDARD, "
                        "not the number the model proposed. Findings being filtered is "
                        "not source exhaustion; collection completeness is recorded "
                        "separately on the source jobs.",
            })
            if not findings and project_status == "FAILED" and is_screened(connection, project_id) and "CANCELLED" not in statuses:
                # L32 (2026-09-15): a completed, validated synthesis in which no candidate met the evidence standard is an
                # honest insufficient-evidence outcome, not an operational failure. Provider errors, invalid responses and
                # interrupted work never reach this point (they stop the synthesis run instead).
                self._append_ledger(connection, project_id, None, "INSUFFICIENT_EVIDENCE", {
                    "reason": "Synthesis completed; no candidate finding met the recurrence and eligibility standard.",
                    "stage": "synthesis", "synthesis_run_id": synthesis_run_id,
                })

    def record_synthesis_candidates(self, project_id: str, synthesis_run_id: str, *,
                                    corpus_sha256: str, assessment: Mapping[str, Any],
                                    prompt_version: str, schema_version: str) -> None:
        """Persist the accept/reject decision for every candidate.

        Rejected candidates are deliberately NOT written to `findings`: downstream
        generation reads that table only, so they are unreachable from Messaging Gap,
        Hooks and Marketing Brief by construction. Only decision metadata and the
        proposed evidence IDs are stored — never evidence text — so this is a
        decision ledger, not a second evidence store.
        """
        now = utc_now()
        with self.database.transaction() as connection:
            for record in assessment["decisions"]:
                key = f"{synthesis_run_id}\0{record['candidate_ordinal']}"
                connection.execute(
                    "INSERT OR IGNORE INTO synthesis_candidates(id,project_id,synthesis_run_id,"
                    "corpus_sha256,candidate_ordinal,title,proposed_evidence_ids,decision,reason,"
                    "evidence_count,independent_origin_count,incident_group_count,platforms,"
                    "candidate_count,accepted_count,prompt_version,schema_version,"
                    "validator_version,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("snc_" + hashlib.sha256(key.encode()).hexdigest()[:20], project_id,
                     synthesis_run_id, corpus_sha256, int(record["candidate_ordinal"]),
                     str(record["title"]), _json(record["proposed_evidence_ids"]),
                     str(record["decision"]), str(record["reason"]),
                     int(record["evidence_count"]), int(record["independent_origin_count"]),
                     int(record["incident_group_count"]), _json(record["platforms"]),
                     int(assessment["candidate_count"]), int(assessment["accepted_count"]),
                     prompt_version, schema_version, str(assessment["validator_version"]), now),
                )

    def synthesis_candidates(self, project_id: str) -> list[Mapping[str, Any]]:
        """Audit read of the decision ledger. Never used to render product content."""
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM synthesis_candidates WHERE project_id=? ORDER BY candidate_ordinal",
                (project_id,))]

    def findings(self, project_id: str) -> list[Mapping[str, Any]]:
        with self.database.connect() as connection:
            support_table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='finding_support_proposals'").fetchone()
            rows = []
            for finding in connection.execute(
                "SELECT * FROM findings WHERE project_id = ? ORDER BY ordinal", (project_id,),
            ):
                item = dict(finding)
                # Original synthesis citations first (so Findings cards keep their quotes); links
                # added later by an approved support check follow, each group in record order.
                added = ("EXISTS (SELECT 1 FROM finding_support_proposals p WHERE p.finding_id = fe.finding_id "
                         "AND p.evidence_row_id = fe.evidence_row_id AND p.decision = 'APPROVED')"
                         if support_table else "0")
                evidence = [dict(row) for row in connection.execute(
                    "SELECT e.*, s.title source_title, s.channel_id, s.channel_name, " + added + " AS verified_addition "
                    "FROM finding_evidence fe "
                    "JOIN evidence e ON e.id = fe.evidence_row_id JOIN sources s ON s.id = e.source_id "
                    "WHERE fe.finding_id = ? ORDER BY verified_addition, e.id", (finding["id"],),
                )]
                # Active support (L5g): links rated Partially or No after founder review leave `evidence` (every
                # card, Evidence view, export, count and downstream pack reads it); the stored links are unchanged.
                item.update(active_support.partition(connection, str(finding["id"]), evidence))
                evidence = item["evidence"]
                item["conversation_count"] = len(evidence)
                item["source_count"] = len({(row["platform"], row["origin_unit_id"]) for row in evidence})
                item["platform_count"] = len({row["platform"] for row in evidence})
                rows.append(item)
            return rows

    def save_demo_outputs(
        self, project_id: str, outputs: Sequence[DemoOutputWrite], *,
        provider: str, model: str, fixture_version: str,
    ) -> None:
        """Persist deterministic product-demo outputs with validated grounding links."""
        now = utc_now()
        with self.database.transaction() as connection:
            project = connection.execute(
                "SELECT workspace_id FROM research_projects WHERE id = ?", (project_id,),
            ).fetchone()
            if not project:
                raise KeyError(project_id)
            for item in outputs:
                key = f"{project_id}\0{item.output_type}\0{item.ordinal}\0{fixture_version}"
                output_id = f"out_{hashlib.sha256(key.encode()).hexdigest()[:20]}"
                connection.execute(
                    "INSERT OR IGNORE INTO demo_outputs(id, project_id, workspace_id, output_type, "
                    "ordinal, provider, model, fixture_version, content_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        output_id, project_id, project["workspace_id"], item.output_type,
                        item.ordinal, provider, model, fixture_version, _json(item.content), now,
                    ),
                )
                for finding_id in item.finding_ids:
                    finding = connection.execute(
                        "SELECT id FROM findings WHERE id = ? AND project_id = ?",
                        (finding_id, project_id),
                    ).fetchone()
                    if not finding:
                        raise ValueError("demo output references a finding outside its project")
                    connection.execute(
                        "INSERT OR IGNORE INTO demo_output_findings VALUES (?, ?)",
                        (output_id, finding_id),
                    )
                for evidence_id in item.evidence_ids:
                    evidence = connection.execute(
                        "SELECT id FROM evidence WHERE evidence_id = ? AND project_id = ?",
                        (evidence_id, project_id),
                    ).fetchone()
                    if not evidence:
                        raise ValueError("demo output references evidence outside its project")
                    connection.execute(
                        "INSERT OR IGNORE INTO demo_output_evidence VALUES (?, ?)",
                        (output_id, evidence["id"]),
                    )
            self._append_ledger(connection, project_id, None, "DEMO_OUTPUTS_SAVED", {
                "fixture_version": fixture_version,
                "provider": provider,
                "counts": {
                    kind: sum(item.output_type == kind for item in outputs)
                    for kind in ("LANGUAGE_GAP", "HOOK", "MARKETING_BRIEF")
                },
            })

    def demo_outputs(
        self, project_id: str, workspace_id: str,
    ) -> dict[str, list[Mapping[str, Any]]]:
        grouped: dict[str, list[Mapping[str, Any]]] = {
            "LANGUAGE_GAP": [], "HOOK": [], "MARKETING_BRIEF": [],
        }
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM demo_outputs WHERE project_id = ? AND workspace_id = ? "
                "ORDER BY output_type, ordinal",
                (project_id, workspace_id),
            )
            for row in rows:
                item = dict(row)
                item["content"] = json.loads(str(row["content_json"]))
                item["findings"] = [dict(link) for link in connection.execute(
                    "SELECT f.id, f.ordinal, f.title FROM demo_output_findings dof "
                    "JOIN findings f ON f.id = dof.finding_id "
                    "WHERE dof.output_id = ? AND f.project_id = ? ORDER BY f.ordinal",
                    (row["id"], project_id),
                )]
                item["evidence"] = [dict(link) for link in connection.execute(
                    "SELECT e.evidence_id, e.verbatim_text, e.platform, e.source_url, "
                    "e.evidence_basis, e.richness FROM demo_output_evidence doe "
                    "JOIN evidence e ON e.id = doe.evidence_row_id "
                    "WHERE doe.output_id = ? AND e.project_id = ? ORDER BY e.id",
                    (row["id"], project_id),
                )]
                grouped[str(row["output_type"])].append(item)
        return grouped

    def begin_downstream_generation(
        self, project: Mapping[str, Any], output_type: str, inputs: Mapping[str, Any],
        evidence_pack: Mapping[str, Any], *, prompt: str, schema: Mapping[str, Any],
        source_gap_generation_id: str | None = None, expected_version: int | None = None,
    ) -> tuple[Mapping[str, Any], bool]:
        """Persist GENERATING before dispatch and deduplicate the submitted screen version."""
        if output_type not in {"LANGUAGE_GAP", "HOOK", "MARKETING_BRIEF"}:
            raise ValueError("unsupported output type")
        now = utc_now()
        prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        schema_sha = hashlib.sha256(_json(schema).encode("utf-8")).hexdigest()
        with self.database.transaction() as connection:
            current = connection.execute(
                "SELECT COALESCE(MAX(version),0)+1 FROM downstream_generations "
                "WHERE project_id=? AND output_type=?", (project["id"], output_type),
            ).fetchone()[0]
            version = int(expected_version if expected_version is not None else current)
            fingerprint = hashlib.sha256(_json({
                "project_id": project["id"], "output_type": output_type, "version": version,
                "inputs": inputs, "evidence_pack": evidence_pack, "prompt_sha256": prompt_sha,
                "schema_sha256": schema_sha, "source_gap_generation_id": source_gap_generation_id,
            }).encode("utf-8")).hexdigest()
            old = connection.execute(
                "SELECT * FROM downstream_generations WHERE project_id=? AND request_fingerprint=?",
                (project["id"], fingerprint),
            ).fetchone()
            if old:
                return self._decode_downstream(old), False
            # Server-side duplicate protection beyond the disabled button: while one generation
            # of this output is in progress, any further submission returns it instead of dispatching.
            running = connection.execute(
                "SELECT * FROM downstream_generations WHERE project_id=? AND output_type=? AND status='GENERATING' "
                "ORDER BY version DESC LIMIT 1", (project["id"], output_type)).fetchone()
            if running:
                return self._decode_downstream(running), False
            if version != current:
                raise ValueError("generation form is stale; reopen the feature and try again")
            generation_id = new_id("dsg")
            connection.execute(
                "INSERT INTO downstream_generations(id,project_id,workspace_id,output_type,version,"
                "request_fingerprint,status,provider,model,profile_json,prompt_sha256,schema_sha256,"
                "input_json,evidence_pack_json,source_gap_generation_id,started_at) "
                "VALUES (?,?,?,?,?,?,'GENERATING','openai','gpt-5.6-sol',?,?,?,?,?,?,?)",
                (generation_id, project["id"], project["workspace_id"], output_type, version,
                 fingerprint, _json({"profile_id":"sol_release_medium","parameters":{
                     "reasoning_effort":"medium","text_verbosity":"low"}}), prompt_sha, schema_sha,
                 _json(inputs), _json(evidence_pack), source_gap_generation_id, now),
            )
            self._append_ledger(connection, str(project["id"]), None, "DOWNSTREAM_GENERATION_STARTED", {
                "generation_id": generation_id, "output_type": output_type, "version": version,
                "request_fingerprint": fingerprint,
            })
            row = connection.execute("SELECT * FROM downstream_generations WHERE id=?", (generation_id,)).fetchone()
            return self._decode_downstream(row), True

    @staticmethod
    def _decode_downstream(row: Mapping[str, Any]) -> dict[str, Any]:
        item = dict(row)
        for column, key in (("input_json","inputs"),("evidence_pack_json","evidence_pack"),
                            ("output_json","output"),("provider_usage_json","provider_usage")):
            item[key] = json.loads(str(item[column])) if item.get(column) else None
        return item

    def downstream_generations(self, project_id: str, workspace_id: str) -> dict[str, list[Mapping[str, Any]]]:
        grouped = {"LANGUAGE_GAP": [], "HOOK": [], "MARKETING_BRIEF": []}
        with self.database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM downstream_generations WHERE project_id=? AND workspace_id=? "
                "ORDER BY output_type,version", (project_id, workspace_id),
            )
            for row in rows:
                item = self._decode_downstream(row)
                item["findings"] = [dict(link) for link in connection.execute(
                    "SELECT f.id,f.ordinal,f.title FROM downstream_generation_findings dgf "
                    "JOIN findings f ON f.id=dgf.finding_id WHERE dgf.generation_id=? ORDER BY f.ordinal",
                    (row["id"],),
                )]
                item["evidence"] = [dict(link) for link in connection.execute(
                    "SELECT e.evidence_id,e.verbatim_text,e.platform,e.source_url FROM downstream_generation_evidence dge "
                    "JOIN evidence e ON e.id=dge.evidence_row_id WHERE dge.generation_id=? ORDER BY e.id",
                    (row["id"],),
                )]
                grouped[str(row["output_type"])].append(item)
        return grouped

    def latest_downstream_generation(self, project_id: str, output_type: str, *, status: str | None = None) -> Mapping[str, Any] | None:
        query = "SELECT workspace_id FROM research_projects WHERE id=?"
        with self.database.connect() as connection:
            project = connection.execute(query, (project_id,)).fetchone()
            if not project:
                return None
        rows = self.downstream_generations(project_id, str(project["workspace_id"]))[output_type]
        matches = [row for row in rows if status is None or row["status"] == status]
        return matches[-1] if matches else None

    def downstream_generation(self, generation_id: str, workspace_id: str) -> Mapping[str, Any] | None:
        with self.database.connect() as connection:
            row = connection.execute(
                "SELECT * FROM downstream_generations WHERE id=? AND workspace_id=?",
                (generation_id, workspace_id),
            ).fetchone()
        return self._decode_downstream(row) if row else None

    def recover_downstream_generations(self, older_than_seconds: float = 0) -> int:
        """A process restart cannot replay a paid request; expose preserved inputs as failed.

        `older_than_seconds` limits recovery to generations no live request could still be serving.
        """
        with self.database.connect() as connection:
            rows = list(connection.execute(
                "SELECT id,started_at FROM downstream_generations WHERE status='GENERATING'"
            ))
        now = datetime.now(timezone.utc)
        recovered = 0
        for row in rows:
            try:
                started = datetime.fromisoformat(str(row["started_at"]).replace("Z", "+00:00"))
                elapsed_ms = max(0, round((now - started).total_seconds() * 1000))
            except ValueError:
                elapsed_ms = 0
            if older_than_seconds and elapsed_ms < older_than_seconds * 1000:
                continue
            self.fail_downstream_generation(str(row["id"]), "RECOVERED_INCOMPLETE", elapsed_ms)
            recovered += 1
        return recovered

    def complete_downstream_generation(self, generation_id: str, output: Mapping[str, Any],
                                       usage: Mapping[str, Any], elapsed_ms: int,
                                       finding_ids: Sequence[str], evidence_ids: Sequence[str]) -> None:
        now = utc_now()
        with self.database.transaction() as connection:
            row = connection.execute("SELECT * FROM downstream_generations WHERE id=?", (generation_id,)).fetchone()
            if not row or row["status"] != "GENERATING":
                return
            for finding_id in finding_ids:
                owned = connection.execute("SELECT 1 FROM findings WHERE id=? AND project_id=?",
                                           (finding_id, row["project_id"])).fetchone()
                if not owned:
                    raise ValueError("downstream finding is outside its project")
                connection.execute("INSERT INTO downstream_generation_findings VALUES (?,?)",
                                   (generation_id, finding_id))
            for evidence_id in evidence_ids:
                owned = connection.execute("SELECT id FROM evidence WHERE evidence_id=? AND project_id=?",
                                           (evidence_id, row["project_id"])).fetchone()
                if not owned:
                    raise ValueError("downstream evidence is outside its project")
                connection.execute("INSERT INTO downstream_generation_evidence VALUES (?,?)",
                                   (generation_id, owned["id"]))
            connection.execute(
                "UPDATE downstream_generations SET status='SUCCEEDED',output_json=?,provider_usage_json=?,"
                "elapsed_ms=?,completed_at=?,error_code='' WHERE id=?",
                (_json(output), _json(usage), int(elapsed_ms), now, generation_id),
            )
            self._append_ledger(connection, str(row["project_id"]), None, "DOWNSTREAM_GENERATION_SUCCEEDED", {
                "generation_id": generation_id, "output_type": row["output_type"],
                "version": row["version"], "elapsed_ms": int(elapsed_ms), "usage": dict(usage),
            })

    def fail_downstream_generation(self, generation_id: str, error_code: str, elapsed_ms: int) -> None:
        now = utc_now()
        safe = re.sub(r"[^A-Za-z0-9_]", "_", str(error_code))[:80] or "UNKNOWN"
        with self.database.transaction() as connection:
            row = connection.execute("SELECT project_id,output_type,version,status FROM downstream_generations WHERE id=?",
                                     (generation_id,)).fetchone()
            if not row or row["status"] != "GENERATING":
                return
            attempt = connection.execute(
                "SELECT usage_json,held_microusd,status FROM live_attempts WHERE project_id=? "
                "AND operation_key LIKE ? ORDER BY rowid DESC LIMIT 1",
                (row["project_id"], f"downstream:{generation_id}:%"),
            ).fetchone()
            usage = None
            if attempt:
                usage = {"attempt_status": attempt["status"], "held_microusd": int(attempt["held_microusd"]),
                         "usage": json.loads(str(attempt["usage_json"])) if attempt["usage_json"] else None}
            connection.execute("UPDATE downstream_generations SET status='FAILED',elapsed_ms=?,error_code=?,completed_at=?,provider_usage_json=? WHERE id=?",
                               (int(elapsed_ms), safe, now, _json(usage) if usage else None, generation_id))
            self._append_ledger(connection, str(row["project_id"]), None, "DOWNSTREAM_GENERATION_FAILED", {
                "generation_id": generation_id, "output_type": row["output_type"],
                "version": row["version"], "elapsed_ms": int(elapsed_ms), "error_code": safe,
            })

    def ledger(self, project_id: str) -> list[Mapping[str, Any]]:
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT * FROM execution_ledger WHERE project_id = ? ORDER BY id", (project_id,),
            )]

    #: Which execution-ledger event proves a run has genuinely reached each stage.
    #:
    #: The stage a user watches is a claim about work that happened, so it is read
    #: back from the append-only ledger rather than tracked in mutable state. That
    #: makes it survive refresh, restart and resume for free, and makes it
    #: impossible to advance a stage without an event that actually fired.
    #:
    #: Deliberately NOT `source_jobs.stage_seq`: that is the minimum across active
    #: jobs and only moves when evidence commits, so one slow source pinned the
    #: whole project to Stage 1 for nearly eight minutes on the Depth-1,000 run.
    #: `stage_seq` keeps its own meaning for resume and is untouched.
    #: LIVE_ADAPTIVE_TOPUP_STARTED is deliberately absent. The top-up still runs and
    #: still writes that event, but it is a background optimisation the user does not
    #: need to see, and a stage that only sometimes happens made the list look broken.
    STAGE_EVENTS = {
        "SOURCE_PLAN_CREATED": 1,
        "LIVE_SHARED_INTERPRETATION": 2,
        "LIVE_AUDIENCE_TEXT_RETRIEVED": 3,
        "LIVE_EXPERIENCE_CLASSIFICATION_STARTED": 4,
        "COMBINED_CORPUS_FROZEN": 5,
    }

    #: The inverse of STAGE_EVENTS, for callers that need to write the event which
    #: proves a stage rather than read it back.
    STAGE_EVENT_FOR = {stage: event for event, stage in STAGE_EVENTS.items()}

    def execution_stages(self, project_id: str) -> list[int]:
        """Every stage this run has evidence of actually reaching, in order.

        The set matters as well as the maximum: a run that never needed an adaptive
        top-up reaches Stage 6 without ever visiting Stage 5, and marking Stage 5
        complete because a later stage was reached would claim work that never
        happened. The caller renders only what is in this list as done.
        """
        placeholders = ",".join("?" * len(self.STAGE_EVENTS))
        with self.database.connect() as connection:
            rows = connection.execute(
                f"SELECT DISTINCT event_type FROM execution_ledger "
                f"WHERE project_id = ? AND event_type IN ({placeholders})",
                (project_id, *self.STAGE_EVENTS),
            )
            return sorted({self.STAGE_EVENTS[row["event_type"]] for row in rows})

    def execution_stage(self, project_id: str) -> int:
        """The furthest stage this run has evidence of actually reaching.

        Earlier work may still be running concurrently — a source that is still in
        discovery does not pull the display back — so this is a high-water mark over
        observed events, never a minimum and never an elapsed-time threshold.
        Returns 0 when no stage event has been recorded at all.
        """
        return max(self.execution_stages(project_id), default=0)

    def cancel_project(self, project_id: str) -> None:
        now = utc_now()
        with self.database.transaction() as connection:
            connection.execute(
                "UPDATE research_projects SET status = 'CANCEL_REQUESTED', cancelled_at = ?, updated_at = ? "
                "WHERE id = ? AND status IN ('QUEUED','RUNNING','SYNTHESIZING')", (now, now, project_id),
            )
            self._append_ledger(connection, project_id, None, "CANCEL_REQUESTED", {})

    def soft_delete_projects(self, workspace_id: str, project_ids: Sequence[str]) -> int:
        """Hide selected stopped projects without deleting any related records.

        RESUMABLE is stopped too: no worker holds it until someone presses Resume, and the status check below runs in
        the same transaction as the update. Without it a resumable project could be selected but never removed.
        """
        unique_ids = list(dict.fromkeys(str(value) for value in project_ids if value))
        if not unique_ids:
            return 0
        placeholders = ",".join("?" for _ in unique_ids)
        terminal = ("COMPLETED", "COMPLETED_LIMITED", "COMPLETED_PARTIAL", "FAILED", "CANCELLED", "RESUMABLE")
        status_placeholders = ",".join("?" for _ in terminal)
        now = utc_now()
        with self.database.transaction() as connection:
            rows = list(connection.execute(
                f"SELECT id FROM research_projects WHERE workspace_id = ? AND deleted_at IS NULL "
                f"AND id IN ({placeholders}) AND status IN ({status_placeholders})",
                (workspace_id, *unique_ids, *terminal),
            ))
            selected = [str(row["id"]) for row in rows]
            if not selected:
                return 0
            selected_placeholders = ",".join("?" for _ in selected)
            connection.execute(
                f"UPDATE research_projects SET deleted_at = ?, updated_at = ? "
                f"WHERE workspace_id = ? AND id IN ({selected_placeholders})",
                (now, now, workspace_id, *selected),
            )
            for project_id in selected:
                self._append_ledger(connection, project_id, None, "PROJECT_SOFT_DELETED", {
                    "workspace_id": workspace_id,
                })
            return len(selected)

    def is_cancel_requested(self, project_id: str) -> bool:
        with self.database.connect() as connection:
            row = connection.execute("SELECT status FROM research_projects WHERE id = ?", (project_id,)).fetchone()
        return bool(row and row["status"] == "CANCEL_REQUESTED")

    def _refresh_project(self, connection: sqlite3.Connection, project_id: str, elapsed_seconds: float, job_id: str) -> None:
        counts = connection.execute(
            "SELECT COUNT(*) total, SUM(classification='PRIMARY') primary_count FROM evidence WHERE project_id = ?",
            (project_id,),
        ).fetchone()
        jobs = list(connection.execute("SELECT status, stage_seq FROM source_jobs WHERE project_id = ?", (project_id,)))
        active = [row for row in jobs if row["status"] not in TERMINAL_SOURCE_STATES]
        stage = min((int(row["stage_seq"]) for row in active), default=5)
        project = connection.execute(
            "SELECT requested_depth, started_at, execution_mode FROM research_projects WHERE id = ?", (project_id,),
        ).fetchone()
        total, primary = depth_count(connection, project_id), int(counts["primary_count"] or 0)
        started = project["started_at"]
        if started:
            began = datetime.fromisoformat(str(started).replace("Z", "+00:00"))
            elapsed = max(elapsed_seconds, (datetime.now(timezone.utc) - began).total_seconds())
        else:
            elapsed = elapsed_seconds
        throughput = total / elapsed if total and elapsed > 0 else None
        eta = int(max(0, project["requested_depth"] - total) / throughput) if throughput else None
        # Live throughput is not a target-completion forecast: startup latency,
        # sparse qualified yield, remaining reservations and source ceilings are
        # not modelled here. Until feasibility is established, no live ETA is earned.
        if project["execution_mode"] == "LIVE_VALIDATION":
            eta = None
        now = utc_now()
        connection.execute(
            "UPDATE research_projects SET conversations_analyzed = ?, useful_experiences = ?, "
            "current_stage = MAX(current_stage, ?), eta_seconds = ?, updated_at = ? WHERE id = ?",
            (total, primary, stage, eta, now, project_id),
        )
        connection.execute(
            "INSERT INTO progress_samples(project_id, source_job_id, stage_seq, conversations_analyzed, "
            "useful_experiences, elapsed_seconds, throughput_per_second, eta_seconds, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (project_id, job_id, stage, total, primary, elapsed, throughput, eta, now),
        )

    @staticmethod
    def _append_ledger(connection: sqlite3.Connection, project_id: str, source_job_id: str | None, event: str, payload: Mapping[str, Any]) -> None:
        connection.execute(
            "INSERT INTO execution_ledger(project_id, source_job_id, event_type, payload_json, created_at) "
            "VALUES (?, ?, ?, ?, ?)", (project_id, source_job_id, event, _json(payload), utc_now()),
        )
