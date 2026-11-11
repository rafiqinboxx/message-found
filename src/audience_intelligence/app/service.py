from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Mapping

from .adapters import (
    FrozenXAdapter, FrozenXConfig, FrozenYouTubeConfig, FrozenYouTubeV3Adapter,
)
from .auth import hash_password, new_session_tokens, verify_password
from .coordinator import ResearchCoordinator
from .database import Database
from .domain import SourceAllocation
from .demo_outputs import DemoOutputWrite, DeterministicDemoOutputProvider
from .repository import Repository
from .synthesis import MockSolFindingsProvider


class ClarificationRequired(ValueError):
    pass


def _isolated_database_root(database_path: Path, required_root: str) -> Path | None:
    """Return the named isolation ancestor, independent of config storage depth."""
    required_parts = Path(required_root).parts
    for candidate in database_path.resolve().parents:
        if candidate.parts[-len(required_parts):] == required_parts:
            return candidate
    return None


class ResearchService:
    def __init__(
        self, database: Database, repository: Repository, coordinator: ResearchCoordinator,
        config: Mapping[str, Any], config_path: Path,
    ) -> None:
        self.database = database
        self.repository = repository
        self.coordinator = coordinator
        self.config = dict(config)
        self.config_path = config_path
        #: True only for a server started to VIEW saved research. Every route that
        #: could start work, spend money or mutate a project is refused.
        self.read_only = False
        demo_path = self.config.get("demo_preview", {}).get("outputs_fixture_path")
        self.demo_output_provider = (
            DeterministicDemoOutputProvider(config_path.parent.parent / str(demo_path))
            if demo_path else None
        )
        approved_path = self.config.get("demo_preview", {}).get("approved_demo_fixture_path")
        self.approved_demo_fixture = (
            json.loads((config_path.parent.parent / str(approved_path)).read_text(encoding="utf-8"))
            if approved_path else None
        )
        self.approved_demo_email = str(
            self.config.get("demo_preview", {}).get("approved_demo_email", "")
        ).strip().casefold()
        self.downstream_coordinator = None
        runtime = getattr(coordinator, "live_runtime", None)
        if runtime is not None:
            from .downstream import DownstreamCoordinator
            from .live_integration import GuardedSol

            class OwnedDownstreamTransport:
                def __init__(self, generation_id: str, stage: str) -> None:
                    self.generation_id, self.stage = generation_id, stage

                def request(self, request):
                    with runtime.ledger(str(request.items[0]["evidence_pack"]["project_id"])).owner():
                        return GuardedSol(runtime, str(request.items[0]["evidence_pack"]["project_id"]),
                                          f"downstream:{self.generation_id}").request(request)

            from .owner_policy import product
            from .website_messaging import check as website_check
            self.downstream_coordinator = DownstreamCoordinator(
                repository, lambda generation_id, stage: OwnedDownstreamTransport(generation_id, stage),
                website_checker=website_check if product(self.config) else None,
            )
            if not product(self.config):self.repository.recover_downstream_generations()

    @classmethod
    def from_config(cls, config_path: Path, database_path: Path, *, live_dependencies=None,
                    read_only: bool = False) -> "ResearchService":
        config_path = config_path.resolve()
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if config.get("mode") == "LIVE_VALIDATION":
            from .live_integration import LiveRuntime, LiveYouTubeAdapter, LiveXAdapter, SolFindingsProvider
            from .live_safety import SafetyError, validate_live_config
            from .live_safety import PHASE2C_DATABASE_ROOT, phase2c_authorized
            # `validate_live_config` vets a configuration that is about to EXECUTE:
            # authorization, arming, budget profile match. A read-only server executes
            # nothing — it composes refusing transports and blocks every mutating
            # route — so requiring it here was what forced a reader to arm a live run.
            # The database-isolation check below still applies in both modes.
            from .prospective_execution import selected, validate as validate_counted
            if selected(config):
                validate_counted(config)
                if config['prospective_execution']['enabled'] and not read_only:
                    if Path(config['prospective_execution']['run_authorization']['database_path']).resolve()!=database_path.resolve():
                        raise SafetyError('authorized isolated database mismatch')
                if not read_only and not config['prospective_execution']['enabled'] and (getattr(live_dependencies, 'counting_qa', False) is not True
                        or getattr(live_dependencies, 'offline_only', False) is not True):
                    raise SafetyError('prospective startup requires explicit offline QA transports')
            elif not read_only:
                validate_live_config(config)
            paid = phase2c_authorized(config)
            if read_only:
                # Serving saved research reads nothing live, so it must not require
                # the paid authorization. Composing transports that refuse everything
                # makes that structural rather than a promise.
                from .phase2c_transports import ReadOnlyTransports
                live_dependencies = ReadOnlyTransports()
            if live_dependencies is None and selected(config) and not read_only:
                from .counted_transports import CountedProviderTransports
                live_dependencies=CountedProviderTransports.real_from_environment(config,config_path.parent.parent / '.env')
            if live_dependencies is None:
                if not paid:
                    raise SafetyError("live validation requires explicit offline transport injection")
                # Real transports are constructed only under the exact Phase 2C
                # authorization together with the explicit live-execution switch.
                from .phase2c_transports import Phase2CTransports
                live_dependencies = Phase2CTransports.real_from_environment(
                    config, config_path.parent.parent / ".env")
            live_dependencies.validate()
            root = PHASE2C_DATABASE_ROOT if (paid or read_only or (selected(config) and config["prospective_execution"]["enabled"])) else "var/live_validation/phase2a_20260906"
            isolation = _isolated_database_root(database_path, root)
            if isolation is None:
                raise SafetyError(
                    "Phase 2C requires an isolated database" if paid
                    else "Phase 2A requires an isolated database") from None
            isolation.mkdir(parents=True, exist_ok=True)
            database = Database(database_path.resolve())
            database.migrate()
            repository = Repository(database)
            runtime = LiveRuntime(repository, config, live_dependencies, isolation / "runs",
                                  read_only=read_only)
            coordinator = ResearchCoordinator(repository,
                {"YOUTUBE": LiveYouTubeAdapter(runtime), "X": LiveXAdapter(runtime)}, SolFindingsProvider(runtime))
            coordinator.live_runtime = runtime
            result = cls(database, repository, coordinator, config, config_path)
            result.live_runtime = runtime
            result.read_only = read_only
            return result
        if config.get("mode") != "FROZEN_STAGE1_ONLY":
            raise ValueError("walking skeleton can only start in FROZEN_STAGE1_ONLY mode")
        root = config_path.parent.parent
        youtube = config["youtube"]
        x_config = config["x"]
        adapters = {
            "YOUTUBE": FrozenYouTubeV3Adapter(FrozenYouTubeConfig(
                comments_path=root / youtube["comments_path"],
                source_metadata_path=root / youtube["source_metadata_path"],
                phase_a_cap=int(youtube["phase_a_cap"]), batch_size=int(youtube["batch_size"]),
                simulated_batch_seconds=float(youtube.get("simulated_batch_seconds", 0.0)),
            )),
            "X": FrozenXAdapter(FrozenXConfig(
                raw_posts_path=root / x_config["raw_posts_path"],
                classified_path=root / x_config["classified_path"],
                max_per_conversation=int(x_config["max_per_conversation"]),
                batch_size=int(x_config["batch_size"]),
                simulated_batch_seconds=float(x_config.get("simulated_batch_seconds", 0.0)),
            )),
        }
        database = Database(database_path)
        database.migrate()
        repository = Repository(database)
        approved_path = config.get("demo_preview", {}).get("approved_demo_fixture_path")
        approved_fixture = (
            json.loads((root / str(approved_path)).read_text(encoding="utf-8"))
            if approved_path else None
        )
        coordinator = ResearchCoordinator(
            repository, adapters, MockSolFindingsProvider(),
            approved_demo_fixture=approved_fixture,
            approved_demo_stage_durations_seconds={
                int(stage): float(seconds)
                for stage, seconds in config.get("demo_preview", {}).get(
                    "approved_demo_stage_durations_seconds",
                    {"1": 3.5, "2": 3.5, "3": 11.0, "4": 6.5, "5": 6.0, "6": 5.5},
                ).items()
            },
        )
        return cls(database, repository, coordinator, config, config_path)

    def initialize_admin(self, email: str, display_name: str, password: str, workspace_name: str) -> str:
        if self.repository.user_by_email(email):
            raise ValueError("an account with that email already exists")
        governance = self.config["governance"]
        return self.repository.create_admin(
            email, display_name, hash_password(password), workspace_name=workspace_name,
            per_user_limit=int(governance["per_user_active_run_limit"]),
            global_limit=int(governance["global_active_run_limit"]),
            cost_ceiling_usd=float(governance["per_run_cost_ceiling_usd"]),
        )

    def reset_admin_password(self, email: str, password: str) -> None:
        user = self.repository.user_by_email(email)
        if not user or user.get("role") != "ADMIN":
            raise ValueError("active admin account not found")
        self.repository.reset_admin_password(email, hash_password(password))

    def authenticate(self, email: str, password: str) -> tuple[str, str] | None:
        user = self.repository.user_by_email(email)
        if not user or not verify_password(password, str(user["password_hash"])):
            return None
        if (
            self.approved_demo_fixture
            and self.approved_demo_email
            and str(user["email"]).casefold() == self.approved_demo_email
        ):
            self.repository.ensure_approved_demo_project(user, self.approved_demo_fixture)
        tokens = new_session_tokens()
        self.repository.create_session(str(user["id"]), tokens)
        return tokens.session_token, tokens.csrf_token

    def create_research(
        self, user: Mapping[str, Any], *, company_name: str, topic: str,
        target_market: str, depth: int,
        start: bool = True, approved_demo: bool = False, submission_id: str | None = None,
        company_website: str = "",
    ) -> str:
        if self.config.get("mode") == "LIVE_VALIDATION":
            return self._create_live(user, company_name, topic, target_market, depth, start, approved_demo, submission_id,
                                     company_website)
        company_name = company_name.strip()
        if not company_name:
            raise ValueError("company is required")
        fixture = self.config.get("fixture_identity", {})
        sector_context = str(fixture.get("sector_context", "")).strip()
        interpretation = self.interpret_topic(
            company_name, sector_context, topic, target_market,
        )
        self._validate_fixture_identity(company_name, topic, target_market, depth)
        if approved_demo:
            approved_depths = {1000, 2000, 3000}
            if depth not in approved_depths or not self.approved_demo_fixture:
                raise ValueError(
                    "The approved deterministic demonstration is available at Depth 1,000, 2,000 or 3,000."
                )
            interpretation = {
                **interpretation,
                "mode": "approved deterministic product demonstration",
                "fixture_version": self.approved_demo_fixture["fixture_version"],
            }
        allocation_map = self.config["supported_depth_allocations"].get(str(depth))
        if not allocation_map:
            supported = ", ".join(sorted(self.config["supported_depth_allocations"], key=int))
            raise ValueError(f"Stage 1 fixture mode supports Depth: {supported}")
        maximum_cost = float(self.config["governance"]["per_run_cost_ceiling_usd"])
        self.repository.enforce_governance(user, maximum_cost)
        allocations: list[SourceAllocation] = []
        research_context = {
            "company_name": company_name,
            "sector_context": sector_context,
            "topic": topic.strip(),
            "region": target_market.strip(),
            "semantic_rule": (
                "Company supplies sector and business context; evidence eligibility depends on "
                "the interpreted topic and region, never brand-name mention."
            ),
        }
        for platform in ("YOUTUBE", "X"):
            source_key = "youtube" if platform == "YOUTUBE" else "x"
            source = self.config[source_key]
            allocations.append(SourceAllocation(
                platform=platform, assigned_depth=int(allocation_map[platform]),
                reason="Active in the approved Stage 1 frozen multi-source replay",
                maximum_topup=int(self.config["source_topup_limits"][platform]),
                config_snapshot={
                    **source["config_snapshot"], "research_context": research_context,
                },
                model_snapshot={
                    **source["model_snapshot"], "research_context": research_context,
                },
                spend_snapshot=source["spend_snapshot"],
            ))
        project_id, _ = self.repository.create_project_with_plan(
            user=user, company_name=company_name, sector_context=sector_context,
            topic=topic, target_market=target_market, depth=depth,
            interpretation=interpretation, allocations=allocations,
            allocator_label=str(self.config["allocator_label"]),
            execution_mode="DEMO" if approved_demo else "FROZEN",
        )
        if start:
            self.coordinator.start(project_id)
        return project_id

    def _create_live(self, user, company, topic, market, depth, start, approved_demo, submission_id, company_website=""):
        from .live_safety import LIVE, MODEL, PROFILE, SafetyError
        # The configured allocation is the authority for depth: Phase 2A/2B compose
        # only depth 1,000, while the Phase 2C authorization additionally composes
        # the approved cheap combined smoke depth (founder decision D5).
        supported_depth = sum(self.config["allocation"].values())
        # The approved research context is declared in the armed run profile rather
        # than hard-coded, so a live run is auditable from the configuration and the
        # topic is not pinned to the one Phase 2A happened to start with. This is
        # STRICTER than the old check, not looser: company, topic and market must all
        # match the armed profile exactly, where before only topic and market were
        # checked and company was merely non-empty. Market stays a declared value
        # because the admission gate implements one market's language.
        active = str(self.config.get("active_run") or "")
        approved = dict(self.config.get("research_context")
                        or (self.config.get("runs", {}).get(active, {}) or {}).get("research_context")
                        or {})
        from .founder_journey import enabled as founder_mode, clean_inputs, claim, bind
        founder_inputs = None
        if founder_mode(self.config):
            from .owner_policy import product
            founder_inputs=clean_inputs(user,company,topic,market,depth,product=product(self.config),website=company_website)
            self.interpret_topic(founder_inputs['company_name'],founder_inputs['sector_context'],founder_inputs['topic'],founder_inputs['target_market'])
            from audience_intelligence.qualification import preflight
            preflight(self.config,depth)
            prior=claim(self,user,founder_inputs,submission_id)
            if prior:return prior
            company,topic,market=(founder_inputs[k] for k in ('company_name','topic','target_market'))
            approved=dict(topic=topic,market=market,sector_context=founder_inputs['sector_context'])
        expected_topic = str(approved.get("topic", "financial freedom")).strip().casefold()
        expected_market = str(approved.get("market", "india")).strip().casefold()
        # `approved_demo` still vetoes here, and must: it is how a caller says "this
        # is a demonstration request", and a demonstration request may never activate
        # a live run. The Depth-1,000 form previously tripped this only because the
        # WEB layer set the flag from depth alone; it now suppresses it in
        # live-validation mode, where no demo branch exists to route to.
        if (approved_demo or depth != supported_depth or not company.strip()
                or topic.strip().casefold() != expected_topic
                or market.strip().casefold() != expected_market):
            raise SafetyError(
                f"live validation permits only the armed research context "
                f"({approved.get('topic', 'Financial Freedom')} / "
                f"{approved.get('market', 'India')}) at depth {supported_depth}")
        from audience_intelligence.qualification import preflight
        preflight(self.config, depth)
        self.repository.enforce_governance(user, 0.0)
        runtime = self.live_runtime
        identity = runtime.identity
        # BOUNDED COORDINATOR REDISTRIBUTION (architecture change, 2026-09-09).
        # Live jobs previously carried supports_coordinator_topup=False and
        # maximum_topup=0, so `_bounded_reallocation` no-opped and an
        # under-delivering source's allocation was simply lost — X reported
        # EXHAUSTED_PARTIAL at 27 of 50 in runs 1 and 3 while YouTube stayed at its
        # own ceiling. The mechanism in coordinator.py is unchanged; it is only
        # switched on for live jobs. Each source may absorb at most what the other
        # sources gave up, so redistribution can never inflate the project beyond its
        # requested depth and no source can claim headroom that was never allocated.
        from audience_intelligence.depth import allocation as depth_allocation
        allocation = depth_allocation(self.config, depth)
        declared = dict(self.config.get("source_topup_limits") or {})
        topups = {platform: int(declared.get(platform,
                    sum(v for k, v in allocation.items() if k != platform)))
                  for platform in allocation}
        allocations = [SourceAllocation(platform=k, assigned_depth=v, reason="Explicit live-validation source",
            maximum_topup=topups[k],
            config_snapshot={"execution_mode":LIVE,"identity":identity,"supports_coordinator_topup":True},
            model_snapshot={"provider":"openai","model":MODEL,"profile":PROFILE},
            spend_snapshot={"execution_mode":LIVE,"limits":self.config["limits"]})
            for k,v in allocation.items()]
        pid,_ = self.repository.create_project_with_plan(user=user,company_name=company,
            sector_context=str(approved.get("sector_context","Financial services")),
            topic=topic,target_market=market,depth=depth,
            interpretation={"execution_mode":LIVE,"status":"PENDING_SHARED_SOL_INTERPRETATION"},
            allocations=allocations,allocator_label="Explicit configurable live-validation allocation",
            execution_mode=LIVE,company_website=str((founder_inputs or {}).get('company_website','')))
        if founder_inputs is not None:bind(self,pid,submission_id)
        runtime.register(pid)
        if start:
            self.coordinator.start(pid)
        return pid

    def _validate_fixture_identity(
        self, company_name: str, topic: str, target_market: str, depth: int,
    ) -> None:
        fixture = self.config.get("fixture_identity", {})
        supported_company = str(fixture.get("company_name", "")).strip()
        supported_topic = str(fixture.get("topic", "")).strip()
        supported_market = str(fixture.get("target_market", "")).strip()
        supported_depths = {int(value) for value in fixture.get("supported_depths", [])}
        if (
            company_name.strip().casefold() != supported_company.casefold()
            or topic.strip().casefold() != supported_topic.casefold()
            or target_market.strip().casefold() != supported_market.casefold()
            or depth not in supported_depths
        ):
            depth_text = ", ".join(str(value) for value in sorted(supported_depths))
            raise ValueError(
                "This preview currently contains saved evidence only for "
                f"{supported_company} / {supported_topic} / {supported_market} "
                f"at Research Depth {depth_text}. Other inputs require live integration."
            )

    @staticmethod
    def interpret_topic(
        company_name: str, sector_context: str, topic: str, target_market: str,
    ) -> Mapping[str, Any]:
        clean_company = company_name.strip()
        clean_sector = sector_context.strip()
        clean_topic, clean_market = topic.strip(), target_market.strip()
        if not clean_company:
            raise ValueError("company is required")
        if not clean_sector:
            raise ValueError("sector context is required")
        if len(clean_topic) < 2 or len(clean_market) < 2:
            raise ValueError("topic and region are required")
        ambiguous = {"claims", "freedom", "education", "ownership"}
        if clean_topic.casefold() in ambiguous:
            raise ClarificationRequired(
                f"What kind of {clean_topic} do you want to understand in {clean_market}?"
            )
        return {
            "status": "PROCEED",
            "company_name": clean_company,
            "sector_context": clean_sector,
            "interpreted_topic": clean_topic,
            "target_market": clean_market,
            "region": clean_market,
            "mode": "deterministic Stage 1 interpretation fixture",
            "semantic_contract": "meaning and context, not exact keyword matching",
            "company_semantic_rule": (
                "Company supplies sector and business context. Topic defines the audience "
                "experience; Region defines the market. Brand mention is neither required "
                "nor sufficient for evidence eligibility."
            ),
        }

    def project_detail(self, project_id: str, user: Mapping[str, Any]) -> Mapping[str, Any] | None:
        project = self.repository.project(project_id, str(user["workspace_id"]))
        if not project:
            return None
        findings = self.repository.findings(project_id)
        outputs = self.repository.demo_outputs(project_id, str(user["workspace_id"]))
        downstream_outputs = self.repository.downstream_generations(project_id, str(user["workspace_id"]))
        if project.get("execution_mode") == "LIVE_VALIDATION":
            evidence = self.repository.all_evidence_with_sources(project_id)
            interpretation = json.loads(project["interpretation_json"])
            unsafe = (
                "fixture_version" in interpretation or any(outputs.values())
                or any(row["model_version"] != "gpt-5.6-sol" or not row["config_version"].startswith("live:")
                       or "example.invalid" in row["source_url"] for row in evidence)
            )
            if unsafe:
                with self.database.transaction() as connection:
                    connection.execute("UPDATE research_projects SET status='FAILED' WHERE id=?", (project_id,))
                return {**project,"status":"FAILED","findings":[],"evidence":[],"outputs":{},
                        "jobs":self.repository.jobs(project_id),"synthesis":None,"ledger":[],
                        "safety_error":"Live provenance violation: content withheld."}
            for finding in findings:
                rows = finding.get("evidence", [])
                finding["support_statistics"] = {
                    "evidence_count":len({r["evidence_id"] for r in rows}),
                    "origin_count":len({(r["platform"],r["origin_unit_id"]) for r in rows}),
                    "incident_count":len({r["incident_group"] for r in rows}),
                    "by_platform":{platform:sum(r["platform"]==platform for r in rows) for platform in ("YOUTUBE","X")},
                }
        ledger = self.repository.ledger(project_id)
        with self.database.connect() as connection:
            tables={row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('founder_submission','owner_submissions')")}
            grant_consumed = bool(
                ('founder_submission' in tables and connection.execute(
                    'SELECT 1 FROM founder_submission WHERE project_id=?',(project_id,)).fetchone())
                or ('owner_submissions' in tables and connection.execute(
                    'SELECT 1 FROM owner_submissions WHERE project_id=?',(project_id,)).fetchone())
            )
        recovery_ready=project['status']=='RESUMABLE' and any(
            row['event_type']=='OPERATIONAL_FAILURE'
            and json.loads(row['payload_json']).get('recovery_ready') is True for row in ledger)
        with self.database.connect() as connection:
            screened_rows = [dict(row) for row in connection.execute(
                "SELECT s.* FROM screened_experiences s JOIN live_attempts a ON a.id=s.attempt_id "
                "AND a.project_id=s.project_id AND a.status='SUCCEEDED_RECONCILED' WHERE s.project_id=?",
                (project_id,))]
        return {
            **project,
            "company_understanding": self.repository.company_understanding(project_id),
            # The stored row carries its own identity: the evidence_id column is authoritative, so a row whose saved
            # JSON lacks it can never break the Evidence tab or an export (2026-09-16).
            "screened_evidence": [{**json.loads(row['row_json']), "evidence_id": row['evidence_id'],
                                    "platform": row['platform'], "qualified": bool(row['qualified']),
                                    "qualification": json.loads(row['dimensions_json'])} for row in screened_rows],
            "grant_consumed": grant_consumed,
            "recovery_ready": recovery_ready,
            "qualification_measures": self.repository.qualification_measures(project_id),
            "depth_contract": self.repository.depth_contract(project_id),
            #: The stages the user watches, read back from the append-only ledger.
            #: `current_stage` stays exactly as it was — resume still depends on it.
            #: The set is carried as well as the maximum so a stage that never
            #: happened is never rendered as complete.
            "execution_stages": self.repository.execution_stages(project_id),
            "jobs": self.repository.jobs(project_id),
            "findings": findings,
            "evidence": self.repository.all_evidence_with_sources(project_id),
            "outputs": outputs,
            "downstream_outputs": downstream_outputs,
            "synthesis": self.repository.latest_synthesis(project_id),
            "ledger": ledger,
        }

    def delete_projects(self, project_ids: list[str], user: Mapping[str, Any]) -> int:
        return self.repository.soft_delete_projects(str(user["workspace_id"]), project_ids)

    def generate_demo_output(
        self, project_id: str, user: Mapping[str, Any], output_type: str,
        submission: Mapping[str, Any] | None = None,
    ) -> None:
        """Persist one explicitly requested saved-data output; never call a live provider."""
        allowed = {"LANGUAGE_GAP", "HOOK", "MARKETING_BRIEF"}
        if output_type not in allowed:
            raise ValueError("unsupported output type")
        project = self.repository.project(project_id, str(user["workspace_id"]))
        if not project:
            raise KeyError(project_id)
        findings = self.repository.findings(project_id)
        if not findings:
            raise ValueError("research findings must be complete before generating an output")
        if project.get("execution_mode") == "LIVE_VALIDATION":
            if self.downstream_coordinator is None or submission is None:
                raise RuntimeError("live downstream generation is unavailable")
            from .founder_journey import enabled as founder_mode, verify
            from .owner_policy import product
            if founder_mode(self.config):verify(self.live_runtime,project_id)
            if founder_mode(self.config) and not product(self.config):
                from .downstream import validate_inputs
                clean=validate_inputs(output_type,submission)
                clean.pop('previous_hooks',None)
                prior=self.repository.latest_downstream_generation(project_id,output_type)
                if prior:
                    prior_inputs={k:v for k,v in prior['inputs'].items() if k!='previous_hooks'}
                    if clean==prior_inputs:return prior
                    raise ValueError('This founder test permits one submission of each downstream output; the allowance is already consumed')
                with self.database.transaction() as c:
                    c.execute('CREATE TABLE IF NOT EXISTS founder_output_claims (project_id TEXT NOT NULL,output_type TEXT NOT NULL,input_hash TEXT NOT NULL,PRIMARY KEY(project_id,output_type))')
                    if c.execute('SELECT 1 FROM founder_output_claims WHERE project_id=? AND output_type=?',(project_id,output_type)).fetchone():
                        raise ValueError('Downstream submission is already preparing or has an unresolved outcome')
                    from .accounting_shadow import digest
                    c.execute('INSERT INTO founder_output_claims VALUES (?,?,?)',(project_id,output_type,digest(clean)))
            raw_submission = dict(submission)
            version = raw_submission.pop("generation_version", None)
            return self.downstream_coordinator.start(
                project, findings, output_type, raw_submission,
                expected_version=int(version) if version not in (None, "") else None,
            )
        existing = self.repository.demo_outputs(project_id, str(user["workspace_id"]))
        if output_type == "LANGUAGE_GAP" and submission is not None:
            self._save_approved_gap_version(project, findings, existing, submission)
            return
        if output_type == "HOOK" and submission is not None:
            self._save_approved_hook_version(project, findings, existing, submission)
            return
        if existing[output_type]:
            return
        if not self.demo_output_provider:
            raise RuntimeError("no saved-data output provider is configured")
        generated = [
            item for item in self.demo_output_provider.generate(project=project, findings=findings)
            if item.output_type == output_type
        ]
        if not generated:
            raise RuntimeError("the saved-data fixture has no output for this section")
        self.repository.save_demo_outputs(
            project_id, generated,
            provider=self.demo_output_provider.provider_name,
            model=self.demo_output_provider.model_name,
            fixture_version=self.demo_output_provider.fixture_version,
        )

    def wait_downstream(self, generation_id: str, timeout: float | None = None) -> None:
        if self.downstream_coordinator:
            self.downstream_coordinator.wait(generation_id, timeout)

    def _save_approved_gap_version(
        self, project: Mapping[str, Any], findings: list[Mapping[str, Any]],
        existing: Mapping[str, list[Mapping[str, Any]]], submission: Mapping[str, Any],
    ) -> None:
        """Persist exactly the non-empty brand messages submitted in the demo UI."""
        if not self.approved_demo_fixture:
            raise RuntimeError("the approved messaging fixture is unavailable")
        messages: list[dict[str, str]] = []
        for value in submission.get("messages", []):
            text = str(value.get("text", "")).strip()
            where = str(value.get("where", "")).strip()
            if not text:
                continue
            if len(text) > 100:
                raise ValueError("each brand message must be 100 characters or fewer")
            messages.append({"text": text, "where": where})
        if not messages:
            raise ValueError("add at least one brand message")
        analyses = list(self.approved_demo_fixture.get("gap_analysis", []))
        if not analyses:
            raise RuntimeError("the approved fixture has no messaging-gap analysis")
        linked = list(findings[: max(1, min(len(findings), len(messages)))])
        evidence_ids = [
            str(row["evidence_id"])
            for finding in linked for row in finding.get("evidence", [])[:2]
        ]
        prior_ordinals = [int(row["ordinal"]) for row in existing.get("LANGUAGE_GAP", [])]
        ordinal = max(prior_ordinals, default=0) + 1
        prior_custom = sum(
            bool(row.get("content", {}).get("messages"))
            for row in existing.get("LANGUAGE_GAP", [])
        )
        has_legacy_version = any(
            not row.get("content", {}).get("messages")
            for row in existing.get("LANGUAGE_GAP", [])
        )
        display_version = prior_custom + (2 if has_legacy_version else 1)
        content = {
            "fixture_version": self.approved_demo_fixture["fixture_version"],
            "version": display_version,
            "messages": messages,
            "website": str(submission.get("website", "")).strip(),
            "response": str(submission.get("response", "")).strip(),
            "analyses": [analyses[index % len(analyses)] for index in range(len(messages))],
        }
        self.repository.save_demo_outputs(
            str(project["id"]),
            [DemoOutputWrite(
                output_type="LANGUAGE_GAP", ordinal=ordinal, content=content,
                finding_ids=[str(item["id"]) for item in linked],
                evidence_ids=list(dict.fromkeys(evidence_ids)),
            )],
            provider="fixture", model="approved-canonical-fixture",
            fixture_version=str(self.approved_demo_fixture["fixture_version"]),
        )

    def _save_approved_hook_version(
        self, project: Mapping[str, Any], findings: list[Mapping[str, Any]],
        existing: Mapping[str, list[Mapping[str, Any]]], submission: Mapping[str, Any],
    ) -> None:
        """Persist one deterministic hook set grounded only in the submitted finding."""
        if not self.approved_demo_fixture:
            raise RuntimeError("the approved hooks fixture is unavailable")
        try:
            source_ordinal = int(str(submission.get("source", "")))
            count = int(str(submission.get("count", "")))
        except ValueError as exc:
            raise ValueError("choose a valid source finding and hook count") from exc
        if count not in {5, 10}:
            raise ValueError("hook count must be 5 or 10")
        selected = next(
            (item for item in findings if int(item["ordinal"]) == source_ordinal), None,
        )
        if not selected:
            raise ValueError("selected source finding does not belong to this project")

        source_key = f"{source_ordinal:02d}"
        fixture_sets = self.approved_demo_fixture.get("hook_sets", {})
        candidates = list(fixture_sets.get(source_key, []))
        if len(candidates) < count:
            base = next(
                (
                    item for item in self.approved_demo_fixture.get("hooks", [])
                    if item.get("src") == f"Finding {source_key}"
                ),
                None,
            )
            if not base:
                raise RuntimeError("the approved fixture has no hook for the selected finding")
            title = str(selected["title"]).rstrip(".")
            summary = str(selected.get("summary", "")).rstrip(".")
            tension = str(selected.get("tension", summary)).rstrip(".")
            fallback = [
                {"t": str(base["t"]), "why": str(base["why"])},
                {"t": f"{title}: the part most financial advice skips.", "why": summary},
                {"t": f"What changes when we start with this truth: {title.lower()}?", "why": tension},
                {"t": f"Before the next financial plan, name what is really happening: {title.lower()}.", "why": summary},
                {"t": f"The real financial freedom problem may be this: {title.lower()}.", "why": tension},
                {"t": f"A plan built for real life starts here: {title.lower()}.", "why": summary},
                {"t": f"Stop asking for more discipline. Start with this: {title.lower()}.", "why": tension},
                {"t": f"If {title.lower()}, the message has to change.", "why": summary},
                {"t": f"The audience already told us where to begin: {title.lower()}.", "why": tension},
                {"t": f"Make room for the reality behind this finding: {title.lower()}.", "why": summary},
            ]
            candidates = fallback
        hooks = [
            {
                "n": f"Hook {index:02d}", "t": str(item["t"]),
                "why": str(item["why"]), "src": f"Finding {source_key}",
            }
            for index, item in enumerate(candidates[:count], 1)
        ]
        prior = list(existing.get("HOOK", []))
        prior_ordinals = [int(row["ordinal"]) for row in prior]
        ordinal = max(prior_ordinals, default=0) + 1
        prior_custom = sum(bool(row.get("content", {}).get("hooks")) for row in prior)
        has_legacy_version = any(not row.get("content", {}).get("hooks") for row in prior)
        version = prior_custom + (2 if has_legacy_version else 1)
        evidence_ids = [str(row["evidence_id"]) for row in selected.get("evidence", [])]
        credits = 6 if count == 5 else 12
        content = {
            "fixture_version": self.approved_demo_fixture["fixture_version"],
            "version": version,
            "source_finding_id": str(selected["id"]),
            "source_finding_ordinal": source_ordinal,
            "source_finding_title": str(selected["title"]).rstrip("."),
            "count": count,
            "credits": credits,
            "include": str(submission.get("include", "")).strip(),
            "avoid": str(submission.get("avoid", "")).strip(),
            "hooks": hooks,
        }
        self.repository.save_demo_outputs(
            str(project["id"]),
            [DemoOutputWrite(
                output_type="HOOK", ordinal=ordinal, content=content,
                finding_ids=[str(selected["id"])], evidence_ids=evidence_ids,
            )],
            provider="fixture", model="approved-canonical-fixture",
            fixture_version=str(self.approved_demo_fixture["fixture_version"]),
        )

    def resume(self, project_id: str, user: Mapping[str, Any]) -> None:
        project = self.repository.project(project_id, str(user["workspace_id"]))
        if not project:
            raise KeyError(project_id)
        if project["status"] not in {"RESUMABLE", "RUNNING", "QUEUED"}:
            return
        jobs = self.repository.jobs(project_id)
        if any(job["status"] == "RESUMABLE" for job in jobs):
            with self.database.transaction() as connection:
                connection.execute(
                    "UPDATE source_jobs SET status = 'QUEUED', retryable = 0, terminal_error = '' "
                    "WHERE project_id = ? AND status = 'RESUMABLE'", (project_id,),
                )
                connection.execute(
                    "UPDATE research_projects SET status = 'QUEUED' WHERE id = ?", (project_id,),
                )
        else:
            synthesis = self.repository.latest_synthesis(project_id)
            if synthesis and synthesis["status"] == "RESUMABLE":
                self.repository.queue_synthesis_retry(str(synthesis["id"]))
            else:
                events=self.repository.ledger(project_id)
                failure=next((json.loads(row['payload_json']) for row in reversed(events)
                    if row['event_type']=='OPERATIONAL_FAILURE'),None)
                if not failure or failure.get('recovery_kind') not in {'DEFINITIVE_COUNT_REQUEST_REJECTION','COMPANY_USAGE_REPLAY'}:
                    return
                with self.live_runtime.ledger(project_id).owner():
                    engine=self.live_runtime.counted(project_id)
                    recovery=(engine.company_replay_available() if failure['recovery_kind']=='COMPANY_USAGE_REPLAY' else engine.reconcile_definitive_count_rejection())
                from .database import utc_now
                with self.database.transaction() as connection:
                    connection.execute("UPDATE research_projects SET status='QUEUED',updated_at=? WHERE id=?",
                                       (utc_now(),project_id))
                    self.repository._append_ledger(connection,project_id,None,
                        'OPERATIONAL_RECOVERY_REQUESTED',recovery)
        self.coordinator.start(project_id)

    def saved_evidence_preflight(self, project_id: str, user: Mapping[str, Any]) -> dict[str, Any]:
        """Read-only check for finishing a failed run from its saved eligible corpus.

        Never collects, reallocates, resends or resets accounting. Returns the facts the
        owner should see before deciding; ``ready`` is False with ``blockers`` otherwise.
        """
        project = self.repository.project(project_id, str(user["workspace_id"]))
        if not project:
            raise KeyError(project_id)
        jobs = self.repository.jobs(project_id)
        primary = self.repository.primary_corpus(project_id)
        blockers = []
        if project.get("execution_mode") != "LIVE_VALIDATION":
            blockers.append("not a live research project")
        if project["status"] != "FAILED":
            blockers.append(f"project status is {project['status']}, not FAILED")
        if not self.repository.depth_contract(project_id):
            blockers.append("no screened-depth contract")
        if self.repository.latest_synthesis(project_id):
            blockers.append("a synthesis run already exists; it is never resent")
        if self.repository.is_cancel_requested(project_id):
            blockers.append("cancellation was requested")
        if any(job["status"] not in {"COMPLETED", "EXHAUSTED_PARTIAL", "FAILED"} for job in jobs):
            blockers.append("a source is not terminal or was cancelled")
        if any(e["event_type"] == "INSUFFICIENT_EVIDENCE" for e in self.repository.ledger(project_id)):
            blockers.append("a prior insufficient-evidence decision exists")
        if (len(primary) < 3 or len({(r["platform"], r["origin_unit_id"]) for r in primary}) < 2
                or len({r["incident_group"] for r in primary}) < 2):
            blockers.append("saved eligible corpus is below the synthesis minimum")
        blockers += self.coordinator.uncertain_paid_work(project_id)
        runtime = getattr(self, "live_runtime", None)
        remaining = None
        if runtime is not None:
            info = runtime.run_info(project_id)
            margin = (int(self.config["limits"].get("sol_request_timeout", 300))
                      + int(self.config.get("prospective_execution", {}).get("count_timeout", 45)) + 60)
            remaining = round(float(info["deadline"]) - runtime.clock())
            if remaining <= margin:
                blockers.append(f"research deadline too close or passed ({remaining}s remaining, {margin}s needed)")
        with self.database.connect() as c:
            screened = c.execute("SELECT COUNT(*) FROM screened_experiences WHERE project_id=?", (project_id,)).fetchone()[0]
        return {"project_id": project_id, "ready": not blockers, "blockers": blockers,
                "screened": screened, "eligible_records": len(primary),
                "platforms": dict(Counter(r["platform"] for r in primary)),
                "jobs": [{"platform": j["platform"], "status": j["status"], "actual_depth": int(j["actual_depth"]),
                          "error": str(j.get("terminal_error") or j.get("exhaustion_reason") or "")[:200]} for j in jobs],
                "research_deadline_seconds_remaining": remaining}

    def finish_saved_evidence(self, project_id: str, user: Mapping[str, Any]) -> dict[str, Any]:
        """Explicit owner action: synthesize the saved eligible corpus of a failed run."""
        if user.get("role") != "ADMIN":
            raise ValueError("Owner access is required")
        check = self.saved_evidence_preflight(project_id, user)
        if not check["ready"]:
            raise ValueError("Saved-evidence synthesis is not available: " + "; ".join(check["blockers"]))
        from .database import utc_now
        with self.database.transaction() as connection:
            # Atomic claim: a repeated click or second process finds the status changed.
            claimed = connection.execute(
                "UPDATE research_projects SET status='QUEUED', updated_at=? WHERE id=? AND status='FAILED'",
                (utc_now(), project_id)).rowcount
            if claimed != 1:
                raise ValueError("Saved-evidence synthesis was already requested")
            self.repository._append_ledger(connection, project_id, None,
                self.coordinator.SAVED_EVIDENCE_EVENT,
                {**{k: check[k] for k in ("screened", "eligible_records", "platforms", "jobs")},
                 "requested_by": user["id"], "previous_status": "FAILED",
                 "no_collection": True, "no_resume": True, "accounting_reset": False})
        self.coordinator.start(project_id)
        return check

    def cancel(self, project_id: str, user: Mapping[str, Any]) -> None:
        if not self.repository.project(project_id, str(user["workspace_id"])):
            raise KeyError(project_id)
        self.repository.cancel_project(project_id)
