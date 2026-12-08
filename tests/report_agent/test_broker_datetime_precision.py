from report_agent.evaluation.registered_broker import convert
from report_agent.evaluation.result_equivalence import compare_receipts
from report_agent.evaluation.field_accuracy import compare_fields


def table(value):
    return convert([{'stamp': '1' + value}], [{'name': 'stamp', 'type': 'datetime'}])


def test_sql_serialized_seventh_fraction_digit_is_preserved():
    value = '2026-01-02T03:04:05.1234567'
    assert table(value)['rows'] == [[value]]
    assert table('2026-01-02T03:04:05.1234560')['rows'] == [['2026-01-02T03:04:05.123456']]


def test_submicrosecond_difference_reaches_both_value_comparators():
    context = {'target_id': 'synthetic', 'data_version': 'fixed', 'parameters': {}}
    a = {'cpt_sha256': 'r', 'context': context, 'complete': True, 'truncated': False,
         'views': {'v': table('2026-01-02T03:04:05.1234567')}}
    b = {'cpt_sha256': 'c', 'context': context, 'complete': True, 'truncated': False,
         'views': {'v': table('2026-01-02T03:04:05.1234568')}}
    arguments = {'reference_sha': 'r', 'candidate_sha': 'c', 'context': context,
                 'views': [{'id': 'v'}]}
    assert compare_receipts(a, b, **arguments)['score'] == 0
    fields = compare_fields(a, b, **arguments)
    assert fields['evaluated_fields'] == 1
    assert fields['correct_fields'] == 0 and fields['field_accuracy'] == 0
