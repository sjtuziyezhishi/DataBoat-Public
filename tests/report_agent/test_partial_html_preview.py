import json

import pytest

from report_agent.portal.diagnostics import planning_details
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.partial_preview import preview_available_fields, record_planning_draft
from report_agent.requirements.workflow import _render_state
from tests.report_agent.test_requirement_generation import candidate, plan, registry
from tests.report_agent.test_requirements_contracts import valid_requirement


def inputs():
    req = valid_requirement()
    req.pop('sha256', None)
    req.update(scope={'organization': {'state': 'confirmed', 'value': 'DEMO'}},
               parameters=[{'name': 'org', 'type': 'text'}], metrics=[])
    req['fields'].append({'id': 'code', 'label': '订单编号', 'meaning': '订单编号'})
    c = candidate()
    c['requirement_sha256'] = artifact_hash(req)
    c['selected_fields'] = {}
    for field, column in [('amount', 'Amount'), ('code', 'Code')]:
        ref = 'schema:u9:column:dbo.Orders.' + column
        c['fields'].append({'field_id': field, 'alternatives': [
            {'ref_id': ref, 'name': column, 'table_ref': 'schema:u9:table:dbo.Orders'}]})
        c['selected_fields'][field] = ref
    c['technical_relationship_evidence'] = {'relations': {'scope_roles': [
        {'role': 'orgcode', 'table': 'dbo.Orders', 'column': 'Org'}]}}
    c['parameter_values'] = {'org': 'DEMO'}
    c['sha256'] = artifact_hash(c)
    r = registry()
    r['resources'][0]['columns'] += [{'name': 'Org', 'type': 'text'}, {'name': 'Code', 'type': 'text'}]
    p = plan()
    p['predicates'] = ['o.Org=@org']
    return req, c, r, p


def test_scoped_recovery_serves_real_subset_and_names_unretrieved_field(tmp_path):
    req, c, r, p = inputs()
    record_planning_draft(tmp_path, req, c, p)
    calls = []

    def fetch(sql, limit):
        calls.append((sql, limit))
        return [{'amount': '10.25'}]

    result = preview_available_fields(tmp_path, req, c, r, {'org': 'DEMO'}, fetch=fetch)
    assert len(calls) == 1 and 'DEMO' in calls[0][0] and calls[0][1] <= 21
    snapshot = result['snapshot']
    assert snapshot['rows'] == [['10.25', None]]
    assert snapshot['unretrieved_columns'] == ['code'] and snapshot['complete'] is False
    issues = planning_details(tmp_path, req, c)
    assert any(x['field_id'] == 'code' and 'dbo.Orders.Code' in x['message'] for x in issues)
    spec = {'title': '订单', 'columns': [{'name': f['id'], 'label': f['label']} for f in req['fields']]}
    status = _render_state(tmp_path, spec, snapshot, issues, 'html_ready', tmp_path/'candidate.json')
    assert status['retrieval_status'] == 'partial_columns_available'
    assert status['unretrieved_columns'] == ['code']
    from pathlib import Path
    page = Path(status['html'])
    assert '未取数' in page.read_text(encoding='utf8')
    assert json.loads((page.parent/'data.json').read_text())['unretrieved_columns'] == ['code']
    assert preview_available_fields(tmp_path, req, c, r, {'org': 'DEMO'}, fetch=fetch)['snapshot'] == snapshot
    assert len(calls) == 1


@pytest.mark.parametrize('case', ['no_scope', 'wrong_parameter', 'unverified_join', 'grouping', 'stale_draft'])
def test_recovery_never_loosens_scope_or_uses_unproven_joins(tmp_path, case):
    req, c, r, p = inputs()
    parameters = {'org': 'DEMO'}
    if case == 'no_scope':
        p['predicates'] = []
        c['technical_relationship_evidence']['relations']['scope_roles']=[]
        c['sha256']=artifact_hash(c)
    if case == 'wrong_parameter':
        parameters['org'] = 'OTHER'
    if case == 'unverified_join':
        p['joins'] = [{'table': 'dbo.Orders', 'alias': 'z', 'kind': 'INNER', 'on': 'o.Org=z.Org'}]
    if case == 'grouping':
        p['group_by'] = ['o.Amount']
    record_planning_draft(tmp_path, req, c, p)
    if case == 'stale_draft':
        c['parameter_values'] = {'org': 'OTHER'}
        c['sha256'] = artifact_hash(c)
    assert preview_available_fields(tmp_path, req, c, r, parameters,
                                    fetch=lambda *_: pytest.fail('unproven read'))['snapshot'] is None


