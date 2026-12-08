"""Shared scope objects must be authorized once, not renamed twice."""
import pytest

from report_agent.execution.registered_namespaces import (
    RegisteredNamespaceCatalog, validate_registered_read_only_sql,
)
from report_agent.execution.safety import UnsafeQueryError


def check(sql):
    catalog = RegisteredNamespaceCatalog([
        {"database": "warehouse", "schema": "dbo", "table": name,
         "columns": [{"name": field, "type": "int"} for field in ("id", "value")],
         "source_sha256": "a" * 64, "provenance": "synthetic regression"}
        for name in ("items", "details")
    ])
    return validate_registered_read_only_sql(sql, 10, catalog, default_database="warehouse")


@pytest.mark.parametrize("operator", ["OUTER APPLY", "CROSS APPLY"])
def test_correlated_apply_preserves_registered_physical_identity(operator):
    sql = ("SELECT TOP (10) i.id, v.total FROM warehouse.dbo.items AS i "
           + operator + " (SELECT MAX(d.value) AS total FROM warehouse.dbo.details AS d "
           "WHERE d.id=i.id) AS v")
    result = check(sql)
    assert result.original_sql == sql
    assert result.resource_names == (("warehouse", "dbo", "details"), ("warehouse", "dbo", "items"))


@pytest.mark.parametrize("sql", [
    "SELECT TOP (10) i.id, v.total FROM dbo.items AS i OUTER APPLY "
    "(SELECT MAX(d.value) AS total FROM dbo.stolen AS d WHERE d.id=i.id) AS v",
    "SELECT TOP (10) i.id, v.total FROM dbo.items AS i OUTER APPLY "
    "(SELECT MAX(d.secret) AS total FROM dbo.details AS d WHERE d.id=i.id) AS v",
    "SELECT TOP (10) i.id, v.total FROM dbo.items AS i OUTER APPLY "
    "(SELECT MAX(d.value) AS total FROM other.dbo.details AS d WHERE d.id=i.id) AS v",
    "SELECT TOP (10) i.id FROM dbo.__registered_fake AS i",
    "SELECT TOP (10) i.id FROM dbo.items AS i; DELETE FROM dbo.items",
])
def test_correlated_apply_does_not_authorize_unregistered_resources_or_writes(sql):
    with pytest.raises(UnsafeQueryError):
        check(sql)
