from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from audience_intelligence.output import write_json


class CheckpointStore:
    """Atomic, append-friendly checkpoints for preparation and retained rounds."""

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = output_dir
        self.checkpoint_dir = output_dir / "checkpoints"

    def load_prepared(self) -> Optional[Dict[str, Any]]:
        return self._read(self.checkpoint_dir / "prepared.json")

    def save_prepared(self, payload: Mapping[str, Any]) -> None:
        write_json(self.checkpoint_dir / "prepared.json", dict(payload))

    def load_latest_round(self) -> Optional[Dict[str, Any]]:
        if not self.checkpoint_dir.exists():
            return None
        paths = sorted(self.checkpoint_dir.glob("round_*.json"))
        return self._read(paths[-1]) if paths else None

    def load_checkpointed_spend(self) -> float:
        latest = self.load_latest_round() or {}
        pending = self._read(self.checkpoint_dir / "pending_round.json") or {}
        prepared = self.load_prepared() or {}
        ledger = self._read(self.checkpoint_dir / "model_spend.json") or {}
        return max(
            float(prepared.get("model_spend_usd", 0.0) or 0.0),
            float(latest.get("model_spend_usd", 0.0) or 0.0),
            float(pending.get("model_spend_usd", 0.0) or 0.0),
            float(ledger.get("model_spend_usd", 0.0) or 0.0),
        )

    def save_model_spend(self, model_spend_usd: float) -> None:
        write_json(
            self.checkpoint_dir / "model_spend.json",
            {"model_spend_usd": float(model_spend_usd)},
        )

    def load_pending_round(self) -> Optional[Dict[str, Any]]:
        payload = self._read(self.checkpoint_dir / "pending_round.json")
        if payload and payload.get("status") == "pending_classification":
            # A crash can occur after the durable round checkpoint is written but
            # before pending_round.json is marked committed. Treat the round file
            # as the source of truth and never classify those comments again.
            round_index = int(payload.get("round_index", 0))
            committed_path = self.checkpoint_dir / f"round_{round_index:04d}.json"
            committed = self._read(committed_path)
            if committed is not None:
                pending_ids = {
                    str(row.get("comment_id", ""))
                    for row in payload.get("comments", [])
                    if row.get("comment_id")
                }
                committed_ids = {str(value) for value in committed.get("analysis_ids", [])}
                if not pending_ids.issubset(committed_ids):
                    raise ValueError(
                        "pending/round checkpoint mismatch; refusing ambiguous reclassification"
                    )
                self.mark_pending_committed(round_index)
                return None
            return payload
        return None

    def save_pending_round(self, payload: Mapping[str, Any]) -> None:
        write_json(
            self.checkpoint_dir / "pending_round.json",
            {"status": "pending_classification", **dict(payload)},
        )

    def mark_pending_committed(self, round_index: int) -> None:
        write_json(
            self.checkpoint_dir / "pending_round.json",
            {
                "status": "committed",
                "round_index": round_index,
                "round_checkpoint": f"round_{round_index:04d}.json",
            },
        )

    def save_round(self, round_index: int, payload: Mapping[str, Any]) -> None:
        write_json(self.checkpoint_dir / f"round_{round_index:04d}.json", dict(payload))
        write_json(
            self.output_dir / "run_state.json",
            {
                "status": "collecting",
                "latest_completed_round": round_index,
                "substantive_comments_analyzed": len(payload.get("analyzed_rows", [])),
                "checkpoint": f"checkpoints/round_{round_index:04d}.json",
            },
        )

    def load_discovery(self) -> Optional[Dict[str, Any]]:
        return self._read(self.checkpoint_dir / "discovery.json")

    def save_discovery(self, payload: Mapping[str, Any]) -> None:
        write_json(self.checkpoint_dir / "discovery.json", dict(payload))

    def mark_complete(self, payload: Mapping[str, Any]) -> None:
        write_json(self.output_dir / "run_state.json", {"status": "completed", **dict(payload)})

    @staticmethod
    def _read(path: Path) -> Optional[Dict[str, Any]]:
        if not path.is_file():
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"checkpoint must be an object: {path}")
        return payload
