import hashlib, json, sys
from pathlib import Path
import pytest
import sqlglot
from report_agent.evaluation import registered_broker as b
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog
R=[{'database':'warehouse','schema':'dbo','table':'items','columns':[{'name':'id','type':'int','ordinal_position':1},{'name':'amount','type':'decimal','ordinal_position':3}],'source_sha256':'a'*64,'provenance':'synthetic'}]


def test_pipeline_cte_and_exact_serialization():
    tree=sqlglot.parse_one('WITH c AS (SELECT id,amount FROM dbo.items) SELECT id,amount FROM c',read='tsql')
    columns,gate=b.output_contract(tree,R,'warehouse',RegisteredNamespaceCatalog(R),10)
    assert columns==[{'name':'id','type':'integer'},{'name':'amount','type':'decimal'}]
    query=b.serialize_query(tree,columns,10)
    from report_agent.execution.registered_namespaces import validate_registered_read_only_sql
    validate_registered_read_only_sql(query,11,RegisteredNamespaceCatalog(R),default_database='warehouse')
    validate_registered_read_only_sql(b.count_query(tree),1,RegisteredNamespaceCatalog(R),default_database='warehouse')
    assert b.convert([{'id':'19007199254740993','amount':'19007199254740993.123456'}],columns)['rows']==[[9007199254740993,'9007199254740993.123456']]


def test_star_and_intrinsic_top():
    tree=b.expand_simple_stars(sqlglot.parse_one('SELECT TOP(2) * FROM dbo.items',read='tsql'),R,'warehouse')
    assert [x.name for x in tree.expressions]==['id','amount']
    plan=b.prepare(tree.sql(dialect='tsql'),10)
    assert b.certify(plan,2)['complete']
    with pytest.raises(ValueError):b.prepare('SELECT TOP(2) PERCENT id FROM dbo.items',10)


def test_link_requires_actual_proof(tmp_path):
    tree=sqlglot.parse_one('SELECT id FROM [DW-server].warehouse.dbo.items',read='tsql')
    with pytest.raises(ValueError):b.resolve_links(tree,{})
    path=tmp_path/'proof.json';path.write_text(json.dumps({'verified':True,'server':'DW-server','database':'warehouse','resolved_database':'warehouse'}))
    runtime={'linked_namespace_resolutions':[{'verified':True,'server':'DW-server','database':'warehouse','resolved_database':'warehouse','proof_file':str(path),'proof_sha256':b.sha(path)}]}
    assert b.resolve_links(tree,runtime).find(sqlglot.exp.Table).catalog=='warehouse'
    path.write_text('{}')
    with pytest.raises(ValueError):b.resolve_links(tree,runtime)


def test_block_and_sha_checks_before_network(tmp_path):
    spec={'id':'logical','reference_dataset':'ds','candidate_dataset':'new','ordered':False}
    config={'view_contracts':[dict(spec,blocked=True,blocked_reason='unsafe')]}
    with pytest.raises(ValueError,match='blocked'):
        b.execute({'artifact_role':'reference','views':[dict(spec,blocked=True,blocked_reason='unsafe')]},config)
    path=tmp_path/'input.cpt';path.write_text('<WorkBook/>')
    config={'view_contracts':[spec],'reference_cpt_sha256':'b'*64}
    req={'artifact_role':'reference','views':[spec],'cpt':str(path),'cpt_sha256':b.sha(path)}
    with pytest.raises(ValueError,match='allowlisted'):b.execute(req,config)

