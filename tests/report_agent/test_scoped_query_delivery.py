"""Nested SQL is addressed by structural paths, never by reused names."""
import hashlib
from pathlib import Path

import pytest

from report_agent.evaluation.catalog_batch import run_batch
from report_agent.evaluation.result_job import read, write, digest
from report_agent.ingestion.cpt import parse_cpt
from report_agent.ingestion.cpt_dependencies import audit_cpt_dependencies
from report_agent.ingestion.finereport_xml import parse_finereport_xml
from report_agent.migration.cpt_case import load_private_cpt_case
from report_agent.reporting.partial_delivery import deliver_partial_report
from report_agent.reporting.scoped_queries import (query_scopes, deliver_nested_pending,
                                                   validate_scoped_query_replacement)


RAW = b'''<WorkBook xmlVersion="20091127"><ReportParameterAttr><Parameter name="date"/></ReportParameterAttr>
<TableDataMap><TableData name="wrapper"><Settings><TableData name="same"><Connection class="Embedded"><Location>source-only</Location></Connection><Query>SELECT code FROM old_inner</Query></TableData></Settings></TableData></TableDataMap>
<Report name="PageA"><Cell columnName="code"><TableData name="same"><Query>SELECT amount FROM old_second</Query></TableData></Cell></Report>
<Report name="PageB"><Cell columnName="code"><TableData><Query>EXEC old_third</Query></TableData></Cell></Report></WorkBook>'''


def test_nested_scope_inventory_preserves_duplicate_and_anonymous_identity(tmp_path):
    source = tmp_path / 'source.cpt'; source.write_bytes(RAW)
    scopes = query_scopes(RAW)
    assert len(scopes) == 3
    assert len({r['scope_id'] for r in scopes}) == 3
    assert [r['owner_name'] for r in scopes] == ['same', 'same', None]
    assert all(not r['top_level'] for r in scopes)
    assert scopes[0]['owner_path'] != scopes[1]['owner_path']
    parsed = parse_cpt(source)
    assert parsed.datasets[0].name == 'wrapper'
    assert parsed.datasets[0].kind == 'non_sql'  # never inherits descendant SQL
    assert parsed.sql_query_count == 3


def test_nested_pending_has_no_executable_source_sql_and_preserves_scoped_template():
    candidate, rows = deliver_nested_pending(RAW, RAW, 2000)
    validate_scoped_query_replacement(RAW, candidate, [r['query_path'] for r in rows])
    scopes = query_scopes(candidate)
    assert all('WHERE 1 = 0' in r['source_sql'] for r in scopes)
    assert all('old_' not in r['source_sql'] for r in scopes)
    assert [r['output_fields'] for r in rows] == [['code'], ['amount'], []]
    assert [r['source_sql'] for r in rows] == [r['source_sql'] for r in query_scopes(RAW)]
    assert b'[code]A' in candidate
    assert rows[0]['source_sql_sha256'] == hashlib.sha256(b'SELECT code FROM old_inner').hexdigest()
    assert parse_finereport_xml(candidate).findtext('./ReportParameterAttr/Parameter') == ''
    assert all(r['source_sql_executable_in_candidate'] is False for r in rows)


def test_scope_rewriter_rejects_shifted_or_changed_source_paths():
    changed = RAW.replace(b'old_inner', b'other_source')
    with pytest.raises(ValueError):
        deliver_nested_pending(RAW, changed, 2000)
    candidate, rows = deliver_nested_pending(RAW, RAW, 2000)
    with pytest.raises(ValueError, match='outside explicit'):
        validate_scoped_query_replacement(RAW, candidate.replace(b'PageB', b'OtherPage'),
                                          [r['query_path'] for r in rows])
    with pytest.raises(ValueError, match='not a Query'):
        validate_scoped_query_replacement(RAW, RAW, [[1]])


