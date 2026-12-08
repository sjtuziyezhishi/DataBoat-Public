import hashlib
import json
from dataclasses import replace
from datetime import datetime, timezone

from report_agent.domain.artifacts import HumanDecision, ReportSpec, SQLCandidate

from .models import SQLPolicy


class AuthorizationError(PermissionError): pass
class SchemaMismatchError(RuntimeError): pass


def _fingerprint(spec: ReportSpec) -> str:
    return hashlib.sha256(json.dumps(spec.to_dict(), sort_keys=True).encode()).hexdigest()


class PolicyService:
    def __init__(self): self._versions: dict[str, list[SQLPolicy]] = {}; self._by_report = {}

    def publish_exact(self, spec: ReportSpec, candidate: SQLCandidate, datasource: str, schema_hash: str,
                      parameter_schema: dict[str, str], required_permissions: set[str],
                      decision: HumanDecision | None, regression_evidence_refs: tuple[str, ...]) -> SQLPolicy:
        if decision is None or decision.decision != "approved" or decision.report_id != spec.report_id:
            raise ValueError("an authorized approval for this report is required")
        if not regression_evidence_refs: raise ValueError("regression evidence is required")
        policy_id = f"exact:{spec.report_id}"; versions = self._versions.setdefault(policy_id, [])
        policy = SQLPolicy(policy_id, len(versions)+1, spec.report_id, _fingerprint(spec), datasource,
                           schema_hash, dict(parameter_schema), frozenset(required_permissions), candidate.sql,
                           tuple(regression_evidence_refs), decision.reviewer_id,
                           datetime.now(timezone.utc).isoformat())
        versions.append(policy); self._by_report[spec.report_id] = policy
        return policy

    def resolve(self, report_id: str, current_schema_hash: str, user_permissions: set[str]) -> SQLPolicy:
        policy = self._by_report[report_id]
        if policy.schema_hash != current_schema_hash: raise SchemaMismatchError("policy disabled by schema mismatch")
        if not policy.required_permissions.issubset(user_permissions): raise AuthorizationError("current user is not authorized")
        return policy

    def rollback(self, policy_id: str, version: int) -> SQLPolicy:
        versions = self._versions[policy_id]
        source = next(p for p in versions if p.version == version)
        restored = replace(source, version=len(versions)+1, approved_at=datetime.now(timezone.utc).isoformat())
        versions.append(restored); self._by_report[restored.report_id] = restored
        return restored
