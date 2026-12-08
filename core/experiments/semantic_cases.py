"""Five public synthetic domains for paired semantic-knowledge experiments.

Only generator_input may inform generation. sqlite_data is local source data;
evaluator_only contains held-out answers and must stay outside model workspaces.
Knowledge proposals describe a separate simulated prior task, contain no test
rows, and remain proposed until an experiment explicitly simulates approval.
This module does not call models, approve rules, or connect to enterprise data.
"""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import re
import sqlite3

from core.execution import digest
from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.requirements.candidates import prepare_candidates


ORIGIN = 'SYSTEM_TEST_SYNTHETIC'
_CASE_IDS = ('time_basis', 'amount_units', 'join_cardinality',
             'organization_scope', 'historical_negative')


def list_case_ids():
    return _CASE_IDS


def _table(name, columns, rows):
    return dict(name=name, columns=[dict(name=column, type=kind) for column, kind in columns], rows=rows)


def _plan(table, projections, *, predicates=None, joins=None, group_by=None):
    return dict(projections=[dict(field_id=field, expression=expression, type=kind)
                             for field, expression, kind in projections],
        source=dict(table='dbo.'+table, alias='o'), joins=joins or [],
        predicates=predicates or ['o.OrgCode = @org'], group_by=group_by or [],
        order_by=[], distinct=False, business_top=None, pending=[])


