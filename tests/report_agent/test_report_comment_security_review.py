"""Independent adversarial checks for AST-authorized inert comment/literal data.

All statements and identifiers here are synthetic; no company SQL or execution.
"""
import pytest
import sqlglot
from sqlglot import exp

from report_agent.execution.report_query_scope import (
    _lexical_validation_copy, prepare_report_query, validate_report_substance,
)
from report_agent.execution.safety import UnsafeQueryError, validate_read_only_sql


REFS = ('schema:u9:table:dbo.review_items', 'schema:u9:column:dbo.review_items.ID',
        'schema:u9:column:dbo.review_items.Label')
BASE = "SELECT x.ID AS ID, N'/* inert */; EXEC ignored' AS Label FROM dbo.review_items AS x"


@pytest.mark.parametrize('sql', [
    BASE + '; DELETE FROM dbo.review_items',
    BASE + '; /* only a comment? */ EXEC dbo.opaque',
    BASE + '; SELECT y.ID FROM forbidden.dbo.review_items y',
    BASE + '; SELECT 1 AS other_output',
    "WITH c AS (DELETE FROM dbo.review_items OUTPUT DELETED.ID) SELECT c.ID AS ID, N'--' AS Label FROM c",
    "WITH c AS (UPDATE dbo.review_items SET Label=N';' OUTPUT INSERTED.ID) SELECT c.ID AS ID, N'--' AS Label FROM c",
    "WITH c AS (INSERT INTO dbo.review_items (ID) SELECT 1) SELECT c.ID AS ID, N'--' AS Label FROM c",
    "WITH c AS (SELECT x.ID INTO dbo.forbidden_copy FROM dbo.review_items x) SELECT c.ID AS ID, N'--' AS Label FROM c",
    "WITH c AS (SELECT y.ID FROM forbidden.dbo.review_items y) SELECT c.ID AS ID, N'--' AS Label FROM c",
    "SELECT x.ID AS ID, N'--' AS Label INTO dbo.forbidden_copy FROM dbo.review_items AS x",
    BASE + ' ORDER BY x.Secret',
    BASE + ' ORDER BY (SELECT MAX(y.ID) FROM forbidden.dbo.review_items y)',
    "SELECT x.ID AS ID, dbo.opaque(N'/* inert */') AS Label FROM dbo.review_items x",
    "SELECT x.ID AS ID, CONNECTIONPROPERTY(N'local_tcp_port; EXEC opaque') AS Label FROM dbo.review_items x",
    "SELECT x.ID AS ID, N'--' AS Label FROM dbo.review_items x CROSS APPLY (SELECT y.Secret FROM dbo.unregistered_items y) z",
    "SELECT TOP (0) x.ID AS ID, N'--' AS Label FROM dbo.review_items x",
    "SELECT TOP (-1) x.ID AS ID, N'--' AS Label FROM dbo.review_items x",
])
def test_inert_literal_never_hides_active_statements_dependencies_or_functions(sql):
    with pytest.raises((UnsafeQueryError, sqlglot.errors.ParseError)):
        prepare_report_query(sql, REFS, 20)


def test_masking_is_validation_only_and_preserves_exact_authored_and_probe_values():
    sql = "/* source note */ SELECT x.ID AS ID, REPLACE(N'it''s; -- /* inert */', N'--', N'EXEC') AS Label FROM dbo.review_items x ORDER BY x.ID"
    result = prepare_report_query(sql, REFS, 20)
    assert result['authored_sql'] == sql and result['authored_scope_modified'] is False
    assert result['probe_presentation_order_removed'] is True
    tree = sqlglot.parse_one(result['probe_sql'], read='tsql')
    strings = [node.this for node in tree.walk() if isinstance(node, exp.National)
        or isinstance(node, exp.Literal) and node.is_string]
    assert "it's; -- /* inert */" in strings and '--' in strings and 'EXEC' in strings
    assert result['source_order_authorization_sql_sha256'] is not None
    validate_report_substance(sql, 20)


def test_disposable_mask_never_masks_identifiers_bounds_or_active_sql_shapes():
    sql = "SELECT TOP (7) x.ID AS ID, x.[DROP] AS [UPDATE], N'--' AS Label FROM dbo.review_items x"
    tree = sqlglot.parse_one(sql, read='tsql')
    lexical, masked = _lexical_validation_copy(tree)
    assert masked and '[DROP]' in lexical and '[UPDATE]' in lexical
    assert 'TOP 7' in lexical or 'TOP (7)' in lexical
    assert "N'--'" not in lexical
    assert "N'--'" in tree.sql(dialect='tsql')
    # The ordinary lexical gate is unchanged; masking inert string contents
    # does not grant a new exception for reserved physical identifier words.
    with pytest.raises(UnsafeQueryError):
        prepare_report_query(sql, REFS + ('schema:u9:column:dbo.review_items.DROP',), 20)


def test_original_function_property_arguments_are_checked_before_literal_mask(monkeypatch):
    import report_agent.execution.function_policy as policy
    original = policy.validate_registered_functions; seen = []
    def validate(tree,raw_sql=None):
        seen.append(tree.sql(dialect='tsql'))
        return original(tree,raw_sql=raw_sql)
    monkeypatch.setattr(policy, 'validate_registered_functions', validate)
    sql = "SELECT x.ID AS ID, CONNECTIONPROPERTY(N'local_tcp_port; DROP ignored') AS Label FROM dbo.review_items x"
    with pytest.raises(UnsafeQueryError): prepare_report_query(sql, REFS, 20)
    assert seen and 'local_tcp_port; DROP ignored' in seen[0]


def test_bare_legacy_gate_has_no_comment_or_literal_masking_exception():
    with pytest.raises(UnsafeQueryError):
        validate_read_only_sql("/* harmless */ SELECT TOP (1) x.ID FROM dbo.review_items x", 1, 'tsql')
    with pytest.raises(UnsafeQueryError):
        validate_read_only_sql("SELECT TOP (1) x.ID, N'-- inert' FROM dbo.review_items x", 1, 'tsql')
