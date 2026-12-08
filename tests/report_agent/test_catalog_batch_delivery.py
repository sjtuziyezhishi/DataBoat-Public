"""Outer-stage recovery uses real synthetic CPTs and formal delivery assembly."""
from pathlib import Path

import pytest

from report_agent.evaluation.catalog_batch import run_batch, _index
from report_agent.evaluation.result_job import read, write, digest
from report_agent.ingestion.finereport_xml import parse_finereport_xml
from report_agent.reporting.template_contract import validate_template_preserved


def setup_job(tmp_path):
    source = tmp_path / 'source.cpt'
    source.write_text('''<WorkBook><ReportParameterAttr><Parameter name="company"/></ReportParameterAttr>
<TableDataMap><TableData name="detail" class="com.fr.data.impl.DBTableData">
<Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>OLD_U8</DatabaseName></Connection>
<Query>SELECT code FROM dbo.old_items WHERE company=${company}</Query></TableData></TableDataMap>
<Report name="Original page"><Cell dsName="detail" columnName="code"/></Report></WorkBook>''')
    job = {'output': str(tmp_path / 'run'), 'transport_config': 'unavailable.json',
           'runtime': {}, 'cases': [{'case_id': 'case', 'name': 'Source only', 'source_cpt': str(source),
                'source_sha256': digest(source), 'evaluation_job': 'NEVER-OPEN'}]}
    path = tmp_path / 'job.json'; write(path, job)
    return path, job, source


class Offline:
    def preflight(self): raise OSError('offline')
    def close(self): pass


@pytest.mark.parametrize('failure', ['exception', 'no_delivery', 'parameter_configuration'])
def test_outer_failures_deliver_preserved_template_and_clear_pending(tmp_path, failure):
    path, job, source = setup_job(tmp_path)
    if failure == 'parameter_configuration':
        job['runtime']['parameter_types'] = {'company': 'unknown'}; write(path, job)
    def generate(path, live):
        if failure == 'exception': raise RuntimeError('model unavailable')
        return {'state': 'blocked'}
    result = run_batch(path, phase='generate', transport_factory=lambda _: Offline(), generator=generate)
    row = result['cases'][0]
    delivered = Path(row['delivered_file'])
    validate_template_preserved(source.read_bytes(), delivered.read_bytes())
    query = parse_finereport_xml(delivered.read_bytes()).findtext('./TableDataMap/TableData/Query')
    assert 'old_items' not in query and 'WHERE 1 = 0' in query
    assert '[code]' in query
    pending = read(delivered.parent / 'pending-review.json')['datasets']
    assert pending[0]['owner'] == 'framework_manager'
    assert pending[0]['requires_company_answer'] is False
    assert pending[0]['business_approved'] is False
    assert row['generation']['report_delivered'] is True
    assert row['generation']['candidate_generated'] is False


@pytest.mark.parametrize('bad', ['fingerprint', 'corrupt', 'duplicate', 'contract_fingerprint'])
def test_invalid_or_conflicting_inputs_never_get_fallback_delivery(tmp_path, bad):
    path, job, source = setup_job(tmp_path)
    if bad == 'fingerprint': job['cases'][0]['source_sha256'] = '0' * 64
    if bad == 'corrupt': source.write_text('<WorkBook>')
    if bad == 'duplicate':
        text = source.read_text(); node = text[text.index('<TableData name='):text.index('</TableData>')+12]
        source.write_text(text.replace('</TableDataMap>', node + '</TableDataMap>'))
    if bad in {'corrupt', 'duplicate'}: job['cases'][0]['source_sha256'] = digest(source)
    if bad == 'contract_fingerprint':
        write(tmp_path / 'contracts.json', [{'dataset_name': 'detail', 'columns': ['code'],
            'verified': True, 'source_cpt_sha256': '0' * 64, 'source_sql_sha256': '0' * 64}])
        job['cases'][0]['source_contracts_file'] = 'contracts.json'
    write(path, job)
    def generate(path, live): raise RuntimeError('generation failed')
    result = run_batch(path, phase='generate', transport_factory=lambda _: Offline(), generator=generate)
    row = result['cases'][0]
    assert row.get('report_delivered') is False
    assert 'delivered_file' not in row
    assert not list(Path(job['output']).rglob('delivery.cpt'))


