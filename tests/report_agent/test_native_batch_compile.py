import hashlib
import pytest
from report_agent.evaluation.native_batch_compile import compile_native_bound_batch


def sha(text):
    return hashlib.sha256(text.encode('utf8')).hexdigest()


def compile(source, captures=None, parameters=None):
    return compile_native_bound_batch(source, parameters=parameters or {}, input_tables=['source'],
        object_bindings={'dbo.original': 'inputs.source', 'tempdb..helper': 'work.helper'}, captures=captures or [])


def capture(text, statement='EXEC(@sql)'):
    return {'statement_sha256': sha(statement), 'text': text, 'text_sha256': sha(text)}


def test_native_assignments_guard_and_later_output():
    text = 'INSERT INTO tempdb..helper SELECT original.x FROM dbo.original'
    source = "DECLARE @sql nvarchar(max); DECLARE @n int; SET @n=1; CREATE TABLE tempdb..helper(x int); SET @sql=N'" + text + "'; EXEC(@sql); SELECT helper.x FROM tempdb..helper;"
    plan = compile(source, [capture(text)])
    sql = plan['sql']
    assert 'SET @n=1' in sql
    assert "SET @sql=N'" + text + "'" in sql
    assert 'FROM inputs.source AS [original]' in sql
    assert 'SELECT helper.x FROM work.helper AS [helper]' in sql
    assert 'DATALENGTH(CONVERT(nvarchar(max),@sql))' in sql
    assert 'CONVERT(varbinary(max),CONVERT(nvarchar(max),@sql))' in sql
    assert plan['source_sha256'] == sha(source)
    assert plan['comparison_authorized'] is False
    assert len(plan['guards']) == 1


def test_helper_insert_column_list_and_drop_preserve_native_scope():
    text = 'INSERT INTO tempdb..helper(x) SELECT original.x FROM dbo.original'
    source = "DECLARE @sql nvarchar(max); CREATE TABLE tempdb..helper(x int); SET @sql=N'" + text + "'; EXEC(@sql); SELECT helper.x FROM tempdb..helper; DROP TABLE tempdb..helper;"
    sql = compile(source, [capture(text)])['sql']
    assert 'CREATE TABLE work.helper(x int)' in sql
    assert 'INSERT INTO work.helper(x) SELECT original.x FROM inputs.source AS [original]' in sql
    assert 'DROP TABLE work.helper;' in sql
    assert 'DROP TABLE work.helper AS' not in sql


def test_scalar_subquery_and_repeated_select_assignment_are_not_emulated():
    sql = compile('DECLARE @n int; SET @n=(SELECT MAX(x) FROM dbo.original); SELECT @n=@n+x FROM dbo.original; SELECT @n AS n')['sql']
    assert 'SET @n=(SELECT MAX(x) FROM inputs.source AS [original]);' in sql
    assert 'SELECT @n=@n+x FROM inputs.source AS [original];' in sql


def test_dynamic_output_clause_is_rejected():
    text = 'INSERT INTO tempdb..helper(x) OUTPUT inserted.x SELECT x FROM dbo.original'
    with pytest.raises(ValueError):
        compile('DECLARE @sql nvarchar(max); EXEC(@sql)', [capture(text)])


@pytest.mark.parametrize('source,expected', [
    ('SELECT original.x FROM remote.db.dbo.original', 'inputs.source AS [original]'),
    ('SELECT a.x FROM remote.db.dbo.original AS a', 'inputs.source AS a'),
])
def test_fourpart_namespace_binding_keeps_column_aliases(source, expected):
    plan = compile_native_bound_batch(source, parameters={}, input_tables=['source'],
        object_bindings={'remote.db.dbo.original': 'inputs.source'}, captures=[])
    assert expected in plan['sql']


def test_native_control_and_owned_probe():
    source = "IF EXISTS(SELECT name FROM tempdb..sysobjects WHERE name='helper') DROP TABLE tempdb..helper; IF 1=0 BEGIN RETURN; END ELSE BEGIN SELECT GETDATE() AS stamp; END"
    sql = compile(source)['sql']
    assert "OBJECT_ID(N'work.helper',N'U') IS NOT NULL" in sql
    assert 'RETURN;' in sql and 'ELSE' in sql and 'GETDATE()' in sql


