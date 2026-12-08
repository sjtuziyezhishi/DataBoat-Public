import datetime
import pytest
from report_agent.connectors.named_execution import prepare_named_readonly_execution


def test_repeat_parameter_has_one_typed_binding_and_sql_is_not_interpolated():
    sql='SELECT TOP (1) DATEDIFF(day,@dates,t.d) n, COUNT_BIG(*) c FROM dbo.T t GROUP BY DATEDIFF(day,@dates,t.d)'
    command,values=prepare_named_readonly_execution(sql,{'dates':datetime.datetime(2026,10,21)},['schema:u9:table:dbo.T','schema:u9:column:dbo.T.d'],1)
    assert command=='EXEC sys.sp_executesql ?, ?, ?'
    assert values==(sql,'@dates datetime2(7)',datetime.datetime(2026,10,21))
    assert '2026-10-21' not in command


def test_literal_at_sign_is_not_a_parameter_and_unused_inputs_ignored():
    sql="SELECT TOP (1) '@unused' label, @x x"
    command,values=prepare_named_readonly_execution(sql,{'x':"a'; DROP TABLE t;--",'unused':'ignored'},['schema:u9:table:dbo.T','schema:u9:column:dbo.T.d'],1,marker='%s')
    assert command=='EXEC sys.sp_executesql %s, %s, %s'
    assert values[1]=='@x nvarchar(max)'
    assert values[2]=="a'; DROP TABLE t;--"


@pytest.mark.parametrize('sql', ['DELETE FROM dbo.T','EXEC dangerous','SELECT TOP (1) * INTO dbo.X FROM dbo.T'])
def test_wrapper_never_authorizes_writes(sql):
    with pytest.raises(ValueError):prepare_named_readonly_execution(sql,{},[],1)


def test_missing_parameter_rejected():
    with pytest.raises(ValueError,match='missing'):prepare_named_readonly_execution('SELECT TOP (1) @x x',{},['schema:u9:table:dbo.T','schema:u9:column:dbo.T.d'],1)

def test_connector_named_submit_uses_validated_inner_select_once():
    from report_agent.connectors.sqlserver_readonly import SQLServerReadonlyConnector,SQLServerReadonlyConfig
    class Cursor:
        description=(('x',),)
        def execute(self,sql,*args):self.executed=(sql,args)
        def fetchmany(self,n):return [(1,)]
        def fetchone(self):return (0,0,0,0)
    class Connection:
        def __init__(self):self.c=Cursor()
        def cursor(self):return self.c
        def close(self):pass
    con=Connection()
    connector=SQLServerReadonlyConnector(SQLServerReadonlyConfig('h','d','u','p'),connect=lambda *a,**k:con,max_rows=1,schema_refs=['schema:u9:table:dbo.T','schema:u9:column:dbo.T.d'])
    q=connector.submit_named('SELECT TOP (1) @x x','u9-review',5,{'x':1})
    assert con.c.executed==('EXEC sys.sp_executesql ?, ?, ?',('SELECT TOP (1) @x x','@x bigint',1))
    assert connector.poll(q.execution_id).status=='succeeded'
