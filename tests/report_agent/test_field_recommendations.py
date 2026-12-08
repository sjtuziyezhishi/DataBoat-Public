from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import pytest
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.demo import build_demo
from report_agent.requirements.candidates import prepare_candidates
from report_agent.evidence.index import NormalizedEvidenceIndex


def inputs(tmp_path):
    import json
    build_demo(tmp_path/'demo')
    root=tmp_path/'demo'
    requirement=json.loads((root/'requirement.json').read_text(encoding='utf8'))
    candidate=prepare_candidates(requirement,NormalizedEvidenceIndex.load(root/'index.json'),{})
    return requirement,candidate


def test_agent_shortlist_preserves_order_and_reasons_without_approving(tmp_path):
    from report_agent.requirements.generation import recommend_fields
    from report_agent.requirements.field_selection import column_options
    requirement,candidate=inputs(tmp_path)
    options=column_options(candidate);refs=[o['ref_id'] for o in options]
    class Client:
        def invoke(self,stage,instructions,payload,schema):
            assert stage=='requirements_candidates'
            assert 'credentials' not in payload
            return SimpleNamespace(data={'fields':[{'field_id':f['id'],'candidates':[
                {'ref_id':refs[-1],'reason':'Relevant registered column'},
                {'ref_id':refs[0],'reason':'Alternative interpretation'}],
                'pending':['Need IT verification']} for f in requirement['fields']]},usage={'input_tokens':10,'output_tokens':5})
    before=deepcopy(candidate)
    result=recommend_fields(requirement,candidate,Client())
    assert result['candidate_sha256']==candidate['sha256']
    assert [r['ref_id'] for r in result['fields'][0]['candidates']]==[refs[-1],refs[0]]
    assert result['automatic_approval'] is False
    assert result['usage']['input_tokens']==10
    assert candidate==before


@pytest.mark.parametrize('kind',['unknown_ref','duplicate_ref','too_many','missing_field','empty_reason'])
def test_agent_cannot_invent_or_overflow_shortlist(tmp_path,kind):
    from report_agent.requirements.generation import recommend_fields
    from report_agent.requirements.field_selection import column_options
    requirement,candidate=inputs(tmp_path);ref=column_options(candidate)[0]['ref_id']
    rows=[{'field_id':f['id'],'candidates':[{'ref_id':ref,'reason':'Matching semantics'}],'pending':[]} for f in requirement['fields']]
    if kind=='unknown_ref':rows[0]['candidates'][0]['ref_id']='schema:u9:column:dbo.Invented.Secret'
    if kind=='duplicate_ref':rows[0]['candidates']*=2
    if kind=='too_many':rows[0]['candidates']*=6
    if kind=='missing_field':rows.pop()
    if kind=='empty_reason':rows[0]['candidates'][0]['reason']=''
    class Client:
        def invoke(self,*args):return SimpleNamespace(data={'fields':rows},usage={})
    with pytest.raises(ValueError):recommend_fields(requirement,candidate,Client())


def test_portal_excel_initial_prepare_calls_live_ranking(tmp_path,monkeypatch):
    import report_agent.portal.core as core
    from tests.report_agent.test_html_portal import config,request
    cfg=config(tmp_path);cfg['workflow_mode']='excel_it'
    p=core.Portal(cfg);t=p.create(request(),'user');task=p.store.get(t['id'])
    task['data']['synthetic']=False
    calls=[]
    def run(*args,**kwargs):calls.append(kwargs);return {'state':'awaiting_confirmation'}
    monkeypatch.setattr(core,'run_job',run)
    p._run(task,'prepare')
    assert calls==[{'stage':'prepare','live':True}]


