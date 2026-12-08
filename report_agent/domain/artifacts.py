"""Immutable, JSON-safe handoff artifacts for the report pipeline."""

from dataclasses import asdict, dataclass
import re
from typing import Any

from .validation import require_non_negative, require_text, require_version, tuple_of_text


class ArtifactMixin:
    """Serialize artifacts without exposing implementation-specific objects."""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DecisionClaim(ArtifactMixin):
    """A concise public claim linked to replayable evidence."""

    stage: str
    claim: str
    evidence_refs: tuple[str, ...]
    severity: str = "info"

    def __post_init__(self) -> None:
        require_text(self.stage, "stage")
        require_text(self.claim, "claim")
        refs = tuple_of_text(self.evidence_refs, "evidence_refs")
        if not refs:
            raise ValueError("evidence_refs must not be empty")
        object.__setattr__(self, "evidence_refs", refs)
        if self.severity not in {"info", "warning", "error"}:
            raise ValueError("severity must be info, warning, or error")


@dataclass(frozen=True)
class DecisionTrace(ArtifactMixin):
    """Public decision record; intentionally excludes private model reasoning."""

    report_id: str
    claims: tuple[DecisionClaim, ...]
    version: int = 1

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        claims = tuple(self.claims)
        if not claims:
            raise ValueError("claims must not be empty")
        if not all(isinstance(claim, DecisionClaim) for claim in claims):
            raise ValueError("claims must contain DecisionClaim values")
        object.__setattr__(self, "claims", claims)
        require_version(self.version)


@dataclass(frozen=True)
class ReportSpec(ArtifactMixin):
    report_id: str
    source_mode: str
    target_system: str
    request_text: str = ""
    source_report_id: str = ""
    version: int = 1

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        require_text(self.source_mode, "source_mode")
        require_text(self.target_system, "target_system")
        require_version(self.version)


@dataclass(frozen=True)
class IdentifierHypothesis(ArtifactMixin):
    """A public, evidence-cited proposal for one physical SQL identifier."""

    identifier_kind: str
    physical_identifier: str
    evidence_refs: tuple[str, ...]
    role: str
    confidence: str
    rationale: str
    failure_impact: str

    def __post_init__(self) -> None:
        if self.identifier_kind not in {"table", "column"}:
            raise ValueError("identifier_kind must be table or column")
        require_text(self.physical_identifier, "physical_identifier")
        refs = tuple_of_text(self.evidence_refs, "evidence_refs")
        if not refs:
            raise ValueError("evidence_refs must not be empty")
        object.__setattr__(self, "evidence_refs", refs)
        if self.role not in {"measure", "dimension", "filter", "date", "join_key", "order"}:
            raise ValueError("unsupported identifier hypothesis role")
        if self.confidence not in {"high", "medium", "low"}:
            raise ValueError("confidence must be high, medium, or low")
        require_text(self.rationale, "rationale")
        require_text(self.failure_impact, "failure_impact")
        if self.identifier_kind == "column":
            parts = re.findall(r"(?:\[[^\]]+\]|[A-Za-z_][A-Za-z0-9_$#]*)", self.physical_identifier)
            if len(parts) < 2:
                raise ValueError("column physical_identifier must be table-qualified")


@dataclass(frozen=True)
class QueryPlan(ArtifactMixin):
    report_id: str
    steps: tuple[str, ...]
    schema_refs: tuple[str, ...] = ()
    mapping_evidence_refs: tuple[str, ...] = ()
    identifier_hypotheses: tuple[IdentifierHypothesis, ...] = ()
    version: int = 1

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        object.__setattr__(self, "steps", tuple_of_text(self.steps, "steps"))
        object.__setattr__(self, "schema_refs", tuple_of_text(self.schema_refs, "schema_refs"))
        object.__setattr__(
            self,
            "mapping_evidence_refs",
            tuple_of_text(self.mapping_evidence_refs, "mapping_evidence_refs"),
        )
        hypotheses = tuple(self.identifier_hypotheses)
        if not all(isinstance(item, IdentifierHypothesis) for item in hypotheses):
            raise ValueError("identifier_hypotheses must contain IdentifierHypothesis values")
        object.__setattr__(self, "identifier_hypotheses", hypotheses)
        require_version(self.version)


@dataclass(frozen=True)
class SQLCandidate(ArtifactMixin):
    report_id: str
    sql: str
    dialect: str = "unknown"
    assumptions: tuple[str, ...] = ()
    version: int = 1

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        require_text(self.sql, "sql")
        require_text(self.dialect, "dialect")
        object.__setattr__(self, "assumptions", tuple_of_text(self.assumptions, "assumptions"))
        require_version(self.version)


@dataclass(frozen=True)
class ExecutionRecord(ArtifactMixin):
    report_id: str
    execution_id: str
    source: str
    status: str
    result_ref: str = ""
    row_count: int = 0
    error_code: str = ""
    version: int = 1

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        require_text(self.execution_id, "execution_id")
        require_text(self.source, "source")
        require_text(self.status, "status")
        require_non_negative(self.row_count, "row_count")
        require_version(self.version)


@dataclass(frozen=True)
class ReviewEvidence(ArtifactMixin):
    report_id: str
    verdict: str
    checks: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    execution_refs: tuple[str, ...] = ()
    version: int = 1

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        require_text(self.verdict, "verdict")
        object.__setattr__(self, "checks", tuple_of_text(self.checks, "checks"))
        object.__setattr__(self, "notes", tuple_of_text(self.notes, "notes"))
        object.__setattr__(
            self, "execution_refs", tuple_of_text(self.execution_refs, "execution_refs")
        )
        require_version(self.version)


@dataclass(frozen=True)
class HumanDecision(ArtifactMixin):
    report_id: str
    decision: str
    reviewer_id: str
    comment: str = ""
    version: int = 1

    def __post_init__(self) -> None:
        require_text(self.report_id, "report_id")
        require_text(self.decision, "decision")
        if self.decision == "approved":
            require_text(self.reviewer_id, "reviewer_id")
        require_version(self.version)


@dataclass(frozen=True)
class ModelUsage(ArtifactMixin):
    stage: str
    input_tokens: int
    output_tokens: int
    model: str = ""
    version: int = 1

    def __post_init__(self) -> None:
        require_text(self.stage, "stage")
        require_non_negative(self.input_tokens, "input_tokens")
        require_non_negative(self.output_tokens, "output_tokens")
        require_version(self.version)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens
