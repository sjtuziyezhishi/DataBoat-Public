import pytest
from report_agent.connectors.sqlserver_readonly import SQLServerReadonlyConfig,SQLServerReadonlyConnector


def test_sa_never_reaches_business_connection():
    calls=[]
    connector=SQLServerReadonlyConnector(SQLServerReadonlyConfig('host','database','sa','synthetic'),connect=lambda *a,**k:calls.append(a),max_rows=1)
    submitted=connector.submit('SELECT TOP (1) ID FROM dbo.T','u9-review',5)
    assert not calls
    assert connector.poll(submitted.execution_id).status=='failed'
    assert connector.poll(submitted.execution_id).error_code=='UnsafeDatabaseIdentity'


@pytest.mark.parametrize('flags',[None,(1,0,0,0),(0,1,0,0),(0,0,1,0),(0,0,0,1),(None,0,0,0)])
def test_unknown_or_writable_account_never_receives_target_query(flags):
    calls=[]
    class Cursor:
        def execute(self,sql,*args):calls.append(sql)
        def fetchone(self):return flags
        def fetchmany(self,n):raise AssertionError('must not fetch business data')
    class Connection:
        def cursor(self):return Cursor()
        def close(self):pass
    connector=SQLServerReadonlyConnector(SQLServerReadonlyConfig('h','d','reader','synthetic'),connect=lambda *a,**k:Connection(),max_rows=1)
    submitted=connector.submit('SELECT TOP (1) ID FROM dbo.T','u9-review',5)
    assert connector.poll(submitted.execution_id).status=='failed'
    assert len(calls)==1 and calls[0]!='SELECT TOP (1) ID FROM dbo.T'


def test_explicit_guard_only_mode_keeps_sql_gate_and_records_privileged_identity():
    calls=[]
    class Cursor:
        description=(('ID',),)
        def execute(self,sql,*args):calls.append(sql)
        def fetchone(self):return (1,1,1,1)
        def fetchmany(self,n):return [(1,)]
    class Connection:
        def cursor(self):return Cursor()
        def close(self):pass
    config=SQLServerReadonlyConfig('h','d','sa','synthetic',identity_mode='application_guard_only')
    connector=SQLServerReadonlyConnector(config,connect=lambda *a,**k:Connection(),max_rows=1,schema_refs=['schema:u9:table:dbo.T','schema:u9:column:dbo.T.ID'])
    submitted=connector.submit('SELECT TOP (1) ID FROM dbo.T','u9-review',5)
    assert connector.poll(submitted.execution_id).status=='succeeded'
    assert calls[-1]=='SELECT TOP (1) ID FROM dbo.T'
    with pytest.raises(ValueError):connector.submit('DELETE FROM dbo.T','u9-review',5)
    assert len(calls)==2