@pytest.mark.parametrize('role,dataset', [('reference','ds'), ('candidate','new'), ('reference_after','ds')])
@pytest.mark.parametrize('reported_count', ['1','2'])
def test_execute_single_view_exact_shape_and_original_default(tmp_path,monkeypatch,role,dataset,reported_count):
    raw=b'<WorkBook xmlVersion="20210101"><TableDataMap><TableData name="ds"><Connection><DatabaseName>SYNTHETIC_ALIAS</DatabaseName></Connection><Query>SELECT id, amount FROM dbo.items -- legitimate comment</Query></TableData></TableDataMap></WorkBook>'
    raw=raw.replace(b'name="ds"',('name="'+dataset+'"').encode())
    path=tmp_path/'report.cpt';path.write_bytes(raw)
    original=b.parse_finereport_xml(raw).findtext('./TableDataMap/TableData/Query')
    spec={'id':'logical','reference_dataset':'ds','candidate_dataset':'new','ordered':False}
    config={'view_contracts':[spec],'reference_cpt_sha256':b.sha(path),'resources':{'logical':{'query_sha256':hashlib.sha256(original.encode()).hexdigest()}},
            'runtime':{'transport_config':{'database':'warehouse'},'registry_resources':R,
                       'dataset_connections':{'reference':{'SYNTHETIC_ALIAS':'warehouse'},'candidate':{'SYNTHETIC_ALIAS':'warehouse'}},'expected_address':'TEST-ENDPOINT'}}
    calls=[]
    class T:
        def __init__(self,*args,**kwargs):pass
        def preflight(self):return {'connected':True,'database':'warehouse'}
        def fetch(self,sql,limit):
            calls.append(sql)
            if 'CONNECTIONPROPERTY' in sql:return [{'local_net_address':'TEST-ENDPOINT'}]
            from report_agent.execution.registered_namespaces import validate_registered_read_only_sql
            validate_registered_read_only_sql(sql,limit,RegisteredNamespaceCatalog(R),default_database='warehouse')
            if 'COUNT_BIG' in sql:return [{'exact_query_rows':reported_count}]
            return [{'id':'19007199254740993','amount':'1123.4500'}]
        def close(self):pass
    monkeypatch.setattr(b,'RegisteredFineReportReadonlyTransport',T)
    req={'artifact_role':role,'views':[spec],'cpt':str(path),'cpt_sha256':b.sha(path),'max_rows':10,
         'context':{'parameters':{},'target_id':'synthetic','data_version':'synthetic'}}
    if reported_count=='2':
        with pytest.raises(ValueError,match='count mismatch'):b.execute(req,config)
        return
    result=b.execute(req,config)
    assert result['complete'] and result['truncated'] is False
    assert result['views']['logical']['rows']==[[9007199254740993,'123.4500']]
    provenance=result['execution_provenance']['logical']
    assert provenance['raw_query_sha256']==hashlib.sha256(original.encode()).hexdigest()
    assert provenance['query_hash_normalization']==('exact' if role!='candidate' else None)
    assert provenance['audit_query_sha256']==(hashlib.sha256(original.encode()).hexdigest() if role!='candidate' else None)
    assert len(calls)==3

@pytest.mark.parametrize('kind,expression,expected', [
    ('nvarchar(max)', "N'${SUBSTITUTE(code,\"'\",\"''\")}'", "N'O''Reilly'"),
    ('date', "TRY_CONVERT(date, N'${SUBSTITUTE(code,\"'\",\"''\")}', 23)", 'TRY_CAST'),
    ('bigint', "TRY_CONVERT(bigint, N'${SUBSTITUTE(code,\"'\",\"''\")}')", 'TRY_CAST'),
])
def test_exact_compiler_declarations_bound_without_execution(kind,expression,expected):
    sql='DECLARE @code '+kind+' = '+expression+';\nSELECT TOP (1) @code AS bound_value'
    bound=b.bind_compiled_parameters(sql,{'code':"O'Reilly"})
    assert expected in bound and 'DECLARE' not in bound


@pytest.mark.parametrize('sql', [
    'EXEC dbo.calculate', 'DELETE FROM dbo.items',
    'SELECT TOP(1) id FROM dbo.items; DROP TABLE dbo.items',
    "SELECT '${missing}' AS value", 'SELECT @unbound AS value',
])
def test_binding_rejects_procedures_dynamic_and_missing_parameters(sql):
    with pytest.raises(ValueError):b.bind_compiled_parameters(sql,{})


@pytest.mark.parametrize('sql', [
    'SELECT secret FROM dbo.items',
    'SELECT id FROM unknown.dbo.items',
    'SELECT dangerous(id) AS bad FROM dbo.items',
    'SELECT id INTO stolen FROM dbo.items',
])
def test_actual_ast_gate_rejects_unauthorized_sql(sql):
    tree=sqlglot.parse_one(sql,read='tsql')
    with pytest.raises(ValueError):
        b.output_contract(tree,R,'warehouse',RegisteredNamespaceCatalog(R),10)


