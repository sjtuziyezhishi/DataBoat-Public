"""Raw T-SQL arity survives sqlglot's lossy CHARINDEX argument decoding."""
import pytest
import sqlglot

from report_agent.execution import function_policy
from report_agent.execution.safety import UnsafeQueryError


def check(sql):
    assert hasattr(function_policy, 'validate_charindex_arity'), 'Raw CHARINDEX arity guard is missing'
    return function_policy.validate_charindex_arity(sql)


@pytest.mark.parametrize('sql', [
    "SELECT CHARINDEX(N'-', value)",
    "SELECT CHARINDEX(N'-', value, 1)",
    "SELECT CHARINDEX(N'-', value, -1)",
    "SELECT CHARINDEX(NULL, value)",
    "SELECT CHARINDEX(N'', NULL, NULL)",
    "SELECT charindex /* comment,() */ ( N'a,b', value, COALESCE(NULL, 1))",
    "SELECT CHARINDEX(CONCAT(N'a',N'b'), REPLACE(value,N'(',N')'), ABS(-1))",
    "SELECT CHARINDEX(N'(', SUBSTRING(value, 1, 5))",
    "SELECT CHARINDEX(N'a', value) + CHARINDEX(N'b', value, 2)",
    "SELECT CHARINDEX(N'a', CONCAT(value, CHARINDEX(N'b',value,2)))",
    "SELECT STR_POSITION(value, N'-')",
    "SELECT STR_POSITION(value, N'-', -2)",
])
def test_two_or_three_nonempty_args_allow_inert_literals_and_nested_commas(sql):
    assert check(sql) is None


@pytest.mark.parametrize('sql', [
    "SELECT CHARINDEX(N'-', value, 1, 2)",
    "SELECT CHARINDEX(N'-', value, 1, MissingFourthColumn)",
    "SELECT STR_POSITION(value, N'-', 1, MissingFourthColumn)",
    "SELECT CHARINDEX(N'a', CONCAT(value, CHARINDEX(N'b',value,2,Missing)))",
    "SELECT CHARINDEX()",
    "SELECT CHARINDEX(value)",
    "SELECT CHARINDEX(,value)",
    "SELECT CHARINDEX(value,)",
    "SELECT CHARINDEX(value,,1)",
    "SELECT CHARINDEX(value,1,)",
    "SELECT CHARINDEX(value,1, /* no argument */ )",
    "SELECT CHARINDEX(value,1,())",
    "SELECT CHARINDEX(value,1",
    "SELECT CHARINDEX(value,COALESCE(1,2)",
    "SELECT STR_POSITION(value, N'-', 1, 2, 3)",
])
def test_unsupported_arity_empty_args_or_unclosed_call_are_rejected(sql):
    with pytest.raises(UnsafeQueryError):
        check(sql)


@pytest.mark.parametrize('sql', [
    "SELECT N'CHARINDEX(a,b,c,d)' AS label",
    "SELECT 'STR_POSITION(a,b,c,d)' AS label",
    "SELECT 1 /* CHARINDEX(a,b,c,d) */",
    "SELECT 1 -- CHARINDEX(a,b,c,d)\n",
    'SELECT [CHARINDEX], [STR_POSITION] FROM dbo.items',
    'SELECT "CHARINDEX", "STR_POSITION" FROM dbo.items',
    'SELECT dbo.CHARINDEX_COLUMN FROM dbo.items',
    'SELECT ABS(a,b,c,d)',
])
def test_literals_comments_identifiers_and_other_functions_do_not_acquire_new_rules(sql):
    assert check(sql) is None


def test_raw_fourth_unknown_column_cannot_disappear_before_function_validation():
    sql = "SELECT TOP (1) CHARINDEX(N'-', i.value, 1, i.Missing) AS position FROM dbo.items i"
    tree = sqlglot.parse_one(sql, read='tsql')
    assert 'Missing' not in tree.sql(dialect='tsql')
    with pytest.raises(UnsafeQueryError):
        function_policy.validate_registered_functions(tree, raw_sql=sql)


def test_optional_raw_guard_keeps_legal_ast_function_validation_compatible():
    sql = "SELECT TOP (1) CHARINDEX(N'-', i.value, -1) AS position FROM dbo.items i"
    tree = sqlglot.parse_one(sql, read='tsql')
    assert function_policy.validate_registered_functions(tree, raw_sql=sql) is None
    assert function_policy.validate_registered_functions(tree) is None


def test_ast_occurrence_rejection_is_retained_even_without_raw_sql():
    tree=sqlglot.parse_one("SELECT STR_POSITION(value,N'-',1,2) AS position",read='tsql')
    with pytest.raises(UnsafeQueryError,match='occurrence'):
        function_policy.validate_registered_functions(tree)


@pytest.mark.parametrize('sql', [
    "SELECT [CHARINDEX](N'-', value, 1, MissingFourthColumn)",
    'SELECT "CHARINDEX"(N\'-\', value, 1, MissingFourthColumn)',
    "SELECT [STR_POSITION](value, N'-', 1, MissingFourthColumn)",
])
def test_quoted_function_names_cannot_hide_a_fourth_argument(sql):
    with pytest.raises(UnsafeQueryError): check(sql)


@pytest.mark.parametrize('sql', [
    "SELECT [CHARINDEX](N'-', value)",
    'SELECT "CHARINDEX"(N\'-\', value, -1)',
])
def test_quoted_function_calls_still_allow_two_or_three_arguments(sql):
    assert check(sql) is None
