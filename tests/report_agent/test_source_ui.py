from pathlib import Path
import shutil,subprocess,json
import pytest

def test_source_ui_has_two_modes_and_saves_only_at_bottom():
 if not shutil.which('node'):pytest.skip('Node needed')
 assets=Path(__file__).resolve().parents[2]/'report_agent/portal/assets'
 choices='function excelModeChoices('+ (assets/'app.js').read_text(encoding='utf8').split('function excelModeChoices(',1)[1].split('function excelFieldPanel(',1)[0]
 flow=(assets/'ui_flow.js').read_text(encoding='utf8')
 status=flow.split('state.unsaved={};state.flowBusy={};',1)[1].split('function warningReply(',1)[0]
 panel='function simpleFieldPanel('+flow.split('function simpleFieldPanel(',1)[1].split('function renderExcelDetail(',1)[0]
 harness=r'''
 const assert=require('node:assert/strict');class E{constructor(tag,text,css){this.tag=tag;this.textContent=text;this.children=[];this.attrs={};this.events={};this.dataset={};this.value='';this.classes=css?css.split(' '):[];this.classList={add:(...c)=>this.classes.push(...c)};}append(...n){this.children.push(...n)}replaceChildren(...n){this.children=n}setAttribute(k,v){this.attrs[k]=v}addEventListener(k,v){this.events[k]=v}}
 const node=(tag,text,css)=>new E(tag,text,css),button=(text,fn)=>{const b=node('button',text);b.click=fn;return b;};
 const state={fieldDrafts:{},unsaved:{},flowBusy:{}};let calls=[],updated=0;const crypto={randomUUID:()=>String(Math.random())};
 const api=async(p,b)=>{calls.push([p,b]);return {saved:true}},toast=()=>{},updateDetail=async()=>updated++,markFieldDirty=()=>{};
 '''
 exercise=r'''
 (async()=>{const d={id:'task',status:'awaiting_confirmation',requirement:{fields:[{id:'f',label:'字段'},{id:'g',label:'第二列'}]},candidate:{sha256:'sha',field_recommendation:{origin:'agent'},fields:[{field_id:'f',alternatives:[{ref_id:'x',rank:1},{ref_id:'y',rank:2}]},{field_id:'g',alternatives:[{ref_id:'x',rank:1}]}],column_options:[{ref_id:'x',table:'dbo.T',name:'C'},{ref_id:'y',table:'dbo.SecondTable',name:'C'},{ref_id:'z',table:'dbo.ManualTable',name:'ManualColumn'}]},field_selection:{complete:false,roles:{it:{}}}};
 const flat=n=>[n,...n.children.flatMap(flat)],p=simpleFieldPanel(d),all=flat(p);
 const method=all.find(n=>n.attrs['aria-label']==='字段 查找方式');assert.deepEqual(method.children.map(o=>o.value),['agent','manual']);
 const select=all.find(n=>n.attrs['aria-label']==='字段 选择字段');
 assert.deepEqual(select.children.slice(1).map(o=>o.textContent),['dbo.T.C','dbo.SecondTable.C']);
 const summary=()=>flat(p).find(n=>n.classes.includes('field-sources-summary'));
 let shown=()=>flat(summary()).map(n=>n.textContent);
 assert(shown().includes('已选来源 · 1 张表'));assert(shown().includes('dbo.T'));
 assert(all.some(n=>n.classes.includes('field-source-table')&&n.textContent==='dbo.T'));
 select.value='y';select.events.change();
 assert(shown().includes('已选来源 · 2 张表'));assert(shown().includes('dbo.SecondTable'));
 assert(flat(p).some(n=>n.classes.includes('field-source-table')&&n.textContent==='dbo.SecondTable'));
 const manual=all.find(n=>n.attrs['aria-label']==='字段 手动输入');
 method.value='manual';method.events.change();manual.value='bad';manual.events.input();
 assert(shown().includes('已选来源 · 1 张表'));assert(!shown().includes('dbo.SecondTable'));
 manual.value='dbo.ManualTable.ManualColumn';manual.events.input();
 assert(shown().includes('dbo.ManualTable'));
 const save=all.find(n=>n.tag==='button'&&n.textContent==='保存全部标注');
 assert.equal(p.children.at(-1).children[0],save);assert.equal(calls.length,0);
 await save.click();assert.equal(calls.length,2);assert.equal(calls[0][1].manual_field,manual.value);assert.equal(calls[1][1].ref_id,'x');assert.equal(updated,1);assert.equal(state.savingFields,false);
 d.field_diagnostics={fields:[{field_id:'f',label:'字段',severity:'error',messages:['方案未采用所选字段']}],report:['组织范围待核对']};const marked=flat(simpleFieldPanel(d));assert(marked.some(n=>n.tag==='tr'&&n.classes.includes('field-error')));assert(marked.some(n=>n.textContent==='方案未采用所选字段'));assert(marked.some(n=>n.textContent==='方案说明与生成状态'));assert(marked.some(n=>n.textContent==='查看：字段'));
 })().catch(e=>{console.error(e);process.exitCode=1});
 '''
 subprocess.run(['node','-e',harness+choices+status+panel+exercise],check=True,capture_output=True,encoding='utf8')

