import pytest
import hashlib,json
from report_agent.connectors.linked_columns import probe_linked_columns


class Transport:
    def __init__(self,host='company-host'):self.calls=[];self.host=host
    def preflight(self):return {'connected':True,'database':'fixture'}
    def _preview(self,sql,limit):
        self.calls.append(sql)
        if 'sys.servers' in sql:
            names=['server_id','name','data_source','catalog'];rows=[['1','ERP-TW','1'+self.host,'0']]
        else:
            names=['TABLE_NAME','COLUMN_NAME','DATA_TYPE','NUMERIC_PRECISION','NUMERIC_SCALE','ORDINAL_POSITION','IS_NULLABLE']
            rows=[['Inventory','cInvCode','nvarchar','__METADATA_NULL__','__METADATA_NULL__','1','NO']]
        return {'data':{'columns':[{'columnName':n} for n in names],'rows':rows}}


def capture(t):
    return probe_linked_columns(t,server='ERP-TW',database='legacy',tables=['Inventory'],
        approved_routes=[{'server':'ERP-TW','database':'legacy','data_source':'company-host'}])


def test_fixed_metadata_only_linked_capture_preserves_actual_query_provenance():
    t=Transport();r=capture(t)
    assert r['complete'] is True and r['database_modified'] is False
    assert '[ERP-TW].[legacy].INFORMATION_SCHEMA.COLUMNS' in r['sql']
    assert r['rows'][0]['COLUMN_NAME']=='cInvCode'
    assert len(t.calls)==2
    assert r['verification_scope']=='remote column metadata only; not business data or semantics'
    assert r['state']=='measured'
    payload={k:v for k,v in r.items() if k!='capture_sha256'}
    assert r['capture_sha256']==hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def test_route_address_mismatch_stops_before_remote_query():
    t=Transport(host='unexpected')
    with pytest.raises(ValueError,match='route'):capture(t)
    assert len(t.calls)==1


def test_unapproved_route_never_reads_metadata():
    t=Transport()
    with pytest.raises(ValueError):probe_linked_columns(t,server='ERP-TW',database='other',tables=['Inventory'],approved_routes=[])
    assert not t.calls
