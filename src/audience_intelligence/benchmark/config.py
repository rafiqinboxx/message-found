from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Mapping, Optional


PROVIDER_IDS = ("openai", "google_gemini", "anthropic", "xai")
PLACEHOLDER_MARKERS = ("REQUIRES_", "FIXTURE", "PLACEHOLDER")


@dataclass(frozen=True)
class ArmConfig:
    arm_id: str
    enabled: bool
    provider_id: str
    model_id: str
    max_model_spend_usd: Optional[float]
    request_timeout_seconds: Optional[float]
    stall_timeout_seconds: Optional[float]
    operating_profile: Optional[Dict[str, Any]]
    pricing_per_million_tokens_usd: Optional[Dict[str, float]] = None
    pricing_basis: Optional[str] = None
    fixture_profile: str = "success"

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ArmConfig":
        known = set(cls.__dataclass_fields__)
        unknown = sorted(set(value) - known)
        if unknown:
            raise ValueError(f"unknown benchmark arm fields: {', '.join(unknown)}")
        return cls(**dict(value))

    def validate(self, *, live: bool) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", self.arm_id):
            raise ValueError(f"unsafe arm_id: {self.arm_id}")
        if self.provider_id not in PROVIDER_IDS:
            raise ValueError(f"unsupported provider_id: {self.provider_id}")
        if not self.model_id.strip():
            raise ValueError(f"model_id is required for {self.arm_id}")
        if self.request_timeout_seconds is not None and self.request_timeout_seconds <= 0:
            raise ValueError(f"request_timeout_seconds must be positive for {self.arm_id}")
        if self.stall_timeout_seconds is not None and self.stall_timeout_seconds <= 0:
            raise ValueError(f"stall_timeout_seconds must be positive for {self.arm_id}")
        if (
            self.request_timeout_seconds is not None
            and self.stall_timeout_seconds is not None
            and self.stall_timeout_seconds <= self.request_timeout_seconds
        ):
            raise ValueError(
                f"stall_timeout_seconds must exceed request_timeout_seconds for {self.arm_id}"
            )
        if not isinstance(self.operating_profile, dict):
            raise ValueError(f"explicit operating_profile is required for {self.arm_id}")
        profile_id = str(self.operating_profile.get("profile_id", ""))
        parameters = self.operating_profile.get("parameters")
        if not profile_id.strip() or not isinstance(parameters, dict) or not parameters:
            raise ValueError(
                f"operating_profile requires profile_id and non-empty parameters for {self.arm_id}"
            )
        if self.provider_id == "anthropic":
            effort = parameters.get("effort")
            if not isinstance(effort, str) or not effort.strip():
                raise ValueError(
                    f"Anthropic operating_profile requires explicit effort for {self.arm_id}"
                )
        if self.pricing_per_million_tokens_usd is not None:
            if not self.pricing_per_million_tokens_usd or any(
                float(value) < 0 for value in self.pricing_per_million_tokens_usd.values()
            ):
                raise ValueError(f"pricing rates must be non-negative for {self.arm_id}")
        if live:
            if self.max_model_spend_usd is None or self.max_model_spend_usd <= 0:
                raise ValueError(f"approved max_model_spend_usd is required for {self.arm_id}")
            if self.request_timeout_seconds is None or self.stall_timeout_seconds is None:
                raise ValueError(f"approved timeout/stall policy is required for {self.arm_id}")
            if any(marker in self.model_id.upper() for marker in PLACEHOLDER_MARKERS):
                raise ValueError(f"approved exact model_id is required for {self.arm_id}")
            if any(marker in profile_id.upper() for marker in PLACEHOLDER_MARKERS):
                raise ValueError(f"approved operating_profile is required for {self.arm_id}")
            if not self.pricing_per_million_tokens_usd or not self.pricing_basis:
                raise ValueError(
                    f"approved pricing telemetry basis is required to enforce spend for {self.arm_id}"
                )
            if any(marker in self.pricing_basis.upper() for marker in PLACEHOLDER_MARKERS):
                raise ValueError(f"approved pricing_basis is required for {self.arm_id}")


@dataclass(frozen=True)
class BenchmarkConfig:
    benchmark_id: str
    topic: str
    market: str
    depth: int
    production_config_path: str
    benchmark_output_dir: str
    cost_purpose: str
    poll_interval_seconds: float
    blind_seed: str
    arms: List[ArmConfig]

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "BenchmarkConfig":
        known = set(cls.__dataclass_fields__)
        unknown = sorted(set(value) - known)
        if unknown:
            raise ValueError(f"unknown benchmark config fields: {', '.join(unknown)}")
        payload = dict(value)
        payload["arms"] = [ArmConfig.from_mapping(row) for row in payload.get("arms", [])]
        return cls(**payload)

    @classmethod
    def from_json(cls, path: Path) -> "BenchmarkConfig":
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("benchmark config must be a JSON object")
        return cls.from_mapping(payload)

    def validate(self, *, mode: str) -> None:
        if mode not in {"fixture", "live"}:
            raise ValueError("benchmark mode must be fixture or live")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", self.benchmark_id):
            raise ValueError("benchmark_id contains unsafe characters")
        if not self.topic.strip() or not self.market.strip() or self.depth <= 0:
            raise ValueError("topic, market and positive depth are required")
        if self.cost_purpose != "TEST":
            raise ValueError("final model benchmark cost_purpose must be TEST")
        if self.poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        enabled = [arm for arm in self.arms if arm.enabled]
        if not enabled:
            raise ValueError("at least one benchmark arm must be enabled")
        if len({arm.arm_id for arm in enabled}) != len(enabled):
            raise ValueError("benchmark arm_id values must be unique")
        if len({arm.provider_id for arm in enabled}) != len(enabled):
            raise ValueError("enabled provider_id values must be unique")
        for arm in enabled:
            arm.validate(live=mode == "live")
        if mode == "live":
            output = Path(self.benchmark_output_dir)
            production_config = Path(self.production_config_path)
            if output.is_absolute() or ".." in output.parts:
                raise ValueError("live benchmark_output_dir must be a safe repository-relative path")
            if production_config.is_absolute() or ".." in production_config.parts:
                raise ValueError("production_config_path must be repository-relative")
            if set(arm.provider_id for arm in enabled) != set(PROVIDER_IDS):
                raise ValueError("live final benchmark requires exactly the four intended providers")
            live_fields = {
                "topic": self.topic,
                "market": self.market,
                "benchmark_id": self.benchmark_id,
                "benchmark_output_dir": self.benchmark_output_dir,
                "blind_seed": self.blind_seed,
            }
            for name, value in live_fields.items():
                if any(marker in value.upper() for marker in PLACEHOLDER_MARKERS):
                    raise ValueError(f"an approved live {name} is required")

    def as_dict(self) -> Dict[str, Any]:
        return {**asdict(self), "arms": [asdict(arm) for arm in self.arms]}

    def enabled_arms(self) -> List[ArmConfig]:
        return [arm for arm in self.arms if arm.enabled]
