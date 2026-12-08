from copy import deepcopy
import pytest
from report_agent.requirements.execution import prepare_query
from tests.report_agent.test_requirement_query_execution import contract

def grouped_contract():
 c=contract();c['resources'][0]['columns'].append({'name':'Amount','type':'decimal'});c['columns'].append({'name':'total','type':'decimal'});c['projection_expressions']['total']='SUM(o.Amount)';c['group_by']=['o.Code'];c['aggregation_mode']='grouped_v1';return c
SQL='SELECT o.Code AS order_number,SUM(o.Amount) AS total FROM dbo.Orders AS o WHERE o.Org=@org GROUP BY o.Code'

def test_grouped_contract_supports_only_frozen_aggregate_and_group_keys():
 c=grouped_contract();p=prepare_query(SQL,{'org':'DEMO'},c,max_rows=20)
 assert 'SUM' in p['probe_sql'] and 'GROUP BY' in p['probe_sql']
 for sql in [SQL.replace('SUM','AVG'),SQL.replace('GROUP BY o.Code','GROUP BY o.Org'),SQL.replace(' WHERE o.Org=@org',''),SQL+'; DELETE FROM dbo.Orders']:
  with pytest.raises(ValueError):prepare_query(sql,{'org':'DEMO'},c,max_rows=20)
 legacy=deepcopy(c);legacy.pop('aggregation_mode')
 with pytest.raises(ValueError):prepare_query(SQL,{'org':'DEMO'},legacy,max_rows=20)

def test_generation_compiles_selected_quantity_aggregate_without_allowing_aggregate_predicates():
 from report_agent.requirements.generation import compile_query_contract
 from tests.report_agent.test_requirement_generation import candidate,registry,plan
 from tests.report_agent.test_requirements_contracts import valid_requirement
 p=plan();p['projections'][0]['expression']='SUM(o.Amount)';p['pending']=[]
 result=compile_query_contract(valid_requirement(),candidate(),registry(),p)
 assert result['query_contract']['aggregation_mode']=='grouped_v1'
 assert 'SUM(o.Amount)' in result['sql_proposal']
 p['predicates']=['SUM(o.Amount)>0']
 with pytest.raises(ValueError):compile_query_contract(valid_requirement(),candidate(),registry(),p)
