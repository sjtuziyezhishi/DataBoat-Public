"""Explicit synthetic three-application integration exercise in a fresh directory.

Runs the formal CPT assembler, HTML workflow and QA workflow. Model responses
and Finance/IT answers are fixtures; HTML and QA execute against a disposable
local SQLite database in read-only mode. This is never enterprise acceptance.
"""
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

import sqlglot
from sqlglot import exp

from core.execution import digest
from core.framework import Framework
from core.semantics import SemanticRepository
from report_agent.domain.artifacts import ModelUsage
from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.requirements.confirmation import ConfirmationStore


_SQL = ('SELECT o.Code AS order_number, o.Amount AS amount '
        'FROM dbo.Orders AS o WHERE o.Org = @org')
_APPS = ('html_reports', 'report_migration', 'data_qa')


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf8')
    path.chmod(0o600)
    return str(path)


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def _versions(rows):
    return [{key: row[key] for key in ('entry_id', 'version', 'sha256')} for row in rows]


class _SyntheticModel:
    def __init__(self, output, expected):
        self.output = output
        self.expected = expected
        self.calls = []

    def invoke(self, stage, instructions, payload, schema):
        entries = payload['knowledge']['entries'] if stage == 'qa_sql' else payload['candidate']['knowledge_entries']
        assert _versions(entries) == self.expected, 'The actual model payload did not contain the expected knowledge versions'
        self.calls.append(dict(stage=stage, payload=deepcopy(payload), synthetic=True,
                               paid_model_called=False, entry_versions=_versions(entries)))
        _write(self.output/'model-inputs.json', self.calls)
        if stage == 'requirements_plan':
            value = dict(projections=[dict(field_id='order_number', expression='o.Code', type='text'),
                                      dict(field_id='amount', expression='o.Amount', type='decimal')],
                         source=dict(table='dbo.Orders', alias='o'), joins=[],
                         predicates=['o.Org = @org'], group_by=[], order_by=[],
                         distinct=False, business_top=None, pending=[])
        elif stage == 'requirements_sql':
            value = dict(sql=_SQL, pending=[], implemented_field_ids=['order_number', 'amount'])
        elif stage == 'qa_sql':
            value = dict(sql=_SQL, pending=[])
        else:
            raise ValueError('Unsupported synthetic model stage: '+stage)
        return SimpleNamespace(data=value, usage=ModelUsage(stage, 0, 0, 'SYSTEM_TEST_SYNTHETIC_NOT_A_MODEL'))


@dataclass
class _Candidate:
    sql: str


@dataclass
class _Review:
    verdict: str


@dataclass
class _Bundle:
    sql_candidate: _Candidate
    review_evidence: _Review