def test_source_shell_uses_supplied_styles_and_no_demo_runtime():
 assets=Path(__file__).resolve().parents[2]/'report_agent/portal/assets'
 page=(assets/'index.html').read_text(encoding='utf8')
 assert '/assets/prototype.css' in page and '/assets/ui_flow.js' in page
 assert 'class="content-inner"' in page and 'toggle-activity' in page
 assert 'xlsx.full.min.js' not in page

def test_report_warning_count_matches_published_report_not_candidate_duplicates():
 if not shutil.which('node'):pytest.skip('Node needed')
 assets=Path(__file__).resolve().parents[2]/'report_agent/portal/assets'
 source=(assets/'ui_flow.js').read_text(encoding='utf8')
 assert 'function reportWarnings(' in source
 fn=source.split('state.unsaved={};state.flowBusy={};',1)[1].split('function warningReply(',1)[0]
 script=fn+'''
 const assert=require('node:assert/strict');
 const pending=['organization','grain','business meaning','semantic warning','sample limit'];
 const d={report_url:'/report/task/index.html',pending,candidate:{planning_pending:pending.slice(0,3)}};
 assert.deepEqual(reportWarnings(d),pending);assert.equal(reportWarnings(d).length,5);
 assert.equal(reportWarnings({...d,report_url:null,pending:[]}).length,3);
 const stage='等待IT逐字段核对推荐候选，尚未生成SQL或查询数据库。';
 assert.deepEqual(reportWarnings({pending:[stage],candidate:{planning_pending:[]}}),[]);
 assert.deepEqual(reportWarnings({pending:[stage,'字段定义需要核对']}),['字段定义需要核对']);
 '''
 subprocess.run(['node','-e',script],check=True,capture_output=True,encoding='utf8')

def test_polling_keeps_unchanged_cards_and_uses_one_task_request():
 if not shutil.which('node'):pytest.skip('Node needed')
 path=Path(__file__).resolve().parents[2]/'report_agent/portal/assets/ui_flow.js'
 source=path.read_text(encoding='utf8');assert 'async function refreshExcelWorkspace(' in source
 fn='async function refreshExcelWorkspace('+source.split('async function refreshExcelWorkspace(',1)[1].split('\nrefresh=',1)[0]
 harness=r'''
 const assert=require('node:assert/strict');let clears=0,requests=0;
 const state={session:{},listFilter:'active',unsaved:{},drafts:{}};let rows=[{id:'x',title:'Report',revision:'r1',workflow_stage:'editing'}];
 const list={children:[],replaceChildren(){clears++;this.children=[]},append(n){this.children.push(n)}};
 const els={'#task-list':list,'#connection-text':{},'#task-count':{},'#overview-panel':{hidden:false}};
 const $=s=>els[s],refreshNotifications=async()=>{};let api=async()=>{requests++;return rows};
 const button=()=>({append(){}}),node=()=>({}),document={activeElement:null};let details=0;const updateDetail=async()=>details++;
 (async()=>{await refreshExcelWorkspace();const card=list.children[0];await refreshExcelWorkspace();assert.equal(clears,1);assert.equal(requests,2);assert.equal(list.children[0],card);
 rows=[{...rows[0],workflow_stage:'generated'}];await refreshExcelWorkspace();assert.equal(clears,2);
 state.listFilter='history';await refreshExcelWorkspace();assert.equal(clears,3);
 state.selected='x';document.activeElement={closest:()=>true};state.unsaved.x=true;await refreshExcelWorkspace();assert.equal(details,0);state.unsaved.x=false;await refreshExcelWorkspace();assert.equal(details,1);details=0;
 document.activeElement=null;await refreshExcelWorkspace();assert.equal(details,1);
 let release;api=async()=>{requests++;await new Promise(resolve=>release=resolve);return rows};
 const a=refreshExcelWorkspace();const before=requests;await refreshExcelWorkspace();assert.equal(requests,before);release();await a;assert.equal(state.refreshingWorkspace,false);
 })().catch(e=>{console.error(e);process.exitCode=1});
 '''
 subprocess.run(['node','-e',fn+harness],check=True,capture_output=True,encoding='utf8')

