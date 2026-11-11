from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping, Protocol, Sequence

from .domain import ProposedFinding


class SynthesisProviderError(RuntimeError):
    """Safe provider failure metadata for deterministic restart decisions."""

    def __init__(
        self, message: str, *, retryable: bool = False,
        outcome_ambiguous: bool = True,
    ) -> None:
        super().__init__(message)
        self.retryable = bool(retryable)
        self.outcome_ambiguous = bool(outcome_ambiguous)


class FindingsProvider(Protocol):
    provider_name: str
    model_name: str
    operating_profile: Mapping[str, Any]

    def synthesize(
        self, *, company_name: str, sector_context: str,
        topic: str, target_market: str,
        evidence: Sequence[Mapping[str, Any]],
    ) -> Sequence[ProposedFinding]:
        ...


THEMES = (
    (
        "Debt can make income feel unavailable",
        "People describe repayments and debt obligations as reducing the freedom their income is meant to provide.",
        "Earning money does not automatically create a sense of control when repayments claim it first.",
        re.compile(r"\b(?:debt|loan|emi|repay|cibil|mortgage)\b", re.IGNORECASE),
    ),
    (
        "Family obligations reshape financial choices",
        "People connect money decisions to responsibilities toward parents, children, partners, or the wider household.",
        "Personal financial goals are negotiated inside family relationships rather than pursued alone.",
        re.compile(r"\b(?:family|father|mother|parents?|children|kids?|wife|husband|ghar)\b", re.IGNORECASE),
    ),
    (
        "Saving and investing involve uncertainty, not just discipline",
        "People report uncertainty, regret, and competing needs while trying to save or invest for the future.",
        "Long-term plans compete with today's needs and the fear of making another costly choice.",
        re.compile(r"\b(?:sav(?:e|ed|ing|ings)|invest|stocks?|mutual fund|sip|ppf|nps|portfolio|trading)\b", re.IGNORECASE),
    ),
    (
        "Work is weighed against autonomy and peace of mind",
        "People describe work and career choices through the freedom, stress, and control those choices create in daily life.",
        "A higher income can conflict with the desire for time, calm, and agency.",
        re.compile(r"\b(?:job|work|career|salary|burnout|office|retire|freedom)\b", re.IGNORECASE),
    ),
)


class MockSolFindingsProvider:
    """Deterministic Stage 1 stand-in behind the dedicated Sol boundary."""

    provider_name = "fixture"
    model_name = "gpt-5.6-sol"
    operating_profile = {
        "profile_id": "stage1_mock_of_approved_sol_findings_profile",
        "parameters": {"reasoning_effort": "mock-no-call"},
    }

    def synthesize(
        self, *, company_name: str, sector_context: str,
        topic: str, target_market: str,
        evidence: Sequence[Mapping[str, Any]],
    ) -> Sequence[ProposedFinding]:
        output: list[ProposedFinding] = []
        used: set[str] = set()
        for title, summary, tension, pattern in THEMES:
            candidates = [row for row in evidence if pattern.search(str(row["verbatim_text"]))]
            candidates = _diverse(candidates, limit=10)
            if _recurs(candidates):
                ids = [str(row["evidence_id"]) for row in candidates]
                output.append(ProposedFinding(title, summary, tension, ids))
                used.update(ids)
        if not output:
            fallback = _diverse(list(evidence), limit=8)
            if _recurs(fallback):
                output.append(ProposedFinding(
                    f"People describe real trade-offs around {topic}",
                    f"People in the retained {target_market} evidence describe concrete situations, constraints, and outcomes connected to {topic}.",
                    "The desired outcome is shaped by practical constraints in everyday life.",
                    [str(row["evidence_id"]) for row in fallback],
                ))
        return output


