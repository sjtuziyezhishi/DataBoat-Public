import pytest
from report_agent.evaluation.scratch_program import validate_scratch_program,execute_scratch_program


def test_owns_intermediate_objects_and_preserves_original_program():
    sql='CREATE TABLE work.t (id int); INSERT INTO work.t SELECT id FROM inputs.source; UPDATE work.t SET id=id+1; DELETE FROM work.t WHERE id=0; SELECT id FROM work.t; DROP TABLE work.t;'
    p=validate_scratch_program(sql,input_tables=['source'])
    assert p['sql']==sql and p['statement_count']==6 and p['result_count']==1


@pytest.mark.parametrize('sql',[
    'DELETE FROM inputs.source; SELECT 1',
    'DROP TABLE inputs.source; SELECT 1',
    'SELECT * FROM inputs.unknown',
    'SELECT * FROM other.dbo.source',
    'SELECT * FROM remote.other.dbo.source',
    'SELECT * FROM source',
    "EXEC sp_executesql N'SELECT 1'",
    "SELECT * FROM OPENROWSET('x','x','x')",
    'CREATE DATABASE x; SELECT 1',
    'SELECT 1; SELECT 2',
    'SELECT id INTO inputs.x FROM inputs.source',
    'CREATE TABLE work.t (x int DEFAULT dbo.unsafe()); SELECT 1',
    'SELECT dbo.unknown(id) FROM inputs.source',
    'SELECT @x',
    'USE master; SELECT 1',
    'WAITFOR DELAY \'00:01:00\'; SELECT 1',
])
def test_rejects_unknown_execution_or_outside_owned_area(sql):
    with pytest.raises(ValueError):validate_scratch_program(sql,input_tables=['source'])


def test_select_into_owned_work_is_supported():
    p=validate_scratch_program('SELECT id INTO work.t FROM inputs.source; SELECT id FROM work.t; DROP TABLE work.t',input_tables=['source'])
    assert p['result_count']==1


class Connection:
    autocommit=False
    timeout=0
    def __init__(self,identity,rows):self.identity=identity;self.rows=rows;self.calls=[];self.description=None
    def cursor(self):return self
    def execute(self,sql):
        self.calls.append(sql)
        self.description=[('id',)] if len(self.calls)>1 else None
        return self
    def fetchone(self):return self.identity
    def fetchmany(self,n):return self.rows[:n]
    def nextset(self):return False


def test_executor_requires_restricted_local_job_and_returns_bounded_native_rows():
    identity=('evoq_job_abcdef','127.0.0.1',15439,0,0,'job_abcdef')
    c=Connection(identity,[(1,)])
    result=execute_scratch_program(c,'SELECT 1 AS id',input_tables=['source'],database=identity[0],port=15439,user='job_abcdef',max_rows=5,timeout=10)
    assert result['rows']==[(1,)] and result['complete'] is True and c.timeout==10
    assert c.calls[1]=='SELECT 1 AS id'
    for index,value in [(1,'192.0.2.1'),(2,1433),(3,1),(4,1),(5,'sa')]:
        bad=list(identity);bad[index]=value;c=Connection(tuple(bad),[(1,)])
        with pytest.raises(ValueError):execute_scratch_program(c,'SELECT 1 AS id',input_tables=['source'],database=identity[0],port=15439,user='job_abcdef',max_rows=5,timeout=10)
        assert len(c.calls)==1


def test_executor_never_calls_truncated_output_complete():
    c=Connection(('evoq_job_abcdef','127.0.0.1',15439,0,0,'job_abcdef'),[(1,),(2,)])
    with pytest.raises(ValueError,match='budget'):
        execute_scratch_program(c,'SELECT 1 AS id',input_tables=['source'],database='evoq_job_abcdef',port=15439,user='job_abcdef',max_rows=1,timeout=10)