def test_null_tags_empty_types_and_precision_are_preserved():
    columns=[{'name':'empty','type':'text'},{'name':'missing','type':'text'},{'name':'d','type':'datetime'}]
    result=b.convert([{'empty':'1','missing':'0','d':'12024-01-01T00:00:00.1234560'}],columns)
    assert result['rows']==[['',None,'2024-01-01T00:00:00.123456']]
    assert b.convert([],columns)=={'columns':columns,'rows':[]}
    assert b.convert([{'empty':'1','missing':'0','d':'12024-01-01T00:00:00.1234567'}],columns)['rows'] == [['',None,'2024-01-01T00:00:00.1234567']]
    with pytest.raises(ValueError,match='Exact extended ISO datetime'):
        b.convert([{'empty':'1','missing':'0','d':'12024-01-01T00:00:00.12345678'}],columns)


def test_count_mismatch_and_sentinel_do_not_certify_complete():
    plan=b.prepare('SELECT TOP(3) id FROM dbo.items',2)
    assert b.certify(plan,3)['complete'] is False
    with pytest.raises(ValueError):b.certify(plan,4)


def test_cli_unknown_mapping_is_structured_blocked(tmp_path):
    import subprocess
    config=tmp_path/'config.json';request=tmp_path/'request.json';output=tmp_path/'output.json'
    config.write_text(json.dumps({'view_contracts':[{'id':'v','reference_dataset':None,'candidate_dataset':None}]}))
    request.write_text(json.dumps({'artifact_role':'candidate','views':[{'id':'v','reference_dataset':None,'candidate_dataset':None}]}))
    script=Path(b.__file__).parents[2]/'scripts'/'registered_benchmark_broker.py'
    run=subprocess.run([sys.executable,str(script),'--config',str(config),'--request',str(request),'--output',str(output)],capture_output=True)
    assert run.returncode==1
    receipt=json.loads(output.read_text())
    assert receipt['state']=='blocked' and receipt['error_type']=='ValueError'

def test_unicode_scalar_macro_remains_one_escaped_literal():
    bound=b.bind_compiled_parameters("SELECT N'${code}' AS code",{'code':"a'b"})
    assert "N'a''b'" in bound and "NN'" not in bound

def test_blocked_receipt_preserves_upstream_cause_and_request_binding():
    from report_agent.connectors.preview_protocol import PreviewExecutionError
    request={'artifact_role':'candidate','cpt_sha256':'a'*64,'context':{'parameters':{},'target_id':'synthetic','data_version':'synthetic'}}
    error=PreviewExecutionError('sql_permission_denied',code=400,message='Synthetic permission denied for function')
    error.diagnostic['unexpected_secret']='must not cross boundary'
    receipt=b.blocked_receipt(request,error)
    assert all(receipt[k]==request[k] for k in ('cpt_sha256','artifact_role','context'))
    assert receipt['complete'] is False and receipt['state']=='blocked'
    assert receipt['diagnostic']=={'category':'sql_permission_denied','upstream_code':'400','server_message':'Synthetic permission denied for function'}
    assert 'license' not in receipt['reason']


def test_main_writes_bound_structured_transport_failure(tmp_path,monkeypatch):
    from report_agent.connectors.preview_protocol import EvidenceTransportUnavailable
    config=tmp_path/'config.json';request=tmp_path/'request.json';output=tmp_path/'output.json'
    config.write_text('{}')
    req={'artifact_role':'reference_after','cpt_sha256':'b'*64,'context':{'target_id':'synthetic','data_version':'synthetic','parameters':{}}}
    request.write_text(json.dumps(req))
    monkeypatch.setattr(sys,'argv',['broker','--config',str(config),'--request',str(request),'--output',str(output)])
    def fail(*_):raise EvidenceTransportUnavailable(code='client_timeout')
    monkeypatch.setattr(b,'execute',fail)
    assert b.main()==1
    receipt=json.loads(output.read_text())
    assert all(receipt[k]==req[k] for k in ('cpt_sha256','artifact_role','context'))
    assert receipt['diagnostic']=={'category':'transport_unavailable','upstream_code':'client_timeout'}

