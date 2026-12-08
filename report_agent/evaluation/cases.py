"""Frozen benchmark cases and experiment controls."""

from dataclasses import asdict, dataclass
import hashlib
import json

from report_agent.domain.validation import require_non_negative, require_text


@dataclass(frozen=True)
class ExperimentControls:
    model: str
    schema_hash: str
    evidence_hash: str
    retry_budget: int
    execution_budget: int

    def __post_init__(self) -> None:
        require_text(self.model, "model")
        require_text(self.schema_hash, "schema_hash")
        require_text(self.evidence_hash, "evidence_hash")
        require_non_negative(self.retry_budget, "retry_budget")
        require_non_negative(self.execution_budget, "execution_budget")

    def fingerprint(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BenchmarkCase:
    case_id: str
    report_id: str
    request_text: str
    controls: ExperimentControls

    def __post_init__(self) -> None:
        require_text(self.case_id, "case_id")
        require_text(self.report_id, "report_id")
        require_text(self.request_text, "request_text")
