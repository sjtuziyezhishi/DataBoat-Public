"""Controlled evaluation contracts for report-agent variants."""

from .cases import BenchmarkCase, ExperimentControls
from .ablation import AblationMatrixRunner, AblationRecord
from .metrics import AggregateMetrics, aggregate_metrics
from .runner import BenchmarkRecord, BenchmarkRunner

__all__ = [
    "AggregateMetrics",
    "BenchmarkCase",
    "AblationMatrixRunner",
    "AblationRecord",
    "BenchmarkRecord",
    "BenchmarkRunner",
    "ExperimentControls",
    "aggregate_metrics",
]
