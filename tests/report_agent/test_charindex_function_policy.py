"""Native SQL Server CHARINDEX remains a pure, evidenced string expression."""
import pytest
import sqlglot

from report_agent.execution.function_policy import validate_registered_functions
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog, validate_registered_read_only_sql
from report_agent.execution.report_query_scope import REPORT_SCOPE_MODE, prepare_report_query, validate_generation_query


REFS = ('schema:u9:table:dbo.items','schema:u9:column:dbo.items.value')
CATALOG = RegisteredNamespaceCatalog([{'database':'warehouse','schema':'dbo','table':'items',
    'source_sha256':'a'*64,'provenance':'synthetic complete metadata',
    'columns':[{'name':'value','type':'nvarchar'}]}])


@pytest.mark.parametrize('expression', ["CHARINDEX(N'-', i.value)", "CHARINDEX(N'-', i.value, 2)",
    "CHARINDEX(N'-', i.value, -1)", "CHARINDEX(NULL, i.value)",
    "CHARINDEX(CONCAT(N'a',N','), COALESCE(i.value,N'(,)'),2)",
    "CHARINDEX(N'x',CONCAT(i.value,N'CHARINDEX(a,b,c,d)'))"])
def test_charindex_uses_parser_canonical_name_and_passes_all_formal_query_gates(expression):
    sql = 'SELECT TOP (20) '+expression+' AS position FROM dbo.items AS i'
    tree = sqlglot.parse_one(sql, read='tsql')
    function = next(tree.find_all(sqlglot.exp.StrPosition))
    assert function.sql_name() == 'STR_POSITION'
    validate_registered_functions(tree)
    generated = validate_generation_query(sql,20,'tsql',REFS,query_scope_mode=REPORT_SCOPE_MODE)
    assert generated['authored_sql'] == sql
    physical = validate_registered_read_only_sql(sql,20,CATALOG,default_database='warehouse')
    assert physical.resource_names == (('warehouse','dbo','items'),)
    probe = prepare_report_query(sql,REFS,20)
    assert probe['authored_sql'] == sql and 'CHARINDEX' in probe['probe_sql']


@pytest.mark.parametrize('sql', [
    "SELECT TOP (20) unknown_string_function(i.value) AS position FROM dbo.items AS i",
    "SELECT TOP (20) dbo.CHARINDEX(N'-', i.value) AS position FROM dbo.items AS i",
    "SELECT TOP (20) dbo.unknown_string_function(i.value) AS position FROM dbo.items AS i",
    "SELECT TOP (20) STR_POSITION(i.value,N'-',2,3) AS position FROM dbo.items AS i",
])
def test_function_policy_still_rejects_unknown_or_qualified_functions(sql):
    with pytest.raises(ValueError):
        validate_registered_functions(sqlglot.parse_one(sql,read='tsql'))
    with pytest.raises(ValueError):
        validate_registered_read_only_sql(sql,20,CATALOG,default_database='warehouse')
    with pytest.raises(ValueError):
        prepare_report_query(sql,REFS,20)


@pytest.mark.parametrize('sql', [
    "SELECT TOP (20) CHARINDEX(N'-', i.Missing) AS position FROM dbo.items AS i",
    "SELECT TOP (20) CHARINDEX(N'-', i.value) AS position FROM other.dbo.items AS i",
    "SELECT TOP (20) CHARINDEX(N'-', i.value) AS position FROM server.warehouse.dbo.items AS i",
    "SELECT TOP (20) CHARINDEX(N'-', i.value) AS position INTO stolen FROM dbo.items AS i",
    "SELECT TOP (20) CHARINDEX(N'-', i.value) AS position FROM dbo.items AS i; DELETE FROM dbo.items",
])
def test_builtin_support_does_not_authorize_new_columns_namespaces_or_writes(sql):
    with pytest.raises(ValueError):
        validate_registered_read_only_sql(sql,20,CATALOG,default_database='warehouse')
    with pytest.raises(ValueError):
        prepare_report_query(sql,REFS,20)


@pytest.mark.parametrize('sql', [
    "SELECT TOP (20) CHARINDEX(N'-',i.value,2,3) AS position FROM dbo.items i",
    "SELECT TOP (20) CHARINDEX(N'-',i.value,2,i.Missing) AS position FROM dbo.items i",
    "SELECT TOP (20) STR_POSITION(i.value,N'-',2,3) AS position FROM dbo.items i",
])
def test_raw_invalid_arity_cannot_disappear_before_formal_query_validation(sql):
    with pytest.raises(ValueError, match='CHARINDEX|STR_POSITION|argument|arity'):
        validate_generation_query(sql,20,'tsql',REFS,query_scope_mode=REPORT_SCOPE_MODE)
    with pytest.raises(ValueError, match='CHARINDEX|STR_POSITION|argument|arity'):
        validate_registered_read_only_sql(sql,20,CATALOG,default_database='warehouse')
    with pytest.raises(ValueError, match='CHARINDEX|STR_POSITION|argument|arity'):
        prepare_report_query(sql,REFS,20)


