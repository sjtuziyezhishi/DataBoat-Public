"""Delivery notices distinguish retained SQL from actual zero-row placeholders."""
import json
from pathlib import Path

from report_agent.ingestion.cpt_dependencies import audit_cpt_dependencies
from report_agent.migration.cpt_case import load_private_cpt_case
from report_agent.reporting.partial_delivery import deliver_partial_report
from report_agent.reporting.scoped_queries import query_scopes


SQL = 'SELECT TOP (2) code AS code FROM dbo.Items'
REFS = ('schema:u9:table:dbo.Items', 'schema:u9:column:dbo.Items.code')


def deliver(tmp_path, kinds, *, nested=0, technical_tasks=()):
    tables = ''.join(
        '<TableData name="detail%d"><Connection class="com.fr.data.impl.NameDatabaseConnection">'
        '<DatabaseName>U8</DatabaseName></Connection><Query>SELECT code FROM old_items</Query></TableData>' % i
        for i in range(len(kinds)))
    local = ''.join('<TableData name="local%d"><Query>SELECT code FROM old_local</Query></TableData>' % i
                    for i in range(nested))
    raw = ('<WorkBook><TableDataMap>' + tables + '</TableDataMap><Report name="page">' +
           local + '</Report></WorkBook>').encode()
    source = tmp_path / 'source.cpt'
    source.write_bytes(raw)
    case = load_private_cpt_case(source, report_id='synthetic-notice')
    items = {}
    for number, kind in enumerate(kinds, 1):
        if kind == 'placeholder':
            continue
        item = {'state': 'generated', 'sql': SQL}
        if kind == 'evidence':
            item['evidence_feedback'] = {'attempts': [{}], 'revisions': [],
                'pending_gap_decision': {'conditions': [{'code': 'mapping_evidence_missing',
                                                        'business_approved': False}]}}
        elif kind == 'review':
            item = {'state': 'rejected', 'safe_rejected_sql': SQL}
        items['dataset-%03d' % number] = item
    output = tmp_path / 'out'
    output.mkdir()
    result = deliver_partial_report(raw, case.datasets, audit_cpt_dependencies(source), items, {},
        {'max_rows': 2, 'target_connection': 'TARGET_READONLY',
         'delivery_technical_tasks': list(technical_tasks)}, output, REFS)
    path = Path(result['delivery_file'])
    manifest = json.loads((path.parent / 'delivery-status.json').read_text(encoding='utf8'))
    assert manifest == json.loads((output / 'delivery-status.json').read_text(encoding='utf8'))
    assert manifest['human_approved'] is False
    assert manifest['finereport_render_verified'] is False
    assert all(row['business_approved'] is False for row in manifest['datasets'])
    return manifest, query_scopes(path.read_bytes())


def test_generated_sql_with_pending_evidence_is_not_described_as_zero_rows(tmp_path):
    manifest, queries = deliver(tmp_path, ['evidence'])
    notice = manifest['notice'].lower()
    assert '1 dataset' in notice and 'generated sql with pending evidence' in notice
    assert 'query execution and business evidence remain unverified' in notice
    assert 'zero' not in notice and 'placeholder' not in notice and 'unimplemented' not in notice
    assert queries[0]['source_sql'] == SQL
    assert manifest['datasets'][0]['state'] == 'generated_with_pending_evidence'
    assert manifest['datasets'][0]['placeholder_query'] is False
    assert manifest['pending_dataset_ids'] == ['dataset-001']
    assert manifest['delivery_state'] == 'partial_with_pending'
    assert manifest['all_business_data_implemented'] is False


def test_only_actual_placeholders_are_described_as_zero_rows(tmp_path):
    manifest, queries = deliver(tmp_path, ['placeholder', 'placeholder'])
    notice = manifest['notice'].lower()
    assert '2 datasets use zero-row placeholder queries' in notice
    assert 'generated sql' not in notice and 'output-contract review' not in notice
    assert all('WHERE 1 = 0' in row['source_sql'] for row in queries)
    assert all(row['placeholder_query'] is True for row in manifest['datasets'])
    assert manifest['all_business_data_implemented'] is False


