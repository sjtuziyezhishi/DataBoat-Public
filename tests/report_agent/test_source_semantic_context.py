import copy
import hashlib
import json
import pytest
from core.semantics.source_context import validate_source_context
from report_agent.orchestration.codex_factory import CodexAgentContext

REF = "schema:u9:column:dbo.SyntheticLine.Quantity"

def packet():
    p={"version":1,"source":{"manifest_sha256":"a"*64,"release":"2026-12-02"},
       "schema_refs":[REF],"topics":[{"id":"quantity","meaning":"Quantity uses the declared unit"}],
       "field_bindings":[{"schema_ref":REF,"property_kind":"scalar","meaning":"Confirmed quantity"}],
       "variants":[{"id":"confirmed","formula":"Line.Quantity","grain":"line"}],"view_context":[]}
    p["sha256"]=hashlib.sha256(json.dumps(p,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return p

def context(p):
    return CodexAgentContext("synthetic-report","cpt","u9",evidence={"source_semantic_context":p,
        "schema_records":[{"ref_id":REF}]})

def test_packet_preserves_variants_and_roles():
    p=packet();out=validate_source_context(p,[REF]);assert out==p
    assert context(p).to_dict("monolithic")["evidence"]["source_semantic_context"]["variants"]==p["variants"]

def test_reviewer_never_receives_generation_semantics():
    assert "source_semantic_context" not in context(packet()).to_dict("reviewer")["evidence"]
    assert "source_semantic_context" not in context(packet()).to_dict("supervisor")["evidence"]

def test_mutable_or_foreign_context_rejected():
    p=packet();p["variants"][0]["formula"]="Line.Other"
    with pytest.raises(ValueError):validate_source_context(p,[REF])
    with pytest.raises(ValueError):validate_source_context(packet(),["schema:u9:column:dbo.Other.X"])

def test_missing_context_is_not_a_treatment():
    assert validate_source_context(None,[REF]) is None
    assert "source_semantic_context" not in CodexAgentContext("r","cpt","u9").to_dict("monolithic")["evidence"]

def test_reference_queries_rejected():
    p=packet();p["variants"][0]["formula"]="SELECT Quantity FROM SecretReference"
    p.pop("sha256");p["sha256"]=hashlib.sha256(json.dumps(p,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    with pytest.raises(ValueError):validate_source_context(p,[REF])
