import json
from pathlib import Path

import pytest

from report_agent.evaluation.catalog_batch import run_batch, export_differences, _index
from report_agent.evaluation.result_job import digest, write, read


def config(tmp_path):
    source=tmp_path/'source.cpt';source.write_text('<WorkBook><TableDataMap><TableData name="detail" class="com.fr.data.impl.DBTableData"><Query>SELECT code FROM dbo.old_items WHERE company=${company}</Query></TableData></TableDataMap></WorkBook>')
    cases=[{'case_id':'c'+str(i),'name':'Original '+str(i),'source_cpt':str(source),
            'source_sha256':digest(source),'evaluation_job':'DO-NOT-OPEN-'+str(i)} for i in range(10)]
    job={'output':str(tmp_path/'run'),'transport_config':'transport.json','runtime':{},'cases':cases}
    path=tmp_path/'batch.json';write(path,job)
    return path,job


class Offline:
    def preflight(self): raise OSError('unavailable')
    def close(self): pass


def test_batch_passes_only_current_case_source_contract_to_generator(tmp_path):
    path,job=config(tmp_path);job['cases']=job['cases'][:2]
    contract=tmp_path/'source-contract.json';write(contract,[])
    job['cases'][0]['source_contracts_file']=contract.name;write(path,job);seen=[]
    def generate(path,live):
        seen.append(read(path));return {'state':'pending'}
    run_batch(path,phase='generate',transport_factory=lambda _:Offline(),generator=generate)
    assert seen[0]['source_contracts_file']==str(contract.resolve())
    assert 'source_contracts_file' not in seen[1]
    assert all('evaluation_job' not in x for x in seen)


def test_all_ten_generation_attempts_are_isolated_and_failures_continue(tmp_path):
    path,job=config(tmp_path); calls=[]
    def generate(path,live):
        payload=read(path);calls.append(payload)
        assert live is True
        assert 'evaluation_job' not in payload
        assert 'DO-NOT-OPEN' not in path.read_text()
        assert payload['parameter_types']=={'company':'nvarchar(max)'}
        assert read(Path(payload['evidence_index']))['config']['origin']=='unavailable'
        if len(calls)==2: raise RuntimeError('synthetic model failure')
        delivery=path.parent/'delivered.cpt';delivery.write_text('new '+str(len(calls)))
        return {'state':'partial_with_pending','delivery_file':str(delivery),'candidate_file':'raw-provenance'}
    result=run_batch(path,phase='generate',transport_factory=lambda _:Offline(),generator=generate)
    assert len(calls)==10
    assert len(result['cases'])==10
    assert result['mean_data_score'] is None
    assert result['cases'][1]['generation_state']=='blocked'
    assert result['cases'][0]['delivered_file'].endswith('delivered.cpt')
    with pytest.raises(FileExistsError): run_batch(path,phase='generate')


def test_evaluate_requires_completed_frozen_generation(tmp_path):
    path,job=config(tmp_path);output=Path(job['output']);output.mkdir()
    write(output/'progress.json',{'source_manifest_hash':'changed','generation_complete':True})
    with pytest.raises(ValueError,match='manifest'):run_batch(path,phase='evaluate')


def test_source_scalar_parameter_override_is_frozen_without_evaluator_input(tmp_path):
    path,job=config(tmp_path);job['cases']=job['cases'][:1]
    job['runtime']['parameter_types']={'company':'bigint'};write(path,job)
    seen=[]
    def generate(path,live):
        seen.append(read(path)['parameter_types'])
        return {'state':'pending'}
    run_batch(path,phase='generate',transport_factory=lambda _:Offline(),generator=generate)
    assert seen==[{'company':'bigint'}]