def test_mixed_notice_counts_each_actual_delivery_category(tmp_path):
    manifest, queries = deliver(tmp_path, ['evidence', 'evidence', 'placeholder', 'review', 'generated'])
    notice = manifest['notice'].lower()
    assert '2 datasets have generated sql with pending evidence' in notice
    assert '1 dataset uses zero-row placeholder queries' in notice
    assert '1 dataset retains sql pending output-contract review' in notice
    assert '1 dataset has generated sql; query execution' in notice
    assert sum(row['placeholder_query'] for row in manifest['datasets']) == 1
    assert sum('WHERE 1 = 0' in row['source_sql'] for row in queries) == 1
    assert manifest['pending_dataset_ids'] == ['dataset-001', 'dataset-002', 'dataset-003', 'dataset-004']
    assert manifest['all_business_data_implemented'] is False


def test_retained_sql_pending_output_review_is_not_a_zero_row_placeholder(tmp_path):
    manifest, queries = deliver(tmp_path, ['review'])
    notice = manifest['notice'].lower()
    assert '1 dataset retains sql pending output-contract review' in notice
    assert 'query execution and business evidence remain unverified' in notice
    assert 'zero' not in notice and 'placeholder' not in notice
    assert queries[0]['source_sql'] == SQL
    assert manifest['datasets'][0]['state'] == 'model_candidate_pending_review'
    assert manifest['all_business_data_implemented'] is False


def test_generated_sql_keeps_existing_implementation_and_approval_state(tmp_path):
    manifest, queries = deliver(tmp_path, ['generated'])
    notice = manifest['notice'].lower()
    assert '1 dataset has generated sql; query execution and business evidence remain unverified' in notice
    assert 'zero' not in notice and 'pending evidence' not in notice
    assert queries[0]['source_sql'] == SQL
    assert manifest['datasets'][0]['state'] == 'generated_not_business_approved'
    assert manifest['pending_dataset_ids'] == []
    assert manifest['delivery_state'] == 'all_queries_generated'
    assert manifest['all_business_data_implemented'] is True


def test_nested_placeholders_are_counted_without_obscuring_generated_sql(tmp_path):
    manifest, queries = deliver(tmp_path, ['evidence'], nested=2)
    notice = manifest['notice'].lower()
    assert '2 datasets use zero-row placeholder queries' in notice
    assert '1 dataset has generated sql with pending evidence' in notice
    assert queries[0]['source_sql'] == SQL
    assert all('WHERE 1 = 0' in row['source_sql'] for row in queries[1:])
    assert manifest['pending_nested_query_count'] == 2
    assert len(manifest['pending_dataset_ids']) == 3


def test_static_template_notice_does_not_invent_pending_datasets(tmp_path):
    manifest, queries = deliver(tmp_path, [])
    notice = manifest['notice'].lower()
    assert 'static template preserved' in notice
    assert 'zero' not in notice and 'dataset' not in notice
    assert manifest['datasets'] == [] and queries == []
    assert manifest['delivery_state'] == 'static_template_preserved'
    assert manifest['all_business_data_implemented'] is False


def test_technical_task_notice_counts_tasks_without_inventing_datasets(tmp_path):
    tasks = [{'kind': 'synthetic_check', 'owner': 'framework_manager'}] * 2
    manifest, queries = deliver(tmp_path, [], technical_tasks=tasks)
    notice = manifest['notice'].lower()
    assert '2 technical tasks remain pending' in notice
    assert 'zero' not in notice and 'dataset' not in notice
    assert manifest['technical_tasks'] == tasks and queries == []
    assert manifest['delivery_state'] == 'partial_with_pending'
    assert manifest['all_business_data_implemented'] is False
