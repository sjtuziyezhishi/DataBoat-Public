import json
import pytest


def test_private_profiles_resolve_stable_id_and_never_guess_duplicate_alias(tmp_path):
    from report_agent.connectors.profiles import load_profiles,resolve_profile
    auth=tmp_path/'auth.json';auth.write_text(json.dumps({'user':'sa','password':'synthetic'}));auth.chmod(0o600)
    source=tmp_path/'profiles.json';source.write_text(json.dumps({'application_guard_required':True,'profiles':[
        {'id':'one','alias':'duplicate','host':'127.0.0.1','port':24033,'database':'One','credential_file':str(auth),'identity_mode':'application_guard_only'},
        {'id':'two','alias':'duplicate','host':'127.0.0.1','port':24035,'database':'Two','credential_file':str(auth),'identity_mode':'application_guard_only'},
    ]}))
    profiles=load_profiles(source)
    assert resolve_profile(profiles,'one').database=='One'
    with pytest.raises(ValueError,match='ambiguous'):resolve_profile(profiles,'duplicate')
    config=resolve_profile(profiles,'one').connection_config()
    assert config.identity_mode=='application_guard_only' and config.user=='sa'
    assert 'synthetic' not in repr(config)


def test_public_bind_and_inline_secrets_are_rejected(tmp_path):
    from report_agent.connectors.profiles import load_profiles
    item={'id':'one','alias':'a','host':'0.0.0.0','port':1433,'database':'d','credential_file':'/private/a.json'}
    path=tmp_path/'profiles.json'
    for row in [item,{**item,'host':'127.0.0.1','password':'do-not-inline'}]:
        path.write_text(json.dumps({'application_guard_required':True,'profiles':[row]}))
        with pytest.raises(ValueError):load_profiles(path)
