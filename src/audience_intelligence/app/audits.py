from __future__ import annotations

import csv
from collections import Counter
import json
from pathlib import Path
import tempfile
from typing import Any, Mapping

from audience_intelligence.x_diagnostic.incidents import incident_fingerprint
from audience_intelligence.x_diagnostic.market import assess_india_market
from audience_intelligence.x_diagnostic.models import XPost

from .service import ResearchService
from .synthesis import MockSolFindingsProvider


def audit_frozen_x_primary(path: Path) -> Mapping[str, Any]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = [dict(row) for row in csv.DictReader(handle)]
    eligible: list[dict[str, str]] = []
    rejected: list[dict[str, str]] = []
    for row in rows:
        contexts = json.loads(row.get("context_json", "[]") or "[]")
        context_texts = [
            str(item.get("text", "")) for item in contexts
            if isinstance(item, dict) and item.get("available", True)
        ]
        post = XPost(
            post_id=row["post_id"], text=row["verbatim_evidence"],
            created_at=row.get("created_at", ""),
            conversation_id=row.get("conversation_id", row["post_id"]),
            language=row.get("language", ""),
        )
        decision = assess_india_market(post, context_texts)
        item = {
            "evidence_id": row["evidence_id"], "market_reason": decision.reason,
            "incident_group": incident_fingerprint(post.text, context_texts),
        }
        (eligible if decision.eligible else rejected).append(item)
    groups: dict[str, list[str]] = {}
    for item in eligible:
        groups.setdefault(item["incident_group"], []).append(item["evidence_id"])
    return {
        "model_primary_records": len(rows),
        "market_eligible_records": len(eligible),
        "market_rejected_records": len(rejected),
        "defensible_unique_india_incidents": len(groups),
        "eligible_evidence_ids": [item["evidence_id"] for item in eligible],
        "rejected": rejected,
        "incident_groups": groups,
        "interpretation": (
            "The diagnostic 13.33% model-output rate is not a validated X yield; "
            "market fidelity and incident independence reduce 24 model-PRIMARY rows to "
            f"{len(groups)} defensible unique India incidents under the Stage 1 deterministic audit."
        ),
    }


class RecordingAuditFindingsProvider(MockSolFindingsProvider):
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def synthesize(
        self, *, company_name: str, sector_context: str,
        topic: str, target_market: str, evidence,
    ):
        self.calls.append({
            "company_name": company_name, "sector_context": sector_context,
            "topic": topic, "target_market": target_market,
            "evidence_ids": [str(row["evidence_id"]) for row in evidence],
            "platforms": sorted({str(row["platform"]) for row in evidence}),
        })
        return super().synthesize(
            company_name=company_name, sector_context=sector_context,
            topic=topic, target_market=target_market, evidence=evidence,
        )


def audit_stage1_combined_corpus(config_path: Path) -> Mapping[str, Any]:
    """Run the frozen branch-and-join boundary and report database-derived counts."""
    with tempfile.TemporaryDirectory() as directory:
        service = ResearchService.from_config(
            config_path, Path(directory) / "combined-audit.sqlite3",
        )
        service.initialize_admin(
            "combined-audit@example.test", "Combined Audit",
            "local-fixture-password-not-a-credential", "Audit Workspace",
        )
        user = service.repository.user_by_email("combined-audit@example.test")
        assert user
        provider = RecordingAuditFindingsProvider()
        service.coordinator.findings_provider = provider
        project_id = service.create_research(
            user, company_name="Demo Financial Services Company",
            topic="Financial Freedom", target_market="India", depth=1000,
        )
        service.coordinator.wait(project_id, timeout=30)
        project = service.project_detail(project_id, user)
        assert project
        all_rows = service.repository.all_evidence(project_id)
        corpus = service.repository.primary_corpus(project_id)
        stored_ids = {str(row["evidence_id"]) for row in all_rows}
        provider_ids = set(provider.calls[0]["evidence_ids"]) if provider.calls else set()
        x_primary = [
            row for row in all_rows
            if row["platform"] == "X" and row["classification"] == "PRIMARY"
            and row["market_eligibility"] == "ELIGIBLE"
        ]
        x_canonical = [row for row in corpus if row["platform"] == "X"]
        return {
            "project_id": project_id,
            "analyzed_evidence_by_platform": dict(Counter(row["platform"] for row in all_rows)),
            "stored_primary_by_platform": dict(Counter(
                row["platform"] for row in all_rows if row["classification"] == "PRIMARY"
            )),
            "canonical_synthesis_corpus_by_platform": dict(Counter(row["platform"] for row in corpus)),
            "x_incident_records_before_collapse": len(x_primary),
            "x_incident_groups_after_collapse": len(x_canonical),
            "findings_provider_calls": len(provider.calls),
            "platforms_received_by_findings_provider": provider.calls[0]["platforms"] if provider.calls else [],
            "company_received_by_findings_provider": provider.calls[0]["company_name"] if provider.calls else "",
            "sector_received_by_findings_provider": provider.calls[0]["sector_context"] if provider.calls else "",
            "provider_visible_ids_exist_in_database": provider_ids <= stored_ids,
            "project_status": project["status"],
            "source_job_states": {row["platform"]: row["status"] for row in project["jobs"]},
            "external_provider_calls": 0,
            "provider_spend_usd": 0.0,
        }
