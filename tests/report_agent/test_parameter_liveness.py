import pytest
import hashlib
from report_agent.migration.unused_join import source_parameter_liveness

SQL="SELECT code,SUM(amount) total FROM (SELECT r.*,COALESCE(i.income,0) income FROM old r LEFT JOIN (SELECT id,SUM(cash) income FROM receipts WHERE dates<=@dates GROUP BY id) i ON r.id=i.id WHERE r.kind=@kind) q GROUP BY code"

def test_parameter_analysis_preserves_source_and_proves_only_dead_branch_parameters():
    result=source_parameter_liveness(SQL,['dates','kind'],'income')
    assert result['source_sql']==SQL
    assert result['active_parameters']==['kind']
    assert result['inactive_parameters']==['dates']
    assert result['execution_sql_rewritten'] is False

def test_date_used_in_live_source_filter_is_still_required():
    result=source_parameter_liveness(SQL.replace('r.kind=@kind','r.kind=@kind AND r.event_date<=@dates'),['dates','kind'],'income')
    assert result['active_parameters']==['dates','kind']
    assert result['inactive_parameters']==[]

def test_unknown_declared_parameter_cannot_be_called_inactive():
    with pytest.raises(ValueError,match='declared'):
        source_parameter_liveness(SQL,['dates','kind','missing'],'income')


def test_cpt_macro_analysis_preserves_source_and_rejects_unknown_expression():
    from report_agent.migration.unused_join import apply_source_parameter_usage
    macro='${if(len(cinvtype) == 0,\'\'," and cinvtype in (\'"+cinvtype+"\') ")}'
    sql=SQL.replace('r.kind=@kind',"r.deleted=0 "+macro).replace('@dates',"'${dates}'")
    source={'source_sql':sql,'source_sql_sha256':hashlib.sha256(sql.encode()).hexdigest(),'source_parameters':['dates','cinvtype']}
    contract={'original_sql_sha256':source['source_sql_sha256'],'unused_output':'income'}
    result=apply_source_parameter_usage(source,contract)
    assert result['source_sql']==sql
    assert result['source_parameters']==['cinvtype']
    assert result['source_declared_parameters']==['dates','cinvtype']
    with pytest.raises(ValueError,match='fingerprint'):
        apply_source_parameter_usage(source,{**contract,'original_sql_sha256':'wrong'})
    bad=sql.replace(macro,'${unknown(cinvtype)}')
    with pytest.raises(ValueError,match='unsupported'):
        apply_source_parameter_usage({**source,'source_sql':bad,'source_sql_sha256':hashlib.sha256(bad.encode()).hexdigest()},
                                     {**contract,'original_sql_sha256':hashlib.sha256(bad.encode()).hexdigest()})
