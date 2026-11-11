from __future__ import annotations
from .live_safety import CollectionBudgetExhausted

from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from collections import Counter
import json
import threading
import time
from typing import Mapping

from .adapters import RetryableSourceError, SourceAdapter
from .repository import Repository
from .live_safety import digest
from .synthesis import (
    FindingsProvider, SynthesisProviderError, assess_findings, corpus_sha256,
)


def _provider_version(provider, kind: str) -> str:
    """A stable identifier for the prompt or schema a synthesis was produced under.

    Providers that expose the real text identify it by digest; the frozen and mock
    providers, which have no live prompt, identify themselves by class name. A stored
    verdict can then always be read against the rules that produced it.
    """
    source = getattr(provider, f"{kind}_identity", None)
    if callable(source):
        try:
            return digest(source())
        except Exception:
            pass
    return f"{type(provider).__name__}:{kind}"


class ResearchCoordinator:
    """Branch-and-join coordinator; source adapters own only assigned budgets."""

    def __init__(
        self, repository: Repository, adapters: Mapping[str, SourceAdapter],
        findings_provider: FindingsProvider, *, max_project_workers: int = 2,
        approved_demo_fixture: Mapping[str, object] | None = None,
        approved_demo_stage_durations_seconds: Mapping[int, float] | None = None,
    ) -> None:
        self.repository = repository
        self.adapters = dict(adapters)
        self.findings_provider = findings_provider
        self.approved_demo_fixture = dict(approved_demo_fixture or {})
        durations = approved_demo_stage_durations_seconds or {
            1: 3.5, 2: 3.5, 3: 11.0, 4: 6.5, 5: 6.0, 6: 5.5,
        }
        self.approved_demo_stage_durations_seconds = {
            stage: max(0.0, float(durations.get(stage, 0.0))) for stage in range(1, 7)
        }
        self._projects = ThreadPoolExecutor(max_workers=max_project_workers, thread_name_prefix="research")
        self._active: dict[str, Future[None]] = {}
        self._lock = threading.Lock()

    def start(self, project_id: str) -> None:
        with self._lock:
            current = self._active.get(project_id)
            if current and not current.done():
                return
            project = self.repository.project(project_id)
            worker = self._run_approved_demo if self._is_approved_demo(project) else self.run
            self._active[project_id] = self._projects.submit(worker, project_id)

    def wait(self, project_id: str, timeout: float | None = None) -> None:
        with self._lock:
            future = self._active.get(project_id)
        if future:
            future.result(timeout=timeout)

    def resume_incomplete(self) -> list[str]:
        resumed: list[str] = []
        # Workspace-scoped listing is enforced at the HTTP/service boundary;
        # startup recovery is an internal system operation.
        with self.repository.database.connect() as connection:
            rows = list(connection.execute(
                "SELECT id FROM research_projects "
                "WHERE deleted_at IS NULL AND "
                "status IN ('QUEUED','RUNNING','SYNTHESIZING','CANCEL_REQUESTED')"
            ))
        for row in rows:
            project_id = str(row["id"])
            self.start(project_id)
            resumed.append(project_id)
        return resumed

    def _is_approved_demo(self, project: Mapping[str, object] | None) -> bool:
        if not project or project.get("execution_mode") != "DEMO" or not self.approved_demo_fixture:
            return False
        try:
            interpretation = json.loads(str(project.get("interpretation_json", "{}")))
        except json.JSONDecodeError:
            return False
        return interpretation.get("fixture_version") == self.approved_demo_fixture.get("fixture_version")

    @property
    def approved_demo_stage_seconds(self) -> float:
        """Backward-compatible test seam for the former single-delay setting."""
        return sum(self.approved_demo_stage_durations_seconds.values())

    @approved_demo_stage_seconds.setter
    def approved_demo_stage_seconds(self, value: float) -> None:
        if float(value) == 0:
            self.approved_demo_stage_durations_seconds = {stage: 0.0 for stage in range(1, 7)}
            return
        raise ValueError("set approved_demo_stage_durations_seconds for non-zero demo timing")

    def _run_approved_demo(self, project_id: str) -> None:
        """Replay the approved product demonstration as persisted, observable stages."""
        project = self.repository.project(project_id)
        if not project or project["status"] in {
            "COMPLETED", "COMPLETED_LIMITED", "COMPLETED_PARTIAL", "FAILED", "CANCELLED",
        }:
            return
        depth = int(project["requested_depth"])
        schedule = (
            (1, 0.00, "Reading your topic and planning where to look"),
            (2, 0.00, "Finding conversations that match your market"),
            (3, 0.04, "Reading audience conversations in detail"),
            (3, 0.10, "Reading audience conversations in detail"),
            (3, 0.24, "Reading audience conversations in detail"),
            (3, 0.36, "Reading audience conversations in detail"),
            (4, 0.45, "Spotting experiences that repeat"),
            (4, 0.55, "Spotting experiences that repeat"),
            (4, 0.65, "Spotting experiences that repeat"),
            (4, 0.72, "Spotting experiences that repeat"),
            (5, 0.80, "Going deeper where the pattern is holding"),
            (5, 0.88, "Going deeper where the pattern is holding"),
            (5, 0.94, "Going deeper where the pattern is holding"),
            (5, 0.97, "Going deeper where the pattern is holding"),
            (6, 0.98, "Confirming what repeats across independent sources"),
            (6, 0.99, "Confirming what repeats across independent sources"),
            (6, 1.00, "Confirming what repeats across independent sources"),
        )
        checkpoints_by_stage = Counter(stage for stage, _, _ in schedule)
        checkpoint_delays = tuple(
            self.approved_demo_stage_durations_seconds[stage] / checkpoints_by_stage[stage]
            for stage, _, _ in schedule
        )
        resume_stage = int(project["current_stage"]) if project["status"] == "RUNNING" else 0
        resume_count = int(project["conversations_analyzed"]) if resume_stage else -1
        for index, (stage, fraction, now_message) in enumerate(schedule):
            analyzed = round(depth * fraction)
            if stage < resume_stage or (stage == resume_stage and analyzed <= resume_count):
                continue
            if self.repository.is_cancel_requested(project_id):
                self._set_project_status(project_id, "CANCELLED")
                return
            self.repository.update_approved_demo_progress(
                project_id, stage=stage, analyzed=analyzed,
                now_message=now_message,
                eta_seconds=round(sum(checkpoint_delays[index:])),
            )
            if checkpoint_delays[index]:
                time.sleep(checkpoint_delays[index])
        self.repository.complete_approved_demo_project(
            project_id, self.approved_demo_fixture,
        )

    def run(self, project_id: str) -> None:
        project = self.repository.project(project_id)
        if project and project.get("execution_mode") == "LIVE_VALIDATION":
            if project["status"] in {"COMPLETED", "COMPLETED_PARTIAL", "FAILED", "CANCELLED"}:
                return
            runtime = getattr(self, "live_runtime", None)
            if runtime is None:
                self._set_project_status(project_id, "FAILED")
                return
            try:
                with runtime.ledger(project_id).owner():
                    prior = self.repository.latest_synthesis(project_id)
                    if prior and prior["status"] == "RUNNING":
                        self.repository.stop_synthesis(project_id, prior["id"], error="ambiguous prior synthesis",
                            retryable=False, outcome_ambiguous=True)
                        return
                    # Finishing saved evidence needs no new interpretation or collection;
                    # synthesis reads the persisted company profile and corpus only.
                    if not self.saved_evidence_recovery_requested(project_id):
                        runtime.prepare(project_id)
                    self._run_sources_and_join(project_id)
            except Exception as exc:
                from .live_safety import OwnershipError
                if isinstance(exc, OwnershipError):
                    # A competitor must not cancel the legitimate owner's project.
                    raise
                cancelled=self.repository.is_cancel_requested(project_id)
                detail=None
                engine=getattr(runtime,'counted_engines',{}).get(project_id)
                if engine is not None:
                    try:detail=engine.failure_detail()
                    except Exception:detail=None
                payload={'stage':'unknown','recovery_kind':'NONE','recovery_ready':False,
                    'message':'Research stopped during an operational step.',
                    'error_type':type(exc).__name__,**(detail or {})}
                payload['error_type']=type(exc).__name__
                if str(exc)=='unresolved count blocks run':
                    payload['local_failure_code']='UNRESOLVED_COUNT_GUARD'
                status='CANCELLED' if cancelled else ('RESUMABLE' if payload.get('recovery_ready') else 'FAILED')
                with self.repository.database.transaction() as connection:
                    self.repository._append_ledger(connection,project_id,None,'OPERATIONAL_FAILURE',payload)
                self._set_project_status(project_id,status)
            return
        self._run_sources_and_join(project_id)

    def _run_sources_and_join(self, project_id: str) -> None:
        project = self.repository.project(project_id)
        if not project or project["status"] in {
            "COMPLETED", "COMPLETED_LIMITED", "COMPLETED_PARTIAL", "FAILED", "CANCELLED",
        }:
            return
        prior_synthesis = self.repository.latest_synthesis(project_id)
        if prior_synthesis and prior_synthesis["status"] == "COMPLETED":
            return
        if prior_synthesis and prior_synthesis["status"] == "RUNNING":
            self.repository.stop_synthesis(
                project_id, str(prior_synthesis["id"]),
                error="restart found a synthesis operation with an ambiguous prior outcome",
                retryable=False, outcome_ambiguous=True,
            )
            return
        jobs = self.repository.jobs(project_id)
        runnable = [job for job in jobs if job["status"] not in {"COMPLETED", "EXHAUSTED_PARTIAL", "FAILED", "CANCELLED"}]
        with ThreadPoolExecutor(max_workers=max(1, len(runnable)), thread_name_prefix=f"source-{project_id[-5:]}") as pool:
            futures = {pool.submit(self._run_job, project_id, job): job for job in runnable}
            for future in as_completed(futures):
                future.result()

        if self.repository.is_cancel_requested(project_id):
            for job in self.repository.jobs(project_id):
                if job["status"] not in {"COMPLETED", "EXHAUSTED_PARTIAL", "FAILED", "CANCELLED"}:
                    self.repository.complete_job(job["id"], status="CANCELLED", reason="user requested cancellation")
            self._set_project_status(project_id, "CANCELLED")
            return

        jobs = self.repository.jobs(project_id)
        if self.repository.project(project_id)["status"] == "FAILED":
            return
        if any(job["status"] == "RESUMABLE" for job in jobs):
            self._set_project_status(project_id, "RESUMABLE")
            return

        # Finishing saved evidence never collects: no reallocation into another source.
        if not self.saved_evidence_recovery_requested(project_id):
            self._bounded_reallocation(project_id)
        jobs = self.repository.jobs(project_id)
        evidence = self.repository.all_evidence(project_id)
        project = self.repository.project(project_id)
        if not project:
            return
        below_target = self.repository.depth_count(project_id) < int(project["requested_depth"])
        # A failed source is not insufficient evidence. Screened-depth research may
        # synthesize the saved eligible corpus once every source is terminal and no
        # paid outcome is uncertain; the corpus minimum and per-finding support
        # gates below still decide whether anything is published.
        saved_partial = (bool(self.repository.depth_contract(project_id))
                         and self._partial_source_synthesis_permitted(project_id, jobs))
        if self.repository.depth_contract(project_id) and any(job['status'] in {'FAILED','CANCELLED'} for job in jobs) and not saved_partial:
            self._set_project_status(project_id, 'FAILED')
            return
        has_primary = any(row["classification"] == "PRIMARY" for row in evidence)
        if below_target and not saved_partial and (
            (not has_primary and not self.repository.depth_contract(project_id)) or any(job["status"] in {"FAILED", "CANCELLED"} for job in jobs)
        ):
            self._set_project_status(project_id, "FAILED")
            return
        if any(job["status"] not in {"COMPLETED", "EXHAUSTED_PARTIAL", "FAILED", "CANCELLED"} for job in jobs):
            return
        self.repository.freeze_corpus(project_id)
        primary = self.repository.primary_corpus(project_id)
        if self.repository.depth_contract(project_id) and (
                len(primary) < 3 or len({(r['platform'],r['origin_unit_id']) for r in primary}) < 2
                or len({r['incident_group'] for r in primary}) < 2):
            self._set_project_status(project_id, "FAILED")
            with self.repository.database.transaction() as c:
                self.repository._append_ledger(c,project_id,None,'INSUFFICIENT_EVIDENCE',
                    {'reason':'Screening ended without the minimum independent eligible corpus.'})
            return
        sha = corpus_sha256(primary)
        synthesis = self.repository.ensure_synthesis(
            project_id, self.findings_provider.provider_name, self.findings_provider.model_name,
            self.findings_provider.operating_profile, sha, len(primary),
        )
        if synthesis["status"] == "COMPLETED":
            return
        run_id = str(synthesis["id"])
        if not self.repository.start_synthesis(run_id):
            return
        try:
            proposed = self.findings_provider.synthesize(
                company_name=str(project["company_name"]),
                sector_context=str(project["sector_context"]),
                topic=str(project["topic"]), target_market=str(project["target_market"]),
                evidence=primary,
            )
            # Two-level validation. A fabricated or foreign evidence reference raises
            # and rejects the whole synthesis; an individual candidate that fails
            # recurrence or eligibility is rejected alone. Every decision is recorded
            # before anything is published, so a rejected candidate is auditable
            # without ever becoming product content.
            assessment = assess_findings(proposed, primary)
            self.repository.record_synthesis_candidates(
                project_id, run_id, corpus_sha256=sha, assessment=assessment,
                prompt_version=_provider_version(self.findings_provider, "prompt"),
                schema_version=_provider_version(self.findings_provider, "schema"))
            self.repository.save_findings(project_id, run_id, assessment["accepted"])
            self._enrich_support(project_id)
        except SynthesisProviderError as exc:
            self.repository.stop_synthesis(
                project_id, run_id, error=f"{type(exc).__name__}: {exc}",
                retryable=exc.retryable, outcome_ambiguous=exc.outcome_ambiguous,
            )
        except Exception as exc:
            self.repository.stop_synthesis(
                project_id, run_id, error=f"{type(exc).__name__}: {exc}",
                retryable=False, outcome_ambiguous=True,
            )

    def _enrich_support(self, project_id: str) -> None:
        """New runs: check saved eligible records against accepted findings once, without collection.

        Findings stay saved whatever happens here. The project waits in SYNTHESIZING while the check
        runs (so downstream generation cannot collide with it) and always returns to its saved status.
        Proposed links stay PENDING until published; nothing here claims complete coverage.
        """
        runtime = getattr(self, "live_runtime", None)
        if runtime is None or not (runtime.config.get("support_check") or {}).get("enabled"):
            return
        from .database import utc_now
        final = self.repository.project(project_id)
        if not final or final["status"] not in {"COMPLETED", "COMPLETED_PARTIAL"} or not self.repository.findings(project_id):
            return
        final_status = str(final["status"])
        with self.repository.database.transaction() as c:
            c.execute("UPDATE research_projects SET status='SYNTHESIZING', updated_at=? WHERE id=?", (utc_now(), project_id))
            self.repository._append_ledger(c, project_id, None, "FINDING_SUPPORT_ENRICHMENT_STARTED", {"final_status": final_status})
        outcome = {"final_status": final_status}
        try:
            from .support_check import execute
            outcome.update(result=execute(runtime, self.repository, self, project_id), status="COMPLETED")
        except Exception as exc:
            outcome.update(status="FAILED", error=f"{type(exc).__name__}: {exc}"[:400],
                           note="Findings are preserved; support enrichment did not complete.")
        finally:
            with self.repository.database.transaction() as c:
                c.execute("UPDATE research_projects SET status=?, updated_at=? WHERE id=? AND status='SYNTHESIZING'",
                          (final_status, utc_now(), project_id))
                self.repository._append_ledger(c, project_id, None, "FINDING_SUPPORT_ENRICHMENT_FINISHED", outcome)

    SAVED_EVIDENCE_EVENT = "SAVED_EVIDENCE_SYNTHESIS_REQUESTED"
    UNCERTAIN_ATTEMPT_STATES = ("RESERVED", "DISPATCHED", "RECEIVED", "AMBIGUOUS")

    def saved_evidence_recovery_requested(self, project_id: str) -> bool:
        return any(row["event_type"] == self.SAVED_EVIDENCE_EVENT
                   for row in self.repository.ledger(project_id))

    def uncertain_paid_work(self, project_id: str) -> list[str]:
        """Reasons a paid outcome is still unknown. Fails closed on any read error."""
        reasons = []
        with self.repository.database.connect() as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) n FROM live_attempts WHERE project_id = ? AND status IN (%s) GROUP BY status"
                % ",".join("?" * len(self.UNCERTAIN_ATTEMPT_STATES)),
                (project_id, *self.UNCERTAIN_ATTEMPT_STATES)).fetchall()
        reasons += [f"{row['n']} attempt(s) {row['status']}" for row in rows]
        runtime = getattr(self, "live_runtime", None)
        if runtime is not None:
            from .prospective_execution import selected
            if selected(runtime.config):
                try:
                    ledger = runtime.counted(project_id).ledger
                    with ledger.tx() as c:
                        held = c.execute("SELECT COUNT(*) FROM shadow_attempts WHERE state IN ('RESERVED','DISPATCHED','AMBIGUOUS')").fetchone()[0]
                        counts = c.execute("SELECT COUNT(*) FROM counted_counts WHERE state NOT IN ('COUNTED','REJECTED')").fetchone()[0]
                except Exception as exc:
                    return reasons + [f"accounting unreadable: {type(exc).__name__}"]
                if held:
                    reasons.append(f"{held} held accounting attempt(s)")
                if counts:
                    reasons.append(f"{counts} unresolved COUNT request(s)")
        return reasons

    def _partial_source_synthesis_permitted(self, project_id: str, jobs) -> bool:
        failed = [job for job in jobs if job["status"] == "FAILED"]
        if not failed or any(job["status"] == "CANCELLED" for job in jobs):
            return False
        if any(job["status"] not in {"COMPLETED", "EXHAUSTED_PARTIAL", "FAILED"} for job in jobs):
            return False
        if self.repository.is_cancel_requested(project_id) or self.uncertain_paid_work(project_id):
            return False
        if not any(event["event_type"] == "PARTIAL_SOURCE_SYNTHESIS" for event in self.repository.ledger(project_id)):
            with self.repository.database.transaction() as c:
                self.repository._append_ledger(c, project_id, None, "PARTIAL_SOURCE_SYNTHESIS", {
                    "failed_sources": [{"platform": job["platform"], "job_id": job["id"],
                                        "actual_depth": int(job["actual_depth"]),
                                        "assigned_depth": int(job["assigned_depth"]),
                                        "error": str(job.get("terminal_error") or "")[:300]} for job in failed],
                    "note": "Source collection failure is recorded as-is. Synthesis uses only saved eligible "
                            "evidence; recurrence and citation gates are unchanged."})
        return True

    def _run_job(self, project_id: str, job: Mapping[str, object]) -> None:
        job_id, platform = str(job["id"]), str(job["platform"])
        adapter = self.adapters[platform]
        if self.repository.start_job(job_id) is False:
            return
        try:
            result = adapter.run(
                project_id=project_id, job_id=job_id, assigned_depth=int(job["assigned_depth"]),
                repository=self.repository,
                progress=lambda stage, checkpoint, elapsed: self.repository.update_job_progress(
                    job_id, stage_seq=stage, checkpoint=checkpoint, elapsed_seconds=elapsed,
                ),
            )
            if self.repository.is_cancel_requested(project_id):
                self.repository.complete_job(
                    job_id, status="CANCELLED", reason="user requested cancellation",
                )
            else:
                self.repository.complete_job(
                    job_id, status=result.status, reason=result.exhaustion_reason,
                    error=result.error, retryable=result.retryable,
                )
        except CollectionBudgetExhausted as exc:
            if self.repository.is_cancel_requested(project_id):
                self.repository.complete_job(job_id, status="CANCELLED", reason="user requested cancellation")
            else:
                self.repository.complete_job(job_id, status="EXHAUSTED_PARTIAL", reason=str(exc), retryable=False)
        except RetryableSourceError as exc:
            if self.repository.is_cancel_requested(project_id):
                self.repository.complete_job(
                    job_id, status="CANCELLED", reason="user requested cancellation",
                    error=str(exc),
                )
            else:
                self.repository.complete_job(
                    job_id, status="RESUMABLE", error=str(exc), retryable=True,
                )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            if self.repository.is_cancel_requested(project_id):
                self.repository.complete_job(
                    job_id, status="CANCELLED", reason="user requested cancellation",
                    error=error,
                )
            else:
                self.repository.complete_job(job_id, status="FAILED", error=error)

    def _bounded_reallocation(self, project_id: str) -> None:
        project = self.repository.project(project_id)
        if not project:
            return
        jobs = self.repository.jobs(project_id)
        total = sum(int(job["actual_depth"]) for job in jobs)
        deficit = max(0, int(project["requested_depth"]) - total)
        if not deficit:
            return
        donors = [job for job in jobs if job["status"] in {"EXHAUSTED_PARTIAL", "FAILED"} and int(job["assigned_depth"]) > int(job["actual_depth"])]
        targets = [
            job for job in jobs
            if bool(json.loads(str(job["config_snapshot_json"])).get(
                "supports_coordinator_topup", False
            ))
            and int(job["maximum_topup"]) > int(job["assigned_depth"]) - int(job["initial_assigned_depth"])
            and job["status"] in {"COMPLETED", "EXHAUSTED_PARTIAL"}
        ]
        if not donors or not targets:
            return
        donor = donors[0]
        target = next((job for job in targets if job["id"] != donor["id"]), None)
        if not target:
            return
        available = min(
            deficit,
            int(donor["assigned_depth"]) - int(donor["actual_depth"]),
            int(target["initial_assigned_depth"]) + int(target["maximum_topup"]) - int(target["assigned_depth"]),
        )
        if available <= 0:
            return
        self.repository.reallocate(
            project_id, from_job_id=str(donor["id"]), to_job_id=str(target["id"]),
            units=available, reason=f"{donor['platform']} exhausted below its assigned budget",
        )
        refreshed = self.repository.job(str(target["id"]))
        self._run_job(project_id, refreshed)

    def _set_project_status(self, project_id: str, status: str) -> None:
        from .database import utc_now
        with self.repository.database.transaction() as connection:
            connection.execute(
                "UPDATE research_projects SET status = ?, updated_at = ? WHERE id = ?",
                (status, utc_now(), project_id),
            )
