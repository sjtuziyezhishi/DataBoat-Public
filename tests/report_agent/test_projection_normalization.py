import copy

import pytest
import sqlglot

from report_agent.evaluation.catalog_batch import _index
from report_agent.evidence.schema_scope import model_record_catalog


def catalog():
    i = _index([{'TABLE_SCHEMA': 'dbo', 'TABLE_NAME': 'items'}], {'dbo.items': [
        {'COLUMN_NAME': 'second', 'DATA_TYPE': 'nvarchar', 'ORDINAL_POSITION': 2},
        {'COLUMN_NAME': 'First', 'DATA_TYPE': 'int', 'ORDINAL_POSITION': 1},
    ]})
    refs = [r.ref_id for r in i.records]
    return model_record_catalog(i, refs), refs


def normalize(sql, records=None):
    from report_agent.execution.projection import normalize_captured_projection
    c, refs = catalog()
    return normalize_captured_projection(sql, c if records is None else records, refs)


def test_complete_capture_expands_physical_and_cte_stars_in_actual_order():
    original = 'WITH x AS (SELECT i.* FROM dbo.items i) SELECT TOP 5 x.* FROM x'
    sql = normalize(original)
    tree = sqlglot.parse_one(sql, read='tsql')
    assert tree.named_selects == ['First', 'second']
    assert not any(s.is_star for s in tree.expressions)
    assert '*' not in sql


@pytest.mark.parametrize('operation',['UNION ALL','UNION','INTERSECT','EXCEPT'])
def test_set_operation_cte_star_uses_first_branch_names_and_checks_width(operation):
    sql=normalize('WITH x AS (SELECT First AS code, second AS label FROM dbo.items '+operation+' SELECT First AS different, second AS other FROM dbo.items) SELECT TOP 5 x.* FROM x')
    assert sqlglot.parse_one(sql,read='tsql').named_selects==['code','label']
    assert '*' not in sql


def test_set_operation_unnamed_right_branch_and_explicit_aliases():
    sql=normalize('WITH x(code,label) AS (SELECT First, second FROM dbo.items UNION ALL SELECT 1, NULL) SELECT TOP 5 x.* FROM x')
    assert sqlglot.parse_one(sql,read='tsql').named_selects==['code','label']
    with pytest.raises(ValueError):
        normalize('WITH x AS (SELECT First, second FROM dbo.items UNION ALL SELECT 1) SELECT TOP 5 x.* FROM x')


@pytest.mark.parametrize('mutation', ['ordinal', 'duplicate_ordinal', 'missing_column', 'unverified'])
def test_star_needs_complete_verified_capture_and_real_ordinals(mutation):
    c, refs = catalog()
    c = copy.deepcopy(c)
    if mutation == 'ordinal': c['schema:u9:column:dbo.items.First'].pop('ordinal_position', None)
    elif mutation == 'duplicate_ordinal':
        c['schema:u9:column:dbo.items.First']['ordinal_position'] = 2
    elif mutation == 'missing_column': c.pop('schema:u9:column:dbo.items.First')
    else: c['schema:u9:column:dbo.items.First']['verified_in_database'] = False
    from report_agent.execution.projection import normalize_captured_projection
    with pytest.raises(ValueError):
        normalize_captured_projection('SELECT TOP 5 i.* FROM dbo.items i', c, refs)


def test_explicit_query_is_byte_identical_without_ordinals():
    sql = 'SELECT TOP (5) i.First FROM dbo.items i WHERE i.First = @p;'
    assert normalize(sql, {}) == sql


def test_star_cannot_discover_new_table_or_cross_database():
    for sql in ['SELECT TOP 5 x.* FROM dbo.unknown x',
                'SELECT TOP 5 x.* FROM other.dbo.items x']:
        with pytest.raises(ValueError): normalize(sql)


def test_captured_ordinals_are_not_guessed_from_ref_name_or_list_order():
    c, refs = catalog()
    assert c['schema:u9:column:dbo.items.First']['ordinal_position'] == 1
    assert c['schema:u9:column:dbo.items.second']['ordinal_position'] == 2


