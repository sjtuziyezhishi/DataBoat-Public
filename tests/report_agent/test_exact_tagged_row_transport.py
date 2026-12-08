"""Exact relation and physical wide-row transports share only typed decoding."""
import pytest

from report_agent.evaluation.complete_relation import decode_row
from report_agent.evaluation.registered_broker import convert
from report_agent.evaluation.wide_rows import TRANSPORT_COLUMN, WIDE_THRESHOLD


def exact_key(tags):
    return ''.join(str(len(tag.encode('utf-16le'))) + ':' + tag
                   for tag in tags).encode('utf-16le').hex().upper()


def columns(count):
    return [{'name': 'field_' + str(i), 'type': 'text'} for i in range(count)]


@pytest.mark.parametrize('count', [WIDE_THRESHOLD + 1, 300])
def test_wide_exact_relation_decodes_without_a_second_transport(count):
    contract = columns(count)
    kinds = ['integer', 'decimal', 'boolean', 'binary', 'date', 'datetime', 'text']
    tags = ['1123', '11.2300', '11', '100AF', '12026-11-12',
            '12026-11-12T01:02:03.1234567', '0']
    for column, kind in zip(contract, kinds):
        column['type'] = kind
    tags += ['1:😀value ' for _ in range(count - len(tags))]
    values = decode_row(exact_key(tags), contract)
    assert values[:7] == [123, '1.2300', True, '00AF', '2026-11-12',
                          '2026-11-12T01:02:03.1234567', None]
    assert values[7:] == [':😀value '] * (count - 7)


@pytest.mark.parametrize('kind,tag,reason', [
    ('text', '2value', 'Null tag'), ('text', '0extra', 'Null tag'),
    ('integer', '101', 'Noncanonical integer'), ('decimal', '1NaN', 'Invalid decimal'),
    ('boolean', '12', 'Invalid bit'), ('binary', '1af', 'Noncanonical binary'),
    ('date', '12026-99-12', 'month'),
    ('datetime', '12026-11-12T01:02:03.12345678', 'Exact extended ISO'),
])
def test_wide_exact_relation_still_rejects_invalid_tags_and_values(kind, tag, reason):
    contract = columns(WIDE_THRESHOLD + 1)
    contract[0]['type'] = kind
    with pytest.raises(ValueError, match=reason):
        decode_row(exact_key([tag] + ['1value'] * WIDE_THRESHOLD), contract)


def test_physical_wide_transport_still_requires_its_single_framed_column():
    contract = columns(WIDE_THRESHOLD + 1)
    tagged = {column['name']: '1value' for column in contract}
    with pytest.raises(ValueError, match='Actual framed column schema changed'):
        convert([tagged], contract)
    framed = ''.join(str(len(tag.encode('utf-16le')) // 2) + ':' + tag
                     for tag in tagged.values())
    assert convert([{TRANSPORT_COLUMN: framed}], contract)['rows'] == [['value'] * len(contract)]


def test_narrow_physical_schema_and_order_checks_remain_strict():
    contract = columns(2)
    with pytest.raises(ValueError, match='Actual column schema changed'):
        convert([{'field_1': '1second', 'field_0': '1first'}], contract)
