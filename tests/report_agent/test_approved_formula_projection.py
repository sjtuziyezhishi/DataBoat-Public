"""Approved formula scopes authorize proposals, never values or business approval."""
from copy import deepcopy

import pytest

from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.generation import compile_query_contract
from report_agent.requirements.execution import prepare_query


@pytest.fixture
def formula_inputs():
    requirement={'schema_version':1,'report_id':'synthetic-amount-units','revision_id':'r1',
        'grain':'detail','fields':[{'id':'amount','label':'Amount','meaning':'amount units'}],
        'scope':{'organization':{'state':'confirmed','value':'SYNTHETIC'}},'parameters':[],'metrics':[]}
    registry={'source_id':'synthetic-source','database':'SyntheticWarehouse','schema_sha256':'a'*64,
        'resources':[{'database':'SyntheticWarehouse','schema':'dbo','table':name,
            'source_sha256':'b'*64,'provenance':'synthetic complete captured schema',
            'columns':[{'name':'Amount','type':'decimal(19,4)'},{'name':'Other','type':'decimal(19,4)'},
                {'name':'OrgCode','type':'nvarchar'}]} for name in ('Amounts','OtherAmounts')]}
    context={'source_id':registry['source_id'],'organization':'SYNTHETIC','schema_sha256':'a'*64,'on_date':'2026-11-25'}
    entry={'entry_id':'synthetic-unit-formula','version':1,'term':'amount','kind':'formula','role':'finance',
        'reviewer':'SYNTHETIC curator','status':'approved','source_id':context['source_id'],
        'organization':context['organization'],'schema_sha256':context['schema_sha256'],
        'valid_from':'2026-01-01','valid_until':'2026-12-31','raw_feedback_refs':['synthetic:feedback:1'],
        'scope':['field:amount'],'content':{'rule':'Express the selected amount in the requested unit'}}
    entry['sha256']=artifact_hash(entry)
    candidate={'report_id':requirement['report_id'],'revision_id':'r1','requirement_sha256':artifact_hash(requirement),
        'selected_fields':{'amount':'schema:u9:column:dbo.Amounts.Amount'},'schema_records':{},
        'knowledge_context':context,'knowledge_entries':[entry],'knowledge_conflicts':[],
        'knowledge_scope_bindings':{},'knowledge_retrieval_context':{**context,'terms':['amount'],'scope':['field:amount']}}
    for resource in registry['resources']:
        for column in resource['columns']:
            ref='schema:u9:column:dbo.'+resource['table']+'.'+column['name']
            candidate['schema_records'][ref]={'ref_id':ref,'name':column['name']}
    candidate['sha256']=artifact_hash(candidate)
    plan={'projections':[{'field_id':'amount','expression':'CAST(v.Amount AS decimal(19,0))*10000','type':'decimal'}],
        'source':{'table':'dbo.Amounts','alias':'v'},'joins':[],'predicates':[],'group_by':[],
        'order_by':[],'distinct':False,'business_top':None,'pending':[]}
    return requirement,candidate,registry,plan


def compile_inputs(values,**options):
    requirement,candidate,registry,plan=values
    candidate['requirement_sha256']=artifact_hash(requirement)
    candidate['sha256']=artifact_hash(candidate)
    return compile_query_contract(requirement,candidate,registry,plan,**options)


@pytest.mark.parametrize('expression',[
    'CAST(v.Amount AS decimal(19,0))*10000',
    'TRY_CAST(v.Amount AS decimal(19,0))*10000',
    'CONVERT(decimal(19,0),v.Amount)*10000',
    'ROUND(v.Amount*10000,0)',
    '(v.Amount+v.Amount)/2',
    '-v.Amount',
    'CAST(Amount AS decimal(19,0))*10000',
    'CASE WHEN v.Amount>0 THEN v.Amount*10000 ELSE 0 END',
    'IIF(v.Amount>0,v.Amount*10000,0)',
])
def test_approved_field_formula_allows_only_a_same_selected_column_scalar_proposal(formula_inputs,expression):
    requirement,candidate,registry,plan=formula_inputs
    plan['projections'][0]['expression']=expression
    before=deepcopy(plan)
    result=compile_inputs(formula_inputs)
    assert result['query_contract']['projection_expressions']=={'amount':expression}
    assert result['semantic_status']=='pending'
    assert result['knowledge_usage']['automatic_business_approval'] is False
    assert result['knowledge_usage']['entry_versions'][0]['sha256']==candidate['knowledge_entries'][0]['sha256']
    assert plan==before