def test_stage_transformation_keeps_raw_and_normalized_artifacts_and_still_validates(tmp_path):
    import json
    from dataclasses import replace
    from types import SimpleNamespace
    from report_agent.agents.codex_stage import CodexStageAgent
    from report_agent.agents.codecs import SQL_CANDIDATE_CODEC
    from report_agent.agents.codex_exec import CodexRuntimeResult
    from report_agent.domain.artifacts import ModelUsage
    from report_agent.agents.base import RetryableGenerationError
    raw = {'report_id': 'r', 'sql': 'SELECT TOP 5 i.* FROM dbo.items i',
           'dialect': 'tsql', 'assumptions': [], 'version': 1}
    class Client:
        config = SimpleNamespace(audit_directory=tmp_path)
        def invoke(self, *args): return CodexRuntimeResult(raw, ModelUsage('worker', 1, 1, 'fixture'), 't')
    def transform(a, _): return replace(a, sql=normalize(a.sql))
    def reject(a, _):
        assert '*' not in a.sql
        raise ValueError('synthetic output contract mismatch')
    agent = CodexStageAgent('worker', 'fixture', SQL_CANDIDATE_CODEC, Client(),
                           output_normalizer=transform, output_validator=reject)
    with pytest.raises(RetryableGenerationError) as error: agent.run({})
    assert '*' not in error.value.artifact.sql
    packet = json.loads(next((tmp_path/'normalizations').glob('*.json')).read_text())
    assert packet['raw_artifact']['sql'] == raw['sql']
    assert packet['normalized_artifact']['sql'] != raw['sql']
    assert packet['origin'] == 'framework-syntax-normalization'
    assert len(packet['raw_sha256']) == 64 and packet['raw_sha256'] != packet['normalized_sha256']


def test_factory_normalization_is_shared_for_worker_and_monolithic():
    from report_agent.orchestration.codex_factory import CodexVariantFactory, CodexAgentContext
    from report_agent.domain.artifacts import SQLCandidate, QueryPlan, ReportSpec, ReviewEvidence, DecisionTrace, DecisionClaim
    from report_agent.orchestration.variants import WorkerInput, MonolithicProposal
    c, refs = catalog()
    context = CodexAgentContext('r', 'migration', 'U9', evidence={'schema_records': list(c.values())})
    factory = CodexVariantFactory(None, context)
    plan = QueryPlan('r', ('capture',), tuple(refs))
    spec = ReportSpec('r', 'migration', 'U9', 'fixture')
    raw = SQLCandidate('r', 'SELECT TOP 5 i.* FROM dbo.items i', 'tsql')
    worker = factory._normalize_generated_output(raw, WorkerInput(spec, plan))
    trace = DecisionTrace('r', (DecisionClaim('worker', 'fixture', ('fixture:1',), 'info'),))
    proposal = MonolithicProposal(spec, plan, raw, ReviewEvidence('r', 'needs_human'), trace)
    mono = factory._normalize_generated_output(proposal, None)
    assert mono.sql_candidate.sql == worker.sql and '*' not in worker.sql
    assert raw.sql.endswith('i.* FROM dbo.items i')


def test_normalization_cannot_discard_later_statement():
    with pytest.raises(ValueError):
        normalize('SELECT TOP 5 i.* FROM dbo.items i; DELETE FROM dbo.items')


@pytest.mark.parametrize('sql', ['SELECT TOP 5 * FROM (', "SELECT TOP 5 * FROM dbo.items WHERE x = '"])
def test_parse_failure_uses_the_same_retryable_validation_boundary(sql):
    with pytest.raises(ValueError, match='invalid T-SQL'):
        normalize(sql)


def test_malformed_candidate_consumes_frozen_retry_budget_and_retains_usage():
    from dataclasses import replace
    from report_agent.agents.codex_stage import CodexStageAgent, RetryingStageAgent, RepairInput
    from report_agent.agents.codecs import SQL_CANDIDATE_CODEC
    from report_agent.agents.codex_exec import CodexRuntimeResult
    from report_agent.domain.artifacts import ModelUsage
    class Client:
        calls = 0
        def invoke(self, stage, instructions, payload, schema):
            self.calls += 1
            sql = 'SELECT TOP 5 * FROM (' if self.calls == 1 else 'SELECT TOP 5 i.* FROM dbo.items i'
            if self.calls == 2: assert payload['input']['validation_error'] == 'invalid T-SQL projection syntax'
            return CodexRuntimeResult({'report_id':'r','sql':sql,'dialect':'tsql','assumptions':[],'version':1}, ModelUsage(stage, 2, 1, 'fixture'))
    client = Client()
    agent = CodexStageAgent('worker', 'fixture', SQL_CANDIDATE_CODEC, client,
                           output_normalizer=lambda a, _: replace(a, sql=normalize(a.sql)))
    result = RetryingStageAgent(agent, 1).run({})
    assert client.calls == 2 and '*' not in result.artifact.sql
    assert result.usage.input_tokens == 4 and result.usage.output_tokens == 2
