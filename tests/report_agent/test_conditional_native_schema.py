"""Synthetic conditional interfaces never stand in for execution results."""
import hashlib
import json
from pathlib import Path

import pytest
import sqlglot

from report_agent.evaluation.conditional_native_schema import (
    derive_schema_evidence, write_schema_evidence, verify_schema_evidence,
)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


INSERT = 'INSERT INTO tempdb..result(code,qty) SELECT code,qty FROM dbo.source'
PREFIX = ('DECLARE @sql nvarchar(max); DECLARE @n int; '
          "IF EXISTS(SELECT name FROM tempdb..sysobjects WHERE name='result') DROP TABLE tempdb..result; "
          'CREATE TABLE tempdb..result(code varchar(500),qty int); '
          "SET @sql=N'" + INSERT + "'; SELECT @n=COUNT(*) FROM dbo.source; ")
SOURCE = PREFIX + 'IF @n=0 RETURN; EXEC(@sql); SELECT * FROM tempdb..result ORDER BY code'


def job(tmp_path, source=SOURCE, capture=INSERT):
    cpt=tmp_path/'source.cpt'
    cpt.write_text('<WorkBook><TableDataMap><TableData name="ds"><Query><![CDATA[' + source +
                   ']]></Query></TableData></TableDataMap></WorkBook>', encoding='utf8')
    captures=tmp_path/'captures.json'
    captures.write_text(json.dumps([{'statement_sha256':sha(b'EXEC(@sql)'), 'text':capture,
                                     'text_sha256':sha(capture.encode())}]), encoding='utf8')
    path=tmp_path/'job.json'
    path.write_text(json.dumps({'source_cpt':str(cpt),'source_sha256':sha(cpt.read_bytes()),
        'dataset':'ds','parameters':{},'snapshots':[{'table':'source'}],
        'object_bindings':{'dbo.source':'inputs.source','tempdb..result':'work.result'},
        'native_captures_file':str(captures),'native_captures_sha256':sha(captures.read_bytes()),
        'clock_context':None}), encoding='utf8')
    return path


def test_conditional_ordered_schema_without_values(tmp_path):
    proof=derive_schema_evidence(job(tmp_path))
    assert proof['columns']==[{'name':'code','type':'text','physical_type':'varchar(500)'},
                              {'name':'qty','type':'integer','physical_type':'int'}]
    assert proof['denominator_basis']=='conditional_authored_interface'
    assert all(proof[k] is False for k in ('values_available','execution_verified','comparison_authorized'))
    assert 'rows' not in proof and 'complete' not in proof and 'truncated' not in proof


def test_qualified_star_and_return_only_else_are_conditional(tmp_path):
    source=SOURCE.replace('IF @n=0 RETURN;', 'IF @n=0 BEGIN RETURN; END ELSE BEGIN RETURN; END;')
    source=source.replace('SELECT * FROM tempdb..result ORDER BY code',
                          'SELECT r.* FROM tempdb..result AS r ORDER BY r.code')
    proof=derive_schema_evidence(job(tmp_path,source))
    # Even a non-reaching output has only a conditional authored interface.
    assert len(proof['columns'])==2 and proof['execution_verified'] is False


def test_exclusive_write_and_independent_reverification(tmp_path):
    path=job(tmp_path); destination=tmp_path/'proof.json'
    record=write_schema_evidence(path,destination)
    expected=json.loads(path.read_text())
    proof=verify_schema_evidence(record,reference_cpt=expected['source_cpt'],
        reference_sha=expected['source_sha256'],dataset='ds',parameters={})
    assert len(proof['columns'])==2
    with pytest.raises(FileExistsError):write_schema_evidence(path,destination)
    document=json.loads(destination.read_text());document['comparison_authorized']=True
    destination.write_text(json.dumps(document));record['sha256']=sha(destination.read_bytes())
    with pytest.raises(ValueError):verify_schema_evidence(record,reference_cpt=expected['source_cpt'],
        reference_sha=expected['source_sha256'],dataset='ds',parameters={})


