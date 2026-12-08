import pytest
import sqlglot
from report_agent.evaluation.result_types import infer_output_types
from report_agent.evaluation.registered_broker import serialize_query, convert
from report_agent.evaluation.result_equivalence import _cell, _table
from report_agent.evaluation.field_accuracy import _columns
from report_agent.evaluation.field_accuracy import compare_fields


def test_primary_field_score_compares_binary_values_and_keys():
    context={'target_id':'fixture','data_version':'fixed','parameters':{}}
    def receipt(sha, rows):
        return {'cpt_sha256':sha,'context':context,'complete':True,'truncated':False,
                'views':{'v':{'columns':[{'name':'picture','type':'binary'}],'rows':rows}}}
    for keys in [[],['picture']]:
        result=compare_fields(receipt('r',[['00FF'],['']]),receipt('c',[[''],['00FF']]),
            reference_sha='r',candidate_sha='c',context=context,views=[{'id':'v','keys':keys}])
        assert result['field_accuracy']==100
        assert result['correct_fields']==1
    result=compare_fields(receipt('r',[['00FF']]),receipt('c',[['00FE']]),
        reference_sha='r',candidate_sha='c',context=context,views=[{'id':'v'}])
    assert result['field_accuracy']==0


@pytest.mark.parametrize('physical', ['binary', 'varbinary', 'image'])
def test_binary_metadata_has_distinct_exact_contract(physical):
    assert infer_output_types('SELECT picture FROM dbo.Inventory', [
        {'TABLE_NAME':'Inventory','COLUMN_NAME':'picture','DATA_TYPE':physical}
    ]) == [{'name':'picture','type':'binary'}]


def test_binary_server_hex_preserves_zero_empty_null_and_non_ascii_bytes():
    cols=[{'name':'picture','type':'binary'}]
    sql=serialize_query(sqlglot.parse_one('SELECT picture FROM dbo.Inventory',read='tsql'),cols,5)
    assert 'CONVERT(VARCHAR(MAX), [picture], 2)' in sql
    result=convert([{'picture':'100FF80'},{'picture':'1'},{'picture':'0'}],cols)
    assert result['rows']==[['00FF80'],[''],[None]]
    _,rows=_table(result,5)
    assert _columns(result,5)[0]['picture'][1] is not None
    assert rows[0] != rows[1] != rows[2]
    assert _cell('00FF80','binary') != _cell('00FF80','text')


@pytest.mark.parametrize('value',['A','GG','00ff','0x00',' 00'])
def test_noncanonical_hex_is_rejected(value):
    with pytest.raises(ValueError):_cell(value,'binary')
    with pytest.raises(ValueError):convert([{'picture':'1'+value}],[{'name':'picture','type':'binary'}])
