import hashlib,json
import pytest
from report_agent.knowledge.store import KnowledgeStore
from report_agent.knowledge.repository import capture_guidance,export_repository
from tests.report_agent.test_confirmed_knowledge import entry

def test_guidance_is_idempotent_and_not_approved(tmp_path):
 source=tmp_path/'guides.json';source.write_text(json.dumps([{'id':'g1','report_id':'case','instruction':'Keep actual signs','roles':['monolithic'],'source_refs':['legacy:1'],'status':'verified'}]))
 sha=hashlib.sha256(source.read_bytes()).hexdigest();store=KnowledgeStore(tmp_path/'semantic.sqlite')
 a=capture_guidance(store,source,report_id='case',source_sha256=sha,origin='legacy_source_guidance')
 assert capture_guidance(store,source,report_id='case',source_sha256=sha,origin='legacy_source_guidance')==a
 store=KnowledgeStore(store.path);v=export_repository(store,tmp_path/'snapshot')
 assert v['observation_count']==1 and v['approved_entry_count']==0
 doc=json.loads((tmp_path/'snapshot/repository.json').read_text())
 assert doc['observations'][0]['automatic_approval'] is False
 assert 'Keep actual signs' in (tmp_path/'snapshot/README.md').read_text(encoding='utf8')
 with pytest.raises(FileExistsError):export_repository(store,tmp_path/'snapshot')
 with pytest.raises(ValueError):capture_guidance(store,source,report_id='case',source_sha256='0'*64,origin='legacy_source_guidance')

def test_export_keeps_all_versions_and_hashes(tmp_path):
 store=KnowledgeStore(tmp_path/'semantic.sqlite');one=store.put(entry());store.put(entry(version=2,status='revoked'))
 result=export_repository(store,tmp_path/'export')
 assert result['entry_version_count']==2 and result['approved_entry_count']==0
 data=json.loads((tmp_path/'export/repository.json').read_text())
 assert data['entry_versions'][0]['sha256']==one['sha256']
 assert result['enterprise_database_accessed'] is False
