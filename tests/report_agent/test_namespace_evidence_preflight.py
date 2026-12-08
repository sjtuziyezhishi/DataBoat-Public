"""A replaced catalog cannot silently inherit unrelated execution bindings."""
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.migration.generation_job import generate_report
from report_agent.reporting.namespace_binding import validate_namespace_evidence


def binding(alias="new_items", fields=("code",)):
    return {"alias": alias, "server": None, "resource": {
        "database": "warehouse", "schema": "dbo", "table": "physical_items",
        "columns": [{"name": field, "type": "nvarchar"} for field in fields],
        "source_sha256": "a" * 64, "provenance": "synthetic captured catalog"}}


REFS = ("schema:u9:table:dbo.new_items", "schema:u9:column:dbo.new_items.code")


@pytest.mark.parametrize("bindings", [[], [binding("old_items")], [binding(fields=("code", "extra"))]])
def test_replaced_catalog_rejects_missing_alias_or_cropped_schema(bindings):
    with pytest.raises(ValueError):
        validate_namespace_evidence(bindings, REFS)


def test_additional_unselected_binding_is_not_granted_or_required():
    assert validate_namespace_evidence([binding(), binding("other")], REFS) is None


@pytest.mark.parametrize("live", [False, True])
def test_generation_detects_bad_binding_before_model_and_preserves_delivery(tmp_path, live):
    raw = (b'<WorkBook><TableDataMap><TableData name="detail" class="com.fr.data.impl.DBTableData">'
           b'<Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName>'
           b'</Connection><Query>SELECT TOP 10 code FROM dbo.old_items</Query></TableData>'
           b'</TableDataMap><Report name="page"/></WorkBook>')
    (tmp_path / "source.cpt").write_bytes(raw)
    records = (EvidenceRecord(REFS[0], "u9", "new_items", "items", "", ("items",), (), "fixture"),
               EvidenceRecord(REFS[1], "u9", "code", "code", REFS[0], ("code",), (), "fixture"))
    index = NormalizedEvidenceIndex(1, records, {"u9": "fixture"},
                                    {"physical_namespace_bindings": [binding("old_items")]})
    index.save(tmp_path / "index.json")
    job = {"report_id": "namespace-preflight", "source_cpt": "source.cpt",
           "source_sha256": hashlib.sha256(raw).hexdigest(), "evidence_index": "index.json",
           "output": "run", "target_connection": "TARGET_READONLY", "codex_home": str(tmp_path / "auth"),
           "architecture": "monolithic_c", "preparation": "planner_direct", "model": "gpt-6.1-sol",
           "reasoning": "low", "max_rows": 10, "retrieval_budget": 20}
    (tmp_path / "job.json").write_text(json.dumps(job), encoding="utf-8")
    with patch("report_agent.migration.generation_job.CodexExecClient") as client, \
            patch("report_agent.migration.generation_job.CodexVariantFactory") as factory:
        result = generate_report(tmp_path / "job.json", live=live)
    client.assert_not_called()
    factory.assert_not_called()
    assert result["unprepared_dataset_ids"] == ["dataset-001"]
    assert not result["codex_invoked"]
    assert any(t["kind"] == "physical_namespace_evidence_unavailable"
               and t["requires_company_answer"] is False for t in result["technical_tasks"])
    if live:
        assert result["report_delivered"]
        assert Path(result["delivery_file"]).is_file()
        assert result["generation_tokens"] == 0
        assert not result["all_business_data_implemented"]
    assert (tmp_path / "source.cpt").read_bytes() == raw
