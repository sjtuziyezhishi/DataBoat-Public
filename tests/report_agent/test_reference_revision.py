import hashlib
import json

import pytest

from report_agent.evaluation.reference_revision import prepare_reference_revision


def _job(tmp_path):
    source = tmp_path / 'source.cpt'
    source.write_text('''<?xml version="1.0" encoding="UTF-8"?>
<WorkBook xmlVersion="20211223"><TableDataMap>
<TableData name="ds1" class="com.fr.data.impl.DBTableData">
<Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName><![CDATA[old]]></DatabaseName></Connection>
<Query><![CDATA[SELECT amount FROM old_table]]></Query></TableData>
</TableDataMap><Report name="original"/></WorkBook>''', encoding='utf-8')
    original = tmp_path / 'original-u9.cpt'
    original.write_bytes(source.read_bytes())
    sql = tmp_path / 'ds1.sql'
    sql.write_text('SELECT amount FROM target_table', encoding='utf-8')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    job = {'version_id': 'source-aligned-v1', 'expected_case_count': 1,
           'excluded_cases': [{'case_id': 'other', 'reason': 'reference unavailable'}],
           'cases': [{'case_id': 'example', 'source_cpt': 'source.cpt', 'source_sha256': digest,
                      'original_reference_cpt': 'original-u9.cpt', 'original_reference_sha256': digest,
                      'requirements': ['same amount meaning and scope'],
                      'scoring_contract': {'scope': 'template_used_business_fields_v1', 'fields': {'ds1': ['amount']}},
                      'datasets': [{'name': 'ds1', 'sql_file': 'ds1.sql', 'connection': 'target',
                                    'change_reason': 'same source requirement on target'}],
                      'unresolved': []}]}
    path = tmp_path / 'job.json'
    path.write_text(json.dumps(job), encoding='utf-8')
    return path, job


def test_build_is_immutable_draft_not_approved_gold(tmp_path):
    path, _ = _job(tmp_path)
    before = (tmp_path / 'original-u9.cpt').read_bytes()
    result = prepare_reference_revision(path, tmp_path / 'output')
    assert result['ready_for_scoring'] is False
    assert result['cases'][0]['status'] == 'assembled_not_validated'
    assert result['cases'][0]['inherits_company_approval'] is False
    assert result['database_executions'] == 0
    assert result['cases'][0]['scoring_contract']['fields'] == {'ds1': ['amount']}
    assert (tmp_path / 'original-u9.cpt').read_bytes() == before
    assert (tmp_path / 'output/example/reference-draft.cpt').is_file()
    replay = prepare_reference_revision(tmp_path / 'output/job.json', tmp_path / 'replay')
    assert replay['cases'][0]['draft_sha256'] == result['cases'][0]['draft_sha256']
    with pytest.raises(FileExistsError):
        prepare_reference_revision(path, tmp_path / 'output')


def test_freezes_static_dependency_inventory_without_approving_contract(tmp_path):
    path, job = _job(tmp_path)
    source = tmp_path / 'source.cpt'
    source.write_bytes(source.read_bytes().replace(b'<Report name="original"/>', b'''<Report name="original">
    <C c="0" r="0"><O t="DSColumn"><Attributes dsName="ds1" columnName="amount"/></O></C>
    </Report><StrategyConfig dsName="unused" enabled="false" activeInitiation="false"/>'''))
    job['cases'][0]['source_sha256'] = hashlib.sha256(source.read_bytes()).hexdigest()
    path.write_text(json.dumps(job), encoding='utf8')
    result = prepare_reference_revision(path, tmp_path / 'output')
    record = result['cases'][0]['template_dependency_inventory']
    raw = (tmp_path / 'output/example' / record['file']).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == record['sha256']
    inventory = json.loads(raw)
    assert inventory['fields'] == {'ds1': ['amount']}
    assert inventory['inactive_cache_datasets'] == ['unused']
    assert inventory['business_equivalence_verified'] is False
    assert result['ready_for_scoring'] is False


@pytest.mark.parametrize('change', ['hash', 'coverage', 'duplicate', 'excluded', 'ready'])
def test_reject_invalid_plan_without_publishing_output(tmp_path, change):
    path, job = _job(tmp_path)
    if change == 'hash': job['cases'][0]['source_sha256'] = '0' * 64
    if change == 'coverage': job['cases'][0]['datasets'] = []
    if change == 'duplicate':
        job['cases'] *= 2
        job['expected_case_count'] = 2
    if change == 'excluded': job['excluded_cases'][0]['case_id'] = 'example'
    if change == 'ready': job['ready_for_scoring'] = True
    path.write_text(json.dumps(job), encoding='utf-8')
    with pytest.raises(ValueError):
        prepare_reference_revision(path, tmp_path / 'output')
    assert not (tmp_path / 'output').exists()
