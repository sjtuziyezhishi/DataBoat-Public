"""Synthetic server configuration and native lifecycle; no real model or SQL."""
import json
from pathlib import Path
import sys

import pytest

from integrations.wenshu_bridge import BridgeClient, BridgeConfig
from tests.databoat.test_bridge import resolver
from tests.databoat.test_confirmed_definition_adoption import source_db, bundle, repository, context


def backend(tmp_path):
    package = tmp_path / 'src/wenshu/v2'
    package.mkdir(parents=True)
    for p in (package.parent, package):
        (p/'__init__.py').write_text('')
    (package/'semantics.py').write_text('''class SemanticLibrary:
 def documents(self): return [{'id':'native'}]
''')
    (package/'tools.py').write_text('''class Tools:
 def __init__(self, agent): self.agent=agent
 def metadata_result(self, result, kind, locator=None): return {**result, 'provenance': {'kind':kind}}
 def search_semantics(self, query): return {'topics':[{'id':'native','title':'native retained'}]}
 def read_topic(self, topic_id): return {'id':topic_id}
 def read_semantic_mapping(self, *args): return {'original':True}
''')
    (package/'agent.py').write_text('''from .tools import Tools
class Agent:
 def __init__(self, question, subject, execute=True, diagnostic=False, session_id=None, department_id=None):
  self.question=question; self.subject=subject; self.execute=execute; self.diagnostic=diagnostic
  self.session_id=session_id; self.department_id=department_id; self.tools=Tools(self)
 def invoke(self, name, *args): return getattr(self.tools,name)(*args)
 def run(self, background_followup):
  assert background_followup is False and self.execute is True and self.diagnostic is False
  data=self.invoke('search_semantics','Amount')
  return {'question':self.question,'subject':self.subject,'session_id':self.session_id,
          'department_id':self.department_id,'semantic_result':data,'executed':False}
def ask(**kwargs): raise AssertionError('Opt-in must use inherited Agent lifecycle')
''')
    return str(tmp_path/'src')


def test_native_opt_in_uses_fresh_repository_and_preserves_identity_and_session(tmp_path):
    db, row=source_db(tmp_path)
    saved=repository(db).adopt(bundle(row),apply=True)['entries'][0]
    src=backend(tmp_path)
    config=BridgeConfig(enabled=True,python_executable=sys.executable,backend_root=str(tmp_path),
        backend_src=src,business_definition_database=str(db),business_definition_context=context())
    identity,lookup=resolver(); grant=lookup.resolve(identity)
    result=BridgeClient(config=config).ask('  原问题  ',grant,session_id='same-session')
    assert (result['question'],result['subject'],result['session_id'],result['department_id']) == (
        '  原问题  ',grant.subject,'same-session',grant.department_id)
    topics=result['semantic_result']['topics']
    assert topics[0]['id']=='native'
    assert topics[1]['entry_sha256']==saved['sha256']
    assert 'Original reviewer' not in json.dumps(result)
    assert result['databoat_semantic_delivery']['events'][0]['model_input_observed'] is False
    assert not list(tmp_path.glob('databoat-native-*'))


@pytest.mark.parametrize('options',[
    {'business_definition_context':context()},
    {'business_definition_database':'relative.sqlite'},
    {'business_definition_database':'/missing.sqlite','business_definition_context':context()},
])
def test_native_definition_admin_config_requires_complete_existing_binding(options):
    with pytest.raises(ValueError): BridgeConfig(**options)


def test_native_timeout_cleans_the_private_export_even_when_worker_finally_cannot_run(tmp_path,monkeypatch):
    import tempfile
    from integrations.wenshu_bridge import BridgeError
    db,row=source_db(tmp_path);repository(db).adopt(bundle(row),apply=True)
    src=backend(tmp_path)
    agent=Path(src)/'wenshu/v2/agent.py'
    text=agent.read_text()
    text=text.replace("data=self.invoke('search_semantics','Amount')",
        "from pathlib import Path; import time\n  Path('entered-native-run').write_text('ready')\n  time.sleep(30)\n  data=self.invoke('search_semantics','Amount')")
    agent.write_text(text)
    monkeypatch.setattr(tempfile,'tempdir',str(tmp_path))
    monkeypatch.setenv('TMP',str(tmp_path));monkeypatch.setenv('TEMP',str(tmp_path))
    config=BridgeConfig(enabled=True,python_executable=sys.executable,backend_root=str(tmp_path),
        backend_src=src,business_definition_database=str(db),business_definition_context=context(),timeout_seconds=6)
    identity,lookup=resolver()
    with pytest.raises(BridgeError,match='timeout'):
        BridgeClient(config=config).ask('original',lookup.resolve(identity))
    assert (tmp_path/'entered-native-run').is_file(), 'Timeout must occur after definition export'
    assert not list(tmp_path.glob('databoat-native-*')), 'Private definition export leaked after worker kill'
