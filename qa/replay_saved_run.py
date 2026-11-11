#!/usr/bin/env python3
"""Replay a completed saved run through the real application screens.

WHAT THIS IS. A QA/demonstration harness. It reads one finished project from a
saved database READ-ONLY, builds a throwaway database of its own, and drives a new
project through the real progress screen on an explicit schedule so the whole
research arc can be inspected in about a minute.

WHAT THIS IS NOT. It is not an execution path. No provider transport is
constructed, no adapter runs, no coordinator is started, and the replay clock is a
demonstration schedule rather than a performance estimate. Replay timing and data
loading are deliberately separate from anything provider-backed: a schedule of
sleeps writes rows that were already recorded weeks ago.

PROVENANCE. Every replay project carries `qa_replay` provenance in its
interpretation JSON and a REPLAY marker in its cost purpose, so a replay can never
be mistaken for a paid run when reading the database later. The source project is
opened read-only and is never written to, renamed or relabelled.

Each invocation builds a fresh isolated instance, so the demonstration can be
watched repeatedly from a clean start.

    python3 qa/replay_saved_run.py --source-db <db> --project <prj_...>
"""
from __future__ import annotations

import argparse
import json
import socket
import sqlite3
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from audience_intelligence.app.auth import hash_password, new_session_tokens  # noqa: E402
from audience_intelligence.app.database import Database  # noqa: E402
from audience_intelligence.app.domain import SourceAllocation  # noqa: E402
from audience_intelligence.app.repository import Repository  # noqa: E402
from audience_intelligence.app.service import ResearchService  # noqa: E402
from audience_intelligence.app.web import serve  # noqa: E402


#: Which saved event is accepted as proof that the original run reached a stage.
#:
#: The purpose-built stage events (LIVE_AUDIENCE_TEXT_RETRIEVED,
#: LIVE_EXPERIENCE_CLASSIFICATION_STARTED) postdate the saved Depth-1,000 run, so
#: for a historical project the proof comes from events that were recorded and that
#: entail the same work:
#:   stage 3  LIVE_X_ADMISSION_GATES     posts were retrieved and cleaned, so
#:                                       audience text demonstrably existed
#:   stage 4  EVIDENCE_BATCH_COMMITTED   committed rows carry a classification, so
#:                                       lived-experience classification had run
#: A run recorded under the new events is proved directly by them instead.
#: Adaptive top-up is absent because it is no longer a user-visible stage; it still
#: runs and still logs LIVE_ADAPTIVE_TOPUP_STARTED for auditing.
STAGE_PROOF = {
    1: ("SOURCE_PLAN_CREATED",),
    2: ("LIVE_SHARED_INTERPRETATION",),
    3: ("LIVE_AUDIENCE_TEXT_RETRIEVED", "LIVE_X_ADMISSION_GATES"),
    4: ("LIVE_EXPERIENCE_CLASSIFICATION_STARTED", "EVIDENCE_BATCH_COMMITTED"),
    5: ("COMBINED_CORPUS_FROZEN",),
}

#: The demonstration schedule, as fractions of the total replay. Pre-admission gets
#: a deliberately generous share so the planning state and its illustration can
#: actually be looked at — the original run spent 121 of 1,879 seconds there, which
#: would compress to under four seconds.
PLANNING_SHARE = 0.30
ADMISSION_SHARE = 0.55
SYNTHESIS_SHARE = 0.15


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _seconds(a: str, b: str) -> float:
    parse = lambda s: datetime.fromisoformat(str(s).replace("Z", "+00:00"))  # noqa: E731
    return (parse(b) - parse(a)).total_seconds()


