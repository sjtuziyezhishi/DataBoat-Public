"""Synthetic dataset admission only; fake runtime/factory, no external calls."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def selection(tmp_path, monkeypatch):
    from tests.report_agent.test_report_generation_job import GenerationJobTests, Bundle, Candidate, Review
    import report_agent.migration.generation_job as engine
    case = GenerationJobTests(); case.setUp()
    raw = b'''<WorkBook><ReportParameterAttr><Parameter name="date"/></ReportParameterAttr>
<TableDataMap><TableData name="detail" class="com.fr.data.impl.DBTableData">
<Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection>
<Query>SELECT TOP 10 code AS code FROM dbo.old_items</Query></TableData>
<TableData name="second" class="com.fr.data.impl.DBTableData">
<Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection>
<Query>SELECT TOP 10 code AS label FROM dbo.old_items</Query></TableData>
<TableData name="static" class="com.fr.data.impl.EmbeddedTableData"><Payload>keep-static</Payload></TableData></TableDataMap>
<Report name="Page"><Cell dsName="detail" columnName="code"/><Cell dsName="second" columnName="label"/></Report></WorkBook>'''
    (case.root/'source.cpt').write_bytes(raw)
    case.job['source_sha256'] = hashlib.sha256(raw).hexdigest(); case.write()
    factory_calls = []; runtimes = []
    class Client:
        def __init__(self, config): self.config = config; runtimes.append(config)
    class Factory:
        def __init__(self, client, context): self.context = context
        def build(self, architecture): return self
        def run(self, value):
            factory_calls.append(self.context.private_source['dataset_id'])
            name = 'code' if self.context.private_source['dataset_name'] == 'detail' else 'label'
            return SimpleNamespace(bundle=Bundle(Candidate('SELECT TOP 10 code AS '+name+' FROM dbo.new_items'),
                Review('needs_human')), total_tokens=12, usage_complete=True, usages=(), retries=0)
    monkeypatch.setattr(engine, 'CodexExecClient', Client)
    monkeypatch.setattr(engine, 'CodexVariantFactory', Factory)
    try:
        yield SimpleNamespace(case=case, root=case.root, job=case.root/'job.json',
            calls=factory_calls, runtimes=runtimes, source_bytes=raw)
    finally:
        case.tearDown()


def test_only_requested_dataset_generates_and_complete_pending_template_is_preserved(selection):
    from report_agent.migration.generation_job import generate_report
    from report_agent.ingestion.finereport_xml import parse_finereport_xml
    selection.case.job['generation_dataset_ids'] = ['dataset-002']; selection.case.write()
    result = generate_report(selection.job, live=True)
    assert selection.calls == ['dataset-002']
    assert result['generation_dataset_ids'] == ['dataset-002']
    assert result['not_requested_dataset_ids'] == ['dataset-001']
    items = json.loads((selection.root/'run/checkpoint.json').read_text(encoding='utf8'))['items']
    not_requested = items['dataset-001']
    assert not_requested['state'] == 'not_requested'
    assert not_requested['owner'] == 'framework_manager' and not_requested['requires_company_answer'] is False
    assert not_requested['generation_tokens'] == not_requested['preparation_tokens'] == not_requested['model_calls'] == 0
    assert not_requested['generation_usages'] == not_requested['preparation_usages'] == []
    assert not_requested['usage_complete'] is True
    assert items['dataset-002']['state'] == 'generated'
    assert result['report_delivered'] and result['delivery_state'] == 'partial_with_pending'
    assert result['candidate_generated'] is False and 'dataset-001' in result['pending_dataset_ids']
    delivered = parse_finereport_xml(Path(result['delivery_file']).read_bytes())
    query = delivered.findtext('./TableDataMap/TableData[@name="detail"]/Query')
    assert '[code]' in query and 'WHERE 1 = 0' in query and 'old_items' not in query
    assert delivered.find('./Report[@name="Page"]') is not None
    assert delivered.find('./ReportParameterAttr/Parameter[@name="date"]') is not None
    assert delivered.findtext('./TableDataMap/TableData[@name="static"]/Payload') == 'keep-static'
    assert [c.get('columnName') for c in delivered.findall('./Report/Cell')] == ['code', 'label']
    assert (selection.root/'source.cpt').read_bytes() == selection.source_bytes


def test_absent_selection_retains_all_dataset_generation(selection):
    from report_agent.migration.generation_job import generate_report
    result = generate_report(selection.job, live=True)
    assert selection.calls == ['dataset-001', 'dataset-002']
    assert result['report_delivered'] and result['candidate_generated']
    items = json.loads((selection.root/'run/checkpoint.json').read_text(encoding='utf8'))['items']
    assert all(row['state'] == 'generated' for row in items.values())
    assert 'not_requested_dataset_ids' not in result


@pytest.mark.parametrize('invalid', [[], ['dataset-002', 'dataset-002'], ['dataset-999'],
    ['dataset-003'], 'dataset-002', None, [1], [True]])
def test_invalid_selection_is_rejected_before_output_or_runtime(selection, invalid):
    from report_agent.migration.generation_job import generate_report
    selection.case.job['generation_dataset_ids'] = invalid; selection.case.write()
    with pytest.raises(ValueError, match='generation_dataset_ids|selection|dataset'):
        generate_report(selection.job, live=True)
    assert selection.calls == selection.runtimes == []
    assert not (selection.root/'run').exists()


def test_preflight_only_prepares_selected_dataset_without_calling_runtime(selection):
    from report_agent.migration.generation_job import generate_report
    selection.case.job['generation_dataset_ids'] = ['dataset-002']; selection.case.write()
    result = generate_report(selection.job)
    assert result['sql_dataset_count'] == 2
    assert set(result['evidence_preparation']) == {'dataset-002'}
    assert selection.calls == selection.runtimes == []
    assert not (selection.root/'run').exists()


def test_changed_selection_cannot_resume_before_runtime_or_replace_delivery(selection):
    from report_agent.migration.generation_job import generate_report
    selection.case.job['generation_dataset_ids'] = ['dataset-002']; selection.case.write()
    first = generate_report(selection.job, live=True)
    delivered = Path(first['delivery_file']); frozen = delivered.read_bytes()
    runtime_count = len(selection.runtimes)
    selection.case.job['generation_dataset_ids'] = ['dataset-001']; selection.case.write()
    with pytest.raises(ValueError, match='input|frozen|checkpoint'):
        generate_report(selection.job, live=True, resume=True)
    assert len(selection.runtimes) == runtime_count and selection.calls == ['dataset-002']
    assert delivered.read_bytes() == frozen


def test_completed_selection_resume_reuses_delivery_without_runtime_or_unselected_calls(selection):
    from report_agent.migration.generation_job import generate_report
    selection.case.job['generation_dataset_ids'] = ['dataset-002']; selection.case.write()
    first = generate_report(selection.job, live=True); count = len(selection.runtimes)
    repeated = generate_report(selection.job, live=True, resume=True)
    assert repeated['input_hash'] == first['input_hash']
    assert repeated['delivery_sha256'] == first['delivery_sha256']
    assert selection.calls == ['dataset-002'] and len(selection.runtimes) == count
