import hashlib,json
from pathlib import Path
import pytest
from report_agent.migration.source_contract_capture import capture_source_contracts


def job(tmp_path,sql='\nSELECT * FROM items WHERE code=\'${code}\''):
 raw=('<WorkBook><TableDataMap><TableData name="ds"><Connection><DatabaseName>legacy</DatabaseName></Connection><Query>'+sql+'</Query></TableData></TableDataMap></WorkBook>').encode()
 (tmp_path/'source.cpt').write_bytes(raw);(tmp_path/'profiles.json').write_text('{}')
 return {'source_cpt':'source.cpt','source_sha256':hashlib.sha256(raw).hexdigest(),'profiles_file':'profiles.json','datasets':{'ds':{'connection_name':'legacy','profile_id':'source','database':'legacydb','expected_endpoint':'192.0.2.1','expected_default_schema':'dbo'}}}


def namespace(spec):return {'database':'legacydb','endpoint':'192.0.2.1','default_schema':'dbo','profile_id':'source','connected':True}
def columns(spec,tables,max_rows):
 r={'complete':True,'database':'legacydb','schema':'dbo','tables':tables,'identity':namespace(spec),'rows':[{'TABLE_NAME':'items','COLUMN_NAME':n,'DATA_TYPE':'nvarchar','ORDINAL_POSITION':i} for i,n in enumerate(['code','label'],1)],'database_modified':False}
 r['capture_sha256']=hashlib.sha256(json.dumps(r,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest();return r


def test_exact_raw_query_and_normalized_hashes_are_separate(tmp_path):
 d=job(tmp_path);out=capture_source_contracts(d,tmp_path,namespace_probe=namespace,columns_probe=columns)
 c=out['contracts'][0];b=out['bindings'][0]
 assert c['columns']==['code','label'];assert c['source_sql_sha256']==b['original_xml_query_sha256']
 assert b['original_xml_query_sha256']!=b['normalized_ingestion_query_sha256']
 assert out['business_rows_read']==0 and out['business_equivalence_verified'] is False
 assert out['captures']['ds']['namespace_receipt']['default_schema']=='dbo'


@pytest.mark.parametrize('sql',['SELECT * FROM items i JOIN other o ON i.code=o.code','SELECT * FROM (SELECT * FROM items) x','SELECT * FROM db2.dbo.items','DELETE FROM items','EXEC p','SELECT * FROM items; SELECT 1','SELECT * FROM other.items'])
def test_unprovable_source_shape_rejected_before_any_probe(tmp_path,sql):
 d=job(tmp_path,sql);calls=[]
 with pytest.raises(ValueError):capture_source_contracts(d,tmp_path,namespace_probe=lambda _:calls.append(1),columns_probe=columns)
 assert calls==[]


@pytest.mark.parametrize('field,value',[('endpoint','192.0.2.2'),('database','other'),('default_schema','other'),('profile_id','other'),('connected',False)])
def test_source_namespace_mismatch_fails_closed(tmp_path,field,value):
 d=job(tmp_path);n=namespace(d);n[field]=value
 with pytest.raises(ValueError):capture_source_contracts(d,tmp_path,namespace_probe=lambda _:n,columns_probe=columns)


def test_source_connection_and_cpt_sha_are_pinned_before_probe(tmp_path):
 d=job(tmp_path);d['datasets']['ds']['connection_name']='other';calls=[]
 with pytest.raises(ValueError):capture_source_contracts(d,tmp_path,namespace_probe=lambda _:calls.append(1),columns_probe=columns)
 assert calls==[]
 d=job(tmp_path);d['source_sha256']='0'*64
 with pytest.raises(ValueError):capture_source_contracts(d,tmp_path,namespace_probe=lambda _:calls.append(1),columns_probe=columns)
 assert calls==[]


@pytest.mark.parametrize('mutate',[lambda r:r.update(complete=False),lambda r:r['identity'].update(endpoint='other'),lambda r:r['rows'].append(dict(r['rows'][0]))])
def test_incomplete_or_modified_column_capture_rejected(tmp_path,mutate):
 d=job(tmp_path)
 def bad(s,t,m):
  r=columns(s,t,m);mutate(r);return r
 with pytest.raises(ValueError):capture_source_contracts(d,tmp_path,namespace_probe=namespace,columns_probe=bad)


def test_namespace_bracket_change_rejects_contract_and_retains_attempts(tmp_path):
 d=job(tmp_path);n=0;events=[]
 def change(spec):
  nonlocal n
  n+=1;r=namespace(spec)
  if n==2:r['default_schema']='other'
  return r
 with pytest.raises(ValueError):capture_source_contracts(d,tmp_path,namespace_probe=change,columns_probe=columns,record_attempt=events.append)
 assert [e['stage'] for e in events]==['namespace_request','namespace_response','columns_request','columns_response','namespace_after_response']


def test_global_full_schema_budget_rejects_before_contract(tmp_path):
 d=job(tmp_path)
 def oversized(s,t,m):
  r=columns(s,t,m);r['rows']=[{'TABLE_NAME':'items','COLUMN_NAME':f'c{i}','DATA_TYPE':'int','ORDINAL_POSITION':i+1} for i in range(5001)]
  r['capture_sha256']=hashlib.sha256(json.dumps({k:v for k,v in r.items() if k!='capture_sha256'},sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest();return r
 with pytest.raises(ValueError):capture_source_contracts(d,tmp_path,namespace_probe=namespace,columns_probe=oversized)


def test_cli_retains_failure_type_without_connector_secret_message(tmp_path,monkeypatch,capsys):
 import importlib.util,sys
 p=Path(__file__).resolve().parents[2]/'scripts'/'capture_source_contracts.py'
 spec=importlib.util.spec_from_file_location('source_capture_cli',p);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
 d=job(tmp_path);jp=tmp_path/'job.json';jp.write_text(json.dumps(d));out=tmp_path/'new'
 def fail(*args,**kwargs):raise RuntimeError('password=synthetic-do-not-serialize')
 monkeypatch.setattr(module,'capture_source_contracts',fail);monkeypatch.setattr(sys,'argv',['capture','--job',str(jp),'--output',str(out)])
 assert module.main()==1
 assert 'synthetic-do-not-serialize' not in capsys.readouterr().out
 assert 'synthetic-do-not-serialize' not in (out/'failure.json').read_text()
 with pytest.raises(FileExistsError):module.main()


def test_leading_newline_connection_is_bound_exactly_not_normalized_away(tmp_path):
 d=job(tmp_path);p=tmp_path/'source.cpt';raw=p.read_bytes().replace(b'<DatabaseName>legacy',b'<DatabaseName>\nlegacy');p.write_bytes(raw);d['source_sha256']=hashlib.sha256(raw).hexdigest()
 with pytest.raises(ValueError):capture_source_contracts(d,tmp_path,namespace_probe=namespace,columns_probe=columns)
 d['datasets']['ds']['connection_name']='\nlegacy'
 result=capture_source_contracts(d,tmp_path,namespace_probe=namespace,columns_probe=columns)
 assert result['bindings'][0]['original_connection_name']=='\nlegacy'


def linked_job(tmp_path):
 d=job(tmp_path);d['kind']='linked_profile';d['datasets']['ds'].update(linked_server='ERP-SOURCE',local_database='demo_legacy')
 roster={'source':'user_supplied','read_only_required':True,'profiles':[{'id':'original-u8','connection_name':'legacy','environment':'u8','host':'192.0.2.1','port':1433,'database':'legacydb','company':'Synthetic'}]}
 p=tmp_path/'roster.json';p.write_text(json.dumps(roster));d['source_authority']={'file':'roster.json','sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'profile_id':'original-u8'};return d


def test_linked_target_is_not_confused_with_local_adm_database(tmp_path):
 d=linked_job(tmp_path)
 def linked(s,t,m):
  r=columns(s,t,m);r['identity']={'database':'demo_legacy','profile_id':'source','connected':True};r.update(server='ERP-SOURCE',route={'data_source':'192.0.2.1'})
  r['capture_sha256']=hashlib.sha256(json.dumps({k:v for k,v in r.items() if k!='capture_sha256'},sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest();return r
 result=capture_source_contracts(d,tmp_path,namespace_probe=namespace,columns_probe=linked)
 assert result['contracts'][0]['columns']==['code','label']
 assert result['captures']['ds']['identity']['database']=='demo_legacy'
 assert result['captures']['ds']['database']=='legacydb'
 assert result['captures']['ds']['server']=='ERP-SOURCE'
 assert result['source_authority']['metadata']['environment']=='u8'
 assert result['bindings'][0]['local_transport_database']=='demo_legacy'


def test_source_roster_mismatch_rejected_before_any_metadata_probe(tmp_path):
 d=linked_job(tmp_path);d['datasets']['ds']['database']='other';events=[]
 with pytest.raises(ValueError):capture_source_contracts(d,tmp_path,namespace_probe=lambda s:events.append(1),columns_probe=columns)
 assert events==[]


def test_profiles_file_mutation_during_probe_cannot_claim_unused_end_bytes(tmp_path):
 d=job(tmp_path)
 def mutate(s):
  (tmp_path/'profiles.json').write_text('{"unused":"changed after selection"}')
  return namespace(s)
 with pytest.raises(ValueError,match='metadata changed'):
  capture_source_contracts(d,tmp_path,namespace_probe=mutate,columns_probe=columns)


def test_actual_profile_loader_receives_pinned_snapshot_not_mutable_original(tmp_path,monkeypatch):
 import report_agent.migration.source_contract_capture as module
 d=job(tmp_path);seen=[]
 def loader(pinned,base):
  p=Path(pinned['profiles_file']);seen.append(p.read_bytes());assert p.resolve()!=(tmp_path/'profiles.json').resolve()
  (tmp_path/'profiles.json').write_text('{"new":"unused"}')
  assert p.read_bytes()==b'{}'
  return namespace,columns
 monkeypatch.setattr(module,'_native_probes',loader)
 with pytest.raises(ValueError,match='metadata changed'):module.capture_source_contracts(d,tmp_path)
 assert seen==[b'{}']


def test_legacy_authority_roster_mutation_during_probe_is_not_accepted(tmp_path):
 d=linked_job(tmp_path)
 def mutate(s):
  (tmp_path/'roster.json').write_text('{"unused":"modified"}');return namespace(s)
 def linked(s,t,m):
  r=columns(s,t,m);r['identity']={'database':'demo_legacy','profile_id':'source','connected':True};r.update(server='ERP-SOURCE',route={'data_source':'192.0.2.1'})
  r['capture_sha256']=hashlib.sha256(json.dumps({k:v for k,v in r.items() if k!='capture_sha256'},sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest();return r
 with pytest.raises(ValueError,match='metadata changed'):capture_source_contracts(d,tmp_path,namespace_probe=mutate,columns_probe=linked)


def test_original_cpt_mutation_during_metadata_capture_rejects_contract(tmp_path):
 d=job(tmp_path)
 def mutate(s):
  p=tmp_path/'source.cpt';p.write_bytes(p.read_bytes()+b'\n');return namespace(s)
 with pytest.raises(ValueError,match='metadata changed'):capture_source_contracts(d,tmp_path,namespace_probe=mutate,columns_probe=columns)


def test_pinned_snapshot_metadata_is_not_serialized_and_temporary_files_are_cleaned(tmp_path,monkeypatch):
 import report_agent.migration.source_contract_capture as module
 d=job(tmp_path);marker='SYNTHETIC-private-metadata-marker';(tmp_path/'profiles.json').write_text(json.dumps({'private_marker':marker}));paths=[]
 before=(tmp_path/'profiles.json').read_bytes()
 def loader(pinned,base):paths.append(Path(pinned['profiles_file']));assert paths[0].read_bytes()==before;return namespace,columns
 monkeypatch.setattr(module,'_native_probes',loader)
 result=module.capture_source_contracts(d,tmp_path)
 assert result['profiles_file_sha256']==hashlib.sha256(before).hexdigest()
 assert result['input_snapshots']['profiles_file']['loader_used_pinned_snapshot']
 assert marker not in json.dumps(result)
 assert all(not p.exists() for p in paths)


def test_unused_native_authority_is_rejected_instead_of_claiming_loader_use(tmp_path):
 d=linked_job(tmp_path);d['kind']='native_profile';d['datasets']['ds'].pop('linked_server');d['datasets']['ds'].pop('local_database');events=[]
 with pytest.raises(ValueError,match='only supported for linked'):
  capture_source_contracts(d,tmp_path,namespace_probe=lambda s:events.append(1),columns_probe=columns)
 assert events==[]
