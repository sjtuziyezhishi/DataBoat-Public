"""Complete-page scalar decoding stays distinct from the wide preview wire.

Synthetic fixtures exercise actual large report interfaces without enterprise SQL
or a caller-controlled switch disabling the normal framed transport header gate.
"""
from collections import Counter
import pytest
import sqlglot

from report_agent.evaluation import complete_relation as cr
from report_agent.evaluation import registered_broker as b
from report_agent.evaluation.wide_rows import TRANSPORT_COLUMN


def fixture(width):
    families = [
        ('text', None, '0'),
        ('text', '', '1'),
        ('text', '汉字😀:0\x00尾  ', '1汉字😀:0\x00尾  '),
        ('decimal', '-9007199254740993.123456789012345678', '1-9007199254740993.123456789012345678'),
        ('integer', 9223372036854775807, '19223372036854775807'),
        ('boolean', True, '11'),
        ('boolean', False, '10'),
        ('date', '2024-02-29', '12024-02-29'),
        ('datetime', '2026-11-12T03:04:05.1234567', '12026-11-12T03:04:05.1234567'),
        ('binary', '00017FFF80', '100017FFF80'),
        ('text', '字' * 9000 + '  ', '1' + '字' * 9000 + '  '),
    ]
    columns = [{'name': 'field_' + str(i), 'type': families[i % len(families)][0]} for i in range(width)]
    values = [families[i % len(families)][1] for i in range(width)]
    tags = [families[i % len(families)][2] for i in range(width)]
    return columns, values, tags


def complete_wire(tags):
    return ''.join(str(len(tag.encode('utf-16-le'))) + ':' + tag for tag in tags).encode('utf-16-le').hex().upper()


def preview_wire(tags):
    return ''.join(str(len(tag.encode('utf-16-le')) // 2) + ':' + tag for tag in tags)


@pytest.mark.parametrize('width', [80, 81, 250, 251, 371])
def test_exact_complete_page_roundtrip_beyond_normal_wide_threshold(width):
    columns, values, tags = fixture(width)
    assert cr.decode_row(complete_wire(tags), columns) == values
    # The exact complete-row decoder preserves already-decoded scalar headers;
    # it cannot infer a second preview frame solely because the schema is wide.
    assert b._convert_tagged_row(dict(zip([c['name'] for c in columns], tags)), columns) == values


@pytest.mark.parametrize('width', [81, 250, 371])
def test_normal_preview_still_requires_its_actual_framed_transport_header(width):
    columns, values, tags = fixture(width)
    scalar_tags = dict(zip([c['name'] for c in columns], tags))
    with pytest.raises(ValueError, match='Actual framed column schema changed'):
        b.convert([scalar_tags], columns)
    assert b.convert([{TRANSPORT_COLUMN: preview_wire(tags)}], columns) == {'columns': columns, 'rows': [values]}
    with pytest.raises(ValueError, match='Actual framed column schema changed'):
        b.convert([{'unexpected_transport': preview_wire(tags)}], columns)
    with pytest.raises(ValueError, match='Actual framed column schema changed'):
        b.convert([{TRANSPORT_COLUMN: preview_wire(tags), 'extra': '1value'}], columns)


@pytest.mark.parametrize('width', [81, 250, 371])
def test_complete_page_collection_keeps_wide_rows_and_true_multiplicities(width):
    columns, values, tags = fixture(width)
    key = complete_wire(tags); calls = []
    def fetch(query, limit):
        calls.append(query)
        assert limit == 2
        return [{cr.KEY: key, cr.COUNT: '3'}]
    relation = sqlglot.parse_one('SELECT ' + ','.join(c['name'] for c in columns) + ' FROM dbo.WideSource', read='tsql')
    result = cr.collect_complete_relation(relation, columns, fetch, page_rows=2, max_pages=2, expected_total=3)
    assert result['rows'] == [values] and result['row_multiplicities'] == [3]
    schema, whole, fields = cr.exact_relation_counters(result)
    assert len(schema) == width and sum(whole.values()) == 3
    assert fields['field_0'] == Counter({('null',): 3})
    assert result['complete_relation']['complete'] is True
    assert result['complete_relation']['row_association_preserved'] is True
    assert result['complete_relation']['hash_equality_used'] is False


@pytest.mark.parametrize('mutation', ['missing', 'extra', 'reordered', 'invalid_null', 'noncanonical_integer', 'bad_binary', 'bad_datetime'])
def test_scalar_adapter_retains_exact_headers_and_tagged_type_guards(mutation):
    columns, values, tags = fixture(81)
    row = dict(zip([c['name'] for c in columns], tags))
    if mutation == 'missing': row.pop('field_0')
    if mutation == 'extra': row['extra'] = '1value'
    if mutation == 'reordered': row = dict(reversed(list(row.items())))
    if mutation == 'invalid_null': row['field_0'] = '00'
    if mutation == 'noncanonical_integer': row['field_4'] = '101'
    if mutation == 'bad_binary': row['field_9'] = '1abcdef'
    if mutation == 'bad_datetime': row['field_8'] = '12026-11-12T03:04:05.12345678'
    with pytest.raises(ValueError): b._convert_tagged_row(row, columns)


@pytest.mark.parametrize('width', [81, 250, 371])
def test_wide_frame_truncation_and_extra_data_do_not_become_complete_rows(width):
    columns, values, tags = fixture(width)
    with pytest.raises(ValueError): cr.decode_row(complete_wire(tags)[:-4], columns)
    with pytest.raises(ValueError): cr.decode_row(complete_wire(tags) + '0000', columns)
    with pytest.raises(ValueError): b.convert([{TRANSPORT_COLUMN: preview_wire(tags)[:-1]}], columns)
    with pytest.raises(ValueError): b.convert([{TRANSPORT_COLUMN: preview_wire(tags) + '1:x'}], columns)