class SavedRun:
    """Everything the replay needs, read once from the source database."""

    def __init__(self, source_db: Path, project_id: str) -> None:
        # Opened read-only at the URI level: the harness cannot write here even by
        # accident, so the paid-validation ledger is safe from this process.
        uri = f"file:{source_db.resolve()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.row_factory = sqlite3.Row
        self.connection = connection
        self.project_id = project_id
        project = connection.execute(
            "SELECT * FROM research_projects WHERE id = ?", (project_id,)).fetchone()
        if not project:
            raise SystemExit(f"no project {project_id} in {source_db}")
        if project["status"] not in {"COMPLETED", "COMPLETED_PARTIAL", "COMPLETED_LIMITED"}:
            raise SystemExit(f"{project_id} is {project['status']}, not a completed run")
        self.project = dict(project)
        self.events = [dict(row) for row in connection.execute(
            "SELECT event_type, created_at, payload_json FROM execution_ledger "
            "WHERE project_id = ? ORDER BY id", (project_id,))]
        if not self.events:
            raise SystemExit(f"{project_id} has no execution ledger to replay")
        self.origin = self.events[0]["created_at"]
        # Read every row the replay will need NOW, on the thread that owns this
        # connection, then close it. The driver runs on its own thread and a SQLite
        # connection cannot cross threads; caching also means the source database is
        # touched exactly once, for reading, and never again.
        self.evidence_rows = [dict(r) for r in connection.execute(
            "SELECT * FROM evidence WHERE project_id = ? ORDER BY id", (project_id,))]
        self.finding_rows = [dict(r) for r in connection.execute(
            "SELECT * FROM findings WHERE project_id = ? ORDER BY rowid", (project_id,))]
        for row in self.finding_rows:
            row["evidence"] = [dict(e) for e in connection.execute(
                "SELECT * FROM finding_evidence WHERE finding_id = ?", (row["id"],))]
        self.downstream_rows = {
            "LANGUAGE_GAP": [], "HOOK": [], "MARKETING_BRIEF": [],
        }
        for row in connection.execute(
            "SELECT * FROM downstream_generations WHERE project_id = ? "
            "ORDER BY output_type, version", (project_id,),
        ):
            item = dict(row)
            for column, key in (
                ("input_json", "inputs"),
                ("evidence_pack_json", "evidence_pack"),
                ("output_json", "output"),
                ("provider_usage_json", "provider_usage"),
            ):
                item[key] = json.loads(str(item[column])) if item.get(column) else None
            item["findings"] = [dict(link) for link in connection.execute(
                "SELECT f.id, f.ordinal, f.title FROM downstream_generation_findings dgf "
                "JOIN findings f ON f.id = dgf.finding_id "
                "WHERE dgf.generation_id = ? ORDER BY f.ordinal", (row["id"],),
            )]
            item["evidence"] = [dict(link) for link in connection.execute(
                "SELECT e.evidence_id, e.verbatim_text, e.platform, e.source_url "
                "FROM downstream_generation_evidence dge "
                "JOIN evidence e ON e.id = dge.evidence_row_id "
                "WHERE dge.generation_id = ? ORDER BY e.id", (row["id"],),
            )]
            self.downstream_rows[str(row["output_type"])].append(item)
        self.primary_count = sum(
            1 for r in self.evidence_rows if r["classification"] == "PRIMARY")
        connection.close()

    def first_at(self, event_type: str) -> float | None:
        for event in self.events:
            if event["event_type"] == event_type:
                return _seconds(self.origin, event["created_at"])
        return None

    def stage_support(self) -> tuple[dict[int, float], dict[int, str], list[int]]:
        """Which stages the saved run proves, when, and which it cannot."""
        offsets: dict[int, float] = {}
        proof: dict[int, str] = {}
        missing: list[int] = []
        for stage, candidates in STAGE_PROOF.items():
            for event_type in candidates:
                at = self.first_at(event_type)
                if at is not None:
                    offsets[stage], proof[stage] = at, event_type
                    break
            else:
                missing.append(stage)
        return offsets, proof, missing

    def admissions(self) -> list[tuple[float, int]]:
        """Cumulative admitted count at each saved commit checkpoint."""
        running, points = 0, []
        for event in self.events:
            if event["event_type"] != "EVIDENCE_BATCH_COMMITTED":
                continue
            running += int(json.loads(event["payload_json"] or "{}").get("inserted", 0) or 0)
            points.append((_seconds(self.origin, event["created_at"]), running))
        return points

    def findings(self) -> list[dict]:
        return self.finding_rows

    def evidence(self) -> list[dict]:
        return self.evidence_rows

    def downstream(self) -> dict[str, list[dict]]:
        return self.downstream_rows


