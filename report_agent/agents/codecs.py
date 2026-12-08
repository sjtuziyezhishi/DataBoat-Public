"""Explicit JSON contracts for artifacts produced by Codex stages."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Generic, Mapping, TypeVar
from report_agent.agents.generation_contract import validate_collection_constraints

from report_agent.domain.artifacts import (
    DecisionClaim,
    DecisionTrace,
    IdentifierHypothesis,
    QueryPlan,
    ReportSpec,
    ReviewEvidence,
    SQLCandidate,
)
from report_agent.evidence.models import EvidenceSelection
from report_agent.orchestration.variants import MonolithicProposal, SupervisorDecision
from report_agent.review.models import ReviewPlan, ReviewProbe

T = TypeVar("T")


@dataclass(frozen=True)
class ArtifactCodec(Generic[T]):
    name: str
    schema: dict[str, Any]
    decoder: Callable[[Mapping[str, Any]], T]

    def decode(self, value: Mapping[str, Any]) -> T:
        if not isinstance(value, Mapping):
            raise ValueError(f"{self.name} must be an object")
        validate_collection_constraints(value, self.schema)
        return self.decoder(value)


def _object(properties: dict[str, Any], required: tuple[str, ...] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required or tuple(properties)),
        "additionalProperties": False,
    }


TEXT = {"type": "string"}
VERSION = {"type": "integer", "minimum": 1}
TEXTS = {"type": "array", "items": TEXT}
EVIDENCE_REFS = {"type": "array", "items": TEXT, "minItems": 1}

IDENTIFIER_HYPOTHESIS_SCHEMA = _object({
    "identifier_kind": {"type": "string", "enum": ["table", "column"]},
    "physical_identifier": TEXT,
    "evidence_refs": EVIDENCE_REFS,
    "role": {
        "type": "string",
        "enum": ["measure", "dimension", "filter", "date", "join_key", "order"],
    },
    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    "rationale": TEXT,
    "failure_impact": TEXT,
})

REPORT_SPEC_SCHEMA = _object({
    "report_id": TEXT,
    "source_mode": {"type": "string", "enum": ["migration", "online"]},
    "target_system": {"type": "string", "enum": ["U8", "U9"]},
    "request_text": TEXT,
    "source_report_id": TEXT,
    "version": VERSION,
})
QUERY_PLAN_SCHEMA = _object({
    "report_id": TEXT,
    "steps": TEXTS,
    "schema_refs": TEXTS,
    "mapping_evidence_refs": TEXTS,
    "identifier_hypotheses": {
        "type": "array", "items": IDENTIFIER_HYPOTHESIS_SCHEMA,
    },
    "version": VERSION,
})
SQL_CANDIDATE_SCHEMA = _object({
    "report_id": TEXT,
    "sql": TEXT,
    "dialect": {"type": "string", "enum": ["tsql"]},
    "assumptions": TEXTS,
    "version": VERSION,
})
REVIEW_EVIDENCE_SCHEMA = _object({
    "report_id": TEXT,
    "verdict": {"type": "string", "enum": ["pass", "fail", "needs_human", "blocked"]},
    "checks": TEXTS,
    "notes": TEXTS,
    "execution_refs": TEXTS,
    "version": VERSION,
})
DECISION_CLAIM_SCHEMA = _object({
    "stage": TEXT,
    "claim": TEXT,
    "evidence_refs": EVIDENCE_REFS,
    "severity": {"type": "string", "enum": ["info", "warning", "error"]},
})
DECISION_TRACE_SCHEMA = _object({
    "report_id": TEXT,
    "claims": {"type": "array", "items": DECISION_CLAIM_SCHEMA, "minItems": 1},
    "version": VERSION,
})
SUPERVISOR_DECISION_SCHEMA = _object({
    "specialists": {
        "type": "array",
        "items": {"type": "string", "enum": ["planner", "worker", "reviewer"]},
        "minItems": 3,
        "maxItems": 3,
    },
    "evidence_ref": TEXT,
})
MONOLITHIC_PROPOSAL_SCHEMA = _object({
    "report_spec": REPORT_SPEC_SCHEMA,
    "query_plan": QUERY_PLAN_SCHEMA,
    "sql_candidate": SQL_CANDIDATE_SCHEMA,
    "review_evidence": REVIEW_EVIDENCE_SCHEMA,
    "decision_trace": DECISION_TRACE_SCHEMA,
})
EVIDENCE_SELECTION_SCHEMA = _object({
    "report_id": TEXT,
    "candidate_snapshot_hash": TEXT,
    "selected_schema_refs": TEXTS,
    "selected_mapping_refs": TEXTS,
    "selected_skill_refs": TEXTS,
    "unresolved_questions": TEXTS,
    "evidence_refs": TEXTS,
})
REVIEW_PROBE_SCHEMA = _object({
    "probe_id": {"type": "string", "minLength": 1},
    "claim": {"type": "string", "minLength": 1},
    "sql": {"type": "string", "minLength": 1},
    "evidence_refs": {"type": "array", "items": TEXT, "minItems": 1},
    "comparison": {"type": "string", "minLength": 1},
    "max_rows": {"type": "integer", "minimum": 1},
    "timeout_seconds": {"type": "integer", "minimum": 1},
})
REVIEW_PLAN_SCHEMA = _object({
    "report_id": TEXT,
    "probes": {"type": "array", "items": REVIEW_PROBE_SCHEMA, "minItems": 1},
    "source": {"type": "string", "enum": ["u9-review"]},
})


def _keys(value: Mapping[str, Any], expected: set[str]) -> None:
    actual = set(value)
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise ValueError(f"object keys mismatch; missing={missing}, extra={extra}")


def _texts(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"{name} must be an array of strings")
    return tuple(value)


def _report_spec(value: Mapping[str, Any]) -> ReportSpec:
    _keys(value, set(REPORT_SPEC_SCHEMA["properties"]))
    if value["source_mode"] not in {"migration", "online"}:
        raise ValueError("unsupported source_mode")
    if value["target_system"] not in {"U8", "U9"}:
        raise ValueError("unsupported target_system")
    return ReportSpec(
        value["report_id"], value["source_mode"], value["target_system"],
        value["request_text"], value["source_report_id"], value["version"],
    )


def _query_plan(value: Mapping[str, Any]) -> QueryPlan:
    _keys(value, set(QUERY_PLAN_SCHEMA["properties"]))
    hypotheses = []
    if not isinstance(value["identifier_hypotheses"], list):
        raise ValueError("identifier_hypotheses must be an array")
    for item in value["identifier_hypotheses"]:
        if not isinstance(item, Mapping):
            raise ValueError("identifier hypothesis must be an object")
        _keys(item, set(IDENTIFIER_HYPOTHESIS_SCHEMA["properties"]))
        hypotheses.append(IdentifierHypothesis(
            item["identifier_kind"], item["physical_identifier"],
            _texts(item["evidence_refs"], "evidence_refs"), item["role"],
            item["confidence"], item["rationale"], item["failure_impact"],
        ))
    return QueryPlan(
        report_id=value["report_id"], steps=_texts(value["steps"], "steps"),
        schema_refs=_texts(value["schema_refs"], "schema_refs"),
        mapping_evidence_refs=_texts(
            value["mapping_evidence_refs"], "mapping_evidence_refs"
        ),
        identifier_hypotheses=tuple(hypotheses), version=value["version"],
    )


def _sql_candidate(value: Mapping[str, Any]) -> SQLCandidate:
    _keys(value, set(SQL_CANDIDATE_SCHEMA["properties"]))
    if value["dialect"] != "tsql":
        raise ValueError("unsupported SQL dialect")
    return SQLCandidate(
        value["report_id"], value["sql"], value["dialect"],
        _texts(value["assumptions"], "assumptions"), value["version"],
    )


def _review_evidence(value: Mapping[str, Any]) -> ReviewEvidence:
    _keys(value, set(REVIEW_EVIDENCE_SCHEMA["properties"]))
    if value["verdict"] not in {"pass", "fail", "needs_human", "blocked"}:
        raise ValueError("unsupported review verdict")
    return ReviewEvidence(
        value["report_id"], value["verdict"], _texts(value["checks"], "checks"),
        _texts(value["notes"], "notes"),
        _texts(value["execution_refs"], "execution_refs"), value["version"],
    )


def _decision_trace(value: Mapping[str, Any]) -> DecisionTrace:
    _keys(value, set(DECISION_TRACE_SCHEMA["properties"]))
    claims = []
    if not isinstance(value["claims"], list):
        raise ValueError("claims must be an array")
    for item in value["claims"]:
        if not isinstance(item, Mapping):
            raise ValueError("claim must be an object")
        _keys(item, set(DECISION_CLAIM_SCHEMA["properties"]))
        claims.append(DecisionClaim(
            item["stage"], item["claim"], _texts(item["evidence_refs"], "evidence_refs"),
            item["severity"],
        ))
    return DecisionTrace(value["report_id"], tuple(claims), value["version"])


def _supervisor(value: Mapping[str, Any]) -> SupervisorDecision:
    _keys(value, set(SUPERVISOR_DECISION_SCHEMA["properties"]))
    return SupervisorDecision(_texts(value["specialists"], "specialists"), value["evidence_ref"])


def _monolithic(value: Mapping[str, Any]) -> MonolithicProposal:
    _keys(value, set(MONOLITHIC_PROPOSAL_SCHEMA["properties"]))
    proposal = MonolithicProposal(
        _report_spec(value["report_spec"]),
        _query_plan(value["query_plan"]),
        _sql_candidate(value["sql_candidate"]),
        _review_evidence(value["review_evidence"]),
        _decision_trace(value["decision_trace"]),
    )
    report_ids = {
        proposal.report_spec.report_id,
        proposal.query_plan.report_id,
        proposal.sql_candidate.report_id,
        proposal.review_evidence.report_id,
        proposal.decision_trace.report_id,
    }
    if len(report_ids) != 1:
        raise ValueError("monolithic proposal report IDs must match")
    return proposal


def _evidence_selection(value: Mapping[str, Any]) -> EvidenceSelection:
    _keys(value, set(EVIDENCE_SELECTION_SCHEMA["properties"]))
    return EvidenceSelection(
        value["report_id"], value["candidate_snapshot_hash"],
        _texts(value["selected_schema_refs"], "selected_schema_refs"),
        _texts(value["selected_mapping_refs"], "selected_mapping_refs"),
        _texts(value["selected_skill_refs"], "selected_skill_refs"),
        _texts(value["unresolved_questions"], "unresolved_questions"),
        _texts(value["evidence_refs"], "evidence_refs"),
    )


def _review_plan(value: Mapping[str, Any]) -> ReviewPlan:
    _keys(value, set(REVIEW_PLAN_SCHEMA["properties"]))
    if value["source"] != "u9-review":
        raise ValueError("review source must be u9-review")
    if not isinstance(value["probes"], list):
        raise ValueError("probes must be an array")
    probes = []
    for item in value["probes"]:
        if not isinstance(item, Mapping):
            raise ValueError("review probe must be an object")
        _keys(item, set(REVIEW_PROBE_SCHEMA["properties"]))
        probes.append(ReviewProbe(
            item["probe_id"], item["claim"], item["sql"],
            _texts(item["evidence_refs"], "evidence_refs"), item["comparison"],
            item["max_rows"], item["timeout_seconds"],
        ))
    return ReviewPlan(value["report_id"], tuple(probes), value["source"])


REPORT_SPEC_CODEC = ArtifactCodec("ReportSpec", REPORT_SPEC_SCHEMA, _report_spec)
QUERY_PLAN_CODEC = ArtifactCodec("QueryPlan", QUERY_PLAN_SCHEMA, _query_plan)
SQL_CANDIDATE_CODEC = ArtifactCodec("SQLCandidate", SQL_CANDIDATE_SCHEMA, _sql_candidate)
REVIEW_EVIDENCE_CODEC = ArtifactCodec(
    "ReviewEvidence", REVIEW_EVIDENCE_SCHEMA, _review_evidence
)
DECISION_TRACE_CODEC = ArtifactCodec("DecisionTrace", DECISION_TRACE_SCHEMA, _decision_trace)
SUPERVISOR_DECISION_CODEC = ArtifactCodec(
    "SupervisorDecision", SUPERVISOR_DECISION_SCHEMA, _supervisor
)
MONOLITHIC_PROPOSAL_CODEC = ArtifactCodec(
    "MonolithicProposal", MONOLITHIC_PROPOSAL_SCHEMA, _monolithic
)
EVIDENCE_SELECTION_CODEC = ArtifactCodec(
    "EvidenceSelection", EVIDENCE_SELECTION_SCHEMA, _evidence_selection
)
REVIEW_PLAN_CODEC = ArtifactCodec("ReviewPlan", REVIEW_PLAN_SCHEMA, _review_plan)