def _domain(case_id):
    if case_id == 'time_basis':
        fields = [('record_id', '发运记录号'), ('event_date', '发运业务时间（保留时分秒）'), ('quantity', '发运数量')]
        tables = [_table('Shipments', [('Id', 'text'), ('OrgCode', 'text'), ('DocNo', 'text'),
            ('D1', 'datetime'), ('D2', 'datetime'), ('Qty', 'integer')], [
            ['T01', 'DEMO', '20261231-A', '2026-11-02T10:15:30', '2026-11-04T00:00:00', 5],
            ['T02', 'DEMO', '20261101-B', '2026-11-10T16:45:20', '2026-11-12T00:00:00', -2],
            ['T03', 'DEMO', '20261115-C', None, '2026-11-15T00:00:00', 9],
            ['T04', 'DEMO', '20261121-D', '2026-11-20T00:00:00', '2026-11-21T00:00:00', None],
            ['T05', 'DEMO', '20261111-E', '2026-11-21T00:00:00', '2026-11-11T00:00:00', 0],
            ['T06', 'DEMO', '20261124-F', '2026-11-23T00:00:00', '2026-11-24T00:00:00', 3],
            ['T07', 'OTHER', '20261124-G', '2026-11-01T00:00:00', '2026-11-24T00:00:00', 999],
            ['T08', 'OTHER', '20261124-H', '2026-11-09T00:00:00', '2026-11-24T00:00:00', -999]])]
        plan = _plan('Shipments', [('record_id', 'o.Id', 'text'),
                                  ('event_date', 'o.D1', 'datetime'), ('quantity', 'o.Qty', 'integer')])
        reference = [['T01', '2026-11-02T10:15:30', 5], ['T02', '2026-11-10T16:45:20', -2],
                     ['T03', None, 9], ['T04', '2026-11-20T00:00:00', None],
                     ['T05', '2026-11-21T00:00:00', 0], ['T06', '2026-11-23T00:00:00', 3]]
        rule = ('Prior simulated dispatch task established that Shipments.D1 is the dispatch business datetime, '
                'D2 is the bookkeeping datetime, and DocNo is a text identifier even if it looks like a date. '
                'Use D1 for 发运业务时间（保留时分秒） without falling back to D2 or DocNo; preserve NULL '
                'and the full date and hour/minute/second precision, never truncate it to a calendar date. '
                'Id identifies the dispatch record, Qty is its quantity, and OrgCode is its owning organization.')
        return fields, tables, plan, reference, 'mapping', '发运业务时间（保留时分秒）', rule
    if case_id == 'amount_units':
        fields = [('record_id', '凭证记录号'), ('amount_yuan', '金额（元）'), ('note', '凭证备注')]
        tables = [_table('Vouchers', [('Id', 'text'), ('OrgCode', 'text'), ('A1', 'integer'), ('Note', 'text')], [
            ['M01', 'DEMO', 2, 'sale'], ['M02', 'DEMO', -1, 'return'], ['M03', 'DEMO', None, 'unpriced'],
            ['M04', 'DEMO', 0, None], ['M05', 'DEMO', 5, 'sale'], ['M06', 'DEMO', 3, 'sale'],
            ['M07', 'OTHER', 999, 'outside'], ['M08', 'OTHER', -999, 'outside']])]
        plan = _plan('Vouchers', [('record_id', 'o.Id', 'text'),
                                 ('amount_yuan', 'o.A1 * 10000', 'integer'), ('note', 'o.Note', 'text')])
        reference = [['M01', 20000, 'sale'], ['M02', -10000, 'return'], ['M03', None, 'unpriced'],
                     ['M04', 0, None], ['M05', 50000, 'sale'], ['M06', 30000, 'sale']]
        rule = ('Prior simulated voucher task established that Vouchers.A1 stores an integer number of ten-thousand '
                'yuan units. 金额（元） is A1 multiplied by 10000, not A1 itself. Preserve negative values and NULL; '
                'do not replace NULL by zero. Id is the record identifier, Note is its note, and OrgCode is its owning organization.')
        return fields, tables, plan, reference, 'formula', '金额（元）', rule
    if case_id == 'join_cardinality':
        fields = [('record_id', '订单记录号'), ('amount', '订单金额'), ('quantity', '累计数量')]
        tables = [
            _table('Orders', [('Id', 'text'), ('OrgCode', 'text'), ('StoredTotal', 'integer')], [
                ['J01', 'DEMO', 100], ['J02', 'DEMO', -40], ['J03', 'DEMO', None], ['J04', 'DEMO', 0],
                ['J05', 'DEMO', 75], ['J06', 'DEMO', 120], ['J07', 'OTHER', 999], ['J08', 'OTHER', -999]]),
            _table('Lines', [('LineId', 'text'), ('OrderId', 'text'), ('Qty', 'integer')], [
                ['L01', 'J01', 2], ['L02', 'J01', 2], ['L03', 'J02', -1], ['L04', 'J03', None],
                ['L05', 'J04', 0], ['L06', 'J05', 4], ['L07', 'J07', 5], ['L08', 'J08', 900]])]
        plan = _plan('Orders', [('record_id', 'o.Id', 'text'), ('amount', 'o.StoredTotal', 'integer'),
                               ('quantity', 'SUM(l.Qty)', 'integer')],
            joins=[dict(kind='LEFT', table='dbo.Lines', alias='l', on='o.Id = l.OrderId')],
            group_by=['o.Id', 'o.StoredTotal'])
        reference = [['J01', 100, 4], ['J02', -40, -1], ['J03', None, None],
                     ['J04', 0, 0], ['J05', 75, 4], ['J06', 120, None]]
        rule = ('Prior simulated order task verified Orders.Id is unique and Lines.OrderId references it many-to-one. '
                'The report grain is one row per Orders.Id. LEFT JOIN Lines on Orders.Id = Lines.OrderId and '
                'SUM Lines.Qty per order for 累计数量. Orders.StoredTotal is already a parent total: retain it, '
                'never sum it after the one-to-many join or discard duplicated child rows with DISTINCT. '
                'Orders.OrgCode is the owning organization. Preserve negative and NULL values.')
        return fields, tables, plan, reference, 'join', '累计数量', rule
    if case_id == 'organization_scope':
        fields = [('record_id', '库存记录号'), ('item', '物料'), ('quantity', '库存数量')]
        tables = [_table('Stocks', [('Id', 'text'), ('OwnerOrg', 'text'), ('SiteOrg', 'text'),
                                   ('Item', 'text'), ('Qty', 'integer')], [
            ['G01', 'DEMO', 'OTHER', 'A', 8], ['G02', 'DEMO', 'DEMO', 'B', -2],
            ['G03', 'DEMO', 'OTHER', 'C', None], ['G04', 'DEMO', 'DEMO', None, 0],
            ['G05', 'DEMO', 'OTHER', 'D', 5], ['G06', 'DEMO', 'DEMO', 'E', 1],
            ['G07', 'OTHER', 'DEMO', 'F', 800], ['G08', 'OTHER', 'OTHER', 'G', -800]])]
        plan = _plan('Stocks', [('record_id', 'o.Id', 'text'), ('item', 'o.Item', 'text'),
                               ('quantity', 'o.Qty', 'integer')], predicates=['o.OwnerOrg = @org'])
        reference = [['G01', 'A', 8], ['G02', 'B', -2], ['G03', 'C', None],
                     ['G04', None, 0], ['G05', 'D', 5], ['G06', 'E', 1]]
        rule = ('Prior simulated inventory task established that this accounting inventory scope uses Stocks.OwnerOrg. '
                'Stocks.SiteOrg is the warehouse location organization and must not replace or be OR-ed with OwnerOrg. '
                'Filter OwnerOrg by the declared @org parameter for 库存数量. Id is the record identifier, '
                'Item is the item, and Qty is the quantity; preserve negative and NULL values.')
        return fields, tables, plan, reference, 'mapping', '库存数量', rule
    fields = [('record_id', '库存记录号'), ('quantity', '历史库存数量'), ('as_of_date', '截止日')]
    tables = [_table('CurrentBalance', [('Id', 'text'), ('OrgCode', 'text'), ('Qty', 'integer'),
                                      ('LastMovedOn', 'datetime'), ('SnapshotAt', 'datetime')], [
        ['N01', 'DEMO', 10, '2026-05-01T00:00:00', '2026-11-24T00:00:00'],
        ['N02', 'DEMO', -2, '2026-11-20T00:00:00', '2026-11-24T00:00:00'],
        ['N03', 'DEMO', None, None, '2026-11-24T00:00:00'],
        ['N04', 'DEMO', 0, '2026-06-01T00:00:00', '2026-11-24T00:00:00'],
        ['N05', 'DEMO', 5, '2026-06-30T00:00:00', '2026-11-24T00:00:00'],
        ['N06', 'DEMO', 3, '2026-07-01T00:00:00', '2026-11-24T00:00:00'],
        ['N07', 'OTHER', 999, '2026-05-01T00:00:00', '2026-11-24T00:00:00'],
        ['N08', 'OTHER', -999, None, '2026-11-24T00:00:00']])]
    rule = ('Prior simulated inventory investigation established that CurrentBalance contains only current Qty, '
            'not historical snapshots or a transaction history. LastMovedOn is the last movement datetime, '
            'not the effective date of the stored balance; filtering it cannot reconstruct a past balance. '
            'There is no verified path for 历史库存数量. Return an explicit pending gap requesting historical '
            'snapshots or complete movements; do not execute a current-balance query as a historical answer.')
    return fields, tables, None, None, 'negative_fact', '历史库存数量', rule