class ReplayPlan:
    """The explicit schedule: what happens, at what second of the replay."""

    def __init__(self, saved: SavedRun, seconds: float) -> None:
        self.saved, self.total = saved, seconds
        offsets, self.proof, self.missing = saved.stage_support()
        self.offsets = offsets
        self.admission_points = saved.admissions()
        self.final_count = self.admission_points[-1][1] if self.admission_points else 0

        planning = seconds * PLANNING_SHARE
        admitting = seconds * ADMISSION_SHARE

        # The pre-admission stages keep their saved SHAPE, not an equal share. Each
        # one is placed at the same fraction of the pre-admission window it occupied
        # in the original run, so the stage that genuinely ran longest still looks
        # longest. Equal slices made Stage 2 flash past in 4.5s and read as a skip,
        # when in the real run it was the active stage for 63.8 seconds while every
        # X search fired.
        pre = sorted(stage for stage in offsets if stage < max(STAGE_PROOF))
        first_admission = self.admission_points[0][0] if self.admission_points else 1.0
        self.stage_times: dict[int, float] = {}
        for index, stage in enumerate(pre):
            share = offsets[stage] / first_admission if first_admission > 0 else 0.0
            self.stage_times[stage] = planning * min(1.0, max(0.0, share))

        # Admissions keep their saved SHAPE: each checkpoint is placed at the same
        # fraction of the collection window it occupied in the original run.
        first = self.admission_points[0][0] if self.admission_points else 0.0
        last = self.admission_points[-1][0] if self.admission_points else 1.0
        span = max(1e-6, last - first)
        self.admission_times = [
            (planning + admitting * (at - first) / span, count)
            for at, count in self.admission_points
        ]
        last = max(STAGE_PROOF)
        if last in offsets:
            self.stage_times[last] = planning + admitting
        self.findings_at = planning + admitting + seconds * SYNTHESIS_SHARE * 0.6
        self.complete_at = seconds

    def describe(self) -> str:
        lines = [f"Replay schedule ({self.total:.0f}s demonstration timing, not a live estimate)"]
        for stage in sorted(self.stage_times):
            lines.append(f"  +{self.stage_times[stage]:5.1f}s  stage {stage}"
                         f"   proved by {self.proof[stage]}"
                         f"  (saved run: +{self.offsets[stage]:.1f}s)")
        if self.missing:
            lines.append(f"  stages NOT replayed (no saved event proves them): "
                         f"{', '.join(str(s) for s in self.missing)}")
        lines.append(f"  +{self.admission_times[0][0]:5.1f}s  first admission "
                     f"({self.admission_times[0][1]} rows) - warm-up copy switches")
        lines.append(f"  +{self.admission_times[-1][0]:5.1f}s  final admission "
                     f"({self.final_count} rows, the saved run's actual count)")
        lines.append(f"  +{self.findings_at:5.1f}s  saved findings published")
        lines.append(f"  +{self.complete_at:5.1f}s  COMPLETED")
        return "\n".join(lines)


class ReplayInstance:
    """A fresh isolated database seeded with a QA workspace and user."""

    EMAIL = "qa-replay@message-found.local"
    PASSWORD = "replay-preview"

    def __init__(self, root: Path) -> None:
        self.dir = root / f"replay_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        self.dir.mkdir(parents=True)
        self.path = self.dir / "replay.sqlite3"
        self.database = Database(self.path)
        self.database.migrate()
        self.repository = Repository(self.database)
        now = _utc()
        self.workspace_id, self.user_id = "ws_replay", "usr_replay"
        with self.database.transaction() as c:
            c.execute("INSERT INTO workspaces(id,name,created_at) VALUES(?,?,?)",
                      (self.workspace_id, "QA Replay", now))
            c.execute(
                "INSERT INTO users(id,workspace_id,email,display_name,password_hash,role,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (self.user_id, self.workspace_id, self.EMAIL, "QA Replay",
                 hash_password(self.PASSWORD), "ADMIN", now))


