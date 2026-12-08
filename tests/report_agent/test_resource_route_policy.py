"""Synthetic pre-transport route coverage; no credentials or query execution."""
import copy
import importlib.util
from pathlib import Path

import pytest
import sqlglot

from report_agent.evaluation import registered_broker as broker
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog
from report_agent.evaluation.resource_route_policy import require_resource_routes, ResourceRoutePolicyError


POLICY = {'policy': 'required-remote-database-routes-v1', 'databases': ['supplier']}


def fixture(tmp_path):
    spec = importlib.util.spec_from_file_location('route_fixture', Path(__file__).with_name('test_verified_remote_routes.py'))
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    route, catalog = module.setup(tmp_path)
    runtime = {'resource_route_policy': copy.deepcopy(POLICY), 'remote_resource_routes': [route]}
    return runtime, catalog, route


def test_validated_complete_route_and_legacy_direct_need_no_transport(tmp_path):
    runtime, catalog, _ = fixture(tmp_path)
    assert require_resource_routes(runtime, catalog, [('supplier', 'dbo', 'items')]) is None
    assert require_resource_routes({}, catalog, [('supplier', 'dbo', 'items')]) is None
    assert require_resource_routes({'resource_route_policy': {'policy': POLICY['policy'], 'databases': []}}, catalog,
                                   [('supplier', 'dbo', 'items')]) is None
    assert require_resource_routes({'resource_route_policy': POLICY}, catalog, [('local', 'dbo', 'items')]) is None


@pytest.mark.parametrize('policy', [None, True, [], {}, {**POLICY, 'extra': True},
    {**POLICY, 'policy': 'other'}, {**POLICY, 'databases': 'supplier'},
    {**POLICY, 'databases': ['supplier', 'SUPPLIER']},
    {**POLICY, 'databases': ['supplier.dbo']}, {**POLICY, 'databases': ['']},
    {**POLICY, 'databases': [1]}])
def test_invalid_policy_is_fixed_structured_error(tmp_path, policy):
    _, catalog, _ = fixture(tmp_path)
    with pytest.raises(ResourceRoutePolicyError) as caught:
        require_resource_routes({'resource_route_policy': policy}, catalog, [])
    assert caught.value.category == 'resource_route_policy_invalid'
    assert broker.blocked_receipt({}, caught.value)['diagnostic']['category'] == caught.value.category


def test_missing_and_partial_routes_reject_entire_physical_closure(tmp_path):
    runtime, catalog, _ = fixture(tmp_path)
    resources = [{'database': db, 'schema': 'dbo', 'table': table, 'columns': [{'name': 'id', 'type': 'int'}],
                  'source_sha256': 'a'*64, 'provenance': 'synthetic'}
                 for db, table in [('supplier', 'items'), ('supplier', 'hidden')]]
    catalog = RegisteredNamespaceCatalog(resources)
    for sql in [
        'WITH h AS (SELECT id FROM supplier.dbo.hidden) SELECT TOP (2) i.id FROM supplier.dbo.items i JOIN h ON h.id=i.id',
        'SELECT TOP (2) i.id FROM supplier.dbo.items i ORDER BY (SELECT MAX(id) FROM supplier.dbo.hidden)',
    ]:
        _, gate = broker.output_contract(sqlglot.parse_one(sql, read='tsql'), resources, 'supplier', catalog, 2)
        assert ('supplier', 'dbo', 'hidden') in gate.resource_names
        for routes in [[], runtime['remote_resource_routes']]:
            with pytest.raises(ResourceRoutePolicyError) as caught:
                require_resource_routes({**runtime, 'remote_resource_routes': routes}, catalog, gate.resource_names)
            assert caught.value.category == 'resource_route_coverage_missing'


def test_tampered_proof_never_counts_as_coverage(tmp_path):
    runtime, catalog, route = fixture(tmp_path)
    Path(route['linked_capture_file']).write_text('secret synthetic error content')
    with pytest.raises(ResourceRoutePolicyError) as caught:
        require_resource_routes(runtime, catalog, [('supplier', 'dbo', 'items')])
    assert caught.value.category == 'resource_route_proof_invalid'
    assert 'secret' not in str(caught.value)


