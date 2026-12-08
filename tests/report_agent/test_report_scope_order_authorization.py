"""Synthetic regression: preview rewriting must not hide report-only reads."""
import pytest

from report_agent.execution.report_query_scope import prepare_report_query
from report_agent.execution.safety import UnsafeQueryError

REFS = ('schema:u9:table:dbo.t', 'schema:u9:column:dbo.t.id')


@pytest.mark.parametrize('sql', [
    'SELECT t.id FROM dbo.t AS t ORDER BY t.secret',
    'SELECT t.id FROM dbo.t AS t ORDER BY (SELECT MAX(s.id) FROM other.dbo.secret AS s)',
])
def test_report_authorization_checks_original_order_dependencies(sql):
    with pytest.raises(UnsafeQueryError):
        prepare_report_query(sql, REFS, 10)


def test_valid_authorized_sort_preserves_business_sql():
    sql = 'SELECT t.id FROM dbo.t AS t ORDER BY t.id'
    proof = prepare_report_query(sql, REFS, 10)
    assert proof['authored_sql'] == sql
    assert proof['probe_presentation_order_removed'] is True
    assert proof['probe_max_rows'] == 10
