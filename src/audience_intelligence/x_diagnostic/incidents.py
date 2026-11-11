from __future__ import annotations

import hashlib
import re
from typing import Iterable, Mapping

from .cleaning import content_fingerprint


CASE_MARKER = re.compile(
    r"(?:loan\s*id|ticket|job\s*sheet|e-?jagriti\s*id)\s*[:#-]?\s*[a-z0-9/-]+",
    re.IGNORECASE,
)


def incident_fingerprint(text: str, contexts: Iterable[str] = ()) -> str:
    combined = " ".join([text, *contexts])
    case_ids = sorted(match.group(0).casefold() for match in CASE_MARKER.finditer(combined))
    if case_ids:
        normalized = [re.sub(r"[^a-z0-9]", "", item) for item in case_ids]
        # A shared repair/job-sheet ID is the strongest incident key even when
        # one retelling also includes an extra ticket or complaint identifier.
        job_sheet = [item for item in normalized if item.startswith("jobsheet")]
        canonical = (job_sheet or normalized)[0]
    else:
        words = content_fingerprint(combined).split()
        canonical = " ".join(words[:80])
    return "inc_" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:20]


def collapse_incidents(rows: Iterable[Mapping[str, str]]) -> tuple[list[Mapping[str, str]], dict[str, str]]:
    canonical_by_group: dict[str, str] = {}
    canonical_rows: list[Mapping[str, str]] = []
    duplicates: dict[str, str] = {}
    for row in rows:
        group = str(row.get("incident_group") or incident_fingerprint(str(row.get("verbatim_evidence", ""))))
        evidence_id = str(row["evidence_id"])
        canonical = canonical_by_group.setdefault(group, evidence_id)
        if canonical == evidence_id:
            canonical_rows.append(row)
        else:
            duplicates[evidence_id] = canonical
    return canonical_rows, duplicates
