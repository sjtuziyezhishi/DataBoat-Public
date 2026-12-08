import pytest
from report_agent.requirements.selected_projection import resolve_projection


def inputs():
    resources=[{'database':'Warehouse','schema':'dbo','table':'OrderView','columns':[{'name':n,'type':t} for n,t in [('Wh','nvarchar'),('Day','datetime'),('Supplier','nvarchar'),('orgCode','nvarchar'),('orgName','nvarchar')]]},
        {'database':'Warehouse','schema':'dbo','table':'Orders','columns':[{'name':'Day','type':'datetime'},{'name':'Supplier','type':'nvarchar'}]}]
    requirement={'fields':[{'id':'f1','label':'仓库'},{'id':'f2','label':'日期'},{'id':'f3','label':'供应商'}], 'grain':'明细记录','parameters':[{'name':'org','type':'text'}], 'scope':{'organization':{'state':'confirmed','value':'DEMO02'}}}
    candidate={'selected_fields':{'f1':'schema:u9:column:dbo.OrderView.Wh','f2':'schema:u9:column:dbo.Orders.Day','f3':'schema:u9:column:dbo.Orders.Supplier'}}
    rows=[{'object_name':'OrderView','definition':'CREATE VIEW dbo.OrderView AS SELECT w.Wh,o.Day,o.Supplier,x.Code AS orgCode,x.Name AS orgName FROM dbo.Orders o JOIN dbo.Warehouse w ON w.ID=o.Wh JOIN dbo.Organization x ON x.ID=o.Org'}]
    return requirement,candidate,{'resources':resources},rows


def test_existing_view_direct_lineage_avoids_unnecessary_join():
    req,c,r,rows=inputs();result=resolve_projection(req,c,r,rows)
    assert result['plan']['joins']==[]
    assert [p['expression'] for p in result['plan']['projections']]==['s.[Wh]','s.[Day]','s.[Supplier]']
    assert result['resolved_fields']['f2']=='schema:u9:column:dbo.OrderView.Day'
    assert c['selected_fields']['f2']=='schema:u9:column:dbo.Orders.Day'
    assert result['plan']['predicates']==['s.[orgCode] = @org']
    assert result['plan']['pending']==[]


def test_orgcode_only_view_uses_definition_proof_without_requiring_orgname():
    req,c,r,rows=inputs()
    r['resources'][0]['columns']=[col for col in r['resources'][0]['columns'] if col['name']!='orgName']
    rows[0]['definition']=rows[0]['definition'].replace(',x.Name AS orgName','')
    result=resolve_projection(req,c,r,rows)
    assert result and result['evidence']['scope_lineage']['definition_sha256']
    assert result['plan']['predicates']==['s.[orgCode] = @org']
    assert resolve_projection(req,c,r,[]) is None


def test_freeform_business_filters_are_not_silently_ignored_by_projection_compiler():
    req,c,r,rows=inputs();req['guidance']=['Demo']
    assert resolve_projection(req,c,r,rows)
    req['guidance']=['Only orders after2026-01-01']
    assert resolve_projection(req,c,r,rows) is None


def test_calculated_view_expression_is_not_equivalent_to_selected_column():
    req,c,r,rows=inputs();rows[0]['definition']=rows[0]['definition'].replace('o.Day,','DATEADD(day,1,o.Day) AS Day,')
    assert resolve_projection(req,c,r,rows) is None


def test_no_same_name_guess_unknown_scope_or_invented_aggregation():
    req,c,r,rows=inputs();rows[0]['definition']=rows[0]['definition'].replace('o.Day,','w.Day,')
    assert resolve_projection(req,c,r,rows) is None
    req,c,r,rows=inputs();req['scope']['organization']['state']='unknown'
    assert resolve_projection(req,c,r,rows) is None
    req,c,r,rows=inputs();req['grain']='按供应商汇总'
    assert resolve_projection(req,c,r,rows) is None


def test_conflicting_view_lineage_is_not_automatically_selected():
    req,c,r,rows=inputs();rows.append(dict(rows[0],definition=rows[0]['definition'].replace('o.Day','w.Day')))
    assert resolve_projection(req,c,r,rows) is None