def test_outer_failure_preserves_source_bound_generated_checkpoint_queries(tmp_path):
    path, job, source = setup_job(tmp_path)
    def generate(path, live):
        config = read(path); output = Path(config['output']); output.mkdir()
        index = _index([{'TABLE_SCHEMA': 'dbo', 'TABLE_NAME': 'Items'}],
                       {'dbo.Items': [{'COLUMN_NAME': 'code', 'DATA_TYPE': 'bigint'}]})
        index.save(Path(config['evidence_index']))
        write(output / 'checkpoint.json', {'controls': {'job': config,
              'source_sha256': digest(source), 'index_hash': index.index_hash},
              'items': {'dataset-001': {'state': 'generated', 'sql': 'SELECT TOP (3) code FROM dbo.Items',
                                        'generation_tokens': 17}}})
        raise RuntimeError('final assembly interrupted')
    result = run_batch(path, phase='generate', transport_factory=lambda _: Offline(), generator=generate)
    row = result['cases'][0]
    raw = Path(row['delivered_file']).read_bytes()
    query = parse_finereport_xml(raw).findtext('./TableDataMap/TableData/Query')
    assert 'code FROM dbo.Items' in query and 'WHERE 1 = 0' not in query
    assert row['generation']['generation_tokens'] == 17
    assert read(Path(row['delivered_file']).parent / 'delivery-status.json')['datasets'][0]['placeholder_query'] is False


def test_unbound_checkpoint_is_rejected_instead_of_losing_implemented_work(tmp_path):
    path, job, source = setup_job(tmp_path)
    def generate(path, live):
        config = read(path); output = Path(config['output']); output.mkdir()
        write(output / 'checkpoint.json', {'controls': {'source_sha256': 'wrong'},
                                          'items': {'dataset-001': {'state': 'generated', 'sql': 'DELETE FROM dbo.x'}}})
        raise RuntimeError('interrupted')
    result = run_batch(path, phase='generate', transport_factory=lambda _: Offline(), generator=generate)
    assert result['cases'][0]['report_delivered'] is False
    assert not list(Path(job['output']).rglob('delivery.cpt'))


@pytest.mark.parametrize('contract', ['missing', 'partial', 'unverified'])
def test_unknown_source_contract_does_not_block_valid_original_delivery(tmp_path, contract):
    path, job, source = setup_job(tmp_path)
    job['cases'][0]['source_contracts_file'] = 'contracts.json'
    if contract != 'missing':
        write(tmp_path / 'contracts.json', [] if contract == 'partial' else [
            {'dataset_name': 'detail', 'columns': ['code'], 'verified': False}])
    write(path, job)
    def generate(path, live): raise ValueError('source contract unavailable')
    result = run_batch(path, phase='generate', transport_factory=lambda _: Offline(), generator=generate)
    row = result['cases'][0]
    assert Path(row['delivered_file']).exists()
    assert row['generation']['source_contract_status'] == 'unavailable_or_incomplete'
    assert row['generation']['candidate_generated'] is False


def test_static_workbook_without_sql_is_delivered_unchanged(tmp_path):
    path, job, source = setup_job(tmp_path)
    source.write_text('<WorkBook><Report name="Static"><Text>Original text</Text></Report></WorkBook>')
    job['cases'][0]['source_sha256'] = digest(source); write(path, job)
    def generate(path, live): raise ValueError('No SQL datasets')
    result = run_batch(path, phase='generate', transport_factory=lambda _: Offline(), generator=generate)
    row = result['cases'][0]
    assert Path(row['delivered_file']).read_bytes() == source.read_bytes()
    assert row['generation']['candidate_generated'] is False


