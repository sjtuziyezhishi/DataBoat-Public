import pytest
import sqlglot
from report_agent.evaluation.readonly_procedure import compile_readonly_procedure

DEFINITION='CREATE PROCEDURE dbo.p @code nvarchar(20), @n int=1 AS BEGIN SET NOCOUNT ON; SELECT id FROM dbo.items WHERE code=@code AND id=@n OPTION(MAXRECURSION 0); END'
TARGET=['linked','warehouse','dbo','p']


def test_integer_ast_alias_is_supported_in_existing_scalar_prefix():
    from report_agent.evaluation.registered_broker import bind_static_parameters
    assert 'CAST(7 AS INTEGER)' in bind_static_parameters('DECLARE @n int=7; SELECT @n AS id',{})


def test_empty_comment_statement_in_static_prefix_is_not_executable_sql():
    from report_agent.evaluation.registered_broker import bind_static_parameters
    sql='DECLARE @n int=7; /* isolated comment */; SELECT @n AS id;'
    assert 'CAST(7 AS INTEGER)' in bind_static_parameters(sql,{})
    with pytest.raises(ValueError):bind_static_parameters(sql.replace('/* isolated comment */','DELETE FROM dbo.items'),{})


def test_static_procedure_becomes_select_with_declared_parameter_casts():
    plan=compile_readonly_procedure(DEFINITION,"EXEC [linked].[warehouse].dbo.p N'O''Brien'",call_target=TARGET)
    tree=sqlglot.parse_one(plan['sql'],read='tsql')
    assert isinstance(tree,sqlglot.exp.Select)
    assert not list(tree.find_all(sqlglot.exp.Parameter))
    assert "CAST(N'O''Brien' AS NVARCHAR(20))" in plan['sql']
    assert 'CAST(1 AS INTEGER)' in plan['sql']
    assert 'OPTION(MAXRECURSION 0)' in plan['sql']
    assert plan['module_database']=='warehouse' and plan['definition_executed'] is False
    assert plan['requires_registered_readonly_gate'] is True


@pytest.mark.parametrize('call',[
    "EXEC [other].[warehouse].dbo.p N'x'", "EXEC [linked].[warehouse].dbo.p N'x'; DELETE dbo.items",
    "EXEC [linked].[warehouse].dbo.p @code=N'x'", "EXEC [linked].[warehouse].dbo.p (SELECT code FROM dbo.items)",
    "EXEC [linked].[warehouse].dbo.p N'x', 1, 2", "EXEC [linked].[warehouse].dbo.p @value",
])
def test_unapproved_call_or_dynamic_arguments_never_expand(call):
    with pytest.raises(ValueError):compile_readonly_procedure(DEFINITION,call,call_target=TARGET)


@pytest.mark.parametrize('definition',[
    DEFINITION.replace('SET NOCOUNT ON','DELETE FROM dbo.items'),
    DEFINITION.replace('SELECT id FROM','SELECT id INTO dbo.copied FROM'),
    DEFINITION.replace('SET NOCOUNT ON','SET XACT_ABORT ON'),
    DEFINITION.replace('END','END; DELETE FROM dbo.items'),
    DEFINITION.replace('MAXRECURSION 0','RECOMPILE'),
    DEFINITION.replace('PROCEDURE dbo.p','PROCEDURE dbo.other'),
    DEFINITION.replace('SELECT id FROM','SELECT @n = id FROM'),
])
def test_side_effects_and_unknown_program_shapes_do_not_expand(definition):
    with pytest.raises(ValueError):compile_readonly_procedure(definition,"EXEC [linked].[warehouse].dbo.p N'x'",call_target=TARGET)


def procedure_case(tmp_path, monkeypatch, role='reference'):
    import hashlib,json
    from report_agent.evaluation import registered_broker as broker
    definition = 'CREATE PROCEDURE dbo.p @n int AS BEGIN SET NOCOUNT ON; WITH c AS (SELECT id FROM dbo.items UNION ALL SELECT id FROM dbo.items) SELECT id FROM c WHERE id=@n OPTION(MAXRECURSION 0); END'
    capture = dict(state='measured',object_type='P',definition_executed=False,database_modified=False,
        database='warehouse',schema='dbo',name='p',identity=dict(connected=True,database='warehouse'),
        definition=definition,definition_bytes=len(definition.encode('utf-16-le')),
        definition_sha256=hashlib.sha256(definition.encode('utf-16-le')).hexdigest())
    file=tmp_path/'capture.json';file.write_text(json.dumps(capture),encoding='utf8')
    query="EXEC linked.warehouse.dbo.p '${n}'"
    path=tmp_path/'report.cpt';path.write_text('<WorkBook><TableDataMap><TableData name="ds"><Connection><DatabaseName>alias</DatabaseName></Connection><Query>'+query+'</Query></TableData></TableDataMap></WorkBook>',encoding='utf8')
    spec=dict(id='v',reference_dataset='ds',candidate_dataset='ds',ordered=False)
    record=dict(capture_file=str(file),capture_sha256=broker.sha(file),call_target=TARGET)
    resource=dict(query_sha256=hashlib.sha256(query.encode()).hexdigest(),reference_procedure=record)
    registered=[dict(database='warehouse',schema='dbo',table='items',columns=[dict(name='id',type='int',ordinal_position=1)],source_sha256='a'*64,provenance='synthetic')]
    config=dict(view_contracts=[spec],reference_cpt_sha256=broker.sha(path),resources={'v':resource},
        runtime=dict(transport_config=dict(database='warehouse'),registry_resources=registered,
            dataset_connections={'reference':{'alias':'other'},'candidate':{'alias':'warehouse'}},expected_address='synthetic'))
    calls=[]
    class Transport:
        def __init__(self,*args,**kwargs):pass
        def preflight(self):return dict(connected=True,database='warehouse')
        def fetch(self,sql,limit):
            calls.append(sql)
            from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog,validate_registered_read_only_sql
            validate_registered_read_only_sql(sql,limit,RegisteredNamespaceCatalog(registered),default_database='warehouse')
            if 'CONNECTIONPROPERTY' in sql:return [{'local_net_address':'synthetic'}]
            if 'COUNT_BIG' in sql:return [{'exact_query_rows':'1'}]
            return [{'id':'17'}]
        def close(self):pass
    monkeypatch.setattr(broker,'RegisteredFineReportReadonlyTransport',Transport)
    request=dict(artifact_role=role,views=[spec],cpt=str(path),cpt_sha256=broker.sha(path),max_rows=10,context=dict(parameters={'n':'7'}))
    return broker,request,config,capture,file,calls

