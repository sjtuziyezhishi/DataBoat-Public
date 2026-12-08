"""Controlled A/B/C orchestration variants over shared report artifacts."""

from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Mapping

from report_agent.agents.base import GenerationError
from report_agent.domain.artifacts import (
    DecisionTrace,
    ModelUsage,
    QueryPlan,
    ReportSpec,
    ReviewEvidence,
    SQLCandidate,
)
from report_agent.domain.validation import require_text, tuple_of_text


class ArchitectureVariant(str, Enum):
    PIPELINE_A = "pipeline_a"
    SUPERVISOR_B = "supervisor_b"
    MONOLITHIC_C = "monolithic_c"


@dataclass(frozen=True)
class VariantContext:
    run_id: str
    report_id: str
    request_text: str

    def __post_init__(self) -> None:
        require_text(self.run_id, "run_id")
        require_text(self.report_id, "report_id")
        require_text(self.request_text, "request_text")


@dataclass(frozen=True)
class PlanningInput:
    report_spec: ReportSpec


@dataclass(frozen=True)
class WorkerInput:
    report_spec: ReportSpec
    query_plan: QueryPlan


@dataclass(frozen=True)
class ReviewInput:
    report_spec: ReportSpec
    query_plan: QueryPlan
    sql_candidate: SQLCandidate


@dataclass(frozen=True)
class ArtifactBundle:
    report_spec: ReportSpec
    query_plan: QueryPlan
    sql_candidate: SQLCandidate
    review_evidence: ReviewEvidence
    decision_trace: DecisionTrace


@dataclass(frozen=True)
class VariantRunResult:
    variant: ArchitectureVariant
    state: str
    bundle: ArtifactBundle
    usages: tuple[ModelUsage, ...]
    selected_stages: tuple[str, ...]
    retries: int = 0
    usage_complete: bool = True
    validation_errors: tuple[str, ...] = ()
    rejected_artifacts: tuple[Any, ...] = ()

    @property
    def total_tokens(self) -> int:
        return sum(usage.total_tokens for usage in self.usages)


@dataclass(frozen=True)
class SupervisorDecision:
    specialists: tuple[str, ...]
    evidence_ref: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "specialists", tuple(self.specialists))
        require_text(self.evidence_ref, "evidence_ref")


@dataclass(frozen=True)
class MonolithicProposal:
    report_spec: ReportSpec
    query_plan: QueryPlan
    sql_candidate: SQLCandidate
    review_evidence: ReviewEvidence
    decision_trace: DecisionTrace

    def to_bundle(self) -> ArtifactBundle:
        return ArtifactBundle(
            self.report_spec,
            self.query_plan,
            self.sql_candidate,
            self.review_evidence,
            self.decision_trace,
        )


def _validate_hypothesis_review(plan: QueryPlan, review: ReviewEvidence) -> None:
    if plan.identifier_hypotheses and review.verdict != "needs_human":
        raise ValueError("identifier hypotheses require needs_human review")


class PipelineARunner:
    stages = ("requirement", "planner", "worker", "reviewer")

    def __init__(self, requirement, planner, worker, reviewer, trace_builder: Callable, retry_budget: int = 0):
        self.agents = (requirement, planner, worker, reviewer)
        self.trace_builder = trace_builder
        self.retry_budget = retry_budget

    def run(self, context: VariantContext) -> VariantRunResult:
        value = context.request_text
        artifacts = []
        usages = []
        retries = 0
        usage_complete = True
        validation_errors = []
        rejected_artifacts = []
        for agent in self.agents:
            try:
                result = agent.run(value)
            except GenerationError as exc:
                exc.usages = tuple(usages) + tuple(exc.usages)
                exc.retries = retries + exc.retries
                exc.usage_complete = usage_complete and exc.usage_complete
                exc.partial_artifacts = tuple(artifacts) + tuple(
                    getattr(exc, "partial_artifacts", ())
                )
                raise
            value = result.artifact
            artifacts.append(value)
            usages.append(result.usage)
            retries += result.attempts - 1
            usage_complete = usage_complete and result.usage_complete
            validation_errors.extend(result.validation_errors)
            rejected_artifacts.extend(result.rejected_artifacts)
            if len(artifacts) == 1:
                value = PlanningInput(artifacts[0])
            elif len(artifacts) == 2:
                value = WorkerInput(artifacts[0], artifacts[1])
            elif len(artifacts) == 3:
                value = ReviewInput(artifacts[0], artifacts[1], artifacts[2])
        spec, plan, candidate, review = artifacts
        _validate_hypothesis_review(plan, review)
        trace = self.trace_builder((spec, plan, candidate, review))
        bundle = ArtifactBundle(spec, plan, candidate, review, trace)
        return VariantRunResult(
            ArchitectureVariant.PIPELINE_A,
            "awaiting_human",
            bundle,
            tuple(usages),
            self.stages,
            retries,
            usage_complete,
            tuple(validation_errors),
            tuple(rejected_artifacts),
        )


