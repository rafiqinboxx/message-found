from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable


def production_fingerprint(production_package: Path, production_config: Path) -> Dict[str, Any]:
    files = sorted(production_package.glob("*.py")) + [production_config]
    manifest = []
    aggregate = hashlib.sha256()
    for path in files:
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        label = (
            f"production/{path.name}"
            if path.parent == production_package
            else f"config/{path.name}"
        )
        manifest.append({"path": label, "sha256": digest, "bytes": len(data)})
        aggregate.update(label.encode("utf-8"))
        aggregate.update(b"\0")
        aggregate.update(data)
        aggregate.update(b"\0")
    return {
        "algorithm": "sha256",
        "fingerprint": aggregate.hexdigest(),
        "files": manifest,
    }


def fingerprint_json(payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
