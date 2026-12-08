import pytest
from report_agent.reporting.finereport_parameters import compile_finereport_query


def test_report_parameter_declared_once_and_query_not_rewritten():
    sql='SELECT TOP 1 @dates AS dates, @code AS code, @code AS same_code'
    result=compile_finereport_query(sql,('schema:u9:table:dbo.T','schema:u9:column:dbo.T.d'))
    assert result.count('DECLARE @code ')==1
    assert 'TRY_CONVERT(date,' in result
    assert '${SUBSTITUTE(code,"\'","\'\'")}' in result
    assert result.endswith(sql)


def test_unknown_parameter_and_writes_are_rejected():
    with pytest.raises(ValueError):compile_finereport_query('SELECT TOP 1 @unknown AS value',('schema:u9:table:dbo.T','schema:u9:column:dbo.T.d'))
    with pytest.raises(Exception):compile_finereport_query('DELETE FROM t',('schema:u9:table:dbo.T','schema:u9:column:dbo.T.d'))



def test_drilldown_macro_names_preserve_original_case_and_numeric_types():
    result=compile_finereport_query('SELECT TOP 1 @Year y, @Mon m, @CN c, @cuscode customer',('schema:u9:table:dbo.T','schema:u9:column:dbo.T.d'))
    assert '${SUBSTITUTE(Year,' in result
    assert '${SUBSTITUTE(Mon,' in result
    assert '${SUBSTITUTE(CN,' in result
    assert 'DECLARE @year bigint = TRY_CONVERT(bigint,' in result
    assert 'DECLARE @mon bigint = TRY_CONVERT(bigint,' in result


def test_explicit_custom_parameter_preserves_case_and_rejects_sql_types():
    refs=('schema:u9:table:dbo.T','schema:u9:column:dbo.T.d')
    result=compile_finereport_query('SELECT TOP 1 @startDate d',refs,parameter_types={'startDate':'date'})
    assert '${SUBSTITUTE(startDate,' in result
    assert 'TRY_CONVERT(date,' in result
    with pytest.raises(ValueError):
        compile_finereport_query('SELECT TOP 1 @x d',refs,parameter_types={'x':'int; DELETE FROM t'})