def test_evaluation_only_uses_delivered_hash_and_keeps_unmeasurable_cases(tmp_path):
    path,job=config(tmp_path)
    def generate(path,live):
        delivery=path.parent/'delivered.cpt';delivery.write_text('new')
        return {'state':'partial','delivery_file':str(delivery)}
    run_batch(path,phase='generate',transport_factory=lambda _:Offline(),generator=generate)
    for case in job['cases']:
        write(tmp_path/case['evaluation_job'],{'reference_cpt':'ref.cpt','reference_sha256':'frozen','views':[]})
    calls=[]
    def evaluate(path,output,execute):
        payload=read(path);calls.append(payload)
        assert payload['candidate_sha256']==digest(payload['candidate_cpt'])
        assert payload['reference_sha256']=='frozen'
        return {'state':'measured','score':None if len(calls)==1 else 100,'field_accuracy':None}
    result=run_batch(path,phase='evaluate',evaluator=evaluate)
    assert len(calls)==10
    assert result['scheduled_cases']==10
    assert result['evaluation_coverage']==.9
    assert result['mean_data_score'] is None


def test_typed_differences_preserve_null_duplicates_and_decimal(tmp_path):
    def receipt(rows):return {'complete':True,'truncated':False,'views':{'v':{'columns':[{'name':'a','type':'decimal'}],'rows':rows}}}
    write(tmp_path/'reference-receipt.json',receipt([['1.00'],[None],[None]]))
    write(tmp_path/'candidate-receipt.json',receipt([['1.0'],['0']]))
    export_differences(tmp_path)
    difference=read(tmp_path/'field-differences.json')[0]
    assert difference['reference_count']==3
    assert sum(v['count'] for v in difference['missing'])==2
    assert sum(v['count'] for v in difference['extra'])==1


def test_empty_unavailable_index_is_valid_and_does_not_claim_live():
    value=_index([],{},live=False)
    assert value.config['origin']=='unavailable'
    assert value.records==()


