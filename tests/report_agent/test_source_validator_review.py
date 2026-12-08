"""Synthetic examples of authored explanatory comments, never enterprise SQL."""
import pytest
from report_agent.execution.report_query_scope import prepare_report_query,validate_report_substance
from report_agent.execution.safety import UnsafeQueryError,validate_read_only_sql

REFS=('schema:u9:table:dbo.business_items','schema:u9:column:dbo.business_items.id',
      'schema:u9:column:dbo.business_items.label')

@pytest.mark.parametrize('sql',[
    '/* Unresolved source relationship; draft needs review. */ SELECT x.id AS id FROM dbo.business_items AS x',
    'SELECT x.id AS id FROM dbo.business_items AS x /* Unresolved status meaning; review required. */;',
])
def test_ast_authorized_report_accepts_explanatory_comments_without_changing_authored_artifact(sql):
    prepared=prepare_report_query(sql,REFS,20)
    assert prepared['authored_sql']==sql
    assert prepared['authored_scope_modified'] is False
    validate_report_substance(sql,20)
    assert '/*' not in prepared['probe_sql']
    assert 'TOP 20' in prepared['probe_sql'] or 'TOP (20)' in prepared['probe_sql']

@pytest.mark.parametrize('sql',[
    '/* draft */ SELECT x.id AS id FROM dbo.business_items x; DELETE FROM dbo.business_items',
    '/* draft */ SELECT x.id AS id INTO dbo.forbidden_copy FROM dbo.business_items x',
    '/* draft */ SELECT x.secret AS id FROM dbo.business_items x',
    '/* draft */ SELECT x.id AS id FROM forbidden.dbo.business_items x',
    '/* draft */ SELECT x.id AS id FROM dbo.business_items x ORDER BY x.secret',
    '/* draft */ EXEC dbo.opaque_program',
    '/* draft */ SELECT dbo.unknown_function(x.id) AS id FROM dbo.business_items x',
    '/* draft */ SELECT x.id AS id FROM dbo.business_items x ORDER BY (SELECT y.id FROM forbidden.dbo.business_items y)',
    '/* draft */ SELECT TOP (0) x.id AS id FROM dbo.business_items x',
])
def test_comment_handling_never_authorizes_writes_unregistered_columns_or_namespaces(sql):
    with pytest.raises(UnsafeQueryError):prepare_report_query(sql,REFS,20)


def test_regex_only_legacy_gate_continues_rejecting_comments_without_ast_authorization():
    with pytest.raises(UnsafeQueryError):
        validate_read_only_sql('/* no AST */ SELECT TOP (1) id FROM dbo.business_items',1,'tsql')

@pytest.mark.parametrize('literal',["N'/* literal text */'","N'-- literal text'", "N'part;label'"])
def test_comment_and_statement_markers_inside_literal_do_not_change_validation_scope(literal):
    sql='SELECT x.id AS id, '+literal+' AS label FROM dbo.business_items x'
    prepared=prepare_report_query(sql,REFS,20)
    assert prepared['authored_sql']==sql
    assert literal.removeprefix('N') in prepared['probe_sql'] or literal in prepared['probe_sql']

@pytest.mark.parametrize('literal',["N';DROP TABLE x;--'","'it''s /* inert */; DELETE FROM x'", "N'UPDATE'", "N'INTO'"])
def test_mutating_words_and_escaped_quotes_in_ast_literals_are_inert(literal):
    sql='/* review */ SELECT x.id AS id, '+literal+' AS label FROM dbo.business_items x'
    prepared=prepare_report_query(sql,REFS,20)
    assert prepared['authored_sql']==sql
    assert literal.removeprefix('N') in prepared['probe_sql'] or literal in prepared['probe_sql']
    validate_report_substance(sql,20)


def test_comments_between_identifiers_are_only_removed_from_disposable_probe():
    sql='SELECT x./* physical column */id AS id FROM dbo./* physical table */business_items x'
    prepared=prepare_report_query(sql,REFS,20)
    assert prepared['authored_sql']==sql and '/*' not in prepared['probe_sql']

@pytest.mark.parametrize('sql',[
    "SELECT x.secret AS id, N'--literal' AS label FROM dbo.business_items x",
    "SELECT x.id AS id, N'--literal' AS label FROM dbo.business_items x ORDER BY x.secret",
    "SELECT x.id AS id, N'--literal' AS label FROM dbo.business_items x ORDER BY (SELECT y.id FROM forbidden.dbo.business_items y)",
    "SELECT dbo.unknown_function(N'/*inert*/') AS label, x.id AS id FROM dbo.business_items x",
    "SELECT x.id AS id, N'--literal' AS label INTO dbo.forbidden_copy FROM dbo.business_items x",
])
def test_literal_marker_normalization_preserves_every_original_physical_and_safety_gate(sql):
    with pytest.raises(UnsafeQueryError):prepare_report_query(sql,REFS,20)


def test_literal_validation_runs_exact_original_ast_after_masked_gate(monkeypatch):
    import report_agent.execution.tsql_ast as ast
    original=ast.validate_tsql_ast_with_timeout;calls=[]
    def record(sql,*args,**kwargs):
        calls.append(sql)
        return original(sql,*args,**kwargs)
    monkeypatch.setattr(ast,'validate_tsql_ast_with_timeout',record)
    sql="SELECT x.id AS id, N'/*exact literal*/' AS label FROM dbo.business_items x"
    prepared=prepare_report_query(sql,REFS,20)
    assert calls[-1]==prepared['probe_sql']
    assert '/*exact literal*/' not in calls[0] and '/*exact literal*/' in calls[-1]


def test_substantive_report_rejects_nested_mutation_before_serializing_vendor_ast():
    sql="WITH c AS (DELETE FROM dbo.business_items OUTPUT DELETED.id) SELECT c.id AS id FROM c"
    with pytest.raises(UnsafeQueryError):validate_report_substance(sql,20)


def test_unserializable_authored_ast_produces_controlled_rejection(monkeypatch):
    from sqlglot import exp
    def fail_serializer(self,*args,**kwargs):raise AttributeError('synthetic unsupported vendor shape')
    monkeypatch.setattr(exp.Select,'sql',fail_serializer)
    with pytest.raises(UnsafeQueryError,match='cannot be safely serialized'):
        prepare_report_query('SELECT x.id AS id FROM dbo.business_items x',REFS,20)
