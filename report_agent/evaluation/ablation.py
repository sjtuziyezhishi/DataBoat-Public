"""Run the two-layer Data Expert × architecture ablation matrix."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable

from report_agent.agents.base import GenerationError
from report_agent.evaluation.cases import BenchmarkCase
from report_agent.evidence.preparation import DataPreparationMode, EvidencePreparationService
from report_agent.orchestration.variants import ArchitectureVariant, VariantContext


@dataclass(frozen=True)
class AblationRecord:
    case_id: str
    controls_fingerprint: str
    preparation_mode: str
    architecture: ArchitectureVariant
    candidate_snapshot_hash: str
    evidence_pack_hash: str
    state: str
    shared_preparation_tokens: int
    amortized_preparation_tokens: float
    generation_tokens: int
    standalone_total_tokens: int
    amortized_total_tokens: float
    preparation_retries: int
    generation_retries: int
    retries: int
    token_usage_complete: bool
    error_type: str = ""
    human_approved: bool | None = None

    def with_human_decision(self, approved: bool) -> "AblationRecord":
        return replace(self, human_approved=approved)


class AblationMatrixRunner:
    """Prepare each upper arm once, then reuse it across A/B/C."""

    def __init__(
        self,
        preparation_service: EvidencePreparationService,
        architecture_runner_factory: Callable,
    ):
        self.preparation_service = preparation_service
        self.architecture_runner_factory = architecture_runner_factory

    def run_case(self, case: BenchmarkCase) -> tuple[AblationRecord, ...]:
        if self.preparation_service.retry_budget(DataPreparationMode.EXPERT) != case.controls.retry_budget:
            raise ValueError("Data Expert retry budget differs from frozen experiment controls")
        candidates = self.preparation_service.retrieve(case.report_id, case.request_text)
        if candidates.schema_hash != case.controls.schema_hash:
            raise ValueError("prepared schema differs from frozen experiment controls")
        if candidates.snapshot_hash != case.controls.evidence_hash:
            raise ValueError("candidate snapshot differs from frozen experiment controls")
        controls_fingerprint = case.controls.fingerprint()

        prepared = {
            DataPreparationMode.PLANNER_DIRECT: self.preparation_service.prepare_candidates(
                DataPreparationMode.PLANNER_DIRECT, candidates, case.request_text
            )
        }
        preparation_errors = {}
        try:
            prepared[DataPreparationMode.EXPERT] = self.preparation_service.prepare_candidates(
                DataPreparationMode.EXPERT, candidates, case.request_text
            )
        except GenerationError as exc:
            preparation_errors[DataPreparationMode.EXPERT] = exc

        records = []
        for mode in (DataPreparationMode.EXPERT, DataPreparationMode.PLANNER_DIRECT):
            if mode in preparation_errors:
                exc = preparation_errors[mode]
                shared_tokens = sum(usage.total_tokens for usage in exc.usages)
                amortized = shared_tokens / len(ArchitectureVariant)
                for architecture in ArchitectureVariant:
                    records.append(AblationRecord(
                        case.case_id, controls_fingerprint, mode.value, architecture,
                        candidates.snapshot_hash, "", "failed",
                        shared_tokens, amortized, 0, shared_tokens, amortized,
                        exc.retries, 0, exc.retries, exc.usage_complete,
                        type(exc).__name__,
                    ))
                continue
            preparation = prepared[mode]
            shared_tokens = preparation.total_tokens
            amortized = shared_tokens / len(ArchitectureVariant)
            for architecture in ArchitectureVariant:
                runner = self.architecture_runner_factory(architecture, preparation.pack)
                if getattr(runner, "retry_budget", None) != case.controls.retry_budget:
                    raise ValueError("architecture retry budget differs from frozen controls")
                try:
                    result = runner.run(VariantContext(
                        run_id=f"{case.case_id}:{mode.value}:{architecture.value}",
                        report_id=case.report_id,
                        request_text=case.request_text,
                    ))
                except GenerationError as exc:
                    generation_tokens = sum(usage.total_tokens for usage in exc.usages)
                    records.append(AblationRecord(
                        case.case_id, controls_fingerprint, mode.value, architecture,
                        preparation.candidates.snapshot_hash, preparation.pack.pack_hash,
                        "failed", shared_tokens, amortized, generation_tokens,
                        shared_tokens + generation_tokens,
                        amortized + generation_tokens,
                        preparation.retries, exc.retries,
                        preparation.retries + exc.retries,
                        preparation.usage_complete and exc.usage_complete,
                        type(exc).__name__,
                    ))
                    continue
                if result.variant is not architecture:
                    raise ValueError("runner returned a different architecture variant")
                generation_tokens = result.total_tokens
                records.append(AblationRecord(
                    case.case_id,
                    controls_fingerprint,
                    mode.value,
                    architecture,
                    preparation.candidates.snapshot_hash,
                    preparation.pack.pack_hash,
                    result.state,
                    shared_tokens,
                    amortized,
                    generation_tokens,
                    shared_tokens + generation_tokens,
                    amortized + generation_tokens,
                    preparation.retries,
                    result.retries,
                    preparation.retries + result.retries,
                    preparation.usage_complete and result.usage_complete,
                ))
        return tuple(records)
