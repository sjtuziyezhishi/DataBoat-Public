"""Pending interfaces use static source closure without claiming implementation."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlglot
from sqlglot import exp

from report_agent.execution.report_query_scope import REPORT_SCOPE_MODE
from report_agent.ingestion.cpt_dependencies import audit_cpt_dependencies
from report_agent.ingestion.finereport_xml import parse_finereport_xml
from report_agent.migration.cpt_case import load_private_cpt_case
from report_agent.reporting.partial_delivery import _pending_columns, deliver_partial_report
from report_agent.reporting.scoped_queries import query_scopes


SOURCE_QUERIES = (
    'SELECT src.* FROM (SELECT code AS Code, amount AS UnboundAmount '
    'FROM dbo.old_items) AS src',
    'WITH src AS (SELECT code AS Code, amount AS UnboundAmount FROM dbo.old_items) '
    'SELECT src.* FROM src',
    'WITH src(Code, UnboundAmount) AS (SELECT code, amount FROM dbo.old_items) '
    'SELECT src.* FROM src',
)
CANDIDATE = 'SELECT i.code AS Code FROM dbo.new_items AS i WHERE i.amount > 0 ORDER BY i.code'
REFS = ('schema:u9:table:dbo.new_items', 'schema:u9:column:dbo.new_items.code',
        'schema:u9:column:dbo.new_items.amount')


@pytest.fixture(autouse=True)
def no_model_or_database_execution(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Synthetic delivery tests must not call models or databases')
    monkeypatch.setattr('report_agent.agents.codex_exec.CodexExecClient.invoke', forbidden)
    monkeypatch.setattr('core.execution.execute_query', forbidden)


def deliver(tmp_path, source_sql, *, retained=True, template_binding=True, contract=None):
    binding = '<Cell dsName="detail" columnName="Code"/>' if template_binding else ''
    raw = ('<WorkBook><ParameterMap><Parameter><Attributes name="OriginalParameter"/>'
           '</Parameter></ParameterMap><TableDataMap><TableData name="detail">'
           '<Connection class="com.fr.data.impl.NameDatabaseConnection">'
           '<DatabaseName>DEMO_U8</DatabaseName></Connection><Query><![CDATA[' + source_sql +
           ']]></Query></TableData></TableDataMap><Report name="Main">' + binding +
           '</Report><Report name="Footer"><Cell value="Keep this page"/></Report></WorkBook>').encode()
    source = tmp_path/'source.cpt'
    source.write_bytes(raw)
    case = load_private_cpt_case(source, report_id='SYSTEM_TEST_SYNTHETIC')
    audit = audit_cpt_dependencies(source)
    items = {'dataset-001': {'state': 'failed', 'safe_rejected_sql': CANDIDATE,
                            'error_type': 'GenerationEvidenceGap'}} if retained else {}
    original_items = deepcopy(items)
    output = tmp_path/'delivery'
    output.mkdir()
    result = deliver_partial_report(raw, case.datasets, audit, items,
        {'detail': contract} if contract is not None else {},
        {'max_rows': 20, 'target_connection': 'DEMO_U9', 'query_scope_mode': REPORT_SCOPE_MODE},
        output, REFS)
    delivered = Path(result['delivery_file'])
    manifest = json.loads((delivered.parent/'delivery-status.json').read_text(encoding='utf-8'))
    assert items == original_items
    assert source.read_bytes() == raw
    root = parse_finereport_xml(delivered.read_bytes())
    assert [report.get('name') for report in root.findall('./Report')] == ['Main', 'Footer']
    assert root.find('./ParameterMap/Parameter/Attributes').get('name') == 'OriginalParameter'
    assert result['report_delivered'] and result['delivery_state'] == 'partial_with_pending'
    assert result['all_business_data_implemented'] is False
    assert manifest['human_approved'] is manifest['finereport_render_verified'] is False
    assert all(row['business_approved'] is False for row in manifest['datasets'])
    return manifest['datasets'][0], query_scopes(delivered.read_bytes())[0]['source_sql']


@pytest.mark.parametrize('source_sql', SOURCE_QUERIES, ids=['subquery-star', 'cte-star', 'cte-column-aliases'])
def test_retained_candidate_adds_source_only_outputs_without_changing_rows(tmp_path, source_sql):
    state, sql = deliver(tmp_path, source_sql)
    assert state['state'] == 'model_candidate_pending_review'
    assert state['placeholder_query'] is False
    assert state['pending_output_fields'] == ['UnboundAmount']
    assert state['requires_company_answer'] is False
    actual = sqlglot.parse_one(sql, read='tsql')
    original = sqlglot.parse_one(CANDIDATE, read='tsql')
    assert [value.alias_or_name for value in actual.expressions] == ['Code', 'UnboundAmount']
    assert actual.expressions[0].this == original.expressions[0].this
    pending = actual.expressions[1].this
    assert isinstance(pending, exp.Cast) and isinstance(pending.this, exp.Null)
    for key in ('from_', 'joins', 'where', 'group', 'having', 'order', 'distinct', 'limit'):
        assert actual.args.get(key) == original.args.get(key)
    assert 'WHERE 1 = 0' not in sql and 'old_items' not in sql


@pytest.mark.parametrize('source_sql', SOURCE_QUERIES[:2], ids=['subquery-star', 'cte-star'])
def test_missing_candidate_still_delivers_full_template_with_complete_static_interface(tmp_path, source_sql):
    state, sql = deliver(tmp_path, source_sql, retained=False)
    assert state['state'] == 'pending_implementation' and state['placeholder_query'] is True
    assert state['output_fields'] == ['Code', 'UnboundAmount']
    assert state['field_contract_complete'] is False
    assert 'WHERE 1 = 0' in sql and 'old_items' not in sql


@pytest.mark.parametrize('contract', [
    {'columns': ['Code']},
    {'columns': [], 'requirements_only': True,
     'template_output_scope': {'kind': 'template_used_business_fields_v1',
                               'administrator_scope_selection': True, 'required_fields': ['Code']}},
], ids=['explicit-source-contract', 'explicit-template-selection'])
def test_explicit_contract_or_template_selection_keeps_priority(contract):
    dataset = SimpleNamespace(source_sql=SOURCE_QUERIES[0], name='detail')
    audit = {'field_references': [{'name': 'detail', 'column_name': 'Code'}]}
    assert _pending_columns(dataset, audit, contract) == ['Code']


@pytest.mark.parametrize('template_binding', [True, False])
def test_unknown_physical_star_is_not_guessed_and_full_template_survives(tmp_path, template_binding):
    state, sql = deliver(tmp_path, 'SELECT src.* FROM dbo.old_items AS src',
                         retained=False, template_binding=template_binding)
    assert state['output_fields'] == (['Code'] if template_binding else [])
    assert state['field_contract_complete'] is False and state['placeholder_query'] is True
    assert 'WHERE 1 = 0' in sql and 'old_items' not in sql
    if not template_binding:
        assert '__pending_review__' in sql


def test_unresolved_star_keeps_only_explicit_outer_outputs_and_template_bindings():
    dataset = SimpleNamespace(source_sql='SELECT src.*, 1 AS KnownLiteral FROM dbo.old_items AS src',
                              name='detail')
    audit = {'field_references': [{'name': 'detail', 'column_name': 'Code'}]}
    assert _pending_columns(dataset, audit, {}) == ['KnownLiteral', 'Code']