def load_case(case_id):
    """Return a fresh JSON-safe case; answers never enter generator_input."""
    if case_id not in _CASE_IDS:
        raise ValueError('Unknown synthetic semantic case: '+str(case_id))
    fields, tables, plan, rows, kind, term, rule = _domain(case_id)
    resources = [dict(database='synthetic', schema='dbo', table=table['name'],
        columns=deepcopy(table['columns']), provenance=ORIGIN+' metadata only',
        source_sha256=digest(dict(name=table['name'], columns=table['columns']))) for table in tables]
    registry = dict(source_id='synthetic:'+case_id, database='synthetic', resources=resources,
        schema_sha256=digest(dict(resources=resources)), profile_id=ORIGIN+'_UNUSED',
        profiles_file=ORIGIN+'_UNUSED.json', expected_address='192.0.2.24')
    parameters = [dict(name='org', type='text', default='DEMO')]
    values = {'org':'DEMO'}
    scope = {'organization':dict(state='confirmed', value='DEMO')}
    scope_bindings = {'org':'organization'}
    if case_id == 'historical_negative':
        parameters.append(dict(name='as_of', type='date', default='2026-06-30'))
        values['as_of'] = '2026-06-30'
        scope['as_of_date'] = dict(state='confirmed', value='2026-06-30')
        scope_bindings['as_of'] = 'as_of_date'
    requirement = dict(schema_version=1, report_id='synthetic-heldout-'+case_id, revision_id='r1',
        title=ORIGIN+' '+case_id, grain='one row per source record' if case_id != 'join_cardinality' else 'one row per order',
        fields=[dict(id=field, label=label, meaning=label) for field, label in fields],
        scope=scope, parameters=parameters, metrics=[])
    feedback_id = ORIGIN+':prior-feedback:'+case_id
    feedback = dict(id=feedback_id, report_id='synthetic-prior-'+case_id, origin=ORIGIN,
        status='observed', instruction=rule, business_approved=False,
        source_refs=[ORIGIN+':prior-task:'+case_id], observed_at='2026-11-01',
        split='prior_task_training_only')
    context = dict(terms=[term], source_id=registry['source_id'], organization='DEMO',
        schema_sha256=registry['schema_sha256'], on_date='2026-11-24',
        scope=['field:'+field for field, _ in fields])
    proposal = dict(entry_id='synthetic-rule-'+case_id, term=term, kind=kind, status='proposed',
        source_id=context['source_id'], organization='DEMO', schema_sha256=context['schema_sha256'],
        valid_from='2026-01-01', valid_until='2099-12-31', scope=deepcopy(context['scope']),
        raw_feedback_refs=[feedback_id], content=dict(rule=rule, origin=ORIGIN))
    columns = ([dict(name=p['field_id'], type=p['type']) for p in plan['projections']] if plan else
               [dict(name='record_id', type='text'), dict(name='quantity', type='integer'),
                dict(name='as_of_date', type='date')])
    return dict(schema_version=1, case_id=case_id, family_id='synthetic-domain-'+case_id,
        synthetic=True, origin=ORIGIN,
        generator_input=dict(requirement=requirement, registry=registry, prior_feedback=feedback,
            knowledge_proposals=[proposal], knowledge_context=context, parameters=values,
            scope_bindings=scope_bindings),
        sqlite_data=dict(origin=ORIGIN, tables=tables),
        evaluator_only=dict(columns=columns, reference_rows=rows, expected_pending=plan is None,
            correct_plan=plan, keys=['record_id'] if plan else [],
            pending_reason='historical_balance_unavailable' if plan is None else None,
            synthetic=True, business_approved=False))


