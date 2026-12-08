import pytest
from report_agent.connectors.finereport_readonly import FineReportReadonlyTransport
from report_agent.connectors.registered_finereport import RegisteredFineReportReadonlyTransport
from report_agent.execution.registered_namespaces import RegisteredNamespaceCatalog

def transport(registered,packet):
    config={'base_url':'http://127.0.0.1:18091/webroot/decision','connection_name':'readonly','database':'warehouse'}
    if registered:
        catalog=RegisteredNamespaceCatalog([{'database':'warehouse','schema':'dbo','table':'items',
            'source_sha256':'a'*64,'provenance':'fixture','columns':[{'name':'id','type':'int'}]}])
        t=RegisteredFineReportReadonlyTransport(config,catalog=catalog)
    else:t=FineReportReadonlyTransport(config)
    t._preview=lambda *_:packet
    return t

@pytest.mark.parametrize('registered',[False,True])
def test_database_failure_preserves_specific_diagnostic(registered):
    t=transport(registered,{'errorCode':'11300000','errorMsg':"SELECT permission denied on object items; password=SECRET"})
    with pytest.raises(ValueError) as caught:t.fetch('SELECT TOP (1) id FROM dbo.items',1)
    error=caught.value
    assert error.diagnostic['category']=='sql_permission_denied'
    assert error.diagnostic['upstream_code']=='11300000'
    assert 'SECRET' not in str(error) and 'SECRET' not in str(error.diagnostic)
    assert 'license' not in str(error).lower()

@pytest.mark.parametrize('registered',[False,True])
def test_unknown_server_failure_not_mislabelled_as_license(registered):
    with pytest.raises(ValueError) as caught:
        transport(registered,{'errorCode':'unfamiliar','errorMsg':'Unexpected failure'}).fetch('SELECT TOP(1) id FROM dbo.items',1)
    assert caught.value.diagnostic['category']=='upstream_unclassified'

def test_success_retains_rows_and_null_values():
    packet={'data':{'columns':[{'columnName':'id'}],'rows':[[None],['0']]}}
    assert transport(False,packet).fetch('SELECT TOP(2) id FROM dbo.items',2)==[{'id':None},{'id':'0'}]

def test_quoted_secrets_and_bearer_are_not_retained():
    with pytest.raises(ValueError) as caught:
        transport(False,{'errorCode':'400','errorMsg':'permission denied; password="hello world"; Authorization: Bearer TOKENSECRET'}).fetch('SELECT TOP(1) id FROM dbo.items',1)
    diagnostic=str(caught.value.diagnostic)
    assert 'hello world' not in diagnostic and 'TOKENSECRET' not in diagnostic

def test_column_budget_rejection_is_not_database_permission_or_license():
    with pytest.raises(ValueError) as caught:
        transport(False,{'errorCode':'21300070','errorMsg':'Dataset has too many columns'}).fetch('SELECT TOP(1) id FROM dbo.items',1)
    assert caught.value.diagnostic['category']=='preview_column_limit'

@pytest.mark.parametrize('code,message,category',[
    ('400','Invalid input for customer 12400002','upstream_unclassified'),
    ('12400002','Registration restriction','license_restriction'),
    ('400','错误代码：12400002 您需要一个注册码','license_restriction'),
])
def test_license_classification_requires_explicit_error_identity(code,message,category):
    with pytest.raises(ValueError) as caught:
        transport(False,{'errorCode':code,'errorMsg':message}).fetch('SELECT TOP(1) id FROM dbo.items',1)
    assert caught.value.diagnostic['category']==category

@pytest.mark.parametrize('packet',[None,{}, {'data':{'columns':[{'columnName':'id'},{'columnName':'id'}],'rows':[]}}])
def test_malformed_packets_report_protocol_failure(packet):
    with pytest.raises(ValueError) as caught:
        transport(False,packet).fetch('SELECT TOP(1) id FROM dbo.items',1)
    assert caught.value.diagnostic['category']=='response_protocol_error'