@pytest.mark.parametrize('change',[
    'none','proposed','revoked','wrong_kind','bad_sha','wrong_source','wrong_org','wrong_schema',
    'expired','not_yet_valid','wrong_scope','overbroad_scope','missing_context','context_source',
    'context_org','context_schema','context_date','retrieval_source','retrieval_date','retrieval_scope',
    'unknown_requirement_org','registry_source','registry_schema','conflict','empty_content',
])
def test_formula_permission_must_be_fingerprinted_approved_current_and_fully_scoped(formula_inputs,change):
    requirement,candidate,registry,plan=formula_inputs
    entry=candidate['knowledge_entries'][0]
    if change=='none': candidate['knowledge_entries']=[]
    elif change in {'proposed','revoked'}: entry['status']=change
    elif change=='wrong_kind': entry['kind']='term'
    elif change=='bad_sha': entry['sha256']='0'*64
    elif change=='wrong_source': entry['source_id']='another-source'
    elif change=='wrong_org': entry['organization']='OTHER'
    elif change=='wrong_schema': entry['schema_sha256']='c'*64
    elif change=='expired': entry['valid_until']='2026-01-31'
    elif change=='not_yet_valid': entry['valid_from']='2026-12-01'
    elif change=='wrong_scope': entry['scope']=['field:other']
    elif change=='overbroad_scope': entry['scope']=['field:amount','field:other']
    elif change=='missing_context': candidate.pop('knowledge_context')
    elif change.startswith('context_'):
        key={'context_source':'source_id','context_org':'organization','context_schema':'schema_sha256','context_date':'on_date'}[change]
        candidate['knowledge_context'][key]={'source_id':'other-source','organization':'OTHER','schema_sha256':'c'*64,'on_date':'2026-11-26'}[key]
    elif change.startswith('retrieval_'):
        key={'retrieval_source':'source_id','retrieval_date':'on_date','retrieval_scope':'scope'}[change]
        candidate['knowledge_retrieval_context'][key]={'source_id':'other-source','on_date':'2026-11-26','scope':['field:other']}[key]
    elif change=='unknown_requirement_org': requirement['scope']['organization']={'state':'unknown','value':None}
    elif change=='registry_source': registry['source_id']='other-source'
    elif change=='registry_schema': registry['schema_sha256']='c'*64
    elif change=='conflict': candidate['knowledge_conflicts']=[{'term':'amount','kind':'formula','field':'field:amount','entry_ids':[entry['entry_id']]}]
    else: entry['content']={}
    if change!='bad_sha': entry['sha256']=artifact_hash(entry)
    with pytest.raises(ValueError): compile_inputs(formula_inputs)


def test_existing_explicit_scope_translation_can_authorize_the_current_field(formula_inputs):
    requirement,candidate,registry,plan=formula_inputs
    entry=candidate['knowledge_entries'][0];entry['scope']=['legacy:units'];entry['sha256']=artifact_hash(entry)
    candidate['knowledge_scope_bindings']={'legacy:units':['field:amount']}
    assert compile_inputs(formula_inputs)['query_contract']
    candidate['knowledge_scope_bindings']={}
    with pytest.raises(ValueError): compile_inputs(formula_inputs)


def test_legacy_binding_without_explicit_retrieval_context_still_checks_frozen_context(formula_inputs):
    formula_inputs[1].pop('knowledge_retrieval_context')
    assert compile_inputs(formula_inputs)['query_contract']


@pytest.mark.parametrize('content',[
    {'origin':'synthetic'}, {'rule':''}, {'rule':'   '}, {'rule':10000},
    {'formula':None}, {'expression':{'sql':'v.Amount*10000'}}, {'statement':False},
])
def test_formula_permission_requires_actual_visible_rule_text(formula_inputs,content):
    entry=formula_inputs[1]['knowledge_entries'][0]
    entry['content']=content;entry['sha256']=artifact_hash(entry)
    with pytest.raises(ValueError): compile_inputs(formula_inputs)


@pytest.mark.parametrize('key',['rule','formula','expression','statement'])
def test_each_existing_visible_formula_text_key_can_authorize_a_proposal(formula_inputs,key):
    entry=formula_inputs[1]['knowledge_entries'][0]
    entry['content']={key:'Express the selected amount in the requested unit'};entry['sha256']=artifact_hash(entry)
    assert compile_inputs(formula_inputs)['query_contract']