def test_formal_delivery_archives_original_nested_queries_with_complete_pending(tmp_path):
    source = tmp_path / 'source.cpt'; source.write_bytes(RAW)
    case = load_private_cpt_case(source, report_id='nested'); output = tmp_path / 'delivery'; output.mkdir()
    result = deliver_partial_report(RAW, case.datasets, audit_cpt_dependencies(source), {}, {},
        {'max_rows': 2000, 'target_connection': 'U9'}, output, ())
    manifest = read(Path(result['delivery_file']).parent / 'delivery-status.json')
    audit = read(manifest['nested_source_queries_file'])
    assert manifest['pending_nested_query_count'] == 3
    assert len(manifest['pending_dataset_ids']) == 3
    assert manifest['all_business_data_implemented'] is False
    assert audit['source_sha256'] == hashlib.sha256(RAW).hexdigest()
    assert [r['source_sql'] for r in audit['queries']] == [r['source_sql'] for r in query_scopes(RAW)]
    assert all('old_' not in r['source_sql'] for r in query_scopes(Path(result['delivery_file']).read_bytes()))


class Offline:
    def preflight(self): raise OSError('offline')
    def close(self): pass


def test_catalog_outer_failure_delivers_nested_only_valid_original(tmp_path):
    source = tmp_path / 'source.cpt'; source.write_bytes(RAW)
    path = tmp_path / 'job.json'
    write(path, {'output': str(tmp_path / 'run'), 'transport_config': 'unused', 'runtime': {},
        'cases': [{'case_id': 'nested', 'name': 'Original', 'source_cpt': str(source),
                   'source_sha256': digest(source), 'evaluation_job': 'NEVER-OPEN'}]})
    def generator(path, live): raise ValueError('Nested generation not implemented')
    result = run_batch(path, phase='generate', transport_factory=lambda _: Offline(), generator=generator)
    record = result['cases'][0]
    assert record['generation']['report_delivered'] is True
    assert record['generation']['candidate_generated'] is False
    assert all('WHERE 1 = 0' in r['source_sql'] for r in query_scopes(Path(record['delivered_file']).read_bytes()))


def test_top_level_query_is_not_replaced_by_duplicate_named_nested_source(tmp_path):
    raw = b'''<WorkBook><TableDataMap><TableData name="same"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection><Query>SELECT code FROM old_top</Query></TableData></TableDataMap><Report name="Page"><TableData name="same"><Query>SELECT amount FROM old_local</Query></TableData></Report></WorkBook>'''
    source = tmp_path / 'source.cpt'; source.write_bytes(raw)
    case = load_private_cpt_case(source, report_id='nested'); output = tmp_path / 'delivery'; output.mkdir()
    result = deliver_partial_report(raw, case.datasets, audit_cpt_dependencies(source),
        {'dataset-001': {'state': 'generated', 'sql': 'SELECT TOP (2) code FROM dbo.Items'}}, {},
        {'max_rows': 2000, 'target_connection': 'U9'}, output,
        ('schema:u9:table:dbo.Items', 'schema:u9:column:dbo.Items.code'))
    scopes = query_scopes(Path(result['delivery_file']).read_bytes())
    assert scopes[0]['top_level'] is True
    assert 'dbo.Items' in scopes[0]['source_sql']
    assert 'WHERE 1 = 0' in scopes[1]['source_sql']
    manifest = read(Path(result['delivery_file']).parent / 'delivery-status.json')
    assert manifest['datasets'][0]['placeholder_query'] is False
    assert manifest['datasets'][1]['owner_name'] == 'same'


