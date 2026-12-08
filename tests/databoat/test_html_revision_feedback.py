"""Synthetic revision API and current-shell checks; no enterprise or model calls."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from report_agent.portal.core import Portal, read
from tests.report_agent.test_html_portal import config, request, wait
from tests.report_agent.test_html_portal_http import service, call, login
from tests.report_agent.test_excel_import import workbook


def warning_report(tmp_path):
    cfg = config(tmp_path)
    cfg['workflow_mode'] = 'excel_it'
    portal = Portal(cfg)
    task = portal.create(request(), 'synthetic-member')
    portal.enqueue(task['id'], 'prepare', 'synthetic-member')
    wait(portal)
    detail = portal.detail(task['id'], 'it')
    refs = {option['name']: option['ref_id'] for option in detail['candidate']['column_options']}
    for field, column in [('order_number', 'Code'), ('amount', 'Amount')]:
        portal.answer(task['id'], dict(candidate_sha256=detail['candidate']['sha256'],
            field_id=field, ref_id=refs[column], decision='accepted', notes='Synthetic mapping',
            idempotency_key=field), {'role': 'it', 'reviewer': 'Synthetic member'})
    portal.enqueue(task['id'], 'generate', 'synthetic-member')
    wait(portal)
    detail = portal.detail(task['id'], 'it')
    assert detail['status'] == 'html_ready' and detail['warning_questions']
    assert not detail['confirmation']['approved_scopes']['it']
    return portal, task, detail


def test_warning_reply_reaches_revision_guidance_with_original_fingerprints(tmp_path):
    portal, task, parent = warning_report(tmp_path)
    question = parent['warning_questions'][0]
    answer = 'SYNTHETIC: use the verified amount excluding VAT.'
    portal.answer_warning(task['id'], dict(candidate_sha256=parent['candidate']['sha256'],
        bundle_sha256=parent['bundle_sha256'], warning_id=question['id'], role='finance',
        answer=answer, idempotency_key='warning-reply'),
        {'role': 'finance', 'reviewer': 'Synthetic finance'}, 'synthetic-finance')
    original = portal.detail(task['id'], 'it')

    child = portal.create({**request(), 'parent_id':task['id'], 'idempotency_key':'next-revision'},
                          'synthetic-member')
    child_task = portal.store.get(child['id'])
    directory, _ = portal._paths(child_task)
    requirement = read(directory / 'requirement.json')
    archived = read(directory / 'previous-feedback.json')
    assert archived['warning_answers'] == original['warning_answers']
    assert archived['automatic_approval'] is False
    guidance = [json.loads(item) for item in requirement['guidance']]
    forwarded = [entry for item in guidance for entry in item['previous_revision_feedback']
                 if entry.get('warning_id') == question['id']]
    assert len(forwarded) == 1, 'Saved warning reply must enter the new planning input'
    assert forwarded[0] == dict(role='finance', warning_id=question['id'], warning_text=question['text'],
                              answer=answer, candidate_sha256=parent['candidate']['sha256'],
                              bundle_sha256=parent['bundle_sha256'])
    assert 'Synthetic finance' not in json.dumps(guidance)
    assert portal.detail(child['id'], 'it')['confirmation'] is None

    portal.enqueue(child['id'], 'prepare', 'synthetic-member')
    wait(portal)
    new_detail = portal.detail(child['id'], 'it')
    assert new_detail['candidate']['sha256'] != parent['candidate']['sha256']
    assert not new_detail['confirmation']['answers']
    restored = Portal(portal.config)
    assert restored.detail(task['id'], 'it')['candidate']['sha256'] == parent['candidate']['sha256']
    assert restored.detail(task['id'], 'it')['warning_answers'] == original['warning_answers']
    assert restored.detail(child['id'], 'it')['candidate']['sha256'] == new_detail['candidate']['sha256']


def test_submission_preserves_scope_gate_and_explicit_confirmation_enables_full_delivery(tmp_path):
    portal, task, partial = warning_report(tmp_path)
    account = {'role':'it', 'reviewer':'Synthetic member'}
    portal.submit_report(task['id'], dict(candidate_sha256=partial['candidate']['sha256'],
        bundle_sha256=partial['bundle_sha256'], idempotency_key='submit-warning-html'), account)
    submitted = portal.detail(task['id'], 'it')
    assert submitted['submissions'] and not submitted['confirmation']['approved_scopes']['it']
    assert submitted['delivery_scope'] != 'full'
    with pytest.raises(ValueError, match='待确认'):
        portal.final_review(task['id'], dict(bundle_sha256=submitted['bundle_sha256'],
            decision='accepted', notes='SYNTHETIC acceptance', idempotency_key='premature-final'), account)

    portal.answer(task['id'], dict(candidate_sha256=submitted['candidate']['sha256'],
        decision='accepted', notes='SYNTHETIC explicit plan confirmation', idempotency_key='confirm-plan'), account)
    portal.enqueue(task['id'], 'generate', 'synthetic-member')
    wait(portal)
    full = portal.detail(task['id'], 'it')
    assert full['delivery_scope'] == 'full' and not full['pending']
    assert full['bundle_sha256'] != partial['bundle_sha256']
    assert portal.final_review(task['id'], dict(bundle_sha256=full['bundle_sha256'],
        decision='accepted', notes='SYNTHETIC acceptance', idempotency_key='explicit-final'), account)['saved']


def test_explicit_plan_confirmation_does_not_turn_truncated_results_into_full_delivery(tmp_path):
    from report_agent.requirements.workflow import _write
    portal, task, detail = warning_report(tmp_path)
    account = {'role':'it', 'reviewer':'Synthetic member'}
    directory, _ = portal._paths(portal.store.get(task['id']))
    job = read(directory / 'job.json')
    _write(directory / 'job.json', {**job, 'max_rows':1})
    portal.answer(task['id'], dict(candidate_sha256=detail['candidate']['sha256'], decision='accepted',
        notes='SYNTHETIC confirmation within this candidate only', idempotency_key='confirm'), account)
    portal.enqueue(task['id'], 'generate', 'synthetic-member')
    wait(portal)
    truncated = portal.detail(task['id'], 'it')
    assert truncated['row_count'] == 1 and truncated['delivery_scope'] == 'partial'
    with pytest.raises(ValueError, match='待确认'):
        portal.final_review(task['id'], dict(bundle_sha256=truncated['bundle_sha256'], decision='accepted',
            notes='SYNTHETIC truncated result cannot pass', idempotency_key='no-full-acceptance'), account)


def test_authenticated_excel_revision_api_keeps_parent_and_original_import(service):
    portal, port = service
    portal.config['workflow_mode'] = 'excel_it'
    cookie, csrf = login(port, 'it')
    code, imported, _ = call(port, 'POST', '/api/import-excel', workbook(), cookie=cookie, csrf=csrf)
    assert code == 201
    sheet = imported['sheets'][0]
    # Only upload/revision APIs are exercised; no queued model/query is run.
    portal.config['profiles']['sample']['example_fields'] = sheet['fields']
    body = {**request(), 'fields':sheet['fields'], 'excel_import':dict(filename=imported['filename'],
        sha256=imported['sha256'], sheet=sheet['name'], query_fields=[],
        field_ids=[field['id'] for field in sheet['fields']])}
    code, parent, _ = call(port, 'POST', '/api/tasks', body, cookie=cookie, csrf=csrf)
    assert code == 201
    code, child, _ = call(port, 'POST', '/api/tasks', {**body, 'parent_id':parent['id'],
        'idempotency_key':'new-revision', 'notes':'SYNTHETIC correction'}, cookie=cookie, csrf=csrf)
    assert code == 201 and child['report_id'] == parent['report_id'] and child['revision'] == 'r2'
    code, detail, _ = call(port, 'GET', '/api/tasks/' + child['id'], cookie=cookie)
    assert code == 200 and detail['parent_id'] == parent['id'] and detail['confirmation'] is None
    child_directory, _ = portal._paths(portal.store.get(child['id']))
    assert read(child_directory / 'excel-import.json')['sha256'] == imported['sha256']
    assert portal.store.get(parent['id'])['revision'] == 1


@pytest.mark.parametrize('action,scenario', [('submit', value) for value in
    ['partial', 'full', 'pending_partial', 'changed', 'bundle_changed', 'no_data', 'unauthorized']] +
    [('confirm', value) for value in ['success', 'changed', 'pending', 'unknown_scope', 'missing', 'no_data', 'unauthorized']])
def test_sample_submission_and_plan_confirmation_remain_separate_bound_actions(action, scenario):
    if not shutil.which('node'):
        pytest.skip('Node needed for current-shell interaction')
    source = (Path(__file__).resolve().parents[2] / 'report_agent/portal/assets/ui_flow.js').read_text(encoding='utf8')
    render = 'function renderExcelDetail(' + source.split('function renderExcelDetail(', 1)[1].split('const previousSetupExcel=', 1)[0]
    start = 'async function excelActionDetail('
    helpers = start + source.split(start, 1)[1].split('function renderExcelDetail(', 1)[0]
    harness = r'''
const assert=require('node:assert/strict');const scenario=SCENARIO,action=ACTION;
const element=()=>({children:[],dataset:{},append(...items){this.children.push(...items)},replaceChildren(){this.children=[]},setAttribute(){}});
const container=element(),$=()=>container,node=(tag,text)=>Object.assign(element(),{tag,text});
const button=(text,click)=>Object.assign(node('button',text),{click});const flat=n=>[n,...n.children.flatMap(flat)];
const state={session:{role:scenario==='unauthorized'?'guest':'finance'},flowBusy:{},unsaved:{}};
const simpleFieldPanel=()=>element(),reportWarnings=()=>[],excelFinalReview=()=>element(),excelApplied=()=>true;
const toast=()=>{},updateDetail=async()=>{};const crypto={randomUUID:()=>String(Math.random())};
const d={id:'task',title:'Synthetic report',status:'html_ready',delivery_scope:'partial',retrieval_status:'rows_available',
 candidate:{sha256:'candidate-a',field_recommendation:{},query_contract:{source_expression:'dbo.Orders'},planning_pending:[],missing:[]},
 requirement:{fields:[],scope:{organization:{state:'confirmed'}}},field_selection:{complete:true},
 confirmation:{approved_scopes:{it:[]}},bundle_sha256:'old-partial-bundle',report_url:'/report/task/index.html',jobs:[]};
if(scenario==='full'){d.delivery_scope='full';d.confirmation.approved_scopes.it=['report'];}
if(['pending','pending_partial'].includes(scenario))d.candidate.planning_pending=['Unresolved meaning'];
let reads=0;const calls=[];
const api=async(path,body)=>{calls.push([path,body]);
 if(path==='/api/tasks/task'&&body===undefined){reads++;const result=structuredClone(d);
  if(scenario==='changed')result.candidate.sha256='candidate-other';if(scenario==='bundle_changed')result.bundle_sha256='another-bundle';if(scenario==='unknown_scope')result.requirement.scope.organization.state='unknown';if(scenario==='missing')result.candidate.missing=[{code:'unverified_join'}];if(scenario==='no_data')result.retrieval_status='not_retrieved';return result;
 }
 if(path.endsWith('/answer')){assert.equal(action,'confirm');assert.equal(body.candidate_sha256,'candidate-a');assert.equal(body.decision,'accepted');assert(!body.field_id);return{saved:true};}
 if(path.endsWith('/generate')){assert.equal(action,'confirm');assert(calls.some(([path])=>path.endsWith('/answer')));return{job_id:'generation-job',state:'queued',new_job:true};}
 if(path.endsWith('/submit-report')){assert.equal(action,'submit');assert.equal(body.candidate_sha256,'candidate-a');assert.equal(body.bundle_sha256,d.bundle_sha256,'Submission must bind the exact HTML the user has seen');assert.equal(reads,1);return{saved:true,business_approved:false};}
 throw Error('Unexpected endpoint '+path);
};
renderExcelDetail(d);const control=flat(container).find(n=>action==='submit'?n.dataset.submit==='task':n.text==='确认方案并重新生成');assert(control,'Explicit plan confirmation needs its own small action');
if(action==='submit'&&['partial','pending_partial'].includes(scenario))assert.equal(control.text,'提交当前样本供检查');
(async()=>{let rejected=false;try{await control.click();}catch(error){rejected=true;}
 const submissions=calls.filter(([path])=>path.endsWith('/submit-report'));
 if(action==='submit'&&['partial','pending_partial','full'].includes(scenario)){assert(!rejected);assert.equal(submissions.length,1);assert.deepEqual(calls.filter(([,body])=>body).map(([path])=>path.split('/').at(-1)),['submit-report']);}
 else if(action==='confirm'&&scenario==='success'){assert(!rejected);assert.equal(submissions.length,0);assert.deepEqual(calls.filter(([,body])=>body).map(([path])=>path.split('/').at(-1)),['answer','generate']);}
 else{assert(rejected,'Unsafe/incomplete flow must stop');assert.equal(submissions.length,0);}
 if(['changed','bundle_changed','pending','unknown_scope','missing','no_data','unauthorized'].includes(scenario))assert(!calls.some(([path])=>path.endsWith('/answer')||path.endsWith('/generate')));
 assert(!state.flowBusy.task);
})().catch(error=>{console.error(error);process.exitCode=1});
'''.replace('SCENARIO', json.dumps(scenario)).replace('ACTION', json.dumps(action))
    result = subprocess.run(['node', '-e', helpers + render + harness], capture_output=True, text=True, encoding='utf8')
    assert result.returncode == 0, result.stderr


def test_current_excel_shell_opens_linked_revision_and_submits_parent_id():
    if not shutil.which('node'):
        pytest.skip('Node needed for current-shell interaction')
    assets = Path(__file__).resolve().parents[2] / 'report_agent/portal/assets'
    flow = (assets / 'ui_flow.js').read_text(encoding='utf8')
    app = (assets / 'app.js').read_text(encoding='utf8')
    render = 'function renderExcelDetail(' + flow.split('function renderExcelDetail(', 1)[1].split('const previousSetupExcel=', 1)[0]
    new_task = 'function newTask(' + app.split('function newTask(', 1)[1].split("$('#new-task')", 1)[0]
    submit = 'async function submitExcel(' + app.split('async function submitExcel(', 1)[1].split('function excelApplied(', 1)[0]
    harness = r'''
const assert=require('node:assert/strict');
const element=()=>({children:[],dataset:{},append(...items){this.children.push(...items)},replaceChildren(){this.children=[]},setAttribute(){}});
const container=element(),$=()=>container;
const node=(tag,text)=>Object.assign(element(),{tag,text});
const button=(text,click)=>Object.assign(node('button',text),{click});
const flat=n=>[n,...n.children.flatMap(flat)];
const state={flowBusy:{},unsaved:{},nonce:'synthetic-request',profiles:[{id:'sample'}]};
const simpleFieldPanel=()=>element(),reportWarnings=()=>[],excelFinalReview=()=>element(),excelApplied=()=>true,excelMode=()=>true;
let opened,posted,shownParent;const newExcelTask=parent=>{opened=parent;state.parent=parent.id};
const openTask=async id=>{shownParent=id};
const d={id:'parent-task',parent_id:'older-task',profile_id:'sample',title:'Synthetic report',status:'html_ready',
 candidate:{sha256:'parent-sha',field_recommendation:{}},requirement:{fields:[]},
 report_url:'/report/parent-task/index.html',jobs:[]};
renderExcelDetail(d);
const revision=flat(container).find(n=>n.tag==='button'&&n.text==='修改并建立下一版');
assert(revision,'Current Excel shell needs a linked next-revision action');
revision.click();assert.equal(opened,d);assert.equal(state.parent,d.id);
const previous=flat(container).find(n=>n.tag==='button'&&n.text==='查看上一版');
assert(previous,'Previous raw replies must remain reachable from the revision');previous.click();assert.equal(shownParent,d.parent_id);
assert(!flat(container).some(n=>n.text==='报表需求'),'Do not restore the removed requirements panel');
state.excelImport={filename:'synthetic.xlsx',sha256:'synthetic-import',sheets:[{name:'Sheet',fields:[{id:'amount',label:'金额',meaning:'amount'}]}]};
const form={elements:{sheet_name:{value:'Sheet'},profile_id:{value:'sample'},notes:{value:'Synthetic correction'}},
 querySelector:()=>({}),querySelectorAll:q=>q.includes('report_fields')?[{value:'amount'}]:[]};
const api=async(path,body)=>{assert.equal(path,'/api/tasks');posted=body;return{id:'child-task',preparation:{state:'queued'}}};
const toast=()=>{},refresh=async()=>{};
(async()=>{await submitExcel(form);assert.equal(posted.parent_id,d.id);assert.equal(posted.notes,'Synthetic correction');})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = subprocess.run(['node', '-e', render + new_task + submit + harness],
                            capture_output=True, text=True, encoding='utf8')
    assert result.returncode == 0, result.stderr