def test_selected_raw_columns_join_via_exposed_id_without_substitution():
 req,c,r,rows=inputs()
 rows[0]['definition']=rows[0]['definition'].replace('w.Wh,','w.Wh,o.ID AS OrderID,')
 r['resources'][0]['columns'].append({'name':'OrderID','type':'bigint'})
 r['resources'][1]['columns'] += [{'name':'ID','type':'bigint'},{'name':'Qty','type':'decimal'}]
 c['selected_fields']['f2']='schema:u9:column:dbo.Orders.Qty'
 result=resolve_projection(req,c,r,rows)
 assert result and result['plan']['joins']==[{'kind':'LEFT','table':'[Warehouse].[dbo].[Orders]','alias':'j1','on':'s.[OrderID] = j1.[ID]'}]
 assert result['plan']['projections'][1]['expression']=='j1.[Qty]'
 assert result['resolved_fields']['f2']==c['selected_fields']['f2']
 assert result['evidence']['join_keys'][0]['column']=='ID'


def test_direct_source_line_id_supplies_default_preview_order_only():
 req,c,r,rows=inputs()
 rows[0]['definition']=rows[0]['definition'].replace('w.Wh,','w.Wh,o.ID AS OrderLineId,')
 r['resources'][0]['columns'].append({'name':'OrderLineId','type':'bigint'})
 result=resolve_projection(req,c,r,rows)
 assert result['plan']['order_by']==['s.[OrderLineId]']
 assert [p['field_id'] for p in result['plan']['projections']]==['f1','f2','f3']
 assert result['plan']['distinct'] is False
 req['sorting']=[{'field_id':'f1','direction':'asc'}]
 assert resolve_projection(req,c,r,rows) is None


def test_transparent_select_star_wrapper_keeps_source_column_lineage():
 req,c,r,rows=inputs()
 body=rows[0]['definition'].split(' AS SELECT ',1)[1]
 rows[0]['definition']='CREATE VIEW dbo.OrderView AS SELECT * FROM (SELECT '+body.replace('w.Wh,','w.Wh,o.ID AS OrderLineId,')+') AS wrapped'
 r['resources'][0]['columns'].append({'name':'OrderLineId','type':'bigint'})
 result=resolve_projection(req,c,r,rows)
 assert result['plan']['order_by']==['s.[OrderLineId]']
 assert result['resolved_fields']['f2']=='schema:u9:column:dbo.OrderView.Day'


def test_resolution_compiles_frozen_contract_and_preserves_original_choices(tmp_path,monkeypatch):
    import json
    from report_agent.requirements.contracts import artifact_hash
    from tests.report_agent.test_requirements_contracts import valid_requirement
    from report_agent.portal.resolution import resolve_saved_selection
    req,c,r,rows=inputs();requirement=valid_requirement()
    requirement.update(req);requirement['fields']=[dict(f,meaning=f['label']) for f in req['fields']]
    r.update(source_id='registered',database='Warehouse')
    for resource in r['resources']:resource.update(source_sha256='a'*64,provenance='test capture')
    c.update(report_id=requirement['report_id'],revision_id=requirement['revision_id'],requirement_sha256=artifact_hash(requirement),schema_records={})
    for resource in r['resources']:
        for col in resource['columns']:
            ref='schema:u9:column:dbo.'+resource['table']+'.'+col['name']
            c['schema_records'][ref]={'ref_id':ref,'name':col['name']}
    c['sha256']=artifact_hash(c);original=dict(c['selected_fields'])
    runtime=tmp_path/'runtime.json';runtime.write_text(json.dumps(r));job={'runtime':str(runtime)}
    monkeypatch.setattr('report_agent.portal.discovery.capture_view_definitions',lambda *args:rows)
    assert resolve_saved_selection(job,requirement,c,tmp_path,tmp_path)
    stored=json.loads((tmp_path/'candidate.json').read_text());assert stored['selected_fields']==original
    proposal=json.loads((tmp_path/('planning-'+stored['sha256']+'.json')).read_text())
    assert proposal['pending']==[] and proposal['query_contract']['required_joins']==[]
    assert proposal['execution_resolution']['business_approval'] is False
    assert proposal['origin']=='deterministic_verified_lineage_compiler'
    from report_agent.requirements.execution import prepare_query
    checked=prepare_query(proposal['sql_proposal'],{'org':'DEMO02'},proposal['query_contract'],max_rows=20)
    assert checked