@pytest.mark.parametrize('connection', ['', '<Connection class="com.fr.data.impl.OtherConnection"><Location>private-source</Location></Connection>'])
def test_unsupported_source_connection_delivers_pending_safe_interface(tmp_path, connection):
    path, job, source = setup_job(tmp_path)
    raw = source.read_text()
    start = raw.index('<Connection '); end = raw.index('</Connection>') + len('</Connection>')
    source.write_text(raw[:start] + connection + raw[end:])
    job['cases'][0]['source_sha256'] = digest(source); write(path, job)
    def generate(path, live): raise ValueError('Unsupported connection shape')
    result = run_batch(path, phase='generate', transport_factory=lambda _: Offline(), generator=generate)
    row = result['cases'][0]; delivered = Path(row['delivered_file'])
    validate_template_preserved(source.read_bytes(), delivered.read_bytes())
    query = parse_finereport_xml(delivered.read_bytes()).findtext('./TableDataMap/TableData/Query')
    assert 'old_items' not in query and 'WHERE 1 = 0' in query
    manifest = read(delivered.parent / 'delivery-status.json')
    assert manifest['pending_connection_names'] == ['detail']
    assert manifest['datasets'][0]['reason'] == 'connection_migration_unverified'


def test_overbudget_contract_evidence_is_unknown_not_lost_delivery(tmp_path, monkeypatch):
    import report_agent.migration.generation_job as generation
    path, job, source = setup_job(tmp_path)
    job['cases'][0]['source_contracts_file'] = 'contracts.json'; write(path, job)
    original_read = generation._metadata_snapshot
    def bounded_read(path, *args, **kwargs):
        if Path(path).name == 'contracts.json': raise ValueError('Benchmark artifact exceeds byte budget')
        return original_read(path, *args, **kwargs)
    monkeypatch.setattr(generation, '_metadata_snapshot', bounded_read)
    def generate(path, live): raise ValueError('Contract too large')
    result = run_batch(path, phase='generate', transport_factory=lambda _: Offline(), generator=generate)
    assert Path(result['cases'][0]['delivered_file']).exists()


def test_pending_connection_retains_implemented_sql_in_immutable_revision(tmp_path):
    from report_agent.ingestion.cpt_dependencies import audit_cpt_dependencies
    from report_agent.migration.cpt_case import load_private_cpt_case
    from report_agent.reporting.partial_delivery import deliver_partial_report
    path, job, source = setup_job(tmp_path)
    source.write_text(source.read_text().replace('com.fr.data.impl.NameDatabaseConnection', 'com.fr.data.impl.EmbeddedConnection'))
    case = load_private_cpt_case(source, report_id='case'); audit = audit_cpt_dependencies(source)
    output = tmp_path / 'delivery'; output.mkdir()
    first = None
    for sql in ['SELECT TOP (2) code FROM dbo.Items', 'SELECT TOP (1) code FROM dbo.Items']:
        result = deliver_partial_report(source.read_bytes(), case.datasets, audit,
            {'dataset-001': {'state': 'generated', 'sql': sql}}, {},
            {'max_rows': 2, 'target_connection': 'TARGET_READONLY'}, output,
            ('schema:u9:table:dbo.Items', 'schema:u9:column:dbo.Items.code'))
        manifest = read(Path(result['delivery_file']).parent / 'delivery-status.json')
        retained = Path(manifest['retained_candidate_queries_file'])
        assert read(retained)['dataset-001']['sql'] == sql
        assert read(retained)['dataset-001']['read_only_compilation_verified'] is True
        assert read(retained)['dataset-001']['execution_verified'] is False
        if first is None: first = retained
    assert first != retained
    assert read(first)['dataset-001']['sql'] == 'SELECT TOP (2) code FROM dbo.Items'


@pytest.mark.parametrize('sql', ['SELECT dbo.unknown_function() AS code WHERE 1=0',
    'SELECT CAST(NULL AS nvarchar(max)) AS code WHERE 1=0; DROP TABLE dbo.Items',
    'SELECT TOP (1) CAST(NULL AS nvarchar(max)) AS code WHERE 1=0 ORDER BY dbo.unknown_function()'])
def test_pending_connection_builder_cannot_bypass_sql_safety(tmp_path, sql):
    from report_agent.reporting.original_migration import build_original_migration
    _, _, source = setup_job(tmp_path)
    with pytest.raises(ValueError, match='table-free zero-row'):
        build_original_migration(source.read_bytes(), {'detail': sql}, {'detail': 'ignored'},
                                 pending_connection_names={'detail'})