@pytest.mark.parametrize('source',[
    SOURCE.replace('SELECT * FROM tempdb..result ORDER BY code','SELECT code,qty+1 FROM tempdb..result'),
    SOURCE.replace('SELECT * FROM tempdb..result ORDER BY code','SELECT * FROM tempdb..result r JOIN dbo.source s ON r.code=s.code'),
    SOURCE.replace('CREATE TABLE tempdb..result','IF 1=1 CREATE TABLE tempdb..result'),
    SOURCE.replace('EXEC(@sql);','EXEC(@sql); DROP TABLE tempdb..result;'),
    SOURCE.replace('SELECT * FROM tempdb..result','SELECT 1 AS extra; SELECT * FROM tempdb..result'),
    SOURCE.replace('code varchar(500),qty int','code varchar(500),CODE int'),
    SOURCE+'; SELECT * FROM tempdb..result',
    SOURCE.replace('EXEC(@sql);','IF @n=1 EXEC(@sql);'),
    SOURCE.replace('IF @n=0 RETURN;', 'IF @n=0 SELECT * FROM tempdb..result;'),
    SOURCE.replace('SELECT * FROM tempdb..result ORDER BY code', 'SELECT * FROM tempdb..result WHERE qty>0'),
    SOURCE.replace('code varchar(500),qty int','code varchar(500),qty float(53)'),
])
def test_unproved_source_shapes_rejected(tmp_path,source):
    with pytest.raises(ValueError):derive_schema_evidence(job(tmp_path,source))


@pytest.mark.parametrize('capture',[
    'INSERT INTO tempdb..result SELECT code,qty FROM dbo.source',
    'INSERT INTO tempdb..result(code,code) SELECT code,code FROM dbo.source',
    'INSERT INTO tempdb..result(code,qty) OUTPUT inserted.qty SELECT code,qty FROM dbo.source',
    'SELECT code,qty FROM dbo.source',
    INSERT+'; SELECT 1 AS extra',
    'INSERT INTO tempdb..result(code,unknown) SELECT code,qty FROM dbo.source',
    'INSERT INTO (',
])
def test_unproved_dynamic_shapes_rejected(tmp_path,capture):
    with pytest.raises(ValueError):derive_schema_evidence(job(tmp_path,capture=capture))


@pytest.mark.parametrize('change',['source','captures','parameters','job'])
def test_changed_pinned_inputs_rejected(tmp_path,change):
    path=job(tmp_path);record=write_schema_evidence(path,tmp_path/'proof.json');data=json.loads(path.read_text())
    if change=='source':Path(data['source_cpt']).write_text('<changed/>')
    elif change=='captures':Path(data['native_captures_file']).write_text('[]')
    elif change=='parameters':data['parameters']={'new':'value'};path.write_text(json.dumps(data))
    else:path.write_text(path.read_text()+' ')
    with pytest.raises(ValueError):verify_schema_evidence(record,reference_cpt=data['source_cpt'],
        reference_sha=data['source_sha256'],dataset='ds',parameters={})


@pytest.mark.parametrize('field,value',[('reference_sha','0'*64),('dataset','other'),('parameters',{'p':'x'})])
def test_expected_reference_scope_cannot_be_changed(tmp_path,field,value):
    path=job(tmp_path);record=write_schema_evidence(path,tmp_path/'proof.json');data=json.loads(path.read_text())
    args={'reference_cpt':data['source_cpt'],'reference_sha':data['source_sha256'],'dataset':'ds','parameters':{}}
    args[field]=value
    with pytest.raises(ValueError):verify_schema_evidence(record,**args)