def test_unicode_and_trailing_spaces_pinned_as_utf16_bytes():
    text = "SELECT N'汉😀' AS x  "
    plan = compile('DECLARE @sql nvarchar(max); EXEC(@sql)', [capture(text)])
    assert text.encode('utf-16le').hex() in plan['sql']
    assert str(len(text.encode('utf-16le'))) in plan['sql']
    assert '@sql IS NULL' in plan['sql']


@pytest.mark.parametrize('text', ['DELETE FROM dbo.original', 'SELECT * FROM other.dbo.secret', 'EXEC xp_cmdshell N\'x\'', 'SELECT OPENROWSET(\'x\',\'y\',\'z\')'])
def test_captured_unsafe_sql_rejected(text):
    with pytest.raises(ValueError):
        compile('DECLARE @sql nvarchar(max); EXEC(@sql)', [capture(text)])


def test_missing_capture_fails_only_if_reached():
    sql = compile('DECLARE @sql nvarchar(max); IF 1=0 EXEC(@sql); SELECT 1 AS x')['sql']
    assert 'IF 1=0' in sql and 'THROW 51000' in sql


@pytest.mark.parametrize('captures', [
    [capture('SELECT 1 AS x'), capture('SELECT 1 AS x')],
    [dict(capture('SELECT 1 AS x'), text_sha256='0'*64)],
    [dict(capture('SELECT 1 AS x'), bound_sql='DELETE FROM inputs.source')],
    [capture('SELECT 1 AS x', 'EXEC(@other)')],
])
def test_bad_or_extra_captures_rejected(captures):
    with pytest.raises(ValueError):
        compile('DECLARE @sql nvarchar(max); EXEC(@sql)', captures)


def test_ambiguous_source_exec_reuse_rejected():
    with pytest.raises(ValueError):
        compile('DECLARE @sql nvarchar(max); EXEC(@sql); EXEC(@sql)', [capture('SELECT 1 AS x')])


def test_parameter_fingerprint_and_literal_preservation():
    source = "SELECT '${p}' AS x, N'dbo.original' AS label FROM dbo.original a"
    one = compile(source, parameters={'p': 'a'})
    two = compile(source, parameters={'p': 'b'})
    assert one['parameters_sha256'] != two['parameters_sha256']
    assert "N'dbo.original'" in one['sql']
    assert 'FROM inputs.source a' in one['sql']


def test_grouping_assignment_and_expression_spelling_preserved():
    source = 'DECLARE @n int; SELECT @n = MAX(a.x) FROM dbo.original AS a; SELECT a.x +  1 AS result,COUNT(*) AS n FROM dbo.original a GROUP BY a.x +  1'
    sql = compile(source)['sql']
    assert 'SELECT @n = MAX(a.x) FROM inputs.source AS a;' in sql
    assert 'SELECT a.x +  1 AS result,COUNT(*) AS n FROM inputs.source a GROUP BY a.x +  1;' in sql


@pytest.mark.parametrize('source', [
    'EXEC xp_cmdshell N\'x\'',
    'EXEC(@sql)',
    'DROP TABLE dbo.original',
    'CREATE TABLE dbo.original(x int)',
    'SELECT other.dbo.original.x FROM dbo.original',
    'SELECT * FROM unregistered',
])
def test_source_unproved_or_unsafe_syntax_rejected(source):
    with pytest.raises(ValueError):
        compile(source)


def test_dynamic_semicolon_extra_command_rejected():
    text = 'SELECT 1 AS x; SELECT 2 AS x'
    with pytest.raises(ValueError):
        compile('DECLARE @sql nvarchar(max); EXEC(@sql)', [capture(text)])


def test_dynamic_outer_variable_scope_rejected():
    with pytest.raises(ValueError):
        compile('DECLARE @sql nvarchar(max); DECLARE @n int; EXEC(@sql)', [capture('SELECT @n AS x')])


def test_capture_statement_hash_addresses_bound_statement():
    source = 'DECLARE @sql nvarchar(max); EXECUTE ( @sql )'
    cap = capture('SELECT 1 AS x', 'EXECUTE ( @sql )')
    plan = compile(source, [cap])
    assert plan['guards'][0]['statement_sha256'] == cap['statement_sha256']
