"""Synthetic adversarial checks for the reserved generation-only metadata channel."""
from copy import deepcopy
from hashlib import sha256
import json
import pytest
from core.semantics.source_context import validate_source_context
from report_agent.orchestration.codex_factory import CodexAgentContext

REF = "schema:u9:column:dbo.SyntheticLine.Quantity"
FOREIGN = "schema:u9:column:dbo.Unselected.Amount"


def sign(value):
    body = {k: v for k, v in value.items() if k != "sha256"}
    value["sha256"] = sha256(json.dumps(body, ensure_ascii=False, sort_keys=True,
                                      separators=(",", ":")).encode()).hexdigest()
    return value


def packet():
    return sign({"version": 1, "source": {"manifest_sha256": "a" * 64,
                 "release": "2026-12-02"}, "schema_refs": [REF], "topics": [],
                 "field_bindings": [{"schema_ref": REF, "property_kind": "scalar"}],
                 "variants": [{"id": "v", "formula": "Line.Quantity"}], "view_context": []})


@pytest.mark.parametrize("role", ["reviewer", "supervisor", "requirement", None])
def test_private_source_cannot_restore_reserved_context_for_excluded_role(role):
    p = packet()
    context = CodexAgentContext("r", "cpt", "u9", evidence={"source_semantic_context": p,
        "schema_records": [{"ref_id": REF}]}, private_source={"source_semantic_context": p})
    assert "source_semantic_context" not in context.to_dict(role)["evidence"]


def test_private_source_alone_cannot_supply_reserved_context():
    context = CodexAgentContext("r", "cpt", "u9", evidence={"schema_records": [{"ref_id": REF}]},
                               private_source={"source_semantic_context": packet()})
    assert "source_semantic_context" not in context.to_dict("monolithic")["evidence"]


def test_private_source_cannot_replace_reserved_evidence_packet():
    p = packet()
    context = CodexAgentContext("r", "cpt", "u9", evidence={"source_semantic_context": p,
        "schema_records": [{"ref_id": REF}]}, private_source={"source_semantic_context": {"poison": True}})
    assert context.to_dict("monolithic")["evidence"]["source_semantic_context"] == p


@pytest.mark.parametrize("section,nested", [
    ("variants", {"id": "v", "registered_inputs": [{"schema_ref": FOREIGN}]}),
    ("view_context", {"object": "dbo.SyntheticLine", "fields": [{"schema_ref": FOREIGN}]}),
])
def test_nested_physical_references_cannot_escape_declared_scope(section, nested):
    p = packet()
    p[section] = [nested]
    sign(p)
    with pytest.raises(ValueError):
        validate_source_context(p, [REF])


def test_validation_returns_detached_metadata():
    p = packet()
    out = validate_source_context(p, [REF])
    out["variants"][0]["formula"] = "changed"
    assert p["variants"][0]["formula"] == "Line.Quantity"