def test_operator_cannot_replace_derived_columns_or_code_pins(tmp_path):
    path=job(tmp_path);destination=tmp_path/'proof.json';record=write_schema_evidence(path,destination)
    data=json.loads(path.read_text());proof=json.loads(destination.read_text())
    proof['columns'][0]['name']='invented'
    destination.write_text(json.dumps(proof));record['sha256']=sha(destination.read_bytes())
    with pytest.raises(ValueError):verify_schema_evidence(record,reference_cpt=data['source_cpt'],
        reference_sha=data['source_sha256'],dataset='ds',parameters={})


def test_uncaptured_exec_has_no_conditional_certificate(tmp_path):
    path=job(tmp_path);data=json.loads(path.read_text());captures=Path(data['native_captures_file'])
    captures.write_text('[]');data['native_captures_sha256']=sha(captures.read_bytes());path.write_text(json.dumps(data))
    with pytest.raises(ValueError):derive_schema_evidence(path)


@pytest.mark.parametrize('physical',[
    'varchar(0)','varchar(8001)','nvarchar(4001)','char(max)',
    'decimal(0,0)','decimal(39,0)','decimal(2,3)','varbinary(0)','varbinary(8001)',
])
def test_physical_type_helper_rejects_invalid_sqlserver_domains(physical):
    from report_agent.evaluation.conditional_native_schema import _physical_type
    column=sqlglot.parse_one('CREATE TABLE result(x '+physical+')',read='tsql').this.expressions[0]
    with pytest.raises(ValueError):_physical_type(column)


@pytest.mark.parametrize('physical,family',[
    ('datetime2(7)','datetime'),('decimal(38,38)','decimal'),('decimal(1,0)','decimal'),
    ('varchar(max)','text'),('nvarchar(max)','text'),('varbinary(max)','binary'),
    ('char(8000)','text'),('nvarchar(4000)','text'),('varbinary(8000)','binary'),
])
def test_physical_type_supported_boundaries(tmp_path,physical,family):
    from report_agent.evaluation.conditional_native_schema import _physical_type
    column=sqlglot.parse_one('CREATE TABLE result(x '+physical+')',read='tsql').this.expressions[0]
    normalized=column.args['kind'].sql(dialect='tsql').lower().replace(' ','')
    assert _physical_type(column)=={'name':'x','type':family,'physical_type':normalized}


def test_datetime2_7_end_to_end_conditional_interface(tmp_path):
    physical='datetime2(7)';family='datetime'
    source=SOURCE.replace('qty int','qty '+physical)
    proof=derive_schema_evidence(job(tmp_path,source))
    assert proof['columns'][1]=={'name':'qty','type':family,'physical_type':physical}


@pytest.mark.parametrize('physical',['DECIMAL(12,2)','NUMERIC(38,9)'])
def test_native_decimal_create_validation_preserves_authored_text(tmp_path,physical):
    from report_agent.evaluation.native_batch_compile import compile_native_bound_batch
    source=SOURCE.replace('qty int','qty '+physical)
    path=job(tmp_path,source);data=json.loads(path.read_text())
    proof=derive_schema_evidence(path)
    assert proof['columns'][1]['type']=='decimal'
    plan=compile_native_bound_batch(source,parameters={},input_tables=['source'],
        object_bindings=data['object_bindings'],captures=json.loads(Path(data['native_captures_file']).read_text()))
    assert 'CREATE TABLE work.result(code varchar(500),qty '+physical+');' in plan['sql']
    assert 'SELECT @n=COUNT(*) FROM inputs.source AS [source];' in plan['sql']


@pytest.mark.parametrize('physical',['DECIMAL(0,0)','NUMERIC(39,0)','DECIMAL(2,3)',
    'varchar(0)','varchar(8001)','nvarchar(4001)','char(max)','varbinary(0)','varbinary(8001)'])
def test_invalid_create_types_still_rejected_by_full_compiler(tmp_path,physical):
    with pytest.raises(ValueError):derive_schema_evidence(job(tmp_path,SOURCE.replace('qty int','qty '+physical)))
