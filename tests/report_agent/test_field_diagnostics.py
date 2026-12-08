from report_agent.portal.diagnostics import field_diagnostics


def test_exact_column_only_marks_its_field_and_retains_report_issue():
    req={'fields':[{'id':'f1','label':'仓库'},{'id':'f2','label':'数量'}]}
    candidate={'selected_fields':{'f1':'schema:u9:column:dbo.Stock.Wh','f2':'schema:u9:column:dbo.Stock.Qty'}}
    result=field_diagnostics(req,candidate,['schema:u9:column:dbo.Stock.Wh 的含义待确认','组织范围待确认'])
    assert [x['field_id'] for x in result['fields']]==['f1']
    assert result['fields'][0]['severity']=='warning'
    assert result['report']==['组织范围待确认']


def test_structured_ids_and_shared_mapping_do_not_lose_fields():
    req={'fields':[{'id':'f1','label':'收货'},{'id':'f2','label':'入库'}]}
    candidate={'selected_fields':{'f1':'schema:u9:column:dbo.Line.Qty','f2':'schema:u9:column:dbo.Line.Qty'}}
    result=field_diagnostics(req,candidate,[{'field_ids':['f1','f2'],'message':'需检查累计规则','severity':'error'}])
    assert len(result['fields'])==2
    assert all(x['severity']=='error' for x in result['fields'])
    assert result['report']==[]


def test_no_substring_guess_or_technical_error_leak():
    req={'fields':[{'id':'f1','label':'量'},{'id':'f2','label':'数量'}]}
    result=field_diagnostics(req,{},['数量规则待确认','查询方案未通过校验'])
    assert [x['field_id'] for x in result['fields']]==['f2']
    assert result['report']==['查询方案未通过校验']