def test_partial_delivery_also_materializes_registered_namespace_bindings(tmp_path):
    raw=b'<WorkBook><TableDataMap><TableData name="ds"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection><Query>SELECT code FROM old</Query></TableData></TableDataMap></WorkBook>'
    source=tmp_path/'source.cpt';source.write_bytes(raw);case=load_private_cpt_case(source,report_id='r')
    out=tmp_path/'delivery';out.mkdir()
    binding={'alias':'Items','server':None,'resource':{'database':'physical','schema':'dbo','table':'RealItems',
        'columns':[{'name':'code','type':'varchar','ordinal_position':1}],'source_sha256':'a'*64,'provenance':'synthetic'}}
    result=deliver_partial_report(raw,case.datasets,audit_cpt_dependencies(source),
        {'dataset-001':{'state':'generated','sql':'SELECT TOP (2) code FROM dbo.Items','physical_namespace_bindings':[binding]}},
        {},{'max_rows':2000,'target_connection':'U9'},out,
        ('schema:u9:table:dbo.Items','schema:u9:column:dbo.Items.code'))
    assert '[physical].[dbo].[RealItems]' in query_scopes(Path(result['delivery_file']).read_bytes())[0]['source_sql']


def test_direct_generation_of_nested_only_report_delivers_pending_without_model(tmp_path, monkeypatch):
    from report_agent.evaluation.catalog_batch import _index
    from report_agent.migration.generation_job import generate_report
    source = tmp_path / 'source.cpt'; source.write_bytes(RAW)
    index = tmp_path / 'evidence.json'; _index([], {}, live=False).save(index)
    home = tmp_path / 'model-home'; home.mkdir()
    path = tmp_path / 'job.json'
    write(path, {'report_id': 'nested', 'source_cpt': str(source), 'source_sha256': digest(source),
        'evidence_index': str(index), 'output': str(tmp_path / 'run'), 'target_connection': 'U9',
        'codex_home': str(home), 'architecture': 'monolithic_c', 'preparation': 'planner_direct',
        'model': 'synthetic', 'reasoning': 'medium', 'max_rows': 2000, 'retrieval_budget': 40})
    def forbidden(*args, **kwargs): raise AssertionError('Nested pending delivery must not invoke model')
    monkeypatch.setattr('report_agent.agents.codex_exec.CodexExecClient.invoke', forbidden)
    result = generate_report(path, live=True)
    assert result['state'] == 'generation_blocked'
    assert result['report_delivered'] is True and result['candidate_generated'] is False
    assert result['generation_tokens'] == 0
    assert len(result['missing_dataset_ids']) == 3
    assert not (tmp_path / 'run' / 'candidate.cpt').exists()
    assert all('WHERE 1 = 0' in r['source_sql'] for r in query_scopes(Path(result['delivery_file']).read_bytes()))


def test_empty_direct_query_and_nested_query_are_both_pending(tmp_path):
    raw = b'<WorkBook><TableDataMap><TableData name="empty"><Query/></TableData></TableDataMap><Report><TableData name="local"><Query>EXEC old_local</Query></TableData></Report></WorkBook>'
    source = tmp_path / 'source.cpt'; source.write_bytes(raw)
    case = load_private_cpt_case(source, report_id='nested'); output = tmp_path / 'out'; output.mkdir()
    result = deliver_partial_report(raw, [], audit_cpt_dependencies(source), {}, {},
        {'max_rows': 2, 'target_connection': 'U9'}, output, ())
    scopes = query_scopes(Path(result['delivery_file']).read_bytes())
    assert len(scopes) == 2
    assert all('WHERE 1 = 0' in r['source_sql'] for r in scopes)
    manifest = read(Path(result['delivery_file']).parent / 'delivery-status.json')
    assert len(manifest['pending_dataset_ids']) == 2


def test_nested_query_body_xml_is_archived_and_replaced_once():
    raw = b'<WorkBook><Report name="Page"><TableData><Query mode="local">SELECT <Fragment>code</Fragment> FROM old_body<Query>EXEC old_inner</Query></Query></TableData></Report></WorkBook>'
    candidate, rows = deliver_nested_pending(raw, raw, 2)
    assert len(rows) == 1
    assert len(rows[0]['covered_query_paths']) == 2
    assert '<Fragment>code</Fragment>' in rows[0]['source_query_xml']
    assert 'old_inner' in rows[0]['source_query_xml']
    assert b'old_body' not in candidate and b'old_inner' not in candidate
    assert parse_finereport_xml(candidate).find('./Report/TableData/Query').get('mode') == 'local'
    validate_scoped_query_replacement(raw, candidate, [r['query_path'] for r in rows])