@pytest.mark.parametrize('sql', [
    "DECLARE @p nvarchar(3); SET @p=N'${serialNumber}'; SET NOCOUNT ON; SELECT @p AS value",
    "DECLARE @p decimal(10,2)=12.345; SELECT @p AS value",
])
def test_original_static_batch_preserves_assignment_cast(sql):
    bound=b.bind_compiled_parameters(sql,{'serialNumber':"a'b; SELECT 9"})
    tree=sqlglot.parse_one(bound,read='tsql')
    assert isinstance(tree,sqlglot.exp.Select)
    assert isinstance(tree.expressions[0].this,sqlglot.exp.Cast)
    assert 'TRY_CAST' not in bound and 'DECLARE' not in bound and 'NOCOUNT' not in bound


@pytest.mark.parametrize('sql', [
    "DECLARE @p nvarchar(3); SET @p='x'; SELECT @p; SELECT 2",
    "DECLARE @p nvarchar(3); SET @p='x'; DELETE FROM items; SELECT @p",
    "DECLARE @p nvarchar(3); SET @p='x'; EXEC run; SELECT @p",
    "DECLARE @p nvarchar(3); SET @p='x'; IF 1=1 SELECT @p",
    "DECLARE @p nvarchar(3); SET @p=GETDATE(); SELECT @p",
])
def test_unsafe_static_batches_are_not_partially_executed(sql):
    with pytest.raises(ValueError):b.bind_compiled_parameters(sql,{})

def test_static_assignment_length_precision_and_injection_remain_ast_values():
    sql="DECLARE @p nvarchar(2); SET @p=N'${serialNumber}'; SET NOCOUNT ON; SELECT @p AS value"
    value="x'; EXEC evil; --"
    tree=sqlglot.parse_one(b.bind_compiled_parameters(sql,{'serialNumber':value}),read='tsql')
    cast=tree.expressions[0].this
    assert isinstance(cast,sqlglot.exp.Cast) and cast.this.this==value
    assert cast.args['to'].sql(dialect='tsql')=='NVARCHAR(2)'
    decimal=sqlglot.parse_one(b.bind_compiled_parameters('DECLARE @n numeric(38,10)=12345678901234567890.1234567890; SELECT @n AS n',{}),read='tsql')
    assert decimal.expressions[0].this.args['to'].sql(dialect='tsql')=='NUMERIC(38, 10)' or decimal.expressions[0].this.args['to'].sql(dialect='tsql')=='DECIMAL(38, 10)'
    assert decimal.expressions[0].this.this.this=='12345678901234567890.1234567890'
    default=sqlglot.parse_one(b.bind_compiled_parameters("DECLARE @p nvarchar='abc'; SELECT @p AS p",{}),read='tsql')
    assert default.expressions[0].this.args['to'].sql(dialect='tsql')=='NVARCHAR(1)'


@pytest.mark.parametrize('sql',[
    "DECLARE @p nvarchar(2)='a'; SET @p='b'; SELECT @p",
    "DECLARE @p int=1; SELECT 2 AS value",
    "DECLARE @p decimal(40,2)=1; SELECT @p",
    "DECLARE @p nvarchar(9000)='x'; SELECT @p",
    "DECLARE @p int; SET @p=(SELECT 1); SELECT @p",
    "CREATE TABLE #t(id int); SELECT id FROM #t",
])
def test_static_prefix_unsupported_semantics_fail_closed(sql):
    with pytest.raises(ValueError):b.bind_compiled_parameters(sql,{})

def test_reference_query_hash_defaults_exact_and_never_falls_back():
    raw='\n SELECT 1 AS value \n'
    resource={'query_sha256':hashlib.sha256(raw.strip().encode()).hexdigest()}
    with pytest.raises(ValueError,match='frozen audited'):b.reference_query_fingerprints(raw,resource)


