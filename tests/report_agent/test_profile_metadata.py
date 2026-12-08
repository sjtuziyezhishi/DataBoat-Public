from types import SimpleNamespace
import pytest
from report_agent.connectors.registered_catalog import _FIELDS
from report_agent.connectors.sqlserver_readonly import SQLServerReadonlyConfig
from report_agent.connectors.profile_metadata import probe_profile_columns


class Connection:
    def __init__(self,database='demo_catalog'):
        self.database=database;self.commands=[];self.closed=False;self.description=None
    def cursor(self):return self
    def execute(self,sql):
        self.commands.append(sql)
        if 'INFORMATION_SCHEMA.COLUMNS' in sql:self.description=[(n,) for n in _FIELDS]
    def fetchone(self):
        return (self.database,'192.0.2.1') if 'DB_NAME()' in self.commands[-1] else (0,0,0,0)
    def fetchmany(self,n):return [('delivery_note_primary','id','int','10','0','1','NO')]
    def close(self):self.closed=True


def profile():
    cfg=SQLServerReadonlyConfig('127.0.0.1,24033','demo_catalog','reader','synthetic')
    return SimpleNamespace(id='source',database='demo_catalog',connection_config=lambda:cfg)


def test_fixed_profile_capture_has_no_sql_argument_and_keeps_identity():
    conns=[]
    def connect(*a,**k):
        assert k['readonly'] is True and k['autocommit'] is True
        c=Connection();conns.append(c);return c
    value=probe_profile_columns(profile(),['delivery_note_primary'],connect=connect)
    assert value['complete'] is True and value['rows'][0]['COLUMN_NAME']=='id'
    assert value['identity']['endpoint']=='192.0.2.1'
    assert all(c.closed for c in conns)
    assert sum('INFORMATION_SCHEMA.COLUMNS' in s for c in conns for s in c.commands)==1


def test_wrong_database_identity_blocks_capture_and_closes_connection():
    c=Connection('other')
    with pytest.raises(ValueError):probe_profile_columns(profile(),['delivery_note_primary'],connect=lambda *a,**k:c)
    assert c.closed
    assert not any('INFORMATION_SCHEMA.COLUMNS' in s for s in c.commands)