def test_pending_connection_preserves_modern_cdata_codec(tmp_path):
    path, job, source = setup_job(tmp_path)
    source.write_text(source.read_text().replace('<WorkBook>', '<WorkBook xmlVersion="20091127">').replace(
        'com.fr.data.impl.NameDatabaseConnection', 'com.fr.data.impl.EmbeddedConnection'))
    job['cases'][0]['source_sha256'] = digest(source); write(path, job)
    def generate(path, live): raise ValueError('Pending connection')
    result = run_batch(path, phase='generate', transport_factory=lambda _: Offline(), generator=generate)
    raw = Path(result['cases'][0]['delivered_file']).read_bytes()
    assert b'[code]A' in raw
    assert '[code]' in parse_finereport_xml(raw).findtext('./TableDataMap/TableData/Query')
    validate_template_preserved(source.read_bytes(), raw)


def test_retained_unvalidated_candidate_is_never_called_implemented(tmp_path):
    from report_agent.ingestion.cpt_dependencies import audit_cpt_dependencies
    from report_agent.migration.cpt_case import load_private_cpt_case
    from report_agent.reporting.partial_delivery import deliver_partial_report
    _, _, source = setup_job(tmp_path)
    source.write_text(source.read_text().replace('com.fr.data.impl.NameDatabaseConnection', 'com.fr.data.impl.EmbeddedConnection'))
    case = load_private_cpt_case(source, report_id='case'); output = tmp_path / 'delivery'; output.mkdir()
    result = deliver_partial_report(source.read_bytes(), case.datasets, audit_cpt_dependencies(source),
        {'dataset-001': {'state': 'generated', 'sql': 'DELETE FROM dbo.Items'}}, {},
        {'max_rows': 2, 'target_connection': 'TARGET_READONLY'}, output, ())
    manifest = read(Path(result['delivery_file']).parent / 'delivery-status.json')
    retained = read(manifest['retained_candidate_queries_file'])['dataset-001']
    assert retained['read_only_compilation_verified'] is False
    assert retained['scope'] == 'raw_unverified_candidate'
    assert retained['execution_verified'] is False
    assert b'DELETE' not in Path(result['delivery_file']).read_bytes()


@pytest.mark.parametrize('failure,expected', [('model', 'generation_entrypoint'),
    ('parameter', 'parameter_contract'), ('delivery', 'delivery_verification')])
def test_outer_recovery_records_safe_failure_stage_and_unresolved_reference_task(tmp_path, failure, expected):
    path, job, source = setup_job(tmp_path)
    source.write_text(source.read_text().replace('</Report>', '<Cell dsName="unresolved_local" columnName="missing_field"/></Report>'))
    job['cases'][0]['source_sha256'] = digest(source)
    if failure == 'parameter': job['runtime']['parameter_types'] = {'company': 'unsupported'}
    write(path, job)
    def generate(path, live):
        if failure == 'model': raise RuntimeError('SECRET connection details must not become a review task')
        return {'state': 'blocked'}
    result = run_batch(path, phase='generate', transport_factory=lambda _: Offline(), generator=generate)
    row = result['cases'][0]; manifest = read(Path(row['delivered_file']).parent / 'delivery-status.json')
    pending = read(Path(row['delivered_file']).parent / 'pending-review.json')
    assert row['generation']['outer_failure']['stage'] == expected
    assert manifest['unresolved_reference_names'] == pending['unresolved_reference_names'] == ['unresolved_local']
    tasks = pending['technical_tasks']
    assert any(task['kind'] == 'outer_generation_failure' and task['stage'] == expected for task in tasks)
    assert any(task['kind'] == 'unresolved_template_reference' and task['name'] == 'unresolved_local' for task in tasks)
    assert all(task['owner'] == 'framework_manager' and task['requires_company_answer'] is False for task in tasks)
    assert 'SECRET' not in str(pending) and 'SECRET' not in str(row['generation'])
