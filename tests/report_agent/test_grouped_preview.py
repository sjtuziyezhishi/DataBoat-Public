import pytest
from report_agent.requirements.grouped_preview import bound_parent_groups

def test_grouped_preview_limits_parents_without_truncating_receipts():
 sql='SELECT p.ID AS id,SUM(r.Qty) AS total FROM dbo.Parent p LEFT JOIN dbo.Receipt r ON r.Parent=p.ID INNER JOIN dbo.Organization o ON o.ID=p.Org WHERE o.Code=@org GROUP BY p.ID'
 calls=[]
 def fetch(query,limit):
  if 'duplicate_count' in query:
   assert 'WHERE [ID] IN (' in query
   return []
  calls.append(query);assert 'Receipt' not in query and 'Organization' in query and "'DEMO02'" in query
  return [{'preview_parent_id':11,'preview_lookup_1':4},{'preview_parent_id':12,'preview_lookup_1':4}]
 c={'aggregation_mode':'grouped_v1','parameters':{'org':{'type':'text'}},'required_predicates':['o.code = @org']}
 bounded,contract,evidence=bound_parent_groups(sql,c,{'org':'DEMO02'},fetch,20)
 assert 'SUM(r.Qty)' in bounded and 'LEFT JOIN dbo.Receipt' in bounded
 assert 'p.ID IN (11, 12)' in bounded and evidence['parent_count']==2
 assert evidence['contributing_children_truncated'] is False
 assert len(contract['required_predicates'])==2 and len(c['required_predicates'])==1

def test_duplicate_lookup_cannot_inflate_aggregate():
 sql='SELECT p.ID,SUM(p.Qty) FROM dbo.Parent p INNER JOIN dbo.Org o ON o.ID=p.Org GROUP BY p.ID'
 c={'aggregation_mode':'grouped_v1','parameters':{},'required_predicates':[]}
 with pytest.raises(ValueError,match='not unique'):
  bound_parent_groups(sql,c,{},lambda query,limit:[{'ID':1,'duplicate_count':2}] if 'duplicate_count' in query else [{'preview_parent_id':1,'preview_lookup_1':2}],20)

def test_grouped_preview_rejects_non_numeric_or_duplicate_keys():
 sql='SELECT p.ID,SUM(p.Qty) FROM dbo.Parent p WHERE p.Org=@org GROUP BY p.ID'
 c={'aggregation_mode':'grouped_v1','parameters':{'org':{'type':'text'}},'required_predicates':[]}
 for rows in [[{'preview_parent_id':"1);DELETE"}],[{'preview_parent_id':1}]*2]:
  with pytest.raises(ValueError):bound_parent_groups(sql,c,{'org':'DEMO02'},lambda *a:rows,20)