@pytest.mark.parametrize('role',['reference','reference_after'])
def test_frozen_reference_procedure_uses_real_broker_gates(tmp_path,monkeypatch,role):
    broker,request,config,capture,file,calls=procedure_case(tmp_path,monkeypatch,role)
    result=broker.execute(request,config)
    provenance=result['execution_provenance']['v']
    assert result['views']['v']['rows']==[[7]]
    assert provenance['raw_query_sha256']==config['resources']['v']['query_sha256']
    assert 'CAST' in provenance['bound_query'] and 'UNION ALL' in provenance['bound_query']
    assert provenance['reference_procedure_expansion']['capture_sha256']==broker.sha(file)
    assert provenance['reference_procedure_expansion']['definition_executed'] is False
    assert len(calls)==3 and all(not sql.lstrip().upper().startswith(('EXEC','CREATE')) for sql in calls)

@pytest.mark.parametrize('change',['file_hash','state','object_type','definition_executed','database','schema','name','definition_bytes','definition_sha256','transport_database','query_hash','cpt_hash'])
def test_reference_procedure_invalid_capture_or_fingerprint_never_reaches_transport(tmp_path,monkeypatch,change):
    import json
    broker,request,config,capture,file,calls=procedure_case(tmp_path,monkeypatch)
    if change=='file_hash':file.write_text('{}')
    elif change=='transport_database':config['runtime']['transport_config']['database']='other'
    elif change=='query_hash':config['resources']['v']['query_sha256']='b'*64
    elif change=='cpt_hash':config['reference_cpt_sha256']='b'*64
    else:
        capture[change]={'state':'unavailable','object_type':'FN','definition_executed':True,'definition_bytes':1}.get(change,'wrong')
        file.write_text(json.dumps(capture));config['resources']['v']['reference_procedure']['capture_sha256']=broker.sha(file)
    with pytest.raises(ValueError):broker.execute(request,config)
    assert not calls


def test_candidate_exec_never_uses_reference_expansion(tmp_path,monkeypatch):
    broker,request,config,capture,file,calls=procedure_case(tmp_path,monkeypatch,'candidate')
    with pytest.raises(ValueError):broker.execute(request,config)
    assert not calls


def test_candidate_select_ignores_invalid_reference_capture(tmp_path,monkeypatch):
    import hashlib
    broker,request,config,capture,file,calls=procedure_case(tmp_path,monkeypatch,'candidate')
    path=__import__('pathlib').Path(request['cpt'])
    path.write_text(path.read_text().replace("EXEC linked.warehouse.dbo.p '${n}'",'SELECT id FROM dbo.items'))
    request['cpt_sha256']=broker.sha(path)
    file.write_text('invalid')
    result=broker.execute(request,config)
    assert 'reference_procedure_expansion' not in result['execution_provenance']['v']
    assert result['views']['v']['rows']==[[7]]


@pytest.mark.parametrize('replacement',['dbo.secret','dbo.evil(id)','id INTO dbo.stolen'])
def test_expanded_procedure_still_runs_physical_and_function_gates(tmp_path,monkeypatch,replacement):
    import hashlib,json
    broker,request,config,capture,file,calls=procedure_case(tmp_path,monkeypatch)
    definition=capture['definition']
    if replacement=='dbo.secret':definition=definition.replace('dbo.items',replacement)
    else:definition=definition.replace('SELECT id FROM dbo.items','SELECT '+replacement+' FROM dbo.items')
    capture.update(definition=definition,definition_bytes=len(definition.encode('utf-16-le')),
        definition_sha256=hashlib.sha256(definition.encode('utf-16-le')).hexdigest())
    file.write_text(json.dumps(capture));config['resources']['v']['reference_procedure']['capture_sha256']=broker.sha(file)
    with pytest.raises(ValueError):broker.execute(request,config)
    assert not calls


def test_capture_change_during_transport_does_not_produce_receipt(tmp_path,monkeypatch):
    broker,request,config,capture,file,calls=procedure_case(tmp_path,monkeypatch)
    factory=broker.RegisteredFineReportReadonlyTransport
    class Changed(factory):
        def fetch(self,sql,limit):
            result=super().fetch(sql,limit)
            if 'COUNT_BIG' in sql:file.write_text('{}')
            return result
    monkeypatch.setattr(broker,'RegisteredFineReportReadonlyTransport',Changed)
    with pytest.raises(ValueError,match='capture changed'):broker.execute(request,config)
