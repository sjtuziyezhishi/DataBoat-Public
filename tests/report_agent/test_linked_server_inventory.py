import pytest

from report_agent.connectors.preview_protocol import PreviewExecutionError


class Transport:
    def __init__(self, rows=None, packet=None):self.calls=[];self.rows=rows or [];self.packet=packet
    def preflight(self):self.calls.append('preflight');return {'connected':True,'database':'warehouse'}
    def _preview(self, sql, limit):
        self.calls.append((sql,limit))
        return self.packet if self.packet is not None else {'data':{'columns':[{'columnName':n} for n in ['server_id','name','data_source','catalog']], 'rows':self.rows}}


def probe(transport, **kwargs):
    from report_agent.connectors.linked_server_inventory import probe_linked_server_inventory
    return probe_linked_server_inventory(transport, **kwargs)


def test_fixed_metadata_inventory_does_not_claim_remote_access_or_resolve_aliases():
    t=Transport([['0','self','1host','0'],['1','legacy alias','1server','1source_db']])
    result=probe(t,max_rows=2)
    assert result['rows'][0]=={'server_id':0,'name':'self','data_source':'host','catalog':None}
    assert result['rows'][1]['catalog']=='source_db'
    assert result['complete'] is True and result['target_access_verified'] is False
    assert result['database_modified'] is False and result['identity']['database']=='warehouse'
    assert len(result['query_sha256'])==64
    sql,limit=t.calls[1]
    assert 'sys.servers' in sql and 'provider_string' not in sql.casefold()
    assert limit==3


def test_max_length_data_source_null_tag_does_not_truncate_the_value():
    value='x'*4000
    t=Transport([['0','self','1'+value,'0']])
    assert probe(t)['rows'][0]['data_source']==value
    assert 'CONVERT(nvarchar(max),data_source)' in t.calls[1][0]


@pytest.mark.parametrize('budget',[0,True,51,'2'])
def test_bad_budget_is_rejected_without_network(budget):
    t=Transport()
    with pytest.raises(ValueError):probe(t,max_rows=budget)
    assert not t.calls


def test_metadata_sentinel_and_uncertified_null_are_not_a_complete_capture():
    for rows in [[['0','self','1host','0'],['1','other','1host','0']], [['0','self','host','']]]:
        with pytest.raises(ValueError):probe(Transport(rows),max_rows=1)


def test_service_error_keeps_its_real_category():
    with pytest.raises(PreviewExecutionError) as error:
        probe(Transport(packet={'errorCode':'400','errorMsg':'SELECT permission denied'}))
    assert error.value.diagnostic['category']=='sql_permission_denied'


def test_preflight_failure_stops_before_metadata_request():
    t=Transport();t.preflight=lambda:{'connected':False}
    with pytest.raises(ValueError):probe(t)
    assert not t.calls


def test_ordinary_data_transport_does_not_gain_general_sys_schema_access():
    from report_agent.connectors.finereport_readonly import FineReportReadonlyTransport
    t=FineReportReadonlyTransport({'base_url':'http://127.0.0.1:1/decision','connection_name':'fixture','database':'warehouse'})
    t._preview=lambda *args:pytest.fail('Arbitrary sys-schema query must not execute')
    with pytest.raises(ValueError,match='Cross database/schema'):
        t.fetch('SELECT TOP (5) name FROM sys.servers',5)
