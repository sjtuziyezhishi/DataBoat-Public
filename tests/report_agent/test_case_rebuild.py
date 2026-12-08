import hashlib
import json
from pathlib import Path
import pytest
from tests.report_agent.test_original_migration_manifest import SOURCE


def test_frozen_case_rebuild_is_repeatable_and_does_not_run_queries(tmp_path):
    from report_agent.reporting.case_rebuild import rebuild_case
    (tmp_path/'source.cpt').write_bytes(SOURCE)
    (tmp_path/'query.sql').write_text('SELECT TOP 1 x FROM dbo.Synthetic',encoding='utf8')
    data={'report_id':'synthetic','inputs':{n:hashlib.sha256((tmp_path/n).read_bytes()).hexdigest() for n in ['source.cpt','query.sql']},
          'migration':{'source_cpt':'source.cpt','source_sha256':hashlib.sha256(SOURCE).hexdigest(),
                       'datasets':[{'name':'a','sql_file':'query.sql','connection':'TARGET_READONLY'}]}}
    manifest=tmp_path/'case.json';manifest.write_text(json.dumps(data),encoding='utf8')
    first=rebuild_case(manifest,tmp_path/'first');second=rebuild_case(manifest,tmp_path/'second')
    assert first['candidate_sha256']==second['candidate_sha256']
    assert first['database_accessed'] is False and first['model_called'] is False
    assert (tmp_path/'first/inputs/query.sql').read_bytes()==(tmp_path/'query.sql').read_bytes()
    (tmp_path/'query.sql').write_bytes(b'SELECT TOP 1 x\r\nFROM dbo.Synthetic')
    data['inputs']['query.sql']=hashlib.sha256((tmp_path/'query.sql').read_bytes()).hexdigest()
    manifest.write_text(json.dumps(data),encoding='utf8')
    third=rebuild_case(manifest,tmp_path/'third')
    assert b'\r\n' not in (tmp_path/'third/candidate.cpt').read_bytes()
    with pytest.raises(ValueError):rebuild_case(manifest,tmp_path/'first')
    (tmp_path/'query.sql').write_text('changed',encoding='utf8')
    with pytest.raises(ValueError,match='fingerprint'):rebuild_case(manifest,tmp_path/'bad')
    assert not (tmp_path/'bad').exists()


def test_case_rebuild_rejects_external_input_and_wrong_expected_candidate(tmp_path):
    from report_agent.reporting.case_rebuild import rebuild_case
    outside=tmp_path/'outside.sql';outside.write_text('SELECT 1')
    root=tmp_path/'case';root.mkdir();manifest=root/'case.json'
    manifest.write_text(json.dumps({'report_id':'synthetic','inputs':{'../outside.sql':hashlib.sha256(outside.read_bytes()).hexdigest()}}))
    with pytest.raises(ValueError,match='path'):rebuild_case(manifest,tmp_path/'bad')


def test_export_and_rebuild_saved_candidate_without_conversation(tmp_path):
    from report_agent.reporting.case_rebuild import export_case, rebuild_case
    from report_agent.reporting.original_migration import build_original_migration
    source=tmp_path/'original.cpt';source.write_bytes(SOURCE)
    candidate=tmp_path/'accepted.cpt'
    candidate.write_bytes(build_original_migration(SOURCE,{'a':'SELECT TOP 1 x FROM dbo.Synthetic'},{'a':'TARGET_READONLY'}))
    manifest=export_case(source,candidate,'synthetic',tmp_path/'case')
    result=rebuild_case(manifest,tmp_path/'restored')
    assert (tmp_path/'restored/candidate.cpt').read_bytes()==candidate.read_bytes()
    assert result['human_approved'] is False


def test_followup_config_cannot_be_exported_as_a_first_review(tmp_path):
    from report_agent.reporting.case_rebuild import export_case
    from report_agent.reporting.original_migration import build_original_migration
    source=tmp_path/'source.cpt';source.write_bytes(SOURCE)
    target=tmp_path/'candidate.cpt';target.write_bytes(build_original_migration(SOURCE,{'a':'SELECT 1 AS x'},{'a':'TARGET_READONLY'}))
    config=tmp_path/'config.json';config.write_text(json.dumps({'feedback_implementation':[{'status':'applied'}]}))
    with pytest.raises(ValueError,match='follow-up'):
        export_case(source,target,'synthetic',tmp_path/'case',review_config=config)
    assert not (tmp_path/'case').exists()