def test_excel_submit_sends_only_checked_report_fields():
 if not shutil.which('node'):pytest.skip('Node needed')
 source=(Path(__file__).resolve().parents[2]/'report_agent/portal/assets/app.js').read_text(encoding='utf8')
 fn='async function submitExcel('+source.split('async function submitExcel(',1)[1].split('function excelApplied(',1)[0]
 harness=r'''
 const assert=require('node:assert/strict');let posted;
 const state={excelImport:{filename:'sample.xlsx',sha256:'sha',sheets:[{name:'Sheet',fields:[{id:'f1'},{id:'f2'},{id:'f3'}]}]},profiles:[{id:'p'}],nonce:'nonce'};
 const form={elements:{sheet_name:{value:'Sheet'},profile_id:{value:'p'},notes:{value:''}},querySelector:()=>({}),querySelectorAll:q=>q.includes('report_fields')?[{value:'f2'}]:[{value:'f2'},{value:'f3'}]};
 const api=async(p,b)=>{if(p==='/api/tasks'){posted=b;return {id:'t'}}return {}},toast=e=>{throw Error(e)},openTask=async()=>{},refresh=async()=>{};
 '''
 harness=harness.replace("toast=e=>{throw Error(e)}","toast=()=>{}")
 subprocess.run(['node','-e',fn+harness+"(async()=>{await submitExcel(form);assert.deepEqual(posted.fields,[{id:'f2'}]);assert.deepEqual(posted.excel_import.field_ids,['f2']);assert.deepEqual(posted.excel_import.query_fields,['f2']);})().catch(e=>{console.error(e);process.exitCode=1});"],check=True,capture_output=True,encoding='utf8')

def test_running_model_does_not_render_empty_recommendation_form():
 if not shutil.which('node'):pytest.skip('Node needed')
 source=(Path(__file__).resolve().parents[2]/'report_agent/portal/assets/ui_flow.js').read_text(encoding='utf8')
 fn='function renderExcelDetail('+source.split('function renderExcelDetail(',1)[1].split('const previousSetupExcel=',1)[0]
 harness=r'''
 const assert=require('node:assert/strict');let panels=0;
 const node=()=>({append(){},replaceChildren(){}}),container=node(),$=()=>container;
 const state={flowBusy:{},detailKey:''},reportWarnings=()=>[],button=()=>node(),simpleFieldPanel=()=>{panels++;return node()},updateDetail=()=>{};
 const d={id:'t',title:'Upload',status:'running',candidate:{},jobs:[]};
 renderExcelDetail(d);assert.equal(panels,0);
 d.status='awaiting_confirmation';d.candidate.field_recommendation={origin:'agent'};
 renderExcelDetail(d);assert.equal(panels,1);
 '''
 subprocess.run(['node','-e',fn+harness],check=True,capture_output=True,encoding='utf8')

def test_detail_retry_and_task_switch_do_not_keep_stale_recommendations():
 if not shutil.which('node'):pytest.skip('Node needed')
 source=(Path(__file__).resolve().parents[2]/'report_agent/portal/assets/app.js').read_text(encoding='utf8')
 prefix='async function updateDetail('+source.split('async function updateDetail(',1)[1].split("const container=$('#detail-content')",1)[0]+'}'
 harness=r'''
 const assert=require('node:assert/strict'),state={selected:'a',detailKey:'',savingFields:false};let resolve,draws=0,fail=false;
 const excelMode=()=>true,renderExcelDetail=()=>{draws++;if(fail)throw Error('temporary render error')};let api=async()=>await new Promise(r=>resolve=r);
 (async()=>{const pending=updateDetail();state.selected='b';resolve({id:'a'});await pending;assert.equal(draws,0);
 api=async()=>({id:'b'});fail=true;await assert.rejects(updateDetail());fail=false;await updateDetail();assert.equal(draws,2);
 })().catch(e=>{console.error(e);process.exitCode=1});
 '''
 subprocess.run(['node','-e',prefix+harness],check=True,capture_output=True,encoding='utf8')

def test_generate_requests_html_even_if_planning_request_fails():
 if not shutil.which('node'):pytest.skip('Node needed')
 source=(Path(__file__).resolve().parents[2]/'report_agent/portal/assets/ui_flow.js').read_text(encoding='utf8')
 fn='async function generateExcelFlow('+source.split('async function generateExcelFlow(',1)[1].split('function simpleFieldPanel(',1)[0]
 harness=r'''
 const assert=require('node:assert/strict'),state={unsaved:{},flowBusy:{}};let generated=0;
 const excelApplied=()=>false,toast=()=>{},updateDetail=async()=>{};
 const api=async path=>{if(path.endsWith('/prepare'))throw Error('Plan invalid');if(path.endsWith('/generate')){generated++;return {}}return {field_selection:{complete:true,consensus:{f:'ref'}}}};
 (async()=>{await generateExcelFlow('t');assert.equal(generated,1);assert.equal(state.flowBusy.t,false);})().catch(e=>{console.error(e);process.exitCode=1});
 '''
 subprocess.run(['node','-e',fn+harness],check=True,capture_output=True,encoding='utf8')
