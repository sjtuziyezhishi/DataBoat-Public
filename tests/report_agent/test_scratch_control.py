import pytest

from report_agent.evaluation.scratch_control import compile_control_program


BINDINGS = {'dbo.source': 'inputs.source', 'tempdb..stage': 'work.stage'}


def compile(source):
    return compile_control_program(source, parameters={'code': 'safe'}, input_tables=['source'], object_bindings=BINDINGS)


def test_nested_branch_return_and_data_derived_strings_compile_without_execution():
    source = """DECLARE @q nvarchar(max);
    DECLARE @codes varchar(max);
    SET @codes='';
    IF EXISTS(SELECT name FROM tempdb..sysobjects WHERE name='stage') DROP TABLE tempdb..stage;
    CREATE TABLE tempdb..stage(id int);
    SELECT @codes=@codes+code FROM dbo.source;
    IF LEN(@codes)>0 SET @codes=LEFT(@codes,LEN(@codes)-1);
    IF @codes='' BEGIN RETURN; END;
    SELECT @q=N'INSERT INTO tempdb..stage SELECT id FROM dbo.source';
    EXEC(@q);
    SELECT * FROM tempdb..stage;
    """
    result = compile(source)
    assert result['dynamic_count'] == 1
    assert result['variables'] == {'@q': 'NVARCHAR(MAX)', '@codes': 'VARCHAR(MAX)'}
    assert result['sql_executed'] is False
    assert result['source_equivalence_verified'] is False
    assert sum(node.kind == 'if' for node in result['nodes']) == 3


def test_unterminated_statements_case_expressions_and_else_are_not_flattened():
    result = compile("DECLARE @x int SET @x=0 IF @x=0 BEGIN SELECT @x=CASE WHEN id=1 THEN 7 ELSE 8 END FROM dbo.source; END ELSE SET @x=9 SELECT @x AS result")
    branch = next(node for node in result['nodes'] if node.kind == 'if')
    assert branch.children[0].kind == 'block'
    assert branch.otherwise[0].kind == 'set'


@pytest.mark.parametrize('source', [
    'USE master;', 'EXEC sp_help;', 'EXEC(N\'SELECT 1\');',
    'DECLARE @q int; EXEC(@q);', 'DECLARE @q nvarchar(max); EXEC(@missing);',
    'DECLARE @q nvarchar(max); SELECT @q=GETENV(\'TOKEN\');',
    'DECLARE @x int; WHILE @x<2 SET @x=@x+1;',
    'DECLARE @x int; IF @x=1 BEGIN SET @x=2;',
    'DECLARE @x int; SELECT @x=id, code FROM dbo.source;',
    'DECLARE @x int; SELECT @missing=id FROM dbo.source;',
    'DECLARE @x int; SELECT @x=id FROM dbo.other;',
    'IF 1=1 DECLARE @q int;',
    'CREATE TABLE dbo.source(id int);',
    'DROP TABLE dbo.source;',
    "IF EXISTS(SELECT name FROM tempdb..sysobjects WHERE name='not_owned') RETURN;",
    'SELECT id INTO other FROM dbo.source;',
    'DECLARE @x int=1;',
    'DECLARE @x varchar(8001);',
    'DECLARE @x nvarchar(4001);',
    'CREATE TABLE tempdb..stage(x int DEFAULT 7);',
    'SELECT id FROM dbo.source WITH(NOLOCK);',
    "IF EXISTS(SELECT name FROM tempdb..sysobjects WITH(NOLOCK) WHERE name='stage') DROP TABLE tempdb..stage;",
    "DECLARE @q nvarchar(max); SELECT @q=code FROM dbo.source FOR XML PATH('');",
    'SELECT DB_NAME() AS identity;',
    "SELECT CONNECTIONPROPERTY('local_net_address') AS identity;",
])
def test_closed_parser_rejects_opaque_or_out_of_scope_programs(source):
    with pytest.raises((ValueError,RuntimeError)):
        compile(source)


def test_parameter_literals_bound_by_formal_scalar_compiler():
    result = compile("DECLARE @x varchar(20); SET @x='${code}'; SELECT @x AS x;")
    assert "N'safe'" in result['bound_source']


def test_binding_cannot_contain_extra_sql():
    with pytest.raises(ValueError):
        compile_control_program('SELECT id FROM dbo.source', parameters={}, input_tables=['source'], object_bindings={'dbo.source; DROP TABLE dbo.other': 'inputs.source'})