def corpus_sha256(evidence: Sequence[Mapping[str, Any]]) -> str:
    payload = [
        {
            "evidence_id": row["evidence_id"], "verbatim_text": row["verbatim_text"],
            "platform": row["platform"], "origin_unit_id": row["origin_unit_id"],
        }
        for row in evidence
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


#: Version of the acceptance contract, persisted with every candidate decision so a
#: stored verdict can always be read against the rules that produced it.
FINDINGS_VALIDATOR_VERSION = "two_level_partial_acceptance_v1"


def validate_findings(
    proposed: Sequence[ProposedFinding], evidence: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Accepted findings only. See `assess_findings` for the full decision record."""
    return assess_findings(proposed, evidence)["accepted"]


def assess_findings(
    proposed: Sequence[ProposedFinding], evidence: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Two-level validation with partial acceptance, plus a set-level check.

    LEVEL 1 — whole response. A fabricated evidence reference, a reference outside
    the frozen corpus, or a duplicated reference inside one finding rejects the
    ENTIRE synthesis by raising. This is an integrity boundary, not a quality one: a
    model that invents citations has produced untrustworthy output and the survivors
    do not get the benefit of the doubt.

    LEVEL 2 — individual finding. Insufficient recurrence, or a cited record that is
    not eligible PRIMARY evidence, rejects that candidate ALONE. There is no
    numerical quality threshold: no minimum accepted count and no maximum rejected
    proportion. Neither would prove anything — a narrow topic may support two
    excellent findings, and ten technically valid ones may be repetitive.

    LEVEL 3 — the accepted set. Deterministic duplicate resolution across survivors.

    A candidate is accepted or rejected WHOLE. An invalid citation is never deleted
    so the unchanged claim can stand on the remainder: the claim was written against
    its full citation set.

    Whether cited text actually SUPPORTS a claim is a semantic judgement this
    function cannot make and does not pretend to. It is left to human review.
    """
    by_id = {str(row["evidence_id"]): row for row in evidence}
    live = any(str(row.get("config_version", "")).startswith("live:") for row in evidence)
    accepted: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    seen_titles: dict[str, int] = {}
    seen_support: dict[tuple[str, ...], int] = {}

    for ordinal, finding in enumerate(proposed, 1):
        ids = list(finding.evidence_ids)
        # ---- LEVEL 1: integrity of the whole response -----------------------
        foreign = [item for item in ids if item not in by_id]
        if foreign or len(ids) != len(set(ids)):
            raise SynthesisProviderError(
                "fabricated, foreign or duplicated evidence reference: "
                + ",".join(sorted(foreign)[:5] or ["duplicate ids"]),
                retryable=False, outcome_ambiguous=False)
        rows = [by_id[item] for item in ids]
        record = {
            "candidate_ordinal": ordinal, "title": finding.title,
            "proposed_evidence_ids": list(ids),
            "evidence_count": len(rows),
            "independent_origin_count": len({
                (str(r["platform"]), str(r["origin_unit_id"])) for r in rows}),
            "incident_group_count": len({str(r["incident_group"]) for r in rows}),
            "platforms": sorted({str(r["platform"]) for r in rows}),
        }
        # ---- LEVEL 2: this candidate only -----------------------------------
        ineligible = [str(r["evidence_id"]) for r in rows
                      if str(r.get("classification", "PRIMARY")) != "PRIMARY"
                      or str(r.get("market_eligibility", "ELIGIBLE"))
                      not in {"ELIGIBLE", "CONTEXTUAL_UNVERIFIED"}]
        if ineligible:
            decisions.append({**record, "decision": "REJECTED",
                              "reason": "CITED_EVIDENCE_NOT_ELIGIBLE_PRIMARY"})
            continue
        if not _recurs(rows):
            decisions.append({**record, "decision": "REJECTED",
                              "reason": "INSUFFICIENT_RECURRENCE"})
            continue
        # ---- LEVEL 3: the accepted set, resolved deterministically -----------
        title_key = " ".join(str(finding.title).casefold().split())
        support_key = tuple(sorted(ids))
        if title_key in seen_titles:
            decisions.append({**record, "decision": "REJECTED",
                              "reason": "DUPLICATE_TITLE_OF_CANDIDATE_%d" % seen_titles[title_key]})
            continue
        if support_key in seen_support:
            decisions.append({**record, "decision": "REJECTED",
                              "reason": "DUPLICATE_SUPPORT_OF_CANDIDATE_%d" % seen_support[support_key]})
            continue
        seen_titles[title_key] = ordinal
        seen_support[support_key] = ordinal
        decisions.append({**record, "decision": "ACCEPTED", "reason": "MEETS_EVIDENCE_STANDARD"})
        accepted.append({
            "title": finding.title, "summary": finding.summary, "tension": finding.tension,
            "evidence_ids": [str(row["evidence_id"]) for row in rows],
        })
    # ORDER BY STRENGTH OF EVIDENTIAL SUPPORT, computed here in code. The model
    # never ranks: its own sense of "importance" or "impact" would be an unearned
    # claim about commercial significance the evidence cannot establish. Support
    # strength is defensible and reproducible. Ordering is applied ONCE, before
    # persistence, so the Findings screen, Hooks' ordinal binding and every other
    # consumer see the same order.
    #   1. independent origin count  — the recurrence rule's own measure
    #   2. cross-source              — corroborated across two platforms
    #   3. evidence count
    #   4. incident-group count
    #   5. the model's original position, as a stable tie-break
    strength = {}
    for record in decisions:
        if record["decision"] != "ACCEPTED":
            continue
        strength[record["title"]] = (
            -int(record["independent_origin_count"]),
            0 if len(record["platforms"]) > 1 else 1,
            -int(record["evidence_count"]),
            -int(record["incident_group_count"]),
            int(record["candidate_ordinal"]),
        )
    accepted.sort(key=lambda finding: strength[finding["title"]])
    return {
        "accepted": accepted,
        "decisions": decisions,
        "validator_version": FINDINGS_VALIDATOR_VERSION,
        # Counts are computed here, in code. The model never asserts them.
        "candidate_count": len(list(proposed)),
        "accepted_count": len(accepted),
        "rejected_count": len(decisions) - len(accepted),
        "live": live,
    }


def _diverse(rows: Sequence[Mapping[str, Any]], limit: int) -> list[Mapping[str, Any]]:
    selected: list[Mapping[str, Any]] = []
    per_origin: dict[tuple[str, str], int] = {}
    for row in rows:
        origin = (str(row["platform"]), str(row["origin_unit_id"]))
        if per_origin.get(origin, 0) >= 3:
            continue
        selected.append(row)
        per_origin[origin] = per_origin.get(origin, 0) + 1
        if len(selected) >= limit:
            break
    return selected


def _recurs(rows: Sequence[Mapping[str, Any]]) -> bool:
    if len(rows) < 3:
        return False
    origins = {(str(row["platform"]), str(row["origin_unit_id"])) for row in rows}
    incidents = {str(row["incident_group"]) for row in rows}
    if len(origins) < 2 or len(incidents) < 2:
        return False
    if {str(row["platform"]) for row in rows} == {"X"}:
        contributors = {str(row["contributor_id"]) for row in rows if str(row["contributor_id"])}
        if len(contributors) < 2:
            return False
    return True