def optional_join_inputs():
    req, c, r, p = inputs()
    c['fields'][1]['alternatives'][0].update(ref_id='schema:u9:column:dbo.Extra.Code',
                                             table_ref='schema:u9:table:dbo.Extra')
    c['selected_fields']['code']='schema:u9:column:dbo.Extra.Code'
    c['sha256']=artifact_hash(c)
    r['resources'].append({**r['resources'][0],'table':'Extra'})
    p['joins']=[{'table':'dbo.Extra','alias':'z','kind':'LEFT','on':'o.Org=z.Org'}]
    p['projections'].append({'field_id':'code','expression':'z.Code','type':'text'})
    return req,c,r,p


def test_rejected_optional_join_keeps_scoped_primary_rows(tmp_path):
    req,c,r,p=optional_join_inputs()
    record_planning_draft(tmp_path,req,c,p)
    calls=[]
    def fetch(sql,limit):
        calls.append(sql)
        return [{'amount':'10.25'}]
    result=preview_available_fields(tmp_path,req,c,r,{'org':'DEMO'},fetch=fetch)
    assert len(calls)==1 and 'DEMO' in calls[0] and 'Extra' not in calls[0]
    assert result['snapshot']['rows']==[['10.25',None]]
    assert result['snapshot']['unretrieved_columns']==['code']
    assert result['code']=='scoped_join_subset'
    assert result['field_issues'][0]['field_id']=='code'


def test_frozen_but_unproven_plan_can_recover_primary_rows(tmp_path):
    from report_agent.requirements.generation import compile_query_contract
    from report_agent.requirements.workflow import _write
    req, origin, r, p = optional_join_inputs()
    proposal=compile_query_contract(req,origin,r,p)
    assert proposal['query_contract'] and not proposal.get('execution_resolution')
    c={**origin,'query_contract':proposal['query_contract'],'planning_pending':proposal['pending']}
    c['sha256']=artifact_hash(c)
    _write(tmp_path/'candidate-history'/(origin['sha256']+'.json'),origin)
    _write(tmp_path/('planning-'+origin['sha256']+'.json'),{**proposal,'sha256':artifact_hash(proposal)})
    result=preview_available_fields(tmp_path,req,c,r,{'org':'DEMO'},fetch=lambda *_:[{'amount':'10.25'}])
    assert result['snapshot']['rows']==[['10.25',None]]
    assert result['code']=='scoped_join_subset'


@pytest.mark.parametrize('change',[
    lambda p:p.update(predicates=['z.Org=@org']),
    lambda p:p.update(predicates=['o.Org=@org','z.Code IS NOT NULL']),
    lambda p:p.update(business_top=10,order_by=['z.Code']),
])
def test_optional_join_recovery_preserves_filters_and_order(tmp_path,change):
    req,c,r,p=optional_join_inputs()
    c['technical_relationship_evidence']['relations']['scope_roles'].append(
        {'role':'orgcode','table':'dbo.Extra','column':'Org'})
    c['sha256']=artifact_hash(c)
    change(p)
    record_planning_draft(tmp_path,req,c,p)
    result=preview_available_fields(tmp_path,req,c,r,{'org':'DEMO'},
                                    fetch=lambda *_:pytest.fail('query constraints were weakened'))
    assert result['snapshot'] is None


def test_missing_org_filter_uses_verified_org_path_without_changing_columns(tmp_path):
    req,c,r,p=inputs()
    org={'role':'orgcode','table':'dbo.Organization','column':'Code'}
    c['technical_relationship_evidence']['relations']={'scope_roles':[org],'edges':[
        {'left_table':'dbo.Orders','left_column':'Org','right_table':'dbo.Organization','right_column':'ID'}]}
    c['sha256']=artifact_hash(c)
    r['resources'].append({**r['resources'][0],'table':'Organization',
                           'columns':[{'name':'ID','type':'text'},{'name':'Code','type':'text'}]})
    p['predicates']=[]
    record_planning_draft(tmp_path,req,c,p)
    calls=[]
    def fetch(sql,limit):
        calls.append(sql)
        if 'duplicate_count' in sql:return []
        if 'scope_code' in sql:return [{'scope_code':'DEMO'}]
        return [{'amount':'10.25'}]
    result=preview_available_fields(tmp_path,req,c,r,{'org':'DEMO'},fetch=fetch)
    assert result['snapshot']['rows']==[['10.25',None]]
    assert result['code']=='scoped_organization_recovery'
    assert any('Organization' in sql and 'WHERE' in sql and 'DEMO' in sql for sql in calls)
    assert 'DEMO' in calls[-1] and 'Organization' in calls[-1]