def test_explicit_reference_outer_whitespace_hash_policy():
    raw='\n SELECT 1 AS value \n'
    resource={'query_sha256':hashlib.sha256(raw.strip().encode()).hexdigest(),'query_hash_normalization':'strip_outer_whitespace'}
    result=b.reference_query_fingerprints(raw,resource)
    assert result['raw_query_sha256']==hashlib.sha256(raw.encode()).hexdigest()
    assert result['audit_query_sha256']==resource['query_sha256']
    assert result['query_hash_normalization']=='strip_outer_whitespace'


def test_unknown_reference_query_hash_policy_is_rejected_even_matching_hash():
    raw='SELECT 1 AS value'
    resource={'query_sha256':hashlib.sha256(raw.encode()).hexdigest(),'query_hash_normalization':'guess'}
    with pytest.raises(ValueError,match='normalization'):b.reference_query_fingerprints(raw,resource)

@pytest.mark.parametrize('message,category', [
    ('physical resource is not registered: test.dbo.items','unregistered_physical_resource'),
    ('Original named connection has no verified database mapping','unverified_connection_mapping'),
    ('Explicit role dataset mapping missing','unmapped_view'),
    ('Static single SELECT required','unsafe_reference_program'),
    ('Unsupported static declaration type','unsupported_static_parameters'),
    ('Reference query differs from frozen audited dataset','reference_fingerprint_mismatch'),
    ('Physical target changed','target_identity_mismatch'),
    ('An unknown license-looking failure','broker_validation_failed'),
])
def test_fixed_framework_reason_categories(message,category):
    assert b.blocked_receipt({},ValueError(message))['diagnostic']['category']==category

@pytest.mark.parametrize('sql,names', [
    ('WITH c AS (SELECT * FROM dbo.items) SELECT c.* FROM c',['id','amount']),
    ('SELECT d.* FROM (SELECT id AS ItemID,amount AS Total FROM dbo.items) d',['ItemID','Total']),
    ('WITH c(A,B) AS (SELECT id,amount FROM dbo.items) SELECT * FROM c',['A','B']),
    ('SELECT * FROM (VALUES(1,2)) AS v(X,Y)',['X','Y']),
    ('SELECT a.*,d.Total FROM dbo.items a JOIN (SELECT amount AS Total FROM dbo.items) d ON a.amount=d.Total',['id','amount','Total']),
    ('WITH items AS (SELECT id AS ShadowID FROM dbo.items) SELECT * FROM items',['ShadowID']),
])
def test_scope_ordered_star_expansion_preserves_original_names(sql,names):
    tree=b.expand_simple_stars(sqlglot.parse_one(sql,read='tsql'),R,'warehouse')
    assert [p.alias_or_name for p in tree.expressions]==names


@pytest.mark.parametrize('sql',[
    'SELECT * FROM dbo.items a JOIN dbo.items b ON a.id=b.id',
    'SELECT missing.* FROM dbo.items',
    'SELECT * FROM (SELECT id,id FROM dbo.items) d',
    'WITH c(X) AS (SELECT id,amount FROM dbo.items) SELECT * FROM c',
    'SELECT * FROM missing.dbo.items',
])
def test_uncertified_star_sources_fail_without_deduplication(sql):
    with pytest.raises(ValueError):b.expand_simple_stars(sqlglot.parse_one(sql,read='tsql'),R,'warehouse')

@pytest.mark.parametrize('sql,names',[
    ('WITH c AS (SELECT * FROM dbo.items) SELECT * FROM c',['id','amount']),
    ('SELECT d.* FROM (SELECT id AS ItemID,amount AS Total FROM dbo.items) d',['ItemID','Total']),
    ('WITH c(A,B) AS (SELECT id,amount FROM dbo.items) SELECT c.* FROM c',['A','B']),
])
def test_expanded_scope_stars_still_pass_actual_namespace_type_gates(sql,names):
    tree=b.expand_simple_stars(sqlglot.parse_one(sql,read='tsql'),R,'warehouse')
    columns,gate=b.output_contract(tree,R,'warehouse',RegisteredNamespaceCatalog(R),10)
    assert [c['name'] for c in columns]==names
    query=b.serialize_query(tree,columns,10)
    from report_agent.execution.registered_namespaces import validate_registered_read_only_sql
    validate_registered_read_only_sql(query,11,RegisteredNamespaceCatalog(R),default_database='warehouse')