def verify_unified_framework(output, *, revoke_shared=False):
    if not __debug__:
        raise RuntimeError("Run verification without Python -O; checks must remain enabled")
    """Write synthetic evidence only; refuse any nonempty output directory.

    The migration factory is replaced explicitly for this exercise. Its normal
    evidence/context assembly, SQL gate and CPT packaging still execute. The
    HTML and QA clients are deterministic fixtures at their existing injection
    points; their actual shared execution gate runs real local SELECT queries.
    """
    root = Path(output).resolve()
    if root.exists() and any(root.iterdir()):
        raise FileExistsError('A fresh empty output directory is required')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in _APPS:
        (root/name).mkdir(mode=0o700)

    resources = [dict(database='demo', schema='dbo', table='Orders', source_sha256='a'*64,
        provenance='SYSTEM_TEST_SYNTHETIC local SQLite fixture', columns=[
            dict(name='Code', type='nvarchar'), dict(name='Org', type='nvarchar'),
            dict(name='Amount', type='decimal(18,2)')])]
    schema_sha256 = digest(dict(resources=resources))
    runtime = dict(source_id='synthetic', database='demo', resources=resources,
        schema_sha256=schema_sha256, profile_id='SYSTEM_TEST_SYNTHETIC_UNUSED',
        profiles_file='SYSTEM_TEST_SYNTHETIC_UNUSED.json', expected_address='192.0.2.24',
        qa_scope=dict(subjects=['synthetic:user'], company_scope='DEMO', department_id='synthetic-pilot',
                      scope_bindings={'company_scope':'org'}, knowledge_scope=['field:order_number']))
    runtime_path = _write(root/'runtime.json', runtime)
    context = dict(terms=['order code'], source_id='synthetic', organization='DEMO',
                   schema_sha256=schema_sha256, on_date='2026-11-24', scope=['field:order_number'])
    repository = SemanticRepository(root/'knowledge.sqlite')
    rule = dict(entry_id='synthetic-order-format', term='order code', kind='term',
                source_id='synthetic', organization='DEMO', schema_sha256=schema_sha256,
                valid_from='2000-01-01', valid_until='2099-12-31', scope=['field:order_number'],
                raw_feedback_refs=['SYSTEM_TEST_SYNTHETIC:feedback:1'],
                content={'rule':'Preserve the hyphens in order identifiers; this is a synthetic fixture rule.'})
    proposed = repository.propose(rule)
    approved = repository.approve(proposed['entry_id'], reviewer='SYSTEM_TEST_SYNTHETIC', role='it',
                                  proposal_sha256=proposed['sha256'])
    unapproved = repository.propose({**rule, 'entry_id':'synthetic-proposed-rule'})
    withdrawn = repository.propose({**rule, 'entry_id':'synthetic-revoked-rule'})
    withdrawn = repository.approve(withdrawn['entry_id'], reviewer='SYSTEM_TEST_SYNTHETIC', role='finance')
    withdrawn = repository.revoke(withdrawn['entry_id'], reviewer='SYSTEM_TEST_SYNTHETIC', role='finance',
                                  reason='Synthetic test of revoked entry exclusion')
    if revoke_shared:
        repository.revoke(approved['entry_id'], reviewer='SYSTEM_TEST_SYNTHETIC', role='it',
                           reason='Synthetic shared entry revocation before three fresh tasks')
    expected = [] if revoke_shared else _versions([approved])
    config = Path(_write(root/'framework.json', dict(schema_version=1,
                        knowledge_db='knowledge.sqlite', output='framework-runs')))
    framework = Framework(config)

    table = 'schema:u9:table:dbo.Orders'
    records = [EvidenceRecord(table, 'u9', 'Orders', 'order code order amount', '',
                              ('order', 'code', 'amount'), (), 'a'*64)]
    for column in resources[0]['columns']:
        records.append(EvidenceRecord('schema:u9:column:dbo.Orders.'+column['name'], 'u9', column['name'],
                       column['name'], table, ('order', 'code', 'amount'), (), 'a'*64))
    index_path = root/'index.json'
    NormalizedEvidenceIndex(1, tuple(records), {'u9':'a'*64}, {}).save(index_path)

    local = root/'synthetic-source.sqlite'
    with sqlite3.connect(local) as db:
        db.execute('CREATE TABLE Orders(Code TEXT NOT NULL, Org TEXT NOT NULL, Amount TEXT NOT NULL)')
        db.executemany('INSERT INTO Orders VALUES(?,?,?)', [
            ('DEMO-001', 'DEMO', '10000.00'), ('DEMO-002', 'DEMO', '2500.50'),
            ('OTHER-ORG', 'OTHER', '900.00')])
    local.chmod(0o600)
    local_source_sha256 = hashlib.sha256(local.read_bytes()).hexdigest()
    fetches = []

    def fetch(sql, limit):
        tree = sqlglot.parse_one(sql, read='tsql')
        for source in tree.find_all(exp.Table):
            source.set('db', None)
            source.set('catalog', None)
        # Namespace adaptation is solely for this explicit disposable fixture.
        # The registered T-SQL gate has already validated the original query.
        with sqlite3.connect(local.as_uri()+'?mode=ro', uri=True) as db:
            db.execute('PRAGMA query_only=ON')
            cursor = db.execute(tree.sql(dialect='sqlite'))
            names = [column[0] for column in cursor.description]
            rows = [dict(zip(names, row)) for row in cursor.fetchmany(limit)]
        for row in rows:
            row['amount'] = Decimal(row['amount'])
        fetches.append(dict(sql=sql, limit=limit, row_count=len(rows), synthetic=True,
                            database_mode='ro', query_only=True))
        _write(root/'readonly-fetches.json', fetches)
        return rows

    def task(application, job):
        folder = root/application
        job_path = _write(folder/'job.json', job)
        return Path(_write(folder/'task.json', dict(application=application,
                            job=job_path, knowledge_context=context)))

    requirement = dict(schema_version=1, report_id='synthetic-unified-orders', revision_id='r1',
        title='SYSTEM_TEST_SYNTHETIC three-application exercise', grain='one row per order',
        fields=[dict(id='order_number', label='订单号', meaning='order code'),
                dict(id='amount', label='金额', meaning='order amount')],
        scope={'organization':{'state':'confirmed', 'value':'DEMO'}},
        parameters=[dict(name='org', type='text', default='DEMO')], metrics=[])
    html_task = task('html_reports', dict(requirement=_write(root/'requirement.json', requirement),
        index=str(index_path), runtime=runtime_path,
        confirmation_db=str(root/'html_reports'/'synthetic-confirmations.sqlite'),
        output=str(root/'html_reports'/'runs'), parameters={'org':'DEMO'},
        scope_bindings={'org':'organization'}, max_rows=10,
        presentation=dict(title=requirement['title'], columns=[dict(name='order_number', label='订单号'),
                          dict(name='amount', label='金额', decimals=2)], charts=[])))
    html_model = _SyntheticModel(root/'html_reports', expected)
    prepared = framework.run(html_task, stage='prepare', client=html_model)
    candidate = _read(prepared['candidate'])
    confirmation = ConfirmationStore(root/'html_reports'/'synthetic-confirmations.sqlite')
    for role in ('finance', 'it'):
        confirmation.append_answer(candidate['report_id'], candidate['revision_id'], candidate['requirement_sha256'],
            candidate['sha256'], 'report-'+role, 1, role, 'SYSTEM_TEST_SYNTHETIC', 'accepted',
            'Synthetic fixture answer only; not human enterprise approval.', ['report'], 'synthetic-'+role)
    html = framework.run(html_task, client=html_model, fetch=fetch)
    html_semantics = _read(html['semantic_knowledge_snapshot'])

    # QA uses the exact query contract produced by the HTML planning stage.
    frozen_contract = _read(prepared['candidate'])['query_contract']
    qa_task = task('data_qa', dict(question='SYSTEM_TEST_SYNTHETIC: list DEMO order codes and amounts',
        request_id='synthetic-request-1', session_id='synthetic-session-1', subject='synthetic:user',
        company_scope='DEMO', department_id='synthetic-pilot', runtime=runtime_path,
        query_contract=_write(root/'data_qa'/'contract.json', frozen_contract),
        parameters={'org':'DEMO'}, max_rows=10, output=str(root/'data_qa'/'runs')))
    qa_model = _SyntheticModel(root/'data_qa', expected)
    qa = framework.run(qa_task, client=qa_model, fetch=fetch)

    raw = (b'<WorkBook><TableDataMap><TableData name="detail" class="com.fr.data.impl.DBTableData">'
        b'<Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName>'
        b'</Connection><Query>SELECT TOP 10 code AS order_number, amount AS amount FROM dbo.old_items '
        b"WHERE Org = 'DEMO'</Query></TableData></TableDataMap><Report name=\"page\"/></WorkBook>")
    source = root/'report_migration'/'source.cpt'
    source.write_bytes(raw)
    migration_task = task('report_migration', dict(report_id='synthetic-unified-migration',
        source_cpt=str(source), source_sha256=hashlib.sha256(raw).hexdigest(), evidence_index=str(index_path),
        output=str(root/'report_migration'/'runs'), target_connection='SYSTEM_TEST_SYNTHETIC_READONLY',
        codex_home=str(root/'unused-auth'), architecture='monolithic_c', preparation='planner_direct',
        model='SYSTEM_TEST_SYNTHETIC_NOT_A_MODEL', reasoning='medium', max_rows=10, retrieval_budget=20))
    migration_payloads = []

    class SyntheticMigrationFactory:
        def __init__(self, client, agent_context):
            self.context = agent_context

        def build(self, architecture):
            return self

        def run(self, variant_context):
            role_payload = self.context.to_dict('monolithic')
            # Exercise the real stage's guide-to-model transformation as well
            # as factory context, so an incompatible guide status cannot pass.
            from report_agent.skills import skill_context
            experience = skill_context('monolithic', role_payload)
            role_payload.pop('human_guides', None)
            role_payload['experience'] = experience
            guides = [row for row in experience['human_guides'] if row.get('knowledge_entry_id')]
            versions = [dict(entry_id=row['knowledge_entry_id'], version=row['knowledge_version'],
                             sha256=row['knowledge_sha256']) for row in guides]
            assert versions == expected, 'Migration generation context does not match shared knowledge'
            migration_payloads.append(dict(payload=role_payload, entry_versions=versions,
                synthetic=True, factory_replaced=True, paid_model_called=False))
            _write(root/'report_migration'/'synthetic-model-context.json', migration_payloads)
            sql = ("SELECT TOP 10 Code AS order_number, Amount AS amount FROM dbo.Orders WHERE Org = 'DEMO'")
            return SimpleNamespace(bundle=_Bundle(_Candidate(sql), _Review('needs_human')),
                                   total_tokens=0, usage_complete=True, usages=(), retries=0)

    with (root/'report_migration'/'progress.log').open('w', encoding='utf8') as log:
        with redirect_stdout(log), patch('report_agent.migration.generation_job.CodexVariantFactory', SyntheticMigrationFactory):
            migration = framework.run(migration_task, live=True)
    migration_semantics = _read(root/'report_migration'/'runs'/'inputs'/'semantic-knowledge.json')
    if html['state'] != 'html_ready' or qa['state'] != 'answered' or migration['state'] != 'candidate_generated':
        raise ValueError('Synthetic integration did not reach all expected terminal states')
    assert html['business_approved'] is False and qa['business_approved'] is False
    assert migration['human_approved'] is False

    applications = dict(
        html_reports=dict(state=html['state'], html=html['html'], rows=html['row_count'],
            entry_versions=_versions(html_semantics['entries']), receipt=html_semantics['retrieval_receipt']),
        report_migration=dict(state=migration['state'], cpt=migration['delivery_file'],
            entry_versions=_versions(migration_semantics['entries']), receipt=migration_semantics['receipt']),
        data_qa=dict(state=qa['state'], rows=qa['row_count'], snapshot=qa['snapshot'],
            entry_versions=qa_model.calls[-1]['entry_versions'], receipt=qa['knowledge_usage']))
    blocked = {unapproved['entry_id'], withdrawn['entry_id']}
    for evidence in applications.values():
        assert evidence['entry_versions'] == expected
        evidence['proposed_or_revoked_entries_sent'] = [entry for entry in evidence['entry_versions'] if entry['entry_id'] in blocked]
        evidence['synthetic'] = True
        evidence['human_business_approved'] = False
    with sqlite3.connect(repository.store.path) as db:
        receipts = [json.loads(row[0]) for row in db.execute('SELECT record FROM knowledge_uses ORDER BY sha256')]
    manifest = dict(synthetic=True, enterprise_database_accessed=False, paid_model_called=False,
        human_business_approved=False, shared_knowledge_db=str(root/'knowledge.sqlite'),
        shared_entry=_versions([approved])[0], shared_entry_revoked=revoke_shared,
        local_source_sha256=local_source_sha256,
        local_source_unchanged=hashlib.sha256(local.read_bytes()).hexdigest() == local_source_sha256,
        readonly_execution_count=len(fetches),
        applications=applications, stored_use_receipts=receipts, manifest=str(root/'manifest.json'),
        limits='Synthetic fixture models and role answers; CPT assembly plus local read-only SQLite execution only. No enterprise or live model acceptance.')
    _write(root/'manifest.json', manifest)
    return manifest