class SupervisorBRunner:
    allowed_specialists = ("planner", "worker", "reviewer")

    def __init__(
        self,
        supervisor,
        specialists: Mapping[str, object],
        initial_spec: ReportSpec | None,
        trace_builder: Callable,
        requirement=None,
        retry_budget: int = 0,
    ):
        self.supervisor = supervisor
        self.specialists = dict(specialists)
        self.initial_spec = initial_spec
        self.trace_builder = trace_builder
        self.requirement = requirement
        self.retry_budget = retry_budget

    def run(self, context: VariantContext) -> VariantRunResult:
        usages = []
        retries = 0
        usage_complete = True
        validation_errors = []
        rejected_artifacts = []
        if self.requirement is not None:
            requirement_result = self.requirement.run(context.request_text)
            initial_spec = requirement_result.artifact
            usages.append(requirement_result.usage)
            retries += requirement_result.attempts - 1
            usage_complete = usage_complete and requirement_result.usage_complete
            validation_errors.extend(requirement_result.validation_errors)
            rejected_artifacts.extend(requirement_result.rejected_artifacts)
        else:
            if self.initial_spec is None:
                raise ValueError("initial_spec or requirement agent is required")
            initial_spec = self.initial_spec

        try:
            supervisor_result = self.supervisor.run(initial_spec)
        except GenerationError as exc:
            exc.usages = tuple(usages) + tuple(exc.usages)
            exc.retries = retries + exc.retries
            exc.usage_complete = usage_complete and exc.usage_complete
            exc.partial_artifacts = tuple(getattr(exc, "partial_artifacts", ()))
            raise
        usages.append(supervisor_result.usage)
        retries += supervisor_result.attempts - 1
        usage_complete = usage_complete and supervisor_result.usage_complete
        validation_errors.extend(supervisor_result.validation_errors)
        rejected_artifacts.extend(supervisor_result.rejected_artifacts)
        decision = supervisor_result.artifact
        selected = tuple_of_text(decision.specialists, "specialists")
        if selected != self.allowed_specialists:
            raise ValueError("supervisor must select planner, worker, and reviewer in order")
        if any(name not in self.specialists for name in selected):
            raise ValueError("selected specialist is unavailable")

        value = initial_spec
        artifacts = [initial_spec]
        for name in selected:
            if name == "planner":
                value = PlanningInput(artifacts[0])
            elif name == "worker":
                value = WorkerInput(artifacts[0], artifacts[1])
            elif name == "reviewer":
                value = ReviewInput(artifacts[0], artifacts[1], artifacts[2])
            try:
                result = self.specialists[name].run(value)
            except GenerationError as exc:
                exc.usages = tuple(usages) + tuple(exc.usages)
                exc.retries = retries + exc.retries
                exc.usage_complete = usage_complete and exc.usage_complete
                exc.partial_artifacts = tuple(artifacts) + tuple(
                    getattr(exc, "partial_artifacts", ())
                )
                raise
            value = result.artifact
            artifacts.append(value)
            usages.append(result.usage)
            retries += result.attempts - 1
            usage_complete = usage_complete and result.usage_complete
            validation_errors.extend(result.validation_errors)
            rejected_artifacts.extend(result.rejected_artifacts)
        spec, plan, candidate, review = artifacts
        _validate_hypothesis_review(plan, review)
        trace = self.trace_builder((spec, plan, candidate, review), selected)
        bundle = ArtifactBundle(spec, plan, candidate, review, trace)
        return VariantRunResult(
            ArchitectureVariant.SUPERVISOR_B,
            "awaiting_human",
            bundle,
            tuple(usages),
            selected,
            retries,
            usage_complete,
            tuple(validation_errors),
            tuple(rejected_artifacts),
        )


class MonolithicCRunner:
    def __init__(self, agent, retry_budget: int = 0):
        self.agent = agent
        self.retry_budget = retry_budget

    def run(self, context: VariantContext) -> VariantRunResult:
        result = self.agent.run(context)
        proposal = result.artifact
        if not isinstance(proposal, MonolithicProposal):
            raise ValueError("monolithic agent must return MonolithicProposal")
        _validate_hypothesis_review(proposal.query_plan, proposal.review_evidence)
        return VariantRunResult(
            ArchitectureVariant.MONOLITHIC_C,
            "awaiting_human",
            proposal.to_bundle(),
            (result.usage,),
            ("monolithic",),
            result.attempts - 1,
            result.usage_complete,
            result.validation_errors,
            result.rejected_artifacts,
        )
