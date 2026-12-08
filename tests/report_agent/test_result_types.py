"""SQL Server explicit conversion types propagate without changing executed SQL."""
import pytest
from report_agent.evaluation.result_types import infer_output_types

CATALOG = [{'TABLE_SCHEMA': 'dbo', 'TABLE_NAME': 'items',
            'COLUMN_NAME': 'value', 'DATA_TYPE': 'nvarchar'}]

@pytest.mark.parametrize(('target', 'kind'), [
    ('int', 'integer'), ('bigint', 'integer'), ('nvarchar(30)', 'text'),
    ('decimal(20,4)', 'decimal'), ('bit', 'boolean'),
    ('datetime2(7)', 'datetime'), ('varbinary(20)', 'binary')])
def test_explicit_convert_type_survives_derived_relation(target, kind):
    sql = (f'WITH c AS (SELECT CONVERT({target}, ISNULL(value, 0)) AS v FROM dbo.items) '
           'SELECT v AS result FROM c')
    assert infer_output_types(sql, CATALOG) == [{'name': 'result', 'type': kind}]

@pytest.mark.parametrize('sql', [
    'SELECT CONVERT(int, Missing) AS result FROM dbo.items',
    'SELECT CONVERT(float, value) AS result FROM dbo.items'])
def test_conversion_does_not_hide_unknown_source_or_unsupported_kind(sql):
    with pytest.raises(ValueError):
        infer_output_types(sql, CATALOG)

def test_try_convert_uses_declared_type_for_null_and_nonnull_results():
    assert infer_output_types('SELECT TRY_CONVERT(int,value) AS result FROM dbo.items', CATALOG) == [
        {'name': 'result', 'type': 'integer'}]
