import hashlib,json
from decimal import Decimal
import pytest
from report_agent.evaluation.scratch_snapshots import compile_snapshot,load_snapshot


def fixture():
    packet={'source_id':'synthetic-source','context':{'parameters':{'id':1},'data_version':'frozen'},
        'complete':True,'truncated':False,'exact_row_count':2,
        'columns':[{'name':'id','sql_type':'int','nullable':False},
                   {'name':'amount','sql_type':'decimal(18,2)','nullable':True},
                   {'name':'label','sql_type':'nvarchar(12)','nullable':True,'collation':'Latin1_General_100_BIN2'},
                   {'name':'bytes','sql_type':'varbinary(4)','nullable':True}],
        'rows':[[1,'12.30','\U0001f600','00FF'],[2,None,'',None]]}
    return packet


def compile(packet):
    raw=json.dumps(packet,ensure_ascii=False).encode()
    return compile_snapshot(raw,expected_sha256=hashlib.sha256(raw).hexdigest(),
        source_id='synthetic-source',context=fixture()['context'],table='amounts',max_rows=20)


def test_preserves_types_nulls_empty_and_binary():
    plan=compile(fixture())
    assert 'COLLATE Latin1_General_100_BIN2' in plan['create_sql']
    assert plan['rows'][0]==(1,Decimal('12.30'),'\U0001f600',b'\x00\xff')
    assert plan['rows'][1]==(2,None,'',None)
    assert plan['insert_sql'].endswith('VALUES (?,?,?,?)')


@pytest.mark.parametrize('mutate',[
    lambda p:p.update(truncated=True),lambda p:p.update(complete=False),
    lambda p:p.update(exact_row_count=3),lambda p:p.update(source_id='wrong'),
    lambda p:p['context']['parameters'].update(id=True),
    lambda p:p['context']['parameters'].update(id=1.0),
    lambda p:p['rows'][0].__setitem__(1,'12.301'),
    lambda p:p['rows'][0].__setitem__(0,True),
    lambda p:p['rows'][0].__setitem__(0,2147483648),
    lambda p:p['columns'][2].update(sql_type='nvarchar(1)'),
    lambda p:p['columns'][2].update(collation='x; DROP TABLE t'),
    lambda p:p['columns'][2].update(name='x] ; --'),
    lambda p:p['columns'][0].update(sql_type='varchar(max)'),
    lambda p:p['columns'][1].update(name='ID'),
])
def test_invalid_snapshot_fails_before_any_database_work(mutate):
    p=fixture();mutate(p)
    with pytest.raises(ValueError):compile(p)


def test_hash_binding_is_required():
    with pytest.raises(ValueError):compile_snapshot(b'{}',expected_sha256='0'*64,
        source_id='synthetic-source',context={},table='amounts',max_rows=20)


class Cursor:
    def __init__(self,identity):self.identity=identity;self.calls=[]
    def execute(self,sql,*args):self.calls.append((sql,args));return self
    def fetchone(self):return self.identity
    def executemany(self,sql,rows):self.calls.append((sql,rows))


def test_loader_checks_local_scratch_database_before_writes():
    plan=compile(fixture())
    for identity in [('company','127.0.0.1',15439),('evoq_job_abcdef','192.0.2.1',15439),('evoq_job_abcdef','127.0.0.1',1433)]:
        c=Cursor(identity)
        with pytest.raises(ValueError):load_snapshot(c,plan,database='evoq_job_abcdef',port=15439)
        assert len(c.calls)==1
    c=Cursor(('evoq_job_abcdef','127.0.0.1',15439))
    receipt=load_snapshot(c,plan,database='evoq_job_abcdef',port=15439)
    assert len(c.calls)==3 and receipt['row_count']==2
    assert "CONVERT(int,CONNECTIONPROPERTY('local_tcp_port'))" in c.calls[0][0]
    assert receipt['business_correctness_verified'] is False


def test_loader_does_not_execute_mutable_plan_sql():
    plan=compile(fixture());plan['create_sql']='DROP DATABASE master';plan['rows']=((999,),)
    c=Cursor(('evoq_job_abcdef','127.0.0.1',15439))
    receipt=load_snapshot(c,plan,database='evoq_job_abcdef',port=15439)
    assert c.calls[1][0].startswith('CREATE TABLE [inputs].[amounts]')
    assert c.calls[2][1][0][0]==1 and receipt['row_count']==2