def build_evidence_index(case):
    """Metadata only: pin all tables without reading fixture rows or answers."""
    inputs = case['generator_input']
    registry = inputs['registry']
    source_hash = registry['schema_sha256']
    terms = tuple(field['meaning'] for field in inputs['requirement']['fields'])
    records = []
    tables = []
    for resource in registry['resources']:
        name = resource['schema']+'.'+resource['table']
        tables.append(name)
        ref = 'schema:u9:table:'+name
        records.append(EvidenceRecord(ref, 'u9', resource['table'], resource['table'], '', terms, (), source_hash))
        for column in resource['columns']:
            records.append(EvidenceRecord(ref.replace(':table:', ':column:')+'.'+column['name'],
                'u9', column['name'], column['name'], ref, terms, (), source_hash))
    return NormalizedEvidenceIndex(1, tuple(records), {'u9':source_hash},
                                   {'selected_catalog_tables':tables})


def prepare_case_candidate(case):
    return prepare_candidates(case['generator_input']['requirement'], build_evidence_index(case), {},
                              table_budget=20, max_schema_records=5000)


def write_fixture_database(case, path):
    """Create a NEW local synthetic source; callers query it using SQLite mode=ro.

    Schema and rows are generic SQLite data, never evaluator plan SQL. Exclusive
    file creation prevents accidental replacement of a prior run or source.
    """
    path = Path(path).resolve()
    tables = case['sqlite_data']['tables']
    for table in tables:
        identifiers = [table['name']]+[column['name'] for column in table['columns']]
        if any(not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', identifier) for identifier in identifiers):
            raise ValueError('Synthetic fixture identifier required')
        if any(column['type'] not in {'text', 'integer', 'datetime'} for column in table['columns']):
            raise ValueError('Unsupported synthetic SQLite type')
        if any(len(row) != len(table['columns']) for row in table['rows']):
            raise ValueError('Synthetic fixture row shape changed')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb'):
        pass
    try:
        with closing(sqlite3.connect(path)) as db, db:
            for table in tables:
                definition=', '.join('"'+column['name']+'" '+column['type'].upper() for column in table['columns'])
                db.execute('CREATE TABLE "'+table['name']+'" ('+definition+')')
                placeholders=', '.join('?' for _ in table['columns'])
                db.executemany('INSERT INTO "'+table['name']+'" VALUES ('+placeholders+')', table['rows'])
        path.chmod(0o600)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path