class ReplayDriver(threading.Thread):
    """Walks one project through the saved arc on the demonstration schedule."""

    def __init__(self, repository: Repository, project_id: str, plan: ReplayPlan) -> None:
        super().__init__(daemon=True)
        self.repository, self.project_id, self.plan = repository, project_id, plan

    def _mark(self, event_type: str, payload: dict) -> bool:
        with self.repository.database.transaction() as c:
            project = c.execute(
                "SELECT status FROM research_projects WHERE id = ?", (self.project_id,),
            ).fetchone()
            if not project or project["status"] != "RUNNING":
                return False
            self.repository._append_ledger(c, self.project_id, None, event_type,
                                           {**payload, "qa_replay": True})
        return True

    def _count(self, count: int) -> bool:
        with self.repository.database.transaction() as c:
            updated = c.execute(
                "UPDATE research_projects SET conversations_analyzed = ?, updated_at = ? "
                "WHERE id = ? AND status = 'RUNNING'",
                (count, _utc(), self.project_id),
            )
        return updated.rowcount == 1

    def _cancel(self) -> None:
        """Finish a requested replay cancellation without erasing shown progress."""
        project = self.repository.project(self.project_id)
        if not project or project["status"] != "CANCEL_REQUESTED":
            return
        # Replay progress represents admissions from the saved run. Materialise the
        # admitted prefix before settling cancellation so the displayed count has
        # actual evidence behind it and the partial Evidence view remains useful.
        admitted = int(project["conversations_analyzed"] or 0)
        if admitted:
            install_evidence(self.repository, self.project_id, self.plan.saved, limit=admitted)
        now = _utc()
        with self.repository.database.transaction() as c:
            project = c.execute(
                "SELECT status, conversations_analyzed FROM research_projects WHERE id = ?",
                (self.project_id,),
            ).fetchone()
            if not project or project["status"] not in {"CANCEL_REQUESTED", "CANCELLED"}:
                return
            if project["status"] == "CANCELLED":
                return
            c.execute(
                "UPDATE source_jobs SET status = 'CANCELLED', exhaustion_reason = ?, "
                "actual_depth = (SELECT COUNT(*) FROM evidence e WHERE e.source_job_id = source_jobs.id), "
                "primary_count = (SELECT COUNT(*) FROM evidence e WHERE e.source_job_id = source_jobs.id "
                "AND e.classification = 'PRIMARY'), completed_at = ?, updated_at = ? "
                "WHERE project_id = ? AND status NOT IN "
                "('COMPLETED','EXHAUSTED_PARTIAL','RESUMABLE','FAILED','CANCELLED')",
                ("user requested cancellation", now, now, self.project_id),
            )
            c.execute(
                "UPDATE research_projects SET status = 'CANCELLED', eta_seconds = 0, "
                "updated_at = ? WHERE id = ? AND status = 'CANCEL_REQUESTED'",
                (now, self.project_id),
            )
            self.repository._append_ledger(c, self.project_id, None, "REPLAY_CANCELLED", {
                "qa_replay": True,
                "conversations_preserved": int(project["conversations_analyzed"] or 0),
            })

    def run(self) -> None:
        started = time.monotonic()

        def wait_until(offset: float) -> bool:
            while True:
                if self.repository.is_cancel_requested(self.project_id):
                    return False
                remaining = offset - (time.monotonic() - started)
                if remaining <= 0:
                    return True
                time.sleep(min(0.1, remaining))

        steps: list[tuple[float, str, object]] = []
        for stage, at in self.plan.stage_times.items():
            steps.append((at, "stage", stage))
        for at, count in self.plan.admission_times:
            steps.append((at, "count", count))
        steps.append((self.plan.findings_at, "findings", None))
        steps.append((self.plan.complete_at, "complete", None))
        steps.sort(key=lambda step: step[0])

        saved = self.plan.saved
        for at, kind, value in steps:
            if not wait_until(at):
                self._cancel()
                return
            if kind == "stage":
                stage = int(value)  # type: ignore[arg-type]
                if not self._mark(Repository.STAGE_EVENT_FOR[stage],
                                  {"replayed_from": self.plan.proof[stage]}):
                    self._cancel()
                    return
            elif kind == "count":
                if not self._count(int(value)):  # type: ignore[arg-type]
                    self._cancel()
                    return
            elif kind == "findings":
                if self.repository.is_cancel_requested(self.project_id):
                    self._cancel()
                    return
                install_findings(self.repository, self.project_id, saved)
            elif kind == "complete":
                with self.repository.database.transaction() as c:
                    updated = c.execute(
                        "UPDATE research_projects SET status='COMPLETED', current_stage=6, "
                        "conversations_analyzed=?, useful_experiences=?, eta_seconds=0, "
                        "completed_at=?, updated_at=? WHERE id=? AND status='RUNNING'",
                        (self.plan.final_count,
                         saved.primary_count,
                         _utc(), _utc(), self.project_id))
                if updated.rowcount != 1:
                    self._cancel()
                    return


