import json
import sys

import pytest

from report_agent.evaluation.result_job import digest, run_job, write


def job(tmp_path, mode):
    cpt=tmp_path/'source.cpt'
    cpt.write_text('<WorkBook><TableDataMap><TableData name="ds1"><Query>SELECT 1 AS id</Query></TableData></TableDataMap></WorkBook>')
    broker=tmp_path/'broker.py'
    broker.write_text('''import argparse,json,time,sys
p=argparse.ArgumentParser();p.add_argument('--request');p.add_argument('--output');a=p.parse_args()
r=json.load(open(a.request));mode=sys.argv[0]
'''+{
        'exit':"json.dump({'state':'blocked','cpt_sha256':r['cpt_sha256'],'artifact_role':r['artifact_role'],'reason':'physical resource is not registered: password=SECRET SQL SELECT private','error_type':'ValueError'},open(a.output,'w'));sys.exit(7)",
        'timeout':"time.sleep(4)",
        'malformed':"open(a.output,'w').write('SECRET malformed receipt')",
        'wrong_binding':"json.dump({'state':'blocked','cpt_sha256':'wrong','artifact_role':r['artifact_role'],'reason':'physical resource is not registered SECRET'},open(a.output,'w'));sys.exit(3)",
        'blocked_zero':"json.dump({'state':'blocked','cpt_sha256':r['cpt_sha256'],'artifact_role':r['artifact_role'],'reason':'read-only rejection SECRET'},open(a.output,'w'))",
    }[mode])
    path=tmp_path/'job.json'
    write(path,{'case_id':'case','candidate_cpt':str(cpt),'reference_cpt':str(cpt),
        'candidate_sha256':digest(cpt),'reference_sha256':digest(cpt),'executor_command':[sys.executable,str(broker)],
        'executor_timeout_seconds':1,'context':{'target_id':'offline','data_version':'fixed','parameters':{}},
        'max_rows':10,'views':[{'id':'ds1','ordered':False}]})
    return path


@pytest.mark.parametrize('mode,category',[('exit','executor_nonzero_exit'),('timeout','executor_timeout'),('malformed','invalid_executor_receipt')])
def test_real_subprocess_failure_is_traceable_and_summary_redacted(tmp_path,mode,category):
    result=run_job(job(tmp_path,mode),tmp_path/'result',execute=True)
    assert result['score'] is None
    assert result['failure']['category']==category
    assert result['failure']['artifact_role']=='reference'
    assert result['failure']['cpt_sha256']==digest(tmp_path/'source.cpt')
    assert 'SECRET' not in json.dumps(result)
    assert 'SELECT private' not in json.dumps(result)
    diagnostic=tmp_path/'result'/result['failure']['diagnostic_artifact']
    assert digest(diagnostic)==result['failure']['diagnostic_sha256']
    assert not (tmp_path/'result'/'candidate-request.json').exists()
    if mode=='exit':
        assert result['failure']['broker_reason_code']=='unregistered_physical_resource'
        assert result['failure']['receipt_binding']=='matched'
        assert result['failure']['exit_code']==7


def test_other_views_continue_and_unknown_field_denominator_stays_unknown(tmp_path):
    path=job(tmp_path,'exit');payload=json.loads(path.read_text());payload['views'].append({'id':'ds2','ordered':False});write(path,payload)
    result=run_job(path,tmp_path/'result',execute=True)
    assert len(result['view_results'])==2
    assert all(v['failure']['category']=='executor_nonzero_exit' for v in result['view_results'])
    assert result['field_metrics']['expected_fields'] is None
    assert result['field_metrics']['known_expected_fields']==0
    assert result['field_metrics']['unknown_denominator_view_ids']==['ds1','ds2']
    assert result['score'] is None


def test_wrong_bound_broker_reason_is_never_promoted(tmp_path):
    result=run_job(job(tmp_path,'wrong_binding'),tmp_path/'result',execute=True)
    assert result['failure']['receipt_binding']=='missing_or_mismatched'
    assert 'broker_reason_code' not in result['failure']
    assert 'SECRET' not in json.dumps(result)


def test_zero_exit_blocked_receipt_has_bound_private_diagnostic(tmp_path):
    result=run_job(job(tmp_path,'blocked_zero'),tmp_path/'result',execute=True)
    assert result['failure']['category']=='invalid_executor_receipt'
    assert result['failure']['broker_reason_code']=='readonly_policy_rejection'
    assert result['failure']['skipped_roles']==['candidate','reference_after']
    assert 'SECRET' not in json.dumps(result)


@pytest.mark.parametrize('category,code,expected_category,expected_code',[
    ('sql_permission_denied','12400001','sql_permission_denied','12400001'),
    ('sql_permission_denied','token=SECRET','sql_permission_denied',None),
    ('SECRET arbitrary category','12400001',None,None),
    ('sql_unknown_column','1'*81,'sql_unknown_column',None),
    *[(category,'21300070',category,'21300070') for category in [
        'unregistered_physical_resource','unverified_connection_mapping','unmapped_view',
        'unsafe_reference_program','unsupported_static_parameters','reference_fingerprint_mismatch',
        'target_identity_mismatch','artifact_fingerprint_mismatch','unsupported_sql_function','preview_column_limit']],
    ('preview_column_limit','FR21300070','preview_column_limit','FR21300070'),
])
def test_preview_error_blocked_receipt_subprocess_integration(tmp_path,category,code,expected_category,expected_code):
    path=job(tmp_path,'exit');payload=json.loads(path.read_text())
    broker=tmp_path/'broker.py'
    broker.write_text('''import argparse,json,sys
from report_agent.connectors.preview_protocol import PreviewExecutionError
from report_agent.evaluation.registered_broker import blocked_receipt
p=argparse.ArgumentParser();p.add_argument('--request');p.add_argument('--output');a=p.parse_args()
r=json.load(open(a.request))
error=PreviewExecutionError('''+repr(category)+''',code='''+repr(code)+''',message='SECRET private SELECT business')
json.dump(blocked_receipt(r,error),open(a.output,'w'));sys.exit(1)
''')
    # Use module search path explicitly in the subprocess, with no enterprise setup.
    payload['executor_command']=[sys.executable,'-c',
        'import runpy,sys;sys.path.insert(0,'+repr(str(__import__('pathlib').Path(__file__).resolve().parents[2]))+');sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name="__main__")',str(broker)]
    payload['executor_timeout_seconds']=20;write(path,payload)
    result=run_job(path,tmp_path/'result',execute=True)
    failure=result['failure']
    assert failure.get('broker_category')==expected_category
    assert failure.get('upstream_code')==expected_code
    assert 'SECRET' not in json.dumps(result)
    diagnostic=json.loads((tmp_path/'result'/failure['diagnostic_artifact']).read_text())
    assert diagnostic['broker_diagnostics']['diagnostic']['server_message']=='SECRET private SELECT business'