def test_excel_workflow_ranks_once_before_sql_and_retains_name_matches(tmp_path):
    import json
    from report_agent.requirements.workflow import run_job
    from report_agent.requirements.field_selection import column_options
    requirement,candidate=inputs(tmp_path)
    root=tmp_path/'demo';job=json.loads((root/'job.json').read_text(encoding='utf8'))
    job.update(workflow_mode='excel_it',output='ranked-runs',model={'name':'TEST_ONLY'})
    (root/'ranked-job.json').write_text(json.dumps(job),encoding='utf8')
    refs=[o['ref_id'] for o in column_options(candidate)];calls=[]
    class Client:
        def invoke(self,stage,*args):
            calls.append(stage)
            return SimpleNamespace(data={'fields':[{'field_id':f['id'],'candidates':[
                {'ref_id':refs[-1],'reason':'Candidate to verify'}],'pending':[]} for f in requirement['fields']]},usage={})
    initial=run_job(root/'ranked-job.json',stage='prepare')
    initial_candidate=json.loads(Path(initial['candidate']).read_text(encoding='utf8'))
    from report_agent.requirements.confirmation import ConfirmationStore
    from report_agent.requirements.field_selection import questions
    q=next(q for q in questions(initial_candidate) if q['question_id']=='field-order_number-it')
    ConfirmationStore(root/'confirmations.sqlite').append_answer(requirement['report_id'],requirement['revision_id'],
        artifact_hash(requirement),initial_candidate['sha256'],q['question_id'],q['revision'],'it','SYSTEM_TEST_IT',
        'accepted','Original annotation must remain',['field:order_number'],'original-choice',
        selection={'field_id':'order_number','ref_id':refs[0]})
    result=run_job(root/'ranked-job.json',stage='prepare',client=Client())
    assert result['state']=='awaiting_confirmation'
    saved=json.loads(Path(result['candidate']).read_text(encoding='utf8'))
    assert saved['field_recommendation']['origin']=='agent'
    assert saved['fields'][0]['alternatives'][0]['reason']=='Candidate to verify'
    assert 'metadata_alternatives' in saved['fields'][0]
    assert saved['field_selection_evidence'][0]['notes']=='Original annotation must remain'
    assert 'query_contract' not in saved and not saved.get('selected_fields')
    run_job(root/'ranked-job.json',stage='prepare',client=Client())
    assert calls==['requirements_candidates']


def test_ui_choice_modes_rank_fuzzy_and_show_full_alphabetical_catalog():
    import json,shutil,subprocess
    from pathlib import Path
    if not shutil.which('node'):pytest.skip('Node required for frontend pure-function check')
    path=Path(__file__).resolve().parents[2]/'report_agent/portal/assets/app.js'
    code=path.read_text(encoding='utf8').split('function excelModeChoices(',1)[1].split('function excelFieldPanel(',1)[0]
    script='const assert=require("node:assert/strict");function excelModeChoices('+code+'''
    const opts=['Zulu','Code','Alpha','Name'].map(x=>({ref_id:x,name:x,table:'dbo.T'}));
    const c={field_recommendation:{origin:'agent'},column_options:opts,fields:[{field_id:'f',
      alternatives:[{ref_id:'Zulu',rank:1,reason:'meaning'},{ref_id:'Code',rank:2,reason:'another'}],
      metadata_alternatives:[{ref_id:'Name'},{ref_id:'Code'}]}]};
    assert.deepEqual(excelModeChoices(c,'f','agent').map(x=>x.ref_id),['Zulu','Code']);
    assert.equal(excelModeChoices(c,'f','agent')[0].reason,'meaning');
    assert.deepEqual(excelModeChoices(c,'f','name').map(x=>x.ref_id),['Name','Code']);
    assert.deepEqual(excelModeChoices(c,'f','all').map(x=>x.ref_id),['Alpha','Code','Name','Zulu']);
    assert.equal(excelModeChoices(c,'f','manual','Cdoe')[0].ref_id,'Code');
    assert.equal(excelModeChoices(c,'f','manual','').length,0);
    assert.equal(excelModeChoices(c,'f','manual','no_such_field').length,0);
    c.column_options=Array.from({length:110},(_,i)=>({ref_id:String(i),name:'Column'+String(109-i).padStart(3,'0'),table:'dbo.T'}));
    assert.equal(excelModeChoices(c,'f','all').length,110);
    assert.equal(excelModeChoices(c,'f','all')[0].name,'Column000');
    '''
    subprocess.run(['node','-e',script],check=True,capture_output=True,text=True)


