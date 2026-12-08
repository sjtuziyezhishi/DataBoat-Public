from report_agent.portal.delivery_plan import build_delivery_plan,persist_delivery_plan

def test_plan_preserves_every_field_before_query_and_history_without_credentials(tmp_path):
 q={'report_id':'r','revision_id':'r1','fields':[{'id':'a','label':'A'},{'id':'b','label':'B'}],'scope':{}}
 c={'sha256':'c','password':'private','selected_fields':{'a':'schema:column:dbo.T.A','b':'schema:column:dbo.T.B'}}
 first=persist_delivery_plan(tmp_path,q,c)
 assert first['state']=='preparing_query' and len(first['fields'])==2
 c['query_contract']={'resources':[{'database':'DB','schema':'dbo','table':'T','provenance':'PRIVATE'}]}
 second=persist_delivery_plan(tmp_path,q,c)
 assert second['state']=='executable' and (tmp_path/'delivery-plan-history'/(first['sha256']+'.json')).exists()
 assert 'private' not in str(second).lower() and second['automatic_business_approval'] is False