def test_fine_report_compiler_and_scalar_binder_keep_legal_parameters_and_refuse_fourth_argument():
    from report_agent.reporting.finereport_parameters import compile_finereport_query
    from report_agent.evaluation.registered_broker import bind_compiled_parameters
    sql = 'SELECT TOP (20) CHARINDEX(@code,i.value,2) AS position FROM dbo.items i'
    compiled = compile_finereport_query(sql,REFS,20)
    bound = bind_compiled_parameters(compiled, {'code':"x'y"})
    assert 'CHARINDEX' in bound and "x''y" in bound
    with pytest.raises(ValueError, match='CHARINDEX|argument|arity'):
        bind_compiled_parameters(compiled.replace('i.value,2)', 'i.value,2,i.Missing)'), {'code':"x'y"})
    invalid = "SELECT TOP (20) CHARINDEX(N'x',i.value,2,i.Missing) AS position FROM dbo.items i"
    with pytest.raises(ValueError, match='CHARINDEX|argument|arity'):
        compile_finereport_query(invalid,REFS,20)
    with pytest.raises(ValueError, match='CHARINDEX|argument|arity'):
        bind_compiled_parameters(invalid,{})


def test_core_contract_preparation_rejects_raw_extra_argument_before_contract_serialization():
    from core.execution.queries import prepare_query
    sql = "SELECT CHARINDEX(N'-',i.value,2) AS position FROM dbo.items i"
    contract = {'source_id':'synthetic', 'database':'warehouse', 'parameters':{},
        'resources':[{'database':'warehouse','schema':'dbo','table':'items','source_sha256':'a'*64,
            'provenance':'synthetic full schema','columns':[{'name':'value','type':'nvarchar'}]}],
        'columns':[{'name':'position','type':'integer'}], 'source_expression':'dbo.items AS i',
        'projection_expressions':{'position':"CHARINDEX(N'-',i.value,2)"}, 'required_predicates':[],
        'required_joins':[], 'business_top':None}
    assert 'CHARINDEX' in prepare_query(sql,{},contract,max_rows=20)['probe_sql']
    invalid = sql.replace('i.value,2)', 'i.value,2,i.Missing)')
    with pytest.raises(ValueError, match='CHARINDEX|argument|arity'):
        prepare_query(invalid,{},contract,max_rows=20)


def test_namespace_and_pending_interface_adapters_cannot_normalize_away_extra_argument():
    from report_agent.reporting.namespace_binding import bind_physical_namespaces
    from report_agent.reporting.partial_delivery import complete_pending_interface
    sql = "SELECT TOP (20) CHARINDEX(N'-',i.value,2,i.Missing) AS position FROM dbo.items i"
    binding = {'alias':'items','server':None,'resource':{'database':'warehouse','schema':'dbo','table':'items',
        'source_sha256':'a'*64,'provenance':'synthetic full metadata','columns':[{'name':'value','type':'nvarchar'}]}}
    with pytest.raises(ValueError, match='CHARINDEX|argument|arity'):
        bind_physical_namespaces(sql,[binding],REFS,20)
    with pytest.raises(ValueError, match='CHARINDEX|argument|arity'):
        complete_pending_interface(sql,['position','missing_output'],20)


@pytest.mark.parametrize('location', ['projection', 'order'])
def test_html_model_plan_compiler_rejects_extra_argument_before_expression_serialization(location):
    from report_agent.requirements.generation import compile_query_contract
    from tests.report_agent.test_requirement_generation import candidate, registry, plan
    from tests.report_agent.test_requirements_contracts import valid_requirement
    value = plan(); value['pending'] = []
    invalid = "CHARINDEX(N'-',CONVERT(nvarchar(30),o.Amount),2,o.Missing)"
    if location == 'projection':
        value['projections'][0]['expression'] = invalid
        value['projections'][0]['type'] = 'integer'
    else:
        value['order_by'] = [invalid+' DESC']
    with pytest.raises(ValueError, match='CHARINDEX|argument|arity'):
        compile_query_contract(valid_requirement(),candidate(),registry(),value)


def test_preview_scope_fence_cannot_erase_old_proposal_fourth_argument(tmp_path, monkeypatch):
    from report_agent.requirements.preview import preview_candidate
    from report_agent.requirements.contracts import artifact_hash
    requirement = {'scope':{'organization':{'state':'confirmed','value':'DEMO'}}}
    resource = {'database':'warehouse','schema':'dbo','table':'items','source_sha256':'a'*64,
        'provenance':'synthetic complete metadata', 'columns':[{'name':'value','type':'nvarchar'}, {'name':'Org','type':'nvarchar'}]}
    contract = {'source_id':'synthetic','database':'warehouse','resources':[resource],
        'columns':[{'name':'position','type':'integer'}],'parameters':{'org':{'type':'text'}},
        'source_expression':'dbo.items AS i','projection_expressions':{'position':"CHARINDEX(N'-',i.value,2)"},
        'required_predicates':[],'required_joins':[],'business_top':None}
    candidate = {'requirement_sha256':artifact_hash(requirement),'query_contract':contract,'parameter_values':{'org':'DEMO'}}
    candidate['sha256'] = artifact_hash(candidate)
    proposal = {'query_contract':contract,'requirement_sha256':artifact_hash(requirement),'candidate_sha256':'b'*64,
        'sql_proposal':"SELECT CHARINDEX(N'-',i.value,2,i.Missing) AS position FROM dbo.items i"}
    (tmp_path/'planning-synthetic.json').write_text('{}',encoding='utf8')
    monkeypatch.setattr('report_agent.requirements.preview._load_checked',
        lambda path: {'requirement_sha256':artifact_hash(requirement)} if path.parent.name=='candidate-history' else proposal)
    calls = []
    def fetch(*args):
        calls.append(args)
        return [{'position':1}]
    policy = {'table':'warehouse.dbo.items','column':'Org','parameter':'org','scope':'organization'}
    with pytest.raises(ValueError, match='CHARINDEX|argument|arity'):
        preview_candidate(candidate,requirement,{'source_id':'synthetic','database':'warehouse'},
            {'org':'DEMO'},tmp_path,fetch=fetch,scope_policy=policy)
    assert calls == []