def test_complete_schema_and_bounded_samples_enter_model_evidence(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import report_agent.evaluation.catalog_batch as batch
    monkeypatch.setattr(batch,'load_private_cpt_case',lambda *a,**k:SimpleNamespace(
        source_sha256='source',datasets=[SimpleNamespace(kind='sql',dataset_id='d')]))
    monkeypatch.setattr(batch.EnterpriseEvidenceRetriever,'select_catalog_tables',lambda *a,**k:('schema:u9:table:dbo.Orders',))
    inventory=[{'TABLE_SCHEMA':'dbo','TABLE_NAME':'Orders','TABLE_TYPE':'BASE TABLE'}]
    columns=[{'COLUMN_NAME':name,'DATA_TYPE':'nvarchar','ORDINAL_POSITION':i} for i,name in enumerate(['ID','DocNo','Status','BusinessDate','Org']+['Field'+str(n) for n in range(15)],start=1)]
    calls=[]
    class Transport:
        def fetch(self,sql,limit):
            calls.append((sql,limit))
            if 'INFORMATION_SCHEMA.COLUMNS' in sql:return columns
            return [{'ID':'1','DocNo':'example'}]
    result=batch.prepare_case({'source_cpt':'unused','case_id':'c','source_sha256':'source','name':'Orders'}, {},inventory,Transport(),tmp_path)
    assert len(result.records)==21  # no truncation to sampled columns
    assert len(calls)==3
    assert calls[0][1]==5001
    assert calls[1][1]==1
    assert calls[1][0].split(' FROM ')[0].count(',')==19
    assert calls[2][1]==3
    assert calls[2][0].split(' FROM ')[0].count(',')==11
    observations=result.config['runtime_observations']['observations']
    assert len(observations)==1
    assert observations[0]['metrics']['sample_row_count']==1


def test_source_label_lookup_uses_only_captured_partner_and_freezes_receipt(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import report_agent.evaluation.catalog_batch as batch
    monkeypatch.setattr(batch,'load_private_cpt_case',lambda *a,**k:SimpleNamespace(
        source_sha256='source',datasets=[SimpleNamespace(kind='sql',dataset_id='d')]))
    names=['Sample_Organization','Sample_Organization_Trl']
    monkeypatch.setattr(batch.EnterpriseEvidenceRetriever,'select_catalog_tables',lambda *a,**k:tuple('schema:u9:table:dbo.'+n for n in names))
    inventory=[{'TABLE_SCHEMA':'dbo','TABLE_NAME':n,'TABLE_TYPE':'BASE TABLE'} for n in names]
    calls=[]
    class Transport:
        def fetch(self,sql,limit):
            calls.append(sql)
            if 'INFORMATION_SCHEMA.COLUMNS' in sql:
                fields=['ID','Name','SysMLFlag'] if '_Trl' in sql else ['ID','Code']
                return [{'COLUMN_NAME':n,'DATA_TYPE':'nvarchar','ORDINAL_POSITION':i} for i,n in enumerate(fields,start=1)]
            if ' JOIN ' in sql:return [{'OrganizationID':'10','OrganizationCode':'example','OrganizationName':'Source % Label'}]
            return []
    result=batch.prepare_case({'source_cpt':'unused','case_id':'c','source_sha256':'source','name':'Organization',
        'organization_label':'Source % Label'}, {},inventory,Transport(),tmp_path)
    lookup=[sql for sql in calls if ' JOIN ' in sql]
    assert len(lookup)==1
    assert "LIKE N'%Source [%] Label%'" in lookup[0]
    observations=result.config['runtime_observations']['observations']
    sample=[o for o in observations if 'source-label lookup' in o['scope']]
    assert len(sample)==1
    assert 'OrganizationCode' in sample[0]['metrics']['sample_rows_json']
    assert len(sample[0]['schema_refs'])==7


@pytest.mark.parametrize('case_label,expected',[(None,'Batch label'),('Case label','Case label')])
def test_batch_label_reaches_preparation_and_prompt(tmp_path,monkeypatch,case_label,expected):
    import report_agent.evaluation.catalog_batch as batch
    path,job=config(tmp_path);job['cases']=job['cases'][:1]
    job['source_organization_labels']={'c0':'Batch label'}
    if case_label:job['cases'][0]['organization_label']=case_label
    write(path,job);seen=[]
    class Connected:
        def preflight(self):return {'connected':True}
        def fetch(self,*args):return []
        def close(self):pass
    def prepare(case,*args):
        seen.append(case.get('organization_label'));return _index([],{},live=False)
    monkeypatch.setattr(batch,'prepare_case',prepare)
    def generate(path,live):
        payload=read(path)
        assert expected in Path(payload['requirements_file']).read_text(encoding='utf8')
        return {'state':'pending'}
    run_batch(path,phase='generate',transport_factory=lambda _:Connected(),generator=generate)
    assert seen==[expected]


@pytest.mark.parametrize('bad_ordinal',[None,True,1.0,0,'0','01',' 1','1.0','1e1','+1','2147483648'])
def test_invalid_column_ordinals_never_enter_live_schema(tmp_path,monkeypatch,bad_ordinal):
    result,calls=_prepare_ordinal_sample(tmp_path,monkeypatch,[bad_ordinal])
    assert result.config['origin']=='unavailable'
    assert result.records==()
    assert len(calls)==1  # no data sampling after rejected metadata
    assert read(tmp_path/'preparation.json')['failures'][0]['stage']=='columns'


def _prepare_ordinal_sample(tmp_path,monkeypatch,ordinals):
    from types import SimpleNamespace
    import report_agent.evaluation.catalog_batch as batch
    monkeypatch.setattr(batch,'load_private_cpt_case',lambda *a,**k:SimpleNamespace(
        source_sha256='source',datasets=[SimpleNamespace(kind='sql',dataset_id='d')]))
    monkeypatch.setattr(batch.EnterpriseEvidenceRetriever,'select_catalog_tables',lambda *a,**k:('schema:u9:table:dbo.Items',))
    calls=[]
    class Transport:
        def fetch(self,sql,limit):
            calls.append(sql)
            if 'INFORMATION_SCHEMA.COLUMNS' in sql:
                return [{'COLUMN_NAME':'Field'+str(i),'DATA_TYPE':'nvarchar','ORDINAL_POSITION':n}
                        for i,n in enumerate(ordinals)]
            return []
    result=batch.prepare_case({'source_cpt':'unused','case_id':'c','source_sha256':'source','name':'Items'},
        {},[{'TABLE_SCHEMA':'dbo','TABLE_NAME':'Items'}],Transport(),tmp_path)
    return result,calls


def test_string_column_ordinals_sort_numerically_before_bounded_sampling(tmp_path,monkeypatch):
    result,calls=_prepare_ordinal_sample(tmp_path,monkeypatch,['10','2','1','12','11','3','4','5','6','7','8','9','13'])
    assert len(result.records)==14  # full schema retained beyond the 12 sampled columns
    selected=calls[2].split(' FROM ')[0]
    assert selected.startswith('SELECT TOP (3) [Field2],[Field1],[Field5]')
    assert '[Field12]' not in selected
    schema=next(tmp_path.glob('schema-*.json'))
    assert all(type(row['ORDINAL_POSITION']) is int for row in read(schema)['rows'])


def test_duplicate_column_ordinals_are_rejected(tmp_path,monkeypatch):
    result,calls=_prepare_ordinal_sample(tmp_path,monkeypatch,['1',1])
    assert result.records==()
    assert len(calls)==1


@pytest.mark.parametrize('outcome,excluded',[('permission',True),('empty',False),('unknown',False),('local_gate',False)])
def test_sample_readiness_excludes_only_confirmed_execution_permission_denial(tmp_path,monkeypatch,outcome,excluded):
    from types import SimpleNamespace
    import report_agent.evaluation.catalog_batch as batch
    from report_agent.connectors.preview_protocol import PreviewExecutionError
    monkeypatch.setattr(batch,'load_private_cpt_case',lambda *a,**k:SimpleNamespace(
        source_sha256='source',datasets=[SimpleNamespace(kind='sql',dataset_id='d')]))
    ref='schema:u9:table:dbo.Items'
    monkeypatch.setattr(batch.EnterpriseEvidenceRetriever,'select_catalog_tables',lambda *a,**k:(ref,))
    if outcome=='local_gate':
        def reject(*a,**k):raise PreviewExecutionError('sql_permission_denied',code='local_test')
        monkeypatch.setattr(batch,'validate_evidenced_read_only_sql',reject)
    class Transport:
        def fetch(self,sql,limit):
            if 'INFORMATION_SCHEMA.COLUMNS' in sql:
                return [{'COLUMN_NAME':'ID','DATA_TYPE':'bigint','ORDINAL_POSITION':'1'}]
            if outcome=='permission':raise PreviewExecutionError('sql_permission_denied',code='11300001',message='EXECUTE permission denied on function')
            if outcome=='unknown':raise PreviewExecutionError('upstream_unclassified',code='11300001')
            return []
    result=batch.prepare_case({'source_cpt':'unused','case_id':'c','source_sha256':'source','name':'Items'},
        {},[{'TABLE_SCHEMA':'dbo','TABLE_NAME':'Items','TABLE_TYPE':'VIEW'}],Transport(),tmp_path)
    assert (ref not in {r.ref_id for r in result.records})==excluded
    readiness=read(tmp_path/'resource-readiness.json')['resources']
    assert readiness[0]['resource_ref']==ref
    if outcome=='local_gate':
        assert readiness[0]['query_sha256'] is None
        assert readiness[0]['collected_at'] is None
    else:assert len(readiness[0]['query_sha256'])==64 and readiness[0]['collected_at']
    assert readiness[0]['status']=={'permission':'permission_denied','empty':'column_chunk_coverage_succeeded','unknown':'unknown_execution_failure','local_gate':'not_probed'}[outcome]
    if excluded:
        assert read(tmp_path/'resource-readiness.json')['pending_investigation'][0]['resource_ref']==ref
        assert result.config['origin']=='unavailable'
    elif outcome=='empty':
        assert result.config['runtime_observations']['observations'][0]['metrics']['sample_row_count']==0


def test_denied_resource_filter_retains_other_full_schemas_and_unprobed_resources(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import report_agent.evaluation.catalog_batch as batch
    from report_agent.connectors.preview_protocol import PreviewExecutionError
    from report_agent.execution.shared_validation import validated_supporting_refs
    monkeypatch.setattr(batch,'load_private_cpt_case',lambda *a,**k:SimpleNamespace(
        source_sha256='source',datasets=[SimpleNamespace(kind='sql',dataset_id='d')]))
    refs=tuple('schema:u9:table:dbo.Items'+str(i) for i in range(7))
    monkeypatch.setattr(batch.EnterpriseEvidenceRetriever,'select_catalog_tables',lambda *a,**k:refs)
    class Transport:
        def fetch(self,sql,limit):
            if 'INFORMATION_SCHEMA.COLUMNS' in sql:return [{'COLUMN_NAME':'ID','DATA_TYPE':'bigint','ORDINAL_POSITION':1}]
            if '[Items0]' in sql:raise PreviewExecutionError('sql_permission_denied')
            return []
    result=batch.prepare_case({'source_cpt':'unused','case_id':'c','source_sha256':'source','name':'Items'},
        {},[{'TABLE_SCHEMA':'dbo','TABLE_NAME':'Items'+str(i)} for i in range(7)],Transport(),tmp_path)
    assert len(result.records)==12
    assert refs[0] not in {r.ref_id for r in result.records}
    assert refs[-1] in {r.ref_id for r in result.records}
    packet=result.config['runtime_observations']
    assert len(validated_supporting_refs(packet,{r.ref_id for r in result.records}))==6
    readiness=read(tmp_path/'resource-readiness.json')['resources']
    assert readiness[-1]['status']=='column_chunk_coverage_succeeded'
    assert len(list(tmp_path.glob('schema-*.json')))==7


def test_readiness_projects_thirteenth_field_and_refreezes_only_surviving_catalog(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import report_agent.evaluation.catalog_batch as batch
    from report_agent.connectors.preview_protocol import PreviewExecutionError
    monkeypatch.setattr(batch,'load_private_cpt_case',lambda *a,**k:SimpleNamespace(
        source_sha256='source',datasets=[SimpleNamespace(kind='sql',dataset_id='d')]))
    inventory=[{'TABLE_SCHEMA':'dbo','TABLE_NAME':n,'TABLE_TYPE':'VIEW'} for n in ['Denied','Good']]
    refs=tuple('schema:u9:table:dbo.'+t['TABLE_NAME'] for t in inventory)
    monkeypatch.setattr(batch.EnterpriseEvidenceRetriever,'select_catalog_tables',lambda *a,**k:refs)
    fields=[{'COLUMN_NAME':'F'+str(i),'DATA_TYPE':'nvarchar','ORDINAL_POSITION':i} for i in range(1,14)]
    calls=[]
    class Transport:
        def fetch(self,sql,limit):
            calls.append((sql,limit))
            if 'INFORMATION_SCHEMA.COLUMNS' in sql:return fields
            if '[Denied]' in sql and '[F13]' in sql:raise PreviewExecutionError('sql_permission_denied')
            if limit==1:return [{'F13':'DO_NOT_PERSIST_FULL_PROBE_VALUE'}]
            return []
    result=batch.prepare_case({'source_cpt':'unused','case_id':'c','source_sha256':'source','name':'report'},
        {},inventory,Transport(),tmp_path)
    full=[sql for sql,limit in calls if limit==1]
    assert len(full)==2 and all('[F13]' in sql and '*' not in sql for sql in full)
    assert refs[0] not in {r.ref_id for r in result.records}
    assert len([sql for sql,limit in calls if limit==3])==1
    original=batch._index(inventory,{'dbo.Denied':fields,'dbo.Good':fields})
    assert original.source_hashes['u9']!=result.source_hashes['u9']
    assert result.config['runtime_observations']['source_catalog_hash']==result.source_hashes['u9']
    assert all(r.source_hash==result.source_hashes['u9'] for r in result.records)
    assert 'DO_NOT_PERSIST_FULL_PROBE_VALUE' not in ''.join(p.read_text() for p in tmp_path.glob('*.json'))


def test_limited_sample_denial_does_not_override_full_projection_readiness(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import report_agent.evaluation.catalog_batch as batch
    from report_agent.connectors.preview_protocol import PreviewExecutionError
    monkeypatch.setattr(batch,'load_private_cpt_case',lambda *a,**k:SimpleNamespace(
        source_sha256='source',datasets=[SimpleNamespace(kind='sql',dataset_id='d')]))
    ref='schema:u9:table:dbo.Items'
    monkeypatch.setattr(batch.EnterpriseEvidenceRetriever,'select_catalog_tables',lambda *a,**k:(ref,))
    class Transport:
        def fetch(self,sql,limit):
            if 'INFORMATION_SCHEMA.COLUMNS' in sql:return [{'COLUMN_NAME':'ID','DATA_TYPE':'bigint','ORDINAL_POSITION':1}]
            if limit==1:return []
            raise PreviewExecutionError('sql_permission_denied')
    result=batch.prepare_case({'source_cpt':'unused','case_id':'c','source_sha256':'source','name':'Items'},
        {},[{'TABLE_SCHEMA':'dbo','TABLE_NAME':'Items'}],Transport(),tmp_path)
    assert ref in {r.ref_id for r in result.records}
    packet=read(tmp_path/'resource-readiness.json')
    assert packet['resources'][0]['status']=='column_chunk_coverage_succeeded'
    assert packet['pending_investigation']
    assert result.config['resource_readiness']['excluded_resource_refs']==[]


@pytest.mark.parametrize('outcome',['empty','denied_last','timeout_first','unknown_first'])
def test_wide_resource_readiness_uses_bounded_column_chunks(tmp_path,monkeypatch,outcome):
    from types import SimpleNamespace
    import report_agent.evaluation.catalog_batch as batch
    from report_agent.connectors.preview_protocol import PreviewExecutionError,EvidenceTransportUnavailable
    monkeypatch.setattr(batch,'load_private_cpt_case',lambda *a,**k:SimpleNamespace(
        source_sha256='source',datasets=[SimpleNamespace(kind='sql',dataset_id='d')]))
    ref='schema:u9:table:dbo.Wide'
    monkeypatch.setattr(batch.EnterpriseEvidenceRetriever,'select_catalog_tables',lambda *a,**k:(ref,))
    fields=[{'COLUMN_NAME':'F'+str(i),'DATA_TYPE':'nvarchar','ORDINAL_POSITION':i} for i in range(1,102)]
    calls=[]
    class Transport:
        def fetch(self,sql,limit):
            calls.append((sql,limit))
            if 'INFORMATION_SCHEMA.COLUMNS' in sql:return fields
            if limit==1:
                assert sql.split(' FROM ')[0].count(',')<80
                if outcome=='denied_last' and '[F101]' in sql:raise PreviewExecutionError('sql_permission_denied')
                if outcome=='timeout_first':raise EvidenceTransportUnavailable()
                if outcome=='unknown_first' and '[F1]' in sql:raise PreviewExecutionError('upstream_unclassified')
            return []
    result=batch.prepare_case({'source_cpt':'unused','case_id':'c','source_sha256':'source','name':'Wide'},
        {},[{'TABLE_SCHEMA':'dbo','TABLE_NAME':'Wide'}],Transport(),tmp_path)
    packet=read(tmp_path/'resource-readiness.json');state=packet['resources'][0]
    probes=[sql for sql,limit in calls if limit==1]
    assert len(probes)==(1 if outcome=='timeout_first' else 2)
    chunks=state['column_chunks']
    if outcome!='timeout_first':
        seen=[r for c in chunks for r in c['column_refs']]
        assert len(seen)==101 and len(set(seen))==101
        assert state['column_chunk_coverage']==1
    if outcome=='denied_last':
        assert result.records==() and state['status']=='permission_denied'
    elif outcome=='empty':
        assert len(result.records)==102 and state['status']=='column_chunk_coverage_succeeded'
        assert all(c['sample_row_count']==0 for c in chunks)
    else:
        assert state['status']=='unknown_execution_failure'
        assert len(result.records)==102
    if outcome=='timeout_first':assert len(calls)==2  # metadata and first chunk only
    assert calls[0][1]==5001  # unchanged structure budget