def test_schema_context_uses_the_full_registry_fingerprint_when_not_declared(formula_inputs):
    requirement,candidate,registry,plan=formula_inputs
    registry.pop('schema_sha256')
    schema=artifact_hash({'resources':registry['resources']})
    candidate['knowledge_context']['schema_sha256']=schema
    candidate['knowledge_retrieval_context']['schema_sha256']=schema
    entry=candidate['knowledge_entries'][0];entry['schema_sha256']=schema;entry['sha256']=artifact_hash(entry)
    assert compile_inputs(formula_inputs)['query_contract']


@pytest.mark.parametrize('expression',[
    '10000','CAST(0 AS decimal(19,0))*10000',
    'v.Other*10000','v.Amount+v.Other','v.Amount+v.Missing',
    'SUM(v.Amount)*10000','SUM(CAST(v.Amount AS decimal(19,0)))','ROUND(SUM(v.Amount),0)',
    'CONCAT(v.Amount,DB_NAME())',"CONCAT(v.Amount,CONNECTIONPROPERTY('local_net_address'))",
    'CONCAT(v.Amount,CURRENT_TIMESTAMP)',
    "STRING_SPLIT(v.Amount,',')", "CONCAT(v.Amount,STRING_SPLIT('a,b',','))",
    '(v.Amount,v.Amount)', 'v.Amount>0', '(v.Amount>0)',
    'v.Amount>0 AND v.Amount<10', 'NOT v.Amount>0',
    'CAST(v.Amount>0 AS int)', 'CONCAT(v.Amount,(v.Amount>0))',
    'CASE WHEN v.Amount>0 THEN v.Amount>1 ELSE v.Amount END',
    'CASE WHEN EXISTS(v.Amount) THEN v.Amount ELSE 0 END',
    'MysteryFunction(v.Amount)','ROW_NUMBER() OVER (ORDER BY v.Amount)',
    '(SELECT TOP(1) w.Amount FROM dbo.Amounts w)',
])
def test_formula_does_not_authorize_constants_other_columns_unknown_functions_or_relational_forms(formula_inputs,expression):
    formula_inputs[3]['projections'][0]['expression']=expression
    with pytest.raises(ValueError): compile_inputs(formula_inputs)


@pytest.mark.parametrize('table,expression',[
    ('dbo.OtherAmounts','x.Amount*10000'),
    ('dbo.OtherAmounts','v.Amount+x.Amount'),
    ('dbo.Amounts','x.Amount*10000'),
    ('dbo.Amounts','v.Amount*10000'),
])
def test_formula_does_not_substitute_another_table_or_relax_self_join_alias_ambiguity(formula_inputs,table,expression):
    requirement,candidate,registry,plan=formula_inputs
    plan['joins']=[{'kind':'LEFT','table':table,'alias':'x','on':'x.OrgCode=v.OrgCode'}]
    plan['projections'][0]['expression']=expression
    with pytest.raises(ValueError): compile_inputs(formula_inputs)


def test_formula_does_not_use_a_resolved_column_override_to_replace_the_human_choice(formula_inputs):
    requirement,candidate,registry,plan=formula_inputs
    plan['projections'][0]['expression']='v.Other*10000'
    with pytest.raises(ValueError): compile_inputs(formula_inputs,resolved_columns={'amount':'schema:u9:column:dbo.Amounts.Other'})


@pytest.mark.parametrize('expression',['v.Amount','SUM(v.Amount)','COUNT(v.Amount)','MIN(v.Amount)','MAX(v.Amount)','AVG(v.Amount)'])
def test_existing_direct_column_and_single_aggregate_need_no_new_formula_permission(formula_inputs,expression):
    requirement,candidate,registry,plan=formula_inputs
    candidate['knowledge_entries']=[];candidate.pop('knowledge_context')
    plan['projections'][0]['expression']=expression
    assert compile_inputs(formula_inputs)['query_contract']


def test_proposed_formula_is_frozen_by_the_existing_exact_projection_contract(formula_inputs):
    result=compile_inputs(formula_inputs)
    contract=result['query_contract']
    assert prepare_query(result['sql_proposal'],{},contract,max_rows=20)
    with pytest.raises(ValueError,match='projection'):
        prepare_query(result['sql_proposal'].replace('10000','100'),{},contract,max_rows=20)
