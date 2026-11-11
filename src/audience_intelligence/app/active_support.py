"""Active support for finding–record links after founder review (policy L5g, approved by Rafiq 2026-09-15).

A founder rating applies to one record–finding pair, never to the record or to another project:
  * Yes (YES)          -> the link counts as support.
  * Partially (PARTIAL) -> the link stays stored and the record stays accessible as context, but it is excluded from
                          full-support counts and from future supporting-evidence packs.
  * No (NO)            -> the link is excluded from active support.
A link with no recorded rating is unchanged (a missing review is never treated as No).

Ratings live in the append-only `finding_support_reviews` table. `finding_evidence`, support proposals, the ledger,
finding wording and saved outputs are never modified or deleted. `partition` is the single calculation that
`Repository.findings` applies, so Findings cards, Evidence tabs and filters, counts, CSV/XLSX exports and downstream
packs all read the same active set. A reviewed finding whose active links no longer meet the recurrence rule used at
synthesis (`synthesis._recurs`) is marked INSUFFICIENT_AFTER_REVIEW and is not offered to new generations.
"""
from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from .database import utc_now

POLICY_VERSION = "active-support-v1-2026-09-15"
SUPPORTED = "SUPPORTED"
INSUFFICIENT = "INSUFFICIENT_AFTER_REVIEW"
INSUFFICIENT_LABEL = "Insufficient support after review"
RATINGS = {"yes": "YES", "partially": "PARTIAL", "partial": "PARTIAL", "no": "NO"}
SHEET_VALUES = {"YES": "Yes", "PARTIAL": "Partially", "NO": "No"}

TABLE = """CREATE TABLE IF NOT EXISTS finding_support_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, finding_id TEXT NOT NULL,
    evidence_row_id INTEGER NOT NULL, evidence_id TEXT NOT NULL, rating TEXT NOT NULL CHECK (rating IN ('YES','PARTIAL','NO')),
    check_id TEXT NOT NULL, review_sha256 TEXT NOT NULL, proposal_id INTEGER, row_kind TEXT NOT NULL,
    policy_version TEXT NOT NULL, recorded_by TEXT NOT NULL, recorded_at TEXT NOT NULL, statement TEXT NOT NULL,
    UNIQUE (finding_id, evidence_row_id, review_sha256))"""
TRIGGERS = (
    "CREATE TRIGGER IF NOT EXISTS finding_support_reviews_no_delete BEFORE DELETE ON finding_support_reviews "
    "BEGIN SELECT RAISE(ABORT,'support reviews are durable'); END",
    "CREATE TRIGGER IF NOT EXISTS finding_support_reviews_no_update BEFORE UPDATE ON finding_support_reviews "
    "BEGIN SELECT RAISE(ABORT,'support reviews are append-only'); END",
)


def ensure_tables(connection) -> None:
    connection.execute(TABLE)
    for trigger in TRIGGERS:
        connection.execute(trigger)


def _ratings(connection, finding_id: str) -> dict[int, str]:
    """Latest recorded rating per evidence row for one finding ({} when nothing was reviewed)."""
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='finding_support_reviews'").fetchone():
        return {}
    return {int(row[0]): str(row[1]) for row in connection.execute(
        "SELECT evidence_row_id, rating FROM finding_support_reviews WHERE finding_id=? ORDER BY id", (finding_id,))}


