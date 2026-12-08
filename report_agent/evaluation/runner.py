"""Execute all architecture variants under one frozen case contract."""

from dataclasses import dataclass, replace
from time import perf_counter
from typing import Mapping

from report_agent.agents.base import GenerationError
from report_agent.orchestration.variants import ArchitectureVariant, VariantContext

from .cases import BenchmarkCase


@dataclass(frozen=True)
class BenchmarkRecord:
    case_id: str
    variant: ArchitectureVariant
    controls_fingerprint: str
    state: str
    total_tokens: int
    latency_ms: float
    retries: int = 0
    execution_count: int = 0
    human_approved: bool | None = None
    token_usage_complete: bool = True
    error_type: str = ""

    def with_human_decision(self, approved: bool) -> "BenchmarkRecord":
        return replace(self, human_approved=approved)


class BenchmarkRunner:
    required_variants = frozenset(ArchitectureVariant)

    def __init__(self, runners: Mapping[ArchitectureVariant, object]):
        self.runners = dict(runners)
        if set(self.runners) != self.required_variants:
            raise ValueError("benchmark requires exactly A, B, and C runners")

    def run_case(self, case: BenchmarkCase) -> tuple[BenchmarkRecord, ...]:
        fingerprint = case.controls.fingerprint()
        records = []
        for variant in ArchitectureVariant:
            runner = self.runners[variant]
            actual_retry_budget = getattr(runner, "retry_budget", case.controls.retry_budget)
            if actual_retry_budget != case.controls.retry_budget:
                raise ValueError("runner retry budget differs from frozen experiment controls")
            context = VariantContext(
                run_id=f"{case.case_id}:{variant.value}",
                report_id=case.report_id,
                request_text=case.request_text,
            )
            started = perf_counter()
            try:
                result = runner.run(context)
            except GenerationError as exc:
                latency_ms = (perf_counter() - started) * 1000
                records.append(BenchmarkRecord(
                    case_id=case.case_id,
                    variant=variant,
                    controls_fingerprint=fingerprint,
                    state="failed",
                    total_tokens=sum(item.total_tokens for item in exc.usages),
                    latency_ms=latency_ms,
                    retries=exc.retries,
                    token_usage_complete=exc.usage_complete,
                    error_type=type(exc).__name__,
                ))
                continue
            latency_ms = (perf_counter() - started) * 1000
            if result.variant is not variant:
                raise ValueError("runner returned a different architecture variant")
            records.append(
                BenchmarkRecord(
                    case_id=case.case_id,
                    variant=variant,
                    controls_fingerprint=fingerprint,
                    state=result.state,
                    total_tokens=result.total_tokens,
                    latency_ms=latency_ms,
                    retries=result.retries,
                    token_usage_complete=result.usage_complete,
                )
            )
        return tuple(records)