def test_field_picker_switches_visible_options_and_saves_manual_suggestion():
    import shutil,subprocess
    if not shutil.which('node'):pytest.skip('Node required for frontend interaction check')
    path=Path(__file__).resolve().parents[2]/'report_agent/portal/assets/app.js'
    code='function excelModeChoices('+path.read_text(encoding='utf8').split('function excelModeChoices(',1)[1].split('function excelFinalReview(',1)[0]
    harness='''const assert=require('node:assert/strict');
    class Element {constructor(tag,text){this.tag=tag;this.textContent=text;this.children=[];this.events={};this.attrs={};this.value='';}
     append(...items){this.children.push(...items);}replaceChildren(...items){this.children=items;}
     setAttribute(k,v){this.attrs[k]=v;}addEventListener(k,fn){this.events[k]=fn;}}
    const node=(tag,text)=>new Element(tag,text),state={fieldDrafts:{},fieldModes:{},detailKey:'',session:{role:'it'}};
    const button=(text,fn)=>{const b=node('button',text);b.events.click=fn;return b;};
    let submitted,failField='';const submissions=[];const api=async(path,body)=>{submitted=body;submissions.push(body);if(body.field_id===failField)throw Error('Test delivery failure');return {saved:true};},toast=()=>{},updateDetail=async()=>{};
    const crypto={randomUUID:()=> 'synthetic-test-id'};
    '''
    exercise='''
    (async()=>{
     const c={field_recommendation:{origin:'agent'},fields:[{field_id:'f',alternatives:[{ref_id:'Code',rank:1,reason:'why'}],metadata_alternatives:[{ref_id:'Name'}]}],
      column_options:['Zulu','Code','Alpha','Name'].map(x=>({ref_id:x,name:x,table:'dbo.Items'}))};
     const panel=excelFieldPanel({id:'test',status:'awaiting_confirmation',candidate:c,requirement:{fields:[{id:'f',label:'物料编码',meaning:'物料编码'}]},field_selection:{roles:{it:{}}}});
     const flat=n=>[n,...n.children.flatMap(flat)],all=flat(panel),byLabel=l=>all.find(n=>n.attrs['aria-label']===l);
     const method=byLabel('物料编码 查找方式'),select=byLabel('物料编码 选择字段'),manual=byLabel('物料编码 手动输入');
     const refs=()=>select.children.map(o=>o.value).filter(v=>v&&!v.startsWith('__'));
     assert.equal(method.value,'agent');assert.deepEqual(refs(),['Code']);
     assert.equal(select.children.find(o=>o.value==='Code').textContent,'1. dbo.Items.Code');
     assert.equal(select.value,'Code');assert.equal(submitted,undefined);assert.ok(all.some(n=>n.tag==='code'&&n.textContent==='dbo.Items.Code'));assert.equal(select.title,'dbo.Items.Code');
     const old=excelFieldPanel({id:'existing',status:'awaiting_confirmation',candidate:c,requirement:{fields:[{id:'f',label:'物料编码'}]},field_selection:{roles:{it:{f:{decision:'accepted',selection:{ref_id:'Name'},notes:'keep'}}}}});
     assert.equal(flat(old).find(n=>n.attrs['aria-label']==='物料编码 选择字段').value,'Name');
     method.value='name';method.events.change();assert.deepEqual(refs(),['Name']);
     method.value='all';method.events.change();assert.deepEqual(refs(),['Alpha','Code','Name','Zulu']);
     method.value='manual';method.events.change();assert.equal(manual.hidden,false);
     manual.value='Cdoe';manual.events.input();assert.deepEqual(refs(),['Code']);
     select.value='Code';select.events.change();assert.equal(manual.value,'dbo.Items.Code');
     await all.find(n=>n.tag==='button'&&n.textContent==='保存标注').events.click();assert.equal(submitted.manual_field,'dbo.Items.Code');assert.equal(submitted.ref_id,undefined);
     const two={...c,fields:[...c.fields,{...c.fields[0],field_id:'g'}]};
     const batch=excelFieldPanel({id:'bulk',status:'awaiting_confirmation',candidate:two,requirement:{fields:[{id:'f',label:'字段一'},{id:'g',label:'字段二'}]},field_selection:{roles:{it:{}}}});
     const bulk=flat(batch).find(n=>n.tag==='button'&&n.textContent==='保存全部标注');assert.ok(bulk);
     const before=submissions.length;await bulk.events.click();assert.equal(submissions.length-before,2);
     assert.deepEqual(submissions.slice(-2).map(b=>b.field_id),['f','g']);assert.ok(submissions.slice(-2).every(b=>b.ref_id==='Code'));
     failField='g';await bulk.events.click();assert.equal(state.savingFields,false);assert.equal(bulk.disabled,false);assert.ok(state.fieldDrafts['bulk:it:g']);assert.equal(state.fieldDrafts['bulk:it:f'],undefined);assert.ok(state.batchResults.bulk.includes('未保存 1 项'));
    })().catch(e=>{console.error(e);process.exitCode=1;});
    '''
    subprocess.run(['node','-e',harness+code+exercise],check=True,capture_output=True,text=True)


