import hashlib,json
import pytest
from report_agent.review.delivery_review import summarize_current_review
from report_agent.review.delivery_review import summarize_unchanged_source_review
from report_agent.review.model_input import requirement_hash
from report_agent.review.reconcile import delivery_handoff

def artifacts():
    requirement={'report_id':'r','dataset_id':'dataset-003','dataset_name':'Example','source_u8_sql':'SELECT amount FROM old_table','parameter_names':[],'runtime_parameters':{}}
    execution={'execution_id':'candidate','probe_id':'candidate','status':'succeeded','row_count':7,'truncated':False,'columns':['amount'],'aggregates':{'private':'do not publish'},'result_ref':'protected://candidate','sql_sha256':'c'*64}
    checks=[{'check_id':'mapping','status':'inconclusive','execution_refs':['candidate'],'note':'pending','actual':'','expected':'','tolerance':'0'}]
    package={'report_id':'r','candidate_hash':'c'*64,'lineage_report':{'parent_cpt_sha256':'a'*64,'review_requirement_sha256':requirement_hash(requirement)},'candidate_execution':execution,'review_plan':{'report_id':'r','source':'independent','probes':[]},'probe_executions':[],'checks':checks}
    package['package_hash']=hashlib.sha256(json.dumps(package,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    result={'package_hash':package['package_hash'],'review_evidence':{'report_id':'r','verdict':'needs_human','execution_refs':['candidate']},'review_agent_gate':'inconclusive','delivery_handoff':delivery_handoff(checks,execution,'needs_human'),'candidate_sql_exposed':False,'generation_context_exposed':False,'database_accessed':False,'human_decision':'pending'}
    state={'candidate_sha256':'a'*64,'datasets':[{'ordinal':3,'name':'Example','current_state':'query_attached','sql_sha256':'b'*64}]}
    receipt={'parent_cpt_sha256':'a'*64,'source_template_sql_sha256':'b'*64,'compiled_sql_sha256':'c'*64,'status':'succeeded','row_count':7,'full_result_rows':7,'truncated':False,'count_observation_consistent':True,'columns':['amount'],'collected_at':'2026-10-31T00:00:00Z','database_modified':False}
    return state,3,receipt,package,result,requirement

def test_current_summary_is_scoped_and_never_human_approval():
    values=artifacts();summary=summarize_current_review(*values)
    assert summary['ordinal']==3 and summary['rows']==7
    assert summary['human_approval'] is False and summary['full_business_approval'] is False
    assert summary['pending_check_ids']==['mapping']
    assert 'private' not in json.dumps(summary) and 'old_table' not in json.dumps(summary)
    values[4]['delivery_handoff']['pending_check_ids'].append('later')
    assert summary['pending_check_ids']==['mapping']

@pytest.mark.parametrize('change',['cpt','sql','compiled','tamper','package_result','requirement','count','bool_count','columns','gate','handoff','exposure','dataset','duplicate_source','executed_count'])
def test_mismatched_receipts_cannot_be_presented_as_current(change):
    values=artifacts();state,ordinal,receipt,package,result,requirement=values
    if change=='cpt':receipt['parent_cpt_sha256']='d'*64
    if change=='sql':receipt['source_template_sql_sha256']='d'*64
    if change=='compiled':receipt['compiled_sql_sha256']='d'*64
    if change=='tamper':package['checks'][0]['status']='pass'
    if change=='package_result':result['package_hash']='d'*64
    if change=='requirement':requirement['runtime_parameters']={'dates':'different'}
    if change=='count':receipt['full_result_rows']=8
    if change=='bool_count':receipt['row_count']=True
    if change=='columns':receipt['columns']=['other']
    if change=='gate':result['review_agent_gate']='pass'
    if change=='handoff':result['delivery_handoff']['automatic_approval']=True
    if change=='exposure':result['candidate_sql_exposed']=True
    if change=='dataset':requirement['dataset_id']='dataset-004'
    if change=='duplicate_source':state['datasets']*=2
    if change=='executed_count':receipt['row_count']=receipt['full_result_rows']=8
    with pytest.raises(ValueError):summarize_current_review(*values)

def inherited_artifacts():
    values=artifacts();parent,ordinal,receipt,package,result,requirement=values
    before=b'<WorkBook><TableDataMap><TableData name="Other"><Query>SELECT 1</Query></TableData><TableData name="Example"><Query>SELECT amount FROM x</Query><Connection>same</Connection></TableData></TableDataMap><Report>same layout</Report></WorkBook>'
    after=before.replace(b'SELECT 1',b'SELECT 2')
    # The supplied source ordinal corresponds to its actual position in the map.
    parent['datasets'][0]['ordinal']=2;values=list(values);values[1]=2;requirement['dataset_id']='dataset-002'
    parent['candidate_sha256']=hashlib.sha256(before).hexdigest()
    parent['datasets'][0]['sql_sha256']=hashlib.sha256(b'SELECT amount FROM x').hexdigest()
    receipt.update(parent_cpt_sha256=parent['candidate_sha256'],source_template_sql_sha256=parent['datasets'][0]['sql_sha256'])
    package['lineage_report'].update(parent_cpt_sha256=parent['candidate_sha256'],review_requirement_sha256=requirement_hash(requirement))
    unsigned={k:v for k,v in package.items() if k!='package_hash'};package['package_hash']=hashlib.sha256(json.dumps(unsigned,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest();result['package_hash']=package['package_hash']
    current={'candidate_sha256':hashlib.sha256(after).hexdigest(),'datasets':[dict(parent['datasets'][0])]}
    return current,*values[1:],parent,before,after

def test_unchanged_source_can_explicitly_reuse_review_without_rewriting_receipts():
    args=inherited_artifacts();summary=summarize_unchanged_source_review(*args)
    assert summary['review_reused'] is True and summary['candidate_sha256']==args[0]['candidate_sha256']
    assert summary['reviewed_cpt_sha256']==args[-3]['candidate_sha256']
    assert summary['observed_at']=='2026-10-31T00:00:00Z'
    assert args[2]['parent_cpt_sha256']==args[-3]['candidate_sha256']
    assert summary['human_approval'] is False

@pytest.mark.parametrize('change',['query','connection','layout','current_fingerprint','parent_fingerprint'])
def test_source_review_inheritance_rejects_changes_outside_its_proven_scope(change):
    args=list(inherited_artifacts())
    if change in ('query','connection','layout'):
        old,new={'query':(b'SELECT amount FROM x',b'SELECT amount FROM y'),'connection':(b'>same</Connection>',b'>other</Connection>'),'layout':(b'same layout',b'changed layout')}[change]
        args[-1]=args[-1].replace(old,new);args[0]['candidate_sha256']=hashlib.sha256(args[-1]).hexdigest()
    if change=='current_fingerprint':args[0]['candidate_sha256']='f'*64
    if change=='parent_fingerprint':args[-3]['candidate_sha256']='f'*64
    with pytest.raises(ValueError):summarize_unchanged_source_review(*args)
