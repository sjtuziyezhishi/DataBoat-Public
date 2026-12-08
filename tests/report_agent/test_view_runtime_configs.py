import hashlib,json
import pytest
from report_agent.evaluation import registered_broker as b


def fixture(tmp_path):
    path=tmp_path/'input.cpt'
    path.write_text('<WorkBook><TableDataMap><TableData name="ds"><Connection><DatabaseName>alias</DatabaseName></Connection><Query>SELECT 1 AS value</Query></TableData></TableDataMap></WorkBook>')
    views=[{'id':v,'reference_dataset':'ds','candidate_dataset':'ds','ordered':False} for v in ['one','two']]
    config={'reference_cpt_sha256':b.sha(path),'view_contracts':views,
            'resources':{v['id']:{'query_sha256':hashlib.sha256(b'SELECT 1 AS value').hexdigest()} for v in views},
            'runtime':{'base':'unused'},'view_runtime_configs':{'two':str(tmp_path/'two.json')}}
    return path,views,config


@pytest.mark.parametrize('role',['candidate','reference','reference_after'])
@pytest.mark.parametrize('view_index',[0,1])
def test_verified_view_selects_same_admin_runtime_for_every_role(tmp_path,monkeypatch,role,view_index):
    path,views,config=fixture(tmp_path);calls=[]
    def load(selected):
        calls.append(selected)
        raise RuntimeError('selected runtime boundary')
    monkeypatch.setattr(b,'runtime_config',load)
    with pytest.raises(RuntimeError,match='selected runtime boundary'):
        b.execute({'artifact_role':role,'views':[views[view_index]],'cpt':str(path),'cpt_sha256':b.sha(path)},config)
    assert calls==[config if view_index==0 else {'runtime_config':config['view_runtime_configs']['two']}]


@pytest.mark.parametrize('overrides',[{'unknown':'/tmp/runtime.json'},{'one':'relative.json'},{'one':{}},None])
def test_invalid_admin_runtime_mapping_fails_closed(tmp_path,overrides):
    _,_,config=fixture(tmp_path);config['view_runtime_configs']=overrides
    with pytest.raises(ValueError,match='absolute file paths'):b.view_runtime_config(config,'one')


def test_missing_override_file_does_not_fall_back(tmp_path):
    _,_,config=fixture(tmp_path)
    with pytest.raises(FileNotFoundError):b.view_runtime_config(config,'two')


def test_request_cannot_choose_runtime_or_change_candidate_mapping(tmp_path,monkeypatch):
    path,views,config=fixture(tmp_path)
    monkeypatch.setattr(b,'runtime_config',lambda _:pytest.fail('runtime loaded before fixed mapping verified'))
    request={'artifact_role':'candidate','views':[dict(views[1],candidate_dataset='other')],
             'runtime_config':'/untrusted/override.json','cpt':str(path),'cpt_sha256':b.sha(path)}
    with pytest.raises(ValueError,match='fixed view contract'):b.execute(request,config)
    config['view_contracts'][1]['candidate_dataset']=None;request['views']=[config['view_contracts'][1]]
    with pytest.raises(ValueError,match='Explicit role dataset mapping missing'):b.execute(request,config)


def test_request_runtime_path_is_ignored_for_fixed_view(tmp_path,monkeypatch):
    path,views,config=fixture(tmp_path);calls=[]
    def load(selected):
        calls.append(selected)
        raise RuntimeError('admin selection')
    monkeypatch.setattr(b,'runtime_config',load)
    request={'artifact_role':'candidate','views':[views[1]],'runtime_config':'/untrusted/runtime.json',
             'view_runtime_configs':{'two':'/untrusted/other.json'},'cpt':str(path),'cpt_sha256':b.sha(path)}
    with pytest.raises(RuntimeError,match='admin selection'):b.execute(request,config)
    assert calls==[{'runtime_config':config['view_runtime_configs']['two']}]
