"""Allowlisted model views; the complete execution package stays private."""
from copy import deepcopy
import hashlib
import json
import re


def validate_requirement(requirement):
    required = {"report_id", "dataset_name", "source_u8_sql", "parameter_names", "runtime_parameters"}
    optional = {"dataset_id", "source_cpt_sha256", "execution_scope", "approved_decisions"}
    if not isinstance(requirement, dict) or not required <= set(requirement) or set(requirement) - required - optional:
        raise ValueError("original business requirement required; generation QueryPlan is forbidden")
    if any(not isinstance(requirement[key], str) or not requirement[key].strip()
           for key in ("report_id", "dataset_name", "source_u8_sql")):
        raise ValueError("original report identity, dataset name and U8 requirement required")
    names = requirement["parameter_names"]
    if not isinstance(names, (list, tuple)) or any(not isinstance(n, str) or not n for n in names) or len(set(names)) != len(names):
        raise ValueError("unique original parameter names required")
    values = requirement["runtime_parameters"]
    if not isinstance(values, dict) or set(values) != set(names) or any(not isinstance(v, str) for v in values.values()):
        raise ValueError("runtime values must match original parameter names")
    if "dataset_id" in requirement and (not isinstance(requirement["dataset_id"], str) or not requirement["dataset_id"]):
        raise ValueError("dataset identity required")
    if "source_cpt_sha256" in requirement and not re.fullmatch(r"[a-f0-9]{64}", requirement["source_cpt_sha256"]):
        raise ValueError("source CPT hash required")
    scope = requirement.get("execution_scope", {})
    if not isinstance(scope, dict) or set(scope) - {"organization_codes", "minimum_business_date", "maximum_business_date", "balance_basis"}:
        raise ValueError("only neutral execution scope fields allowed")
    for key, value in scope.items():
        if key == "organization_codes":
            if not isinstance(value, list) or any(not isinstance(item, str) or not item for item in value):
                raise ValueError("organization codes must be strings")
        elif not isinstance(value, str) or not value:
            raise ValueError("execution scope values must be strings")
    decisions = requirement.get("approved_decisions", [])
    if not isinstance(decisions, list):
        raise ValueError("approved decisions must be a list")
    identities = set()
    for decision in decisions:
        if (not isinstance(decision, dict)
                or set(decision) != {"decision_id", "instruction", "authorization_ref", "temporary"}
                or any(not isinstance(decision[key], str) or not decision[key].strip()
                       for key in ("decision_id", "instruction", "authorization_ref"))
                or type(decision["temporary"]) is not bool):
            raise ValueError("approved decisions require explicit authorization and temporary status")
        if decision["decision_id"] in identities:
            raise ValueError("approved decision identities must be unique")
        identities.add(decision["decision_id"])
    result = deepcopy(requirement)
    result["parameter_names"] = sorted(names)
    result["execution_scope"] = deepcopy(scope)
    return result


def requirement_hash(requirement):
    return model_input_hash(validate_requirement(requirement))


def _view(value, keys):
    if not isinstance(value, dict):
        raise ValueError("structured review object required")
    return {key: deepcopy(value[key]) for key in keys if key in value}


def review_model_payload(package, requirement, rubric):
    requirement = validate_requirement(requirement)
    if package.get("report_id") != requirement["report_id"]:
        raise ValueError("review package and original requirement report IDs differ")
    if package.get("lineage_report", {}).get("review_requirement_sha256") != requirement_hash(requirement):
        raise ValueError("executed package original requirement or parameters hash mismatch")
    execution_keys = ("execution_id", "probe_id", "status", "row_count", "truncated", "columns", "aggregates", "result_ref", "sql_sha256")
    probe_keys = ("probe_id", "claim", "sql", "evidence_refs", "comparison", "max_rows", "timeout_seconds")
    check_keys = ("check_id", "status", "actual", "expected", "tolerance", "execution_refs", "note")
    view = _view(package, ("report_id", "candidate_hash", "package_hash"))
    view["candidate_execution"] = _view(package.get("candidate_execution", {}), execution_keys)
    view["probe_executions"] = [_view(item, execution_keys) for item in package.get("probe_executions", ())]
    plan = _view(package.get("review_plan", {}), ("report_id", "source"))
    plan["probes"] = [_view(item, probe_keys) for item in package.get("review_plan", {}).get("probes", ())]
    view["review_plan"] = plan
    view["checks"] = [_view(item, check_keys) for item in package.get("checks", ())]
    return {
        "review_package": view,
        "original_business_requirement": requirement,
        "review_rubric": list(rubric),
        "boundary": (
            "Allowlisted view of the private immutable package; package_hash identifies the original, "
            "not these projected bytes. Generation Evidence, QueryPlan, lineage explanations and "
            "candidate SQL are excluded. Independent probe SQL is the reviewer's own work. "
            "Missing evidence remains inconclusive and can accompany an available-data "
            "candidate to human review. It is not a demonstrated contradiction or full "
            "business approval. Human approval remains mandatory."
            " User-authorized approved_decisions are original requirement policies, not generation evidence."
            " Respect temporary policies without requesting duplicate authorization; independently verify"
            " their actual implementation, and do not treat them as permanent semantic equivalence."
        ),
    }


def model_input_hash(payload):
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()