def test_it_plan_panel_shows_actual_fields_joins_filters_and_pending():
    import shutil,subprocess
    if not shutil.which('node'):pytest.skip('Node required')
    path=Path(__file__).resolve().parents[2]/'report_agent/portal/assets/app.js'
    code='function excelPlanPanel('+path.read_text(encoding='utf8').split('function excelPlanPanel(',1)[1].split('function excelModeChoices(',1)[0]
    script='''const assert=require('node:assert/strict');const node=(tag,text)=>({tag,textContent:text,children:[],append(...x){this.children.push(...x);}});const excelApplied=()=>true;
    '''+code+'''
    const d={id:'test',requirement:{grain:'one shipment',scope:{organization:{value:'TEST'}},fields:[{id:'date',label:'签收日期'}]},candidate:{parameter_values:{org:'TEST'},planning_pending:['Date rule unresolved'],query_contract:{source_expression:'dbo.Sign AS s',source_id:'test-source',database:'demo',projection_expressions:{date:'s.SignDate'},columns:[{name:'date',type:'date'}],required_joins:['JOIN dbo.Customer c ON c.ID=s.Customer'],required_predicates:['s.Org=@org'],order_by:['s.ID'],distinct:false,business_top:20}}};
    const text=n=>[n.textContent||'',...n.children.map(text)].join(' ');const output=text(excelPlanPanel(d));
    for(const value of ['签收日期','s.SignDate','dbo.Sign AS s','JOIN dbo.Customer','s.Org=@org','TEST','s.ID','20','Date rule unresolved'])assert.ok(output.includes(value),value);
    d.candidate.query_contract={};assert.ok(text(excelPlanPanel(d)).includes('应用字段'));
    '''
    subprocess.run(['node','-e',script],check=True,capture_output=True,text=True)

def test_empty_direct_match_gets_explicit_investigation_candidates(tmp_path):
 from report_agent.requirements.generation import recommend_fields
 requirement,candidate=inputs(tmp_path)
 class Client:
  def invoke(self,*args,**kwargs):return SimpleNamespace(data={'fields':[{'field_id':f['id'],'candidates':[],'pending':['No confirmed direct column; formula unresolved']} for f in requirement['fields']]},usage={})
 result=recommend_fields(requirement,candidate,Client())
 for row in result['fields']:
  assert row['candidates']
  assert row['suggestion_kind']=='investigation'
  assert row['pending']
  assert all('待核对' in c['reason'] for c in row['candidates'])
 assert result['automatic_approval'] is False

def test_old_empty_recommendations_upgrade_without_replaying_model(tmp_path):
 import json
 from report_agent.requirements.workflow import run_job
 root=tmp_path/'demo';build_demo(root)
 job=json.loads((root/'job.json').read_text(encoding='utf8'));job.update(workflow_mode='excel_it',output='coverage-runs')
 p=root/'coverage-job.json';p.write_text(json.dumps(job),encoding='utf8')
 first=run_job(p,stage='prepare');cp=Path(first['candidate']);c=json.loads(cp.read_text(encoding='utf8'))
 c['field_recommendation']={'origin':'agent','automatic_approval':False}
 for f in c['fields']:f['alternatives']=[];f['recommendation_pending']=['No direct mapping']
 c['sha256']=artifact_hash(c);old=c['sha256'];cp.write_text(json.dumps(c),encoding='utf8')
 result=run_job(p,stage='prepare');new=json.loads(cp.read_text(encoding='utf8'))
 assert result['state']=='awaiting_confirmation'
 assert all(f['alternatives'] for f in new['fields'])
 assert (cp.parent/'candidate-history'/(old+'.json')).exists()
 assert all(a['recommendation_origin']=='catalog_investigation' for f in new['fields'] for a in f['alternatives'])
 assert not new.get('selected_fields') and not new.get('query_contract')
