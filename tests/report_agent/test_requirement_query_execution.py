import pytest

from report_agent.requirements.execution import prepare_query, execute_query


def contract():
    return {
        'source_id': 'synthetic', 'database': 'demo',
        'resources': [{'database': 'demo', 'schema': 'dbo', 'table': 'Orders',
                       'source_sha256': 'a'*64, 'provenance': 'synthetic fixture',
                       'columns': [{'name': 'Code', 'type': 'nvarchar'},
                                   {'name': 'Org', 'type': 'nvarchar'}]}],
        'columns': [{'name': 'order_number', 'type': 'text'}],
        'required_predicates': ['o.Org = @org'],
        'parameters': {'org': {'type': 'text'}},
        'source_expression': 'dbo.Orders AS o',
        'projection_expressions': {'order_number':'o.Code'}, 'required_joins': [],
    }


SQL = 'SELECT o.Code AS order_number FROM dbo.Orders AS o WHERE o.Org = @org'


def test_native_fetcher_preserves_verified_routes_and_closes_transport(monkeypatch):
    from report_agent.requirements.execution import native_fetcher
    from report_agent.connectors import registered_native
    seen=[]
    class Transport:
        def __init__(self,config,*,catalog,remote_routes):seen.append(remote_routes)
        def preflight(self):pass
        def fetch(self,sql,limit):
            return [{'endpoint':'192.0.2.1'}] if 'local_net_address' in sql else [{'order_number':'A'}]
        def close(self):seen.append('closed')
    monkeypatch.setattr(registered_native,'RegisteredNativeReadonlyTransport',Transport)
    routes=[{'proof':'private measured fixture'}]
    runtime=dict(resources=contract()['resources'],profiles_file='private',profile_id='reader',
                 database='demo',expected_address='192.0.2.1',remote_resource_routes=routes)
    assert native_fetcher(runtime)(SQL,10)==[{'order_number':'A'}]
    assert seen==[routes,'closed']


def test_missing_scope_is_rejected_before_executor():
    with pytest.raises(ValueError, match='predicate'):
        prepare_query(SQL.split(' WHERE')[0], {'org':'demo'}, contract(), max_rows=10)


def test_scope_under_or_does_not_satisfy_confirmation():
    with pytest.raises(ValueError, match='predicate'):
        prepare_query(SQL+' OR 1=1', {'org':'demo'}, contract(), max_rows=10)


def test_extra_filter_or_grouping_cannot_silently_change_confirmed_scope():
    for sql in [SQL+' AND 1=0', SQL+' GROUP BY o.Code', SQL.replace('SELECT ', 'SELECT DISTINCT ')]:
        with pytest.raises(ValueError):
            prepare_query(sql, {'org':'demo'}, contract(), max_rows=10)


def test_bound_parameter_is_inert_and_authored_query_has_no_artificial_top():
    plan = prepare_query(SQL, {'org': "x'quoted"}, contract(), max_rows=10)
    assert plan['parameters']['org'].startswith("x'")
    assert 'TOP' not in plan['sql'].upper()
    assert 'TOP' in plan['probe_sql'].upper()
    # The shared gate conservatively refuses executable-looking literal text.
    with pytest.raises(ValueError):
        prepare_query(SQL, {'org': "x'; DROP TABLE Orders;--"}, contract(), max_rows=10)


def test_write_unknown_table_and_float_parameter_fail_closed():
    for sql in ['DELETE FROM dbo.Orders', 'SELECT x.Code AS order_number FROM dbo.Other x']:
        with pytest.raises(ValueError):
            prepare_query(sql, {'org':'demo'}, contract(), max_rows=10)
    with pytest.raises(ValueError):
        prepare_query(SQL, {'org':1.2}, contract(), max_rows=10)


def test_complete_and_truncated_results_have_different_status():
    plan = prepare_query(SQL, {'org':'demo'}, contract(), max_rows=1)
    complete = execute_query(plan, lambda sql, limit: [{'order_number':'A'}])
    truncated = execute_query(plan, lambda sql, limit: [{'order_number':'A'}, {'order_number':'B'}])
    assert complete['complete'] is True
    assert truncated['complete'] is False
    assert truncated['truncated'] is True
    assert len(truncated['rows']) == 1


def test_executor_failure_is_not_successful_empty_snapshot():
    def fail(sql, limit):
        raise ConnectionError('private endpoint detail')
    with pytest.raises(ConnectionError):
        execute_query(prepare_query(SQL, {'org':'demo'}, contract(), max_rows=10), fail)


def test_result_output_columns_must_match_contract():
    with pytest.raises(ValueError):
        execute_query(prepare_query(SQL, {'org':'demo'}, contract(), max_rows=10),
                      lambda sql, limit: [{'unexpected':'A'}])


def test_model_cannot_replace_confirmed_fields_with_constants_or_extra_sources():
    bad = SQL.replace('o.Code AS order_number', "'fake' AS order_number")
    c = contract()
    c['projection_expressions'] = {'order_number':'o.Code'}
    with pytest.raises(ValueError, match='projection'):
        prepare_query(bad, {'org':'demo'}, c, max_rows=10)


def test_registered_other_table_or_nested_population_cannot_replace_confirmed_source():
    c=contract()
    c['resources'].append({**c['resources'][0], 'table':'Other'})
    for source in ['dbo.Other AS o', '(SELECT TOP (1) Code, Org FROM dbo.Orders) AS o']:
        sql=SQL.replace('dbo.Orders AS o',source)
        with pytest.raises(ValueError):
            prepare_query(sql, {'org':'demo'}, c, max_rows=10)


def test_authored_business_top_is_preserved_not_replaced_by_preview_limit():
    c=contract();c['business_top']=1
    p=prepare_query(SQL.replace('SELECT ', 'SELECT TOP (1) '), {'org':'demo'},c,max_rows=10)
    assert 'TOP 1 ' in p['probe_sql']
