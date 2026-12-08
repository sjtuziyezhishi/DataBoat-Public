from dataclasses import dataclass
from typing import Mapping


@dataclass(frozen=True)
class SQLPolicy:
    policy_id: str
    version: int
    report_id: str
    report_spec_fingerprint: str
    datasource: str
    schema_hash: str
    parameter_schema: Mapping[str, str]
    required_permissions: frozenset[str]
    sql_template: str
    regression_evidence_refs: tuple[str, ...]
    reviewer_id: str
    approved_at: str
    status: str = "active"


@dataclass(frozen=True)
class FamilyPolicy:
    family_id: str
    source_policy_ids: tuple[str, ...]
    parameter_schema: Mapping[str, str]
    status: str = "pending"
    reviewer_id: str = ""