def test_whole_snapshot_validates_before_any_write():
    p=fixture();p['rows'][1][1]=0.1
    raw=json.dumps(p).encode()
    with pytest.raises(ValueError,match='decimal string'):
        compile_snapshot(raw,expected_sha256=hashlib.sha256(raw).hexdigest(),
            source_id=p['source_id'],context=p['context'],table='amounts',max_rows=20)


def test_seven_digit_datetime_and_fixed_char_preserve_exact_input():
    p=fixture()
    p['columns'][2].update(sql_type='char(3)')
    p['columns'][3]={'name':'occurred','sql_type':'datetime2(7)','nullable':True}
    p['rows']=[[1,'12.30','412020','2026-11-11T12:34:56.1234567'],[2,None,'202020',None]]
    plan=compile(p)
    assert plan['rows'][0][2:]==(b'A  ','2026-11-11T12:34:56.1234567')
    assert 'char(3) COLLATE Latin1_General_100_BIN2' in plan['create_sql']


@pytest.mark.parametrize('kind,value',[
    ('datetime2(6)','2026-11-11T12:34:56.1234567'),
    ('datetime2(7)','2026-02-30T12:34:56.1234567'),
    ('datetime2(7)','2026-11-11T24:00:00.0000000'),
    ('datetime2(7)','2026-11-11T12:34:56.1234567Z'),
    ('char(3)','41'),('char(3)','41414141'),('char(3)','41414g'),
])
def test_storage_extensions_reject_loss_or_invalid_values(kind,value):
    p=fixture();p['columns'][2]['sql_type']=kind;p['rows'][0][2]=value
    with pytest.raises(ValueError):compile(p)


@pytest.mark.parametrize('kind,value,expected', [
    ('varchar(4)', '41D6D0', b'A\xd6\xd0'),
    ('varchar(4)', '', b''),
    ('varchar(max)', '412020', b'A  '),
])
def test_exact_varchar_snapshot_retains_codepage_bytes_and_padding(kind, value, expected):
    p = fixture()
    p['columns'][2].update(sql_type=kind, collation='Chinese_PRC_CI_AS')
    p['rows'][0][2] = value
    p['rows'][1][2] = None
    plan = compile(p)
    assert plan['rows'][0][2] == expected
    assert plan['rows'][1][2] is None
    assert kind + ' COLLATE Chinese_PRC_CI_AS' in plan['create_sql']


@pytest.mark.parametrize('kind,value', [
    ('varchar(2)', 'D6D0CE'),
    ('varchar(3)', '汉字'),
    ('varchar(8001)', ''),
    ('varchar(3)', '0A0'),
])
def test_varchar_rejects_decoded_or_oversized_snapshot_values(kind, value):
    p = fixture()
    p['columns'][2].update(sql_type=kind)
    p['rows'][0][2] = value
    with pytest.raises(ValueError):
        compile(p)


@pytest.mark.parametrize('value', [float(0).hex(), (1.0000000000000002).hex(), (1e-300).hex(), (-1e300).hex()])
def test_exact_float53_uses_canonical_ieee_hex(value):
    p = fixture()
    p['columns'][2].update(sql_type='float(53)')
    p['rows'][0][2] = value
    p['rows'][1][2] = None
    plan = compile(p)
    assert plan['rows'][0][2].hex() == value


@pytest.mark.parametrize('value', ['1.1', 'nan', 'inf', '0x1p+0', 1.1, True])
def test_float53_rejects_ambiguous_or_nonfinite_values(value):
    p = fixture()
    p['columns'][2].update(sql_type='float(53)')
    p['rows'][0][2] = value
    with pytest.raises(ValueError): compile(p)


def test_unicode_physical_column_names_do_not_expand_object_identifier_grammar():
    from report_agent.evaluation.scratch_snapshots import identifier
    p = fixture()
    p['columns'][2]['name'] = '到货/在检'
    plan = compile(p)
    assert '[到货/在检]' in plan['create_sql']
    assert '[到货/在检]' in plan['insert_sql']
    with pytest.raises(ValueError): identifier('到货/在检')