def test_nested_scope_rejects_owner_rename_despite_identical_query_text():
    with pytest.raises(ValueError, match='configuration|layout|parameters'):
        deliver_nested_pending(RAW, RAW.replace(b'name="same"', b'name="renamed"', 1), 2)


def test_top_level_query_body_xml_replaced_and_original_fully_archived(tmp_path):
    raw = b'<WorkBook><TableDataMap><TableData name="top"><Query mode="original">SELECT <Fragment>code</Fragment> FROM old_top<Query>EXEC old_inner</Query></Query></TableData></TableDataMap><Report name="Page"/></WorkBook>'
    source = tmp_path / 'source.cpt'; source.write_bytes(raw)
    case = load_private_cpt_case(source, report_id='nested'); output = tmp_path / 'out'; output.mkdir()
    result = deliver_partial_report(raw, case.datasets, audit_cpt_dependencies(source), {}, {},
        {'max_rows': 2, 'target_connection': 'U9'}, output, ())
    candidate = Path(result['delivery_file']).read_bytes()
    assert b'old_top' not in candidate and b'old_inner' not in candidate
    assert 'WHERE 1 = 0' in parse_finereport_xml(candidate).findtext('./TableDataMap/TableData/Query')
    manifest = read(Path(result['delivery_file']).parent / 'delivery-status.json')
    inventory = read(manifest['source_query_inventory_file'])['queries']
    assert len(inventory) == 2
    assert '<Fragment>code</Fragment>' in inventory[0]['source_query_xml']
    assert inventory[1]['source_sql'] == 'EXEC old_inner'


def test_query_body_mask_cannot_authorize_other_page_or_attribute_changes():
    from report_agent.reporting.template_contract import validate_template_preserved
    raw = b'<WorkBook><TableDataMap><TableData name="top"><Query mode="keep">SELECT <Fragment>code</Fragment></Query></TableData></TableDataMap><Report name="Page"/></WorkBook>'
    candidate = b'<WorkBook><TableDataMap><TableData name="top"><Query mode="keep">SELECT 1 AS code</Query></TableData></TableDataMap><Report name="Page"/></WorkBook>'
    validate_template_preserved(raw, candidate, query_body_paths=[(0, 0, 0)])
    with pytest.raises(ValueError):
        validate_template_preserved(raw, candidate.replace(b'Page', b'Changed'), query_body_paths=[(0, 0, 0)])
    with pytest.raises(ValueError):
        validate_template_preserved(raw, candidate.replace(b'keep', b'changed'), query_body_paths=[(0, 0, 0)])
    with pytest.raises(ValueError):
        validate_template_preserved(raw, candidate, query_body_paths=[(1,)])


def test_same_candidate_from_distinct_original_queries_keeps_both_source_archives(tmp_path):
    source = tmp_path / 'source.cpt'; output = tmp_path / 'out'; output.mkdir()
    versions = []
    for table in ['old_first', 'old_second']:
        raw = ('<WorkBook><TableDataMap><TableData name="top"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection><Query>SELECT code FROM '+table+'</Query></TableData></TableDataMap></WorkBook>').encode()
        source.write_bytes(raw); case = load_private_cpt_case(source, report_id='same')
        result = deliver_partial_report(raw, case.datasets, audit_cpt_dependencies(source), {}, {},
            {'max_rows': 2, 'target_connection': 'U9'}, output, ())
        manifest = read(Path(result['delivery_file']).parent / 'delivery-status.json')
        versions.append((Path(result['delivery_file']), Path(manifest['source_query_inventory_file'])))
    assert versions[0][0].read_bytes() == versions[1][0].read_bytes()
    assert versions[0][0] != versions[1][0]
    assert 'old_first' in read(versions[0][1])['queries'][0]['source_sql']
    assert 'old_second' in read(versions[1][1])['queries'][0]['source_sql']
