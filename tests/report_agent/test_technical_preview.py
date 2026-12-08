from report_agent.requirements.technical_preview import prove_selected_plan,valid_preview_proof

def test_definition_proof_is_distinct_from_business_approval_and_bound_to_plan():
 req={'scope':{'organization':{'state':'confirmed','value':'DEMO02'}}}
 facts={'edges':[{'left_table':'dbo.Parent','left_column':'Org','right_table':'dbo.Organization','right_column':'ID'}],
        'scope_roles':[{'role':'orgcode','table':'dbo.Organization','column':'Code'}]}
 c={'selected_fields':{'a':'schema:u9:column:dbo.Parent.ID'},'technical_relationship_evidence':{'relations':facts},'planning_pending':['Final business acceptance is pending']}
 contract={'aggregation_mode':'grouped_v1'}
 sql='SELECT p.ID FROM dbo.Parent p INNER JOIN dbo.Organization o ON o.ID=p.Org WHERE o.Code=@org GROUP BY p.ID'
 proof=prove_selected_plan(req,c,contract,sql)
 assert proof and proof['business_approved'] is False
 c.update(query_contract=contract,execution_resolution=proof)
 assert valid_preview_proof(c)
 c['query_contract']={'changed':True}
 assert not valid_preview_proof(c)
 assert prove_selected_plan(req,c,contract,sql.replace('p.Org','p.Wrong')) is None
 assert prove_selected_plan(req,c,contract,sql.replace('o.Code=@org','p.Org=@org')) is None
