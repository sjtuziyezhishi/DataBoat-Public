import hashlib

import pytest

from report_agent.evaluation.scratch_prepare import prepare_scratch_program


def test_static_string_expansion_and_explicit_object_binding():
    source = "DECLARE @q nvarchar(max); SET @q = N'SELECT id FROM ' + N'dbo.original'; EXEC(@q);"
    result = prepare_scratch_program(source, input_tables=['source'], object_bindings={'dbo.original': 'inputs.source'})
    assert result['sql'] == 'SELECT id FROM inputs.source;'
    assert result['source_sha256'] == hashlib.sha256(source.encode()).hexdigest()
    assert result['expanded_sha256'] == hashlib.sha256(result['expanded_sql'].encode()).hexdigest()
    assert result['program_sha256'] == hashlib.sha256(result['sql'].encode()).hexdigest()
    assert result['sql_executed'] is False


def test_work_mutations_remap_and_preserve_string_literals():
    source = "CREATE TABLE dbo.stage (id int); INSERT INTO dbo.stage SELECT id FROM dbo.original; SELECT id, N'dbo.stage;EXEC x' AS label FROM dbo.stage; DROP TABLE dbo.stage;"
    result = prepare_scratch_program(source, input_tables=['source'], object_bindings={'dbo.original': 'inputs.source', 'dbo.stage': 'work.stage'})
    assert 'CREATE TABLE work.stage' in result['sql']
    assert "N'dbo.stage;EXEC x'" in result['sql']


@pytest.mark.parametrize('source', [
    "DECLARE @q nvarchar(max); SELECT @q = id FROM inputs.source; EXEC(@q);",
    "DECLARE @q nvarchar(10); SET @q=N'SELECT 1'; EXEC(@q);",
    "DECLARE @q nvarchar(max); SET @q = (SELECT id FROM inputs.source); EXEC(@q);",
    "DECLARE @q nvarchar(max); SET @q = @missing; EXEC(@q);",
    "DECLARE @q nvarchar(max); EXEC(@q);",
    "EXEC sp_executesql N'SELECT 1';",
    "EXEC(N'DELETE FROM inputs.source; SELECT 1');",
    "EXEC(N'USE master; SELECT 1');",
    "IF 1=1 SELECT 1;",
    "SELECT 1 -- comment\n;",
    "DECLARE @q nvarchar(max); SET @q=N'SELECT 1'; EXEC(@q) SELECT 2;",
])
def test_rejects_non_closed_or_unsafe_programs(source):
    with pytest.raises(ValueError):
        prepare_scratch_program(source, input_tables=['source'], object_bindings={})


@pytest.mark.parametrize('bindings', [
    {'dbo.x': 'other.x'}, {'dbo.x': 'inputs.missing'},
    {'dbo.x': 'work.x', 'dbo.X': 'work.y'},
    {'dbo.x': 'work.x', 'dbo.y': 'work.x'},
    {'other.dbo.x': 'work.x'},
])
def test_rejects_ambiguous_or_external_bindings(bindings):
    with pytest.raises(ValueError):
        prepare_scratch_program('SELECT 1;', input_tables=['source'], object_bindings=bindings)


def test_recursive_dynamic_execution_is_rejected():
    with pytest.raises(ValueError):
        prepare_scratch_program("EXEC(N'EXEC(N''SELECT 1'')');", input_tables=['source'], object_bindings={})


def test_preparation_does_not_bypass_final_policy():
    with pytest.raises(ValueError):
        prepare_scratch_program('DELETE FROM dbo.x; SELECT 1;', input_tables=['source'], object_bindings={'dbo.x': 'inputs.source'})


@pytest.mark.parametrize('expression', ["'汉字'", "N'" + 'x' * 4001 + "'"])
def test_rejects_codepage_conversion_and_intermediate_string_truncation(expression):
    with pytest.raises(ValueError):
        prepare_scratch_program('DECLARE @q nvarchar(max); SET @q=' + expression + '; SELECT 1;', input_tables=['source'], object_bindings={})


def test_rejects_qualified_columns_that_need_scope_aware_rebinding():
    with pytest.raises(ValueError):
        prepare_scratch_program('SELECT original.id FROM dbo.original;', input_tables=['source'], object_bindings={'dbo.original': 'inputs.source'})
