import hashlib
import pytest
from report_agent.connectors.registered_catalog import probe_registered_columns, _FIELDS


class Transport:
    def __init__(self):
        self.calls = []
        self.rows = [['items', 'id', 'int', 10, 0, 1, 'NO']]

    def preflight(self):
        self.calls.append('preflight')
        return {'connected': True, 'database': 'warehouse'}

    def _preview(self, sql, limit):
        self.calls.append((sql, limit))
        return {'data': {'columns': [{'columnName': k} for k in _FIELDS], 'rows': self.rows}}


def probe(transport, **kwargs):
    return probe_registered_columns(transport, kwargs.get('database', 'portal'),
                                    kwargs.get('tables', ['items']),
                                    kwargs.get('approved_databases', ['portal']),
                                    kwargs.get('max_rows', 10))


def test_fixed_metadata_capture_receipt():
    transport = Transport()
    result = probe(transport)
    assert result['complete'] and not result['database_modified']
    assert result['identity']['database'] == 'warehouse'
    assert result['query_sha256'] == hashlib.sha256(result['sql'].encode()).hexdigest()
    assert len(result['capture_sha256']) == 64 and result['collected_at']
    assert 'FROM [portal].INFORMATION_SCHEMA.COLUMNS' in result['sql']
    assert transport.calls == ['preflight', (result['sql'], 11)]


def test_fixed_metadata_keeps_actual_permission_failure_category():
    from report_agent.connectors.preview_protocol import PreviewExecutionError
    transport=Transport();transport._preview=lambda *args:{'errorCode':'400','errorMsg':'SELECT permission denied'}
    with pytest.raises(PreviewExecutionError) as error:probe(transport)
    assert error.value.diagnostic['category']=='sql_permission_denied'


@pytest.mark.parametrize('kwargs', [
    {'database': 'unknown'}, {'database': "portal]; DELETE FROM x--"},
    {'tables': ["items' OR 1=1--"]}, {'tables': ['dbo.items']},
    {'tables': []}, {'tables': ['items']*51}, {'tables': ['items', 'ITEMS']},
    {'max_rows': 5001}, {'max_rows': 0}, {'max_rows': True},
    {'approved_databases': 'portal'},
])
def test_bad_inputs_fail_before_transport(kwargs):
    transport = Transport()
    with pytest.raises(ValueError):
        probe(transport, **kwargs)
    assert transport.calls == []


@pytest.mark.parametrize('rows', [
    [], [['other', 'id', 'int', 10, 0, 1, 'NO']],
    [['items', 'id', 'int', 10, 0, 1, 'NO']]*2,
    [['items', 'id', 'int', 10, 0, 1, 'NO'], ['items', 'value', 'int', 10, 0, 1, 'NO']],
    [['items', 'id', 'int', '010', 0, 1, 'NO']],
    [['items', 'id', 'int', 10, 0, 1]],
])
def test_incomplete_or_bad_rows_fail(rows):
    transport = Transport()
    transport.rows = rows
    with pytest.raises(ValueError):
        probe(transport)


def test_sentinel_and_wrong_packet():
    transport = Transport()
    transport.rows *= 2
    with pytest.raises(ValueError, match='sentinel'):
        probe(transport, max_rows=1)
    transport._preview = lambda *_: {'data': {'columns': [], 'rows': []}}
    with pytest.raises(ValueError, match='columns'):
        probe(transport)


def test_dropped_column_ordinal_gaps_are_valid_and_sorted():
    transport = Transport()
    transport.rows = [['items', 'value', 'int', 10, 0, 3, 'YES'],
                      ['items', 'id', 'int', 10, 0, 1, 'NO']]
    result = probe(transport)
    assert result['complete']
    assert [row['ORDINAL_POSITION'] for row in result['rows']] == [1, 3]


def test_preflight_failure_prevents_preview():
    transport = Transport()
    transport.preflight = lambda: {'connected': False}
    with pytest.raises(ValueError, match='preflight'):
        probe(transport)
    assert transport.calls == []


def test_finereport_exact_integer_string_metadata_packet():
    transport=Transport()
    transport.rows=[['items','id','int','10','0','1','NO'],
                    ['items','price','decimal','18','2','3','YES'],
                    ['items','name','nvarchar',None,None,'4','YES']]
    result=probe(transport)
    assert result['complete'] is True
    assert [r['ORDINAL_POSITION'] for r in result['rows']]==[1,3,4]
    assert result['rows'][1]['NUMERIC_PRECISION']==18
    assert result['rows'][1]['NUMERIC_SCALE']==2
    assert result['rows'][2]['NUMERIC_PRECISION'] is None


def test_explicit_null_token_is_selected_and_decoded_without_accepting_blank():
    transport=Transport()
    transport.rows=[['items','name','nvarchar','__METADATA_NULL__','__METADATA_NULL__','1','YES']]
    result=probe(transport)
    assert result['rows'][0]['NUMERIC_PRECISION'] is None
    assert result['rows'][0]['NUMERIC_SCALE'] is None
    assert "COALESCE(CAST(NUMERIC_PRECISION AS varchar(3)), '__METADATA_NULL__') AS NUMERIC_PRECISION" in result['sql']
    transport.rows[0][3]=''
    with pytest.raises(ValueError):probe(transport)


@pytest.mark.parametrize('field,value',[
    (5,'0'),(5,'01'),(5,'-1'),(5,'+1'),(5,'1.0'),(5,'1e0'),(5,' 1'),(5,'1 '),
    (5,'2147483648'),(5,True),(5,1.0),(5,None),(5,'١'),
    (3,'256'),(3,-1),(3,'00'),(3,'NaN'),(4,'-1'),(4,0.0),(4,False),
])
def test_noncanonical_or_out_of_range_metadata_integer_rejected(field,value):
    transport=Transport();transport.rows[0][field]=value
    with pytest.raises(ValueError):probe(transport)
