"""Strict loader for branch-local architecture experiment manifests."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from report_agent.domain.validation import require_text
from report_agent.orchestration.variants import ArchitectureVariant

_FIELDS = frozenset({
    "variant", "model", "reasoning_effort", "retry_budget", "max_rows",
})


@dataclass(frozen=True)
class ExperimentVariantConfig:
    variant: ArchitectureVariant
    model: str
    reasoning_effort: str
    retry_budget: int
    max_rows: int

    def __post_init__(self) -> None:
        require_text(self.model, "model")
        if self.reasoning_effort not in {"low", "medium", "high"}:
            raise ValueError("reasoning_effort must be low, medium, or high")
        if isinstance(self.retry_budget, bool) or not isinstance(self.retry_budget, int):
            raise ValueError("retry_budget must be an integer")
        if self.retry_budget < 0:
            raise ValueError("retry_budget must be non-negative")
        if isinstance(self.max_rows, bool) or not isinstance(self.max_rows, int):
            raise ValueError("max_rows must be an integer")
        if self.max_rows <= 0:
            raise ValueError("max_rows must be positive")

    def to_dict(self) -> dict[str, object]:
        return {
            "variant": self.variant.value,
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
            "retry_budget": self.retry_budget,
            "max_rows": self.max_rows,
        }


def load_experiment_config(path: Path | str) -> ExperimentVariantConfig:
    config_path = Path(path)
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"experiment configuration could not be loaded: {config_path}") from exc
    if not isinstance(data, dict):
        raise ValueError("experiment configuration must be a JSON object")
    if set(data) != _FIELDS:
        raise ValueError("experiment configuration fields do not match the frozen contract")
    try:
        variant = ArchitectureVariant(data["variant"])
    except (TypeError, ValueError) as exc:
        raise ValueError("variant must be pipeline_a, supervisor_b, or monolithic_c") from exc
    return ExperimentVariantConfig(
        variant=variant,
        model=data["model"],
        reasoning_effort=data["reasoning_effort"],
        retry_budget=data["retry_budget"],
        max_rows=data["max_rows"],
    )
