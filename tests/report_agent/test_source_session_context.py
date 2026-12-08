import copy
import pytest
from report_agent.connectors.source_context import probe_source_context, _FIELDS, _SQL

ROW = ['source_db', 'synthetic-endpoint', 'Chinese_PRC_CI_AS', 'SQL_Latin1_General_CP1_CI_AS',
       '2026-01-02T03:04:05.123', '2026-01-01T19:04:05.123', 'us_english', 7, 100]


class Transport:
    def __init__(self):
        self.identity = {'connected': True, 'database': 'source_db'}
        self.packet = {'data': {'columns': [{'columnName': name} for name in _FIELDS], 'rows': [copy.copy(ROW)]}}
        self.calls = []
    def preflight(self): return self.identity
    def _preview(self, sql, limit):
        self.calls.append((sql, limit)); return self.packet


def test_source_context_is_one_fixed_metadata_select_with_explicit_database_identity():
    transport = Transport(); result = probe_source_context(transport, database='source_db', expected_address='synthetic-endpoint')
    assert transport.calls == [(_SQL, 1)]
    assert result['context']['database_collation'] != result['context']['tempdb_collation']
    assert result['context']['date_first'] == 7
    assert result['database_modified'] is False
    assert result['source_data_snapshot_consistency_verified'] is False


@pytest.mark.parametrize('database', ['other', "source_db'; DROP DATABASE t", ''])
def test_invalid_database_never_issues_metadata_query(database):
    transport = Transport()
    with pytest.raises(ValueError): probe_source_context(transport, database=database, expected_address='synthetic-endpoint')
    assert not transport.calls


@pytest.mark.parametrize(('column', 'value'), [(0, 'other'), (1, 'other-endpoint'), (2, 'bad;SQL'), (4, 'bad clock'),
                                             (5, '2026-19-01T19:04:05'), (6, ''), (7, 8)])
def test_invalid_metadata_never_establishes_source_context(column, value):
    transport = Transport(); transport.packet['data']['rows'][0][column] = value
    with pytest.raises(ValueError): probe_source_context(transport, database='source_db', expected_address='synthetic-endpoint')


def test_extra_or_missing_rows_and_columns_are_not_accepted():
    for mutation in ['empty', 'extra', 'columns']:
        transport = Transport()
        if mutation == 'empty': transport.packet['data']['rows'] = []
        elif mutation == 'extra': transport.packet['data']['rows'] *= 2
        else: transport.packet['data']['columns'][0]['columnName'] = 'unknown'
        with pytest.raises(ValueError): probe_source_context(transport, database='source_db', expected_address='synthetic-endpoint')


@pytest.mark.parametrize('bad', [None, 'wrong_endpoint', 'date_format', 'null_option', 'bad_option'])
def test_session_options_pin_identity_and_refuse_unknown_semantics(bad):
    from report_agent.connectors.source_context import probe_source_session_options, _OPTION_FIELDS
    transport = Transport()
    row = ['source_db', 'synthetic-endpoint', 'ymd', 1, 1, 1, 0, 1, 0, 1, 0]
    transport.packet = {'data': {'columns': [{'columnName': n} for n in _OPTION_FIELDS], 'rows': [row]}}
    if bad == 'wrong_endpoint': row[1] = 'other'
    if bad == 'date_format': row[2] = 'unknown'
    if bad == 'null_option': row[3] = None
    if bad == 'bad_option': row[4] = 2
    if bad is None:
        result = probe_source_session_options(transport, database='source_db', expected_address='synthetic-endpoint')
        assert result['context']['date_format'] == 'ymd'
        assert result['context']['arithabort'] == 0
        assert result['source_data_snapshot_consistency_verified'] is False
    else:
        with pytest.raises(ValueError):
            probe_source_session_options(transport, database='source_db', expected_address='synthetic-endpoint')
