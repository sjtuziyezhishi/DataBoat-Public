import pytest
import sqlglot
from report_agent.evaluation.parameter_scenarios import build_parameter_domain_query


SQL="SELECT TOP(100) t.id,t.label FROM demo_catalog.dbo.items AS t WHERE t.active=1 AND t.company=LOWER(LTRIM(RTRIM('${company}'))) AND t.doc='${doc}'"


def test_parameter_domain_is_separate_from_unchanged_scoring_query():
    plan=build_parameter_domain_query(SQL,['company','doc'],max_rows=20)
    assert plan['source_sql']==SQL and plan['purpose']=='parameter_discovery_only_not_scoring'
    query=plan['sql'];tree=sqlglot.parse_one(query,read='tsql')
    assert tree.args['distinct'] and int(tree.args['limit'].expression.this)==20
    assert "t.active = 1" in query and 't.company' in query and 'LOWER' in query
    assert '${' not in query and '__SCENARIO_' not in query
    assert [e.alias for e in tree.expressions]==['company','doc']
    assert 'ORDER BY' in query
    assert 'CASE' not in query.split('ORDER BY',1)[1]


@pytest.mark.parametrize('sql,names',[
    ("SELECT id FROM dbo.t WHERE id='${x}' OR active=1",['x']),
    ("SELECT '${x}' AS id FROM dbo.t",['x']),
    ("SELECT id FROM dbo.t WHERE LOWER(id)='${x}'",['x']),
    ("SELECT DISTINCT id FROM dbo.t WHERE id='${x}'",['x']),
    ("SELECT id INTO dbo.copy FROM dbo.t WHERE id='${x}'",['x']),
    ("SELECT id FROM dbo.t WHERE id='${x}'",['x','missing']),
    ("SELECT id FROM dbo.t WHERE id='${x}'",['x','x']),
    ("SELECT id FROM dbo.t WHERE id='${x}' AND other='${x}'",['x']),
])
def test_ambiguous_or_noncertified_domain_shape_is_not_guessed(sql,names):
    with pytest.raises(ValueError):build_parameter_domain_query(sql,names,max_rows=20)


def test_discovery_budget_does_not_change_the_scoring_query():
    with pytest.raises(ValueError):build_parameter_domain_query(SQL,['company','doc'],max_rows=True)


def test_common_cte_filter_scope_keeps_only_transitive_dependencies():
    sql="WITH base AS (SELECT id FROM dbo.items), chosen AS (SELECT id FROM base WHERE id='${id}'), unused AS (SELECT id FROM dbo.other) SELECT id FROM chosen"
    p=build_parameter_domain_query(sql,['id'])
    assert p['source_sql']==sql and p['parameter_scope']=='cte'
    tree=sqlglot.parse_one(p['sql'],read='tsql')
    assert [c.alias for c in tree.args['with_'].expressions]==['base']
    assert 'dbo.other' not in p['sql'] and '${' not in p['sql']


def test_parameters_in_different_query_scopes_are_not_guessed():
    sql="WITH a AS (SELECT id FROM dbo.items WHERE id='${x}') SELECT id FROM a WHERE id='${y}'"
    with pytest.raises(ValueError):build_parameter_domain_query(sql,['x','y'])


@pytest.mark.parametrize('use_view_runtime',[False,True])
@pytest.mark.parametrize('trial_outcome',['nonempty','empty','error'])
def test_selected_tuple_is_validated_by_original_broker_not_domain_projection(monkeypatch,tmp_path,trial_outcome,use_view_runtime):
    from report_agent.evaluation.parameter_scenarios import discover_parameter_scenarios
    from report_agent.evaluation import registered_broker as broker
    import hashlib
    sql="SELECT id FROM dbo.items WHERE id='${id}'"
    raw=('<WorkBook><TableDataMap><TableData name="ds"><Connection><DatabaseName>alias</DatabaseName></Connection><Query>'+sql+'</Query></TableData></TableDataMap></WorkBook>').encode()
    path=tmp_path/'reference.cpt';path.write_bytes(raw)
    spec={'id':'v','reference_dataset':'ds','candidate_dataset':'new'}
    request={'artifact_role':'reference','cpt':str(path),'cpt_sha256':hashlib.sha256(raw).hexdigest(),'views':[spec],
             'context':{'parameters':{'id':''}},'max_rows':20}
    runtime={'registry_resources':[],'transport_config':{'database':'warehouse'},'dataset_connections':{'reference':{'alias':'warehouse'}},'expected_address':'synthetic'}
    config={'runtime':runtime,'view_contracts':[spec]}
    if use_view_runtime:
        override=tmp_path/'view-runtime.json'
        override.write_text(__import__('json').dumps(runtime))
        config['view_runtime_configs']={'v':str(override)}
        config['runtime']={'invalid_default_runtime':True}
    calls=[]
    def execute(req,cfg):
        calls.append(req['context']['parameters'].copy())
        if req['context']['parameters']['id'] and trial_outcome=='error':raise ValueError('synthetic trial failure')
        return {'complete':True,'views':{'v':{'rows':[['3']] if req['context']['parameters']['id'] and trial_outcome=='nonempty' else []}}}
    monkeypatch.setattr(broker,'execute',execute)
    monkeypatch.setattr(broker,'blocked_receipt',lambda request,error:{'complete':False})
    monkeypatch.setattr(broker,'RegisteredNamespaceCatalog',lambda _:object())
    class T:
        closed=False
        def preflight(self):return {'connected':True}
        def fetch(self,query,limit):return [{'local_net_address':'synthetic'}] if 'CONNECTIONPROPERTY' in query else [{'id':'3'}]
        def close(self):self.closed=True
    t=T();monkeypatch.setattr(broker,'make_transport',lambda *args:t)
    result=discover_parameter_scenarios(request,config,max_candidates=5)
    if trial_outcome=='nonempty':
        assert result['state']=='selected' and result['selected_request']['context']['parameters']=={'id':'3'}
    else:
        assert result['state']=='no_validated_nonempty_scenario' and result['selected_request'] is None
    assert calls==[{'id':''},{'id':'3'}] and t.closed
    assert request['context']['parameters']=={'id':''}
    assert result['plan']['source_sql']==sql and result['scoring_sql_changed'] is False


def test_baseline_fingerprint_failure_prevents_discovery_transport(monkeypatch):
    from report_agent.evaluation.parameter_scenarios import discover_parameter_scenarios
    from report_agent.evaluation import registered_broker as broker
    def rejected(*args):raise ValueError('Reference is not fixed allowlisted CPT')
    monkeypatch.setattr(broker,'execute',rejected)
    monkeypatch.setattr(broker,'make_transport',lambda *args:pytest.fail('Probe must not connect'))
    with pytest.raises(ValueError,match='allowlisted'):
        discover_parameter_scenarios({'artifact_role':'reference'}, {})