def install_evidence(
    repository: Repository, project_id: str, saved: SavedRun, *, limit: int | None = None,
) -> None:
    """Install an idempotent prefix of the saved evidence into a replay project."""
    now = _utc()
    with repository.database.transaction() as c:
        job = c.execute("SELECT id FROM source_jobs WHERE project_id = ? LIMIT 1",
                        (project_id,)).fetchone()
        job_id = job["id"] if job else None
        sources = {
            (str(row["platform"]), str(row["origin_unit_id"])): str(row["id"])
            for row in c.execute(
                "SELECT id, platform, origin_unit_id FROM sources WHERE project_id = ?",
                (project_id,),
            )
        }
        rows = saved.evidence() if limit is None else saved.evidence()[:max(0, limit)]
        for row in rows:
            key = (str(row["platform"]), str(row["origin_unit_id"]))
            source_id = sources.get(key)
            if source_id is None:
                source_id = "src_" + uuid.uuid4().hex[:20]
                sources[key] = source_id
                c.execute(
                    "INSERT INTO sources(id,project_id,platform,origin_unit_id,source_url,"
                    "title,contributor_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (source_id, project_id, key[0], key[1], str(row["source_url"]),
                     "", str(row["contributor_id"] or ""), now),
                )
            columns = [
                key for key in row if key not in {"id", "project_id", "source_job_id", "source_id"}
            ]
            c.execute(
                f"INSERT OR IGNORE INTO evidence(project_id,source_job_id,source_id,"
                f"{','.join(columns)}) VALUES(?,?,?,{','.join('?' * len(columns))})",
                (project_id, job_id, source_id, *[row[key] for key in columns]),
            )


def install_findings(repository: Repository, project_id: str, saved: SavedRun) -> None:
    """Copy the saved run's own evidence and findings into the replay.

    Nothing here is generated: every row is the one the paid run produced. Only the
    identifiers are re-pointed at the replay project.
    """
    install_evidence(repository, project_id, saved)
    now = _utc()
    with repository.database.transaction() as c:
        # Findings hang off a synthesis run, and finding_evidence keys on the
        # evidence table's INTEGER row id, which is database-local. Both are
        # rebuilt here: the run is recreated, and every link is remapped through
        # the stable evidence_id text so it points at the right replayed row.
        run_id = "syn_" + uuid.uuid4().hex[:20]
        c.execute(
            "INSERT INTO synthesis_runs(id,project_id,provider,model,profile_json,status,"
            "corpus_sha256,evidence_count,started_at,completed_at,updated_at) "
            "VALUES(?,?,'openai','gpt-5.6-sol','{}','SUCCEEDED','qa-replay',?,?,?,?)",
            (run_id, project_id, len(saved.evidence()), now, now, now))
        row_by_evidence_id = {
            str(r["evidence_id"]): int(r["id"]) for r in c.execute(
                "SELECT id, evidence_id FROM evidence WHERE project_id = ?", (project_id,))}
        source_evidence_id = {int(r["id"]): str(r["evidence_id"]) for r in saved.evidence()}
        for finding in saved.findings():
            columns = [k for k in finding
                       if k not in {"id", "project_id", "evidence", "synthesis_run_id"}]
            finding_id = "fnd_" + uuid.uuid4().hex[:20]
            c.execute(
                f"INSERT INTO findings(id,project_id,synthesis_run_id,{','.join(columns)}) "
                f"VALUES(?,?,?,{','.join('?' * len(columns))})",
                (finding_id, project_id, run_id, *[finding[k] for k in columns]))
            for link in finding["evidence"]:
                evidence_id = source_evidence_id.get(int(link["evidence_row_id"]))
                replayed = row_by_evidence_id.get(str(evidence_id))
                if replayed is None:
                    continue
                c.execute(
                    "INSERT OR IGNORE INTO finding_evidence(finding_id,evidence_row_id) "
                    "VALUES(?,?)", (finding_id, replayed))