def partition(connection, finding_id: str, evidence: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Split one finding's stored links into active support, context (Partially) and excluded (No)."""
    from .synthesis import _recurs
    ratings = _ratings(connection, finding_id)
    active = [row for row in evidence if ratings.get(int(row["id"])) not in {"PARTIAL", "NO"}]
    context = [row for row in evidence if ratings.get(int(row["id"])) == "PARTIAL"]
    excluded = [row for row in evidence if ratings.get(int(row["id"])) == "NO"]
    reviewed = any(int(row["id"]) in ratings for row in evidence)
    return {"evidence": active, "context_evidence": context, "excluded_evidence": excluded,
            "linked_evidence_count": len(evidence), "support_reviewed": reviewed,
            "support_status": INSUFFICIENT if reviewed and not _recurs(active) else SUPPORTED}


def eligible(finding: Mapping[str, Any]) -> bool:
    """Whether a finding may feed a new downstream generation."""
    return finding.get("support_status", SUPPORTED) != INSUFFICIENT


def record_reviewed_sheet(repository, project_id: str, check_id: str, user: Mapping[str, Any], statement: str,
                          reviewed_rows: Sequence[Mapping[str, Any]], review_sha256: str) -> dict[str, Any]:
    """Record the ratings of a founder-reviewed sheet as per-pair active-support reviews.

    The sheet must already have been verified and recorded by `support_check.publish_reviewed` for the same check and
    file hash, and each rating must equal the one that workflow stored in the ledger. Only pairs that are currently
    linked are recorded (a rating on an unpublished proposal never creates support). A pair already rated differently
    by another sheet refuses the whole file. Repeating a sheet changes nothing."""
    from .support_check import UNMATCHED_ORIGINAL, ensure_tables as ensure_proposals
    if user.get("role") != "ADMIN":
        raise ValueError("Owner access is required")
    if not statement or check_id not in statement:
        raise ValueError("Approval statement must name the support check whose review is applied")
    with repository.database.transaction() as c:
        ensure_proposals(c)
        ensure_tables(c)
        published = [json.loads(p) for (p,) in c.execute(
            "SELECT payload_json FROM execution_ledger WHERE project_id=? AND event_type='FINDING_SUPPORT_REVIEW_PUBLISHED'",
            (project_id,))]
        published = [p for p in published if p.get("check_id") == check_id and p.get("review_sha256") == review_sha256
                     and not p.get("already_applied")]
        if not published:
            raise ValueError("This reviewed sheet has not been recorded by the support review workflow for this check")
        ledger_decisions = {int(k): v for k, v in published[0].get("decisions", {}).items()}
        ledger_originals = {(o["evidence_id"], o["finding"]): o["review"]
                            for o in published[0].get("original_links_reviewed_without_effect", [])}
        finding_by_label = {f"Finding {int(r[1]):02d}": str(r[0]) for r in c.execute(
            "SELECT id, ordinal FROM findings WHERE project_id=?", (project_id,))}
        stored = {int(r["id"]): dict(r) for r in c.execute(
            "SELECT * FROM finding_support_proposals WHERE project_id=? AND check_id=?", (project_id, check_id))}
        links = {(str(r[0]), int(r[1])) for r in c.execute(
            "SELECT fe.finding_id, fe.evidence_row_id FROM finding_evidence fe JOIN findings f ON f.id=fe.finding_id "
            "WHERE f.project_id=?", (project_id,))}
        problems, planned, not_linked, blank, seen = [], [], [], [], set()
        for row in reviewed_rows:
            value = RATINGS.get(str(row.get("review", "")).strip().lower())
            label = (row.get("evidence_id"), row.get("finding"))
            if row.get("check_result") == UNMATCHED_ORIGINAL:
                fid = finding_by_label.get(str(row.get("finding")))
                ev = c.execute("SELECT id FROM evidence WHERE project_id=? AND evidence_id=?",
                               (project_id, row.get("evidence_id"))).fetchone()
                if not fid or not ev or (fid, int(ev[0])) not in links:
                    problems.append(f"{label} is not an original link of this project"); continue
                if any(s["finding_id"] == fid and int(s["evidence_row_id"]) == int(ev[0]) for s in stored.values()):
                    problems.append(f"{label} has a stored result in {check_id}; it is not an unmatched original"); continue
                if value and ledger_originals.get(label) != SHEET_VALUES[value]:
                    problems.append(f"{label} rating differs from the recorded review"); continue
                pair, proposal_id, kind = (fid, int(ev[0])), None, UNMATCHED_ORIGINAL
            else:
                try:
                    proposal_id = int(row.get("proposal_id"))
                except (TypeError, ValueError):
                    problems.append(f"unreadable proposal_id {row.get('proposal_id')!r}"); continue
                s = stored.get(proposal_id)
                if not s or label != (s["evidence_id"], next((k for k, v in finding_by_label.items() if v == s["finding_id"]), None)):
                    problems.append(f"#{proposal_id} does not match a stored proposal of {check_id}"); continue
                if value and ledger_decisions.get(proposal_id) != SHEET_VALUES[value]:
                    problems.append(f"#{proposal_id} rating differs from the recorded review"); continue
                pair, kind = (str(s["finding_id"]), int(s["evidence_row_id"])), "PROPOSAL"
            if pair in seen:
                problems.append(f"{label} appears more than once"); continue
            seen.add(pair)
            item = {"finding": row.get("finding"), "evidence_id": row.get("evidence_id"), "proposal_id": proposal_id,
                    "row_kind": kind, "rating": value, "pair": pair}
            if not value:
                blank.append(item)
            elif pair not in links:
                not_linked.append(item)
            else:
                planned.append(item)
        existing = {}
        for r in c.execute("SELECT finding_id, evidence_row_id, rating, review_sha256 FROM finding_support_reviews WHERE project_id=?",
                           (project_id,)):
            existing.setdefault((str(r[0]), int(r[1])), []).append((str(r[2]), str(r[3])))
        for item in planned:
            other = [rating for rating, sha in existing.get(item["pair"], []) if sha != review_sha256 and rating != item["rating"]]
            if other:
                problems.append(f"{(item['evidence_id'], item['finding'])} is already rated {other[0]} by another sheet")
        if problems:
            raise ValueError("Active-support review refused; nothing recorded: " + "; ".join(problems))
        new = [item for item in planned if (item["rating"], review_sha256) not in existing.get(item["pair"], [])]
        view = lambda items: [{k: v for k, v in item.items() if k != "pair"} for item in items]
        result = {"check_id": check_id, "review_sha256": review_sha256, "policy_version": POLICY_VERSION,
                  "recorded": len(new), "linked_pairs_rated": len(planned),
                  "by_rating": {v: sum(i["rating"] == v for i in planned) for v in ("YES", "PARTIAL", "NO")},
                  "not_linked_no_effect": view(not_linked), "blank_not_recorded": view(blank)}
        if not new:
            return {**result, "already_applied": True}
        now = utc_now()
        for item in new:
            c.execute("INSERT INTO finding_support_reviews(project_id,finding_id,evidence_row_id,evidence_id,rating,check_id,"
                      "review_sha256,proposal_id,row_kind,policy_version,recorded_by,recorded_at,statement) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (project_id, item["pair"][0], item["pair"][1], item["evidence_id"], item["rating"], check_id,
                       review_sha256, item["proposal_id"], item["row_kind"], POLICY_VERSION, user["id"], now, statement))
        repository._append_ledger(c, project_id, None, "FINDING_ACTIVE_SUPPORT_REVIEWS_RECORDED", {
            **result, "pairs": view(new), "recorded_by": user["id"], "statement": statement,
            "unchanged": ["finding wording", "finding_evidence links", "support proposals", "saved downstream outputs"]})
    return result
