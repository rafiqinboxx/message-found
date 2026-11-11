from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Iterable

from .errors import CredentialError


def load_env_file(path: Path) -> None:
    """Load a small, conventional KEY=VALUE .env file without overriding the shell."""
    if not path.exists():
        return
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise CredentialError(f"invalid .env entry at {path}:{line_number}")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def require_credentials(names: Iterable[str]) -> Dict[str, str]:
    credentials = {name: os.environ.get(name, "").strip() for name in names}
    missing = [name for name, value in credentials.items() if not value]
    if missing:
        joined = ", ".join(missing)
        raise CredentialError(
            f"Missing required credentials: {joined}. Copy .env.example to .env, "
            "replace the placeholders, then rerun. The .env file is ignored by Git."
        )
    return credentials