def test_execute_missing_route_fails_before_transport_and_preserves_cpt(tmp_path, monkeypatch):
    sql = 'SELECT TOP (2) id FROM supplier.dbo.items'
    path = tmp_path/'candidate.cpt'
    path.write_text('<WorkBook><TableDataMap><TableData name="main"><Connection><DatabaseName>test</DatabaseName></Connection><Query><![CDATA['+sql+']]></Query></TableData></TableDataMap></WorkBook>')
    resource = {'database': 'supplier', 'schema': 'dbo', 'table': 'items', 'columns': [{'name':'id','type':'int'}], 'source_sha256':'a'*64,'provenance':'synthetic'}
    runtime = {'registry_resources':[resource], 'resource_route_policy':POLICY,
        'transport_config':{'database':'supplier'}, 'dataset_connections':{'candidate':{'test':'supplier'}}}
    view = {'id':'logical', 'candidate_dataset':'main'}
    config = {'runtime':runtime,'view_contracts':[view], 'resources':{'logical':{}}}
    request = {'artifact_role':'candidate','views':[view], 'cpt':str(path),'cpt_sha256':broker.sha(path), 'max_rows':2,'context':{'parameters':{}}}
    before = path.read_bytes()
    monkeypatch.setattr(broker, 'make_transport', lambda *a: pytest.fail('Transport creation must follow route coverage'))
    with pytest.raises(ResourceRoutePolicyError) as caught: broker.execute(request, config)
    assert caught.value.category == 'resource_route_coverage_missing'
    assert path.read_bytes() == before


@pytest.mark.parametrize('mode', ['covered', 'legacy', 'local'])
def test_ordinary_execute_reaches_transport_only_after_valid_route_policy(tmp_path, monkeypatch, mode):
    runtime, catalog, _ = fixture(tmp_path)
    path = tmp_path/'candidate.cpt'
    path.write_text('<WorkBook><TableDataMap><TableData name="main"><Connection><DatabaseName>test</DatabaseName></Connection><Query>SELECT TOP (2) id FROM supplier.dbo.items</Query></TableData></TableDataMap></WorkBook>')
    runtime.update(registry_resources=[{'database':'supplier','schema':'dbo','table':'items','columns':[{'name':'id','type':'int'}], 'source_sha256':'a'*64,'provenance':'synthetic'}],
                   transport_config={'database':'supplier'}, dataset_connections={'candidate':{'test':'supplier'}})
    if mode == 'legacy': runtime.pop('resource_route_policy'); runtime.pop('remote_resource_routes')
    if mode == 'local': runtime['resource_route_policy'] = {'policy':POLICY['policy'], 'databases':['different_remote_database']};runtime.pop('remote_resource_routes')
    view = {'id':'logical','candidate_dataset':'main'}
    request = {'artifact_role':'candidate','views':[view],'cpt':str(path),'cpt_sha256':broker.sha(path),'max_rows':2,'context':{'parameters':{}}}
    class ReachedTransport(Exception): pass
    calls = []
    def transport(*args):
        calls.append('construction'); raise ReachedTransport
    monkeypatch.setattr(broker,'make_transport',transport)
    with pytest.raises(ReachedTransport): broker.execute(request,{'runtime':runtime,'view_contracts':[view],'resources':{'logical':{}}})
    assert calls == ['construction']  # No connector or database query was executed.


@pytest.mark.parametrize('category', ['resource_route_policy_invalid','resource_route_proof_invalid','resource_route_coverage_missing'])
def test_safe_result_failure_retains_only_closed_route_category(tmp_path, category):
    from report_agent.evaluation.result_job import _failure_diagnostic, write
    request = tmp_path/'candidate-request.json'; response = tmp_path/'candidate-response.json'
    packet = {'artifact_role':'candidate','cpt_sha256':'a'*64,'context':{}}
    write(request,packet)
    write(response,broker.blocked_receipt(packet,ResourceRoutePolicyError(category)))
    result = _failure_diagnostic(tmp_path,'candidate_receipt_validation',ValueError('unavailable'),request,response)
    assert result['broker_category'] == category and result['broker_reason_code'] == category
    assert 'accuracy' not in result and 'upstream_code' not in result


def test_route_policy_never_expands_physical_authorization(tmp_path):
    runtime,catalog,_ = fixture(tmp_path)
    with pytest.raises(ValueError, match='not registered'):
        broker.output_contract(sqlglot.parse_one('SELECT TOP (2) id FROM supplier.dbo.unregistered',read='tsql'),[], 'supplier',catalog,2)


def test_static_complete_interface_absence_needs_no_execution_routes(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('absence_fixture', Path(__file__).with_name('test_field_absence_comment_parity.py'))
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    config, request, _ = module.fixture(tmp_path, monkeypatch, 'SELECT TOP (2) value AS other FROM dbo.items')
    config['runtime']['resource_route_policy'] = {'policy':POLICY['policy'], 'databases':['warehouse']}
    config['runtime']['remote_resource_routes'] = []
    packet = broker.execute(request,config)
    assert packet['query_executed'] is False and packet['scope_absence_certification']['candidate_field_absence_verified'] is True
