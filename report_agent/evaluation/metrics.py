"""Aggregate metrics without inventing missing human labels."""

from dataclasses import dataclass
from typing import Iterable

from report_agent.orchestration.variants import ArchitectureVariant

from .runner import BenchmarkRecord


@dataclass(frozen=True)
class AggregateMetrics:
    runs: int
    total_tokens: int
    total_latency_ms: float
    total_retries: int
    total_executions: int
    human_accuracy: float | None
    token_usage_complete: bool


def aggregate_metrics(
    records: Iterable[BenchmarkRecord],
) -> dict[ArchitectureVariant, AggregateMetrics]:
    grouped = {variant: [] for variant in ArchitectureVariant}
    for record in records:
        grouped[record.variant].append(record)

    result = {}
    for variant, values in grouped.items():
        labels = [value.human_approved for value in values if value.human_approved is not None]
        accuracy = None if not labels else sum(bool(label) for label in labels) / len(labels)
        result[variant] = AggregateMetrics(
            runs=len(values),
            total_tokens=sum(value.total_tokens for value in values),
            total_latency_ms=sum(value.latency_ms for value in values),
            total_retries=sum(value.retries for value in values),
            total_executions=sum(value.execution_count for value in values),
            human_accuracy=accuracy,
            token_usage_complete=all(value.token_usage_complete for value in values),
        )
    return result
