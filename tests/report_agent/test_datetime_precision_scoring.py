import pytest
import copy
from report_agent.evaluation.result_equivalence import _cell,compare_receipts
from report_agent.evaluation.field_accuracy import compare_fields


def test_seventh_datetime_digit_is_part_of_the_answer():
    assert _cell('2026-11-11T12:34:56.1234567','datetime')!=_cell('2026-11-11T12:34:56.1234568','datetime')


def test_trailing_zero_precision_does_not_change_datetime_value():
    assert _cell('2026-11-11T12:34:56.1','datetime')==_cell('2026-11-11T12:34:56.1000000','datetime')
    assert _cell('2026-11-11T12:34:56','datetime')==_cell('2026-11-11T12:34:56.0000000','datetime')


def test_more_than_sql_server_precision_is_not_rounded():
    with pytest.raises(ValueError):_cell('2026-11-11T12:34:56.12345678','datetime')


def test_field_score_counts_a_changed_seventh_digit_as_wrong():
    context={'target_id':'synthetic','data_version':'frozen','parameters':{}}
    reference={'cpt_sha256':'ref','context':context,'complete':True,'truncated':False,
        'views':{'v':{'columns':[{'name':'occurred','type':'datetime'}],'rows':[['2026-11-11T12:34:56.1234567']]}}}
    candidate=copy.deepcopy(reference);candidate['cpt_sha256']='candidate'
    candidate['views']['v']['rows']=[['2026-11-11T12:34:56.1234568']]
    args={'reference_sha':'ref','candidate_sha':'candidate','context':context,'views':[{'id':'v'}],'max_rows':5}
    assert compare_fields(reference,candidate,**args)['field_accuracy']==0
    assert compare_receipts(reference,candidate,**args)['score']==0
