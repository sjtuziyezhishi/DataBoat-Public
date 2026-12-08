"""APPLY-derived values retain types established by physical metadata."""
import pytest
from report_agent.evaluation.result_types import infer_output_types


CATALOG = [
    {"TABLE_SCHEMA": "dbo", "TABLE_NAME": table, "COLUMN_NAME": column, "DATA_TYPE": kind}
    for table, fields in (("items", (("id", "int"),)),
                          ("details", (("id", "int"), ("label", "nvarchar"), ("amount", "decimal(18,4)"))))
    for column, kind in fields
]


@pytest.mark.parametrize("join", ["OUTER APPLY", "CROSS APPLY"])
@pytest.mark.parametrize(("column", "kind"), [("label", "text"), ("amount", "decimal")])
def test_correlated_lateral_aggregate_uses_source_type(join, column, kind):
    sql = (f"SELECT i.id, MAX(v.result) AS value FROM dbo.items AS i {join} "
           f"(SELECT MAX(d.{column}) AS result FROM dbo.details AS d WHERE d.id=i.id) AS v "
           "GROUP BY i.id")
    assert infer_output_types(sql, CATALOG) == [{"name": "id", "type": "integer"},
                                               {"name": "value", "type": kind}]


@pytest.mark.parametrize("source", ["d.missing", "missing.value"])
def test_lateral_type_inference_cannot_hide_invalid_columns(source):
    sql = ("SELECT v.result AS value FROM dbo.items AS i OUTER APPLY "
           f"(SELECT MAX({source}) AS result FROM dbo.details AS d WHERE d.id=i.id) AS v")
    with pytest.raises(ValueError):
        infer_output_types(sql, CATALOG)
