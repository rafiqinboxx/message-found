from __future__ import annotations

import csv
import hashlib
from pathlib import Path
from typing import Any, Dict, Mapping, Sequence

from audience_intelligence.output import write_csv, write_json


BLIND_COLUMNS = [
    "evidence_id", "verbatim_comment", "video_id", "channel_id", "channel_name",
    "source_title", "source_url", "comment_id", "comment_published_at", "like_count",
    "relevance", "evidence_basis", "richness", "language",
]


def create_blind_packages(
    benchmark_dir: Path,
    arm_records: Sequence[Mapping[str, Any]],
    seed: str,
) -> Dict[str, Any]:
    ordered = sorted(
        arm_records,
        key=lambda row: hashlib.sha256(
            f"{seed}\0{row['arm_id']}".encode("utf-8")
        ).hexdigest(),
    )
    blind_dir = benchmark_dir / "blinded_corpora"
    admin_mapping: Dict[str, Any] = {}
    blind_manifest = {"corpora": []}
    for index, arm in enumerate(ordered):
        label = chr(ord("A") + index)
        arm_dir = Path(str(arm["arm_output_path"]))
        source = arm_dir / "evidence_corpus.csv"
        rows = _read_csv(source) if source.is_file() else []
        output = blind_dir / f"Corpus_{label}.csv"
        write_csv(output, rows, BLIND_COLUMNS)
        content_hash = hashlib.sha256(output.read_bytes()).hexdigest()
        blind_manifest["corpora"].append({
            "blind_label": f"Corpus {label}",
            "file": f"blinded_corpora/Corpus_{label}.csv",
            "evidence_rows": len(rows),
            "sha256": content_hash,
            "provider_identity_exposed": False,
        })
        admin_mapping[f"Corpus {label}"] = {
            "arm_id": arm["arm_id"],
            "provider": arm["provider"],
            "model": arm["model"],
            "status": arm["status"],
            "arm_output_dir": str(arm["arm_output_dir"]),
        }
    write_json(blind_dir / "blind_review_manifest.json", blind_manifest)
    write_json(benchmark_dir / "benchmark_admin_mapping.json", {
        "warning": "Administrator-only attribution. Do not include in blinded review package.",
        "mapping": admin_mapping,
    })
    return {"blind_manifest": blind_manifest, "admin_mapping": admin_mapping}


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))