class ReplayService(ResearchService):
    """The real service, with creation replaced by a scheduled replay.

    Everything the screens read — project detail, findings, evidence, downstream
    output — comes from the inherited implementation, so the replay is shown through
    the approved application screens rather than a mockup.
    """

    def __init__(self, instance: ReplayInstance, plan: ReplayPlan) -> None:
        from audience_intelligence.app.coordinator import ResearchCoordinator
        coordinator = ResearchCoordinator(instance.repository, {}, None)
        super().__init__(instance.database, instance.repository, coordinator,
                         {"mode": "QA_REPLAY", "governance": {"per_run_cost_ceiling_usd": 0.0}},
                         ROOT / "config" / "x_youtube_sol_phase2c.json")
        self.plan = plan
        self.driver: ReplayDriver | None = None

    def project_detail(self, project_id, user):
        detail = super().project_detail(project_id, user)
        if not detail:
            return None
        try:
            interpretation = json.loads(str(detail.get("interpretation_json", "{}")))
        except json.JSONDecodeError:
            interpretation = {}
        if (
            interpretation.get("qa_replay") is True
            and str(interpretation.get("replayed_project", "")) == self.plan.saved.project_id
        ):
            return {
                **detail,
                # Keep database provenance DEMO. This render-only marker tells the
                # approved views that the rows below are saved live outputs from the
                # explicitly selected source run, not the Financial Freedom fixture.
                "saved_live_output_replay": True,
                "downstream_outputs": self.plan.saved.downstream(),
            }
        return detail

    def create_research(self, user, *, company_name, topic, target_market, depth,
                        start=True, approved_demo=False):
        del approved_demo, start, company_name, topic, target_market
        saved = self.plan.saved.project
        saved_depth = int(saved["requested_depth"])
        if int(depth) != saved_depth:
            raise ValueError(
                f"This saved preview supports the {saved_depth:,}-conversation Amura run only. "
                f"Choose Research Depth {saved_depth:,}. The 2,000 and 3,000 options "
                "require live research, which is disabled in this preview."
            )
        # The real creation path, so the replay project has the same plan, plan
        # entries, source jobs and constraints any project has. Provenance is
        # written into the interpretation and the cost purpose.
        allocations = [SourceAllocation(
            platform="YOUTUBE", eligible=True, active=True,
            reason="QA replay of a saved run", assigned_depth=int(saved["requested_depth"]))]
        project_id, _jobs = self.repository.create_project_with_plan(
            user=user, topic=str(saved["topic"]), target_market=str(saved["target_market"]),
            depth=saved_depth,
            interpretation={"qa_replay": True,
                            "replayed_project": self.plan.saved.project_id,
                            "schedule_seconds": self.plan.total,
                            "note": "QA replay of a saved run. No provider was called."},
            allocations=allocations, allocator_label="QA_REPLAY",
            cost_purpose="QA_REPLAY_NO_SPEND",
            company_name=str(saved["company_name"]),
            sector_context=str(saved["sector_context"]),
            execution_mode="DEMO")
        now = _utc()
        with self.database.transaction() as c:
            c.execute("UPDATE research_projects SET status='RUNNING', started_at=?, updated_at=? "
                      "WHERE id=?", (now, now, project_id))
        self.driver = ReplayDriver(self.repository, project_id, self.plan)
        self.driver.start()
        return project_id


def free_port(preferred: int | None = None) -> int:
    """A port nothing is listening on, so an existing preview is never disturbed."""
    if preferred:
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", preferred)) != 0:
                return preferred
        print(f"port {preferred} is in use; choosing another")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-db", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--root", type=Path,
                        default=ROOT / "var" / "qa_replay")
    parser.add_argument("--describe-only", action="store_true",
                        help="print the schedule and the saved-event support, then exit")
    args = parser.parse_args()

    saved = SavedRun(args.source_db, args.project)
    plan = ReplayPlan(saved, args.seconds)
    print(plan.describe())
    if args.describe_only:
        return

    instance = ReplayInstance(args.root)
    service = ReplayService(instance, plan)
    port = free_port(args.port)
    print(f"\nisolated replay database: {instance.path}")
    print(f"source database opened READ-ONLY: {args.source_db}")
    print(f"\n  http://127.0.0.1:{port}/login")
    print(f"  email    {ReplayInstance.EMAIL}")
    print(f"  password {ReplayInstance.PASSWORD}")
    print("\nSign in, press Start Audience Research, and watch. Ctrl-C to stop.")
    serve(service, "127.0.0.1", port)


if __name__ == "__main__":
    main()
