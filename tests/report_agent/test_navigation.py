from pathlib import Path
import shutil,subprocess
import pytest

APP=Path(__file__).resolve().parents[2]/'report_agent/portal/assets/app.js'

def run(script):
 if not shutil.which('node'):pytest.skip('Node needed')
 subprocess.run(['node','-e',script],check=True,capture_output=True,encoding='utf8')

def function(name,next_name):
 s=APP.read_text(encoding='utf8');return s[s.index(name):s.index(next_name,s.index(name))]

HARNESS=r"""
const assert=require('node:assert/strict');let href='https://example.test/?task=old';
const location={get href(){return href}};const history={calls:[],pushState(a,b,u){href=new URL(u,href).href;this.calls.push(href)},replaceState(a,b,u){href=new URL(u,href).href;this.calls.push(href)}};
const state={selected:null,detailKey:'',listFilter:'active'};const els={};const $=s=>els[s]||(els[s]={hidden:false,replaceChildren(){}});const node=()=>({});
"""

def test_older_open_cannot_rewrite_current_task_url():
 code=function('function show(','function button(')+function('async function openTask(','function infoLine(')
 run(HARNESS+code+r"""
 const waits={};const updateDetail=()=>new Promise(r=>waits[state.selected]=r);
 (async()=>{const a=openTask('a'),b=openTask('b');waits.b();await b;waits.a();await a;assert.equal(state.selected,'b');assert.equal(new URL(href).searchParams.get('task'),'b');show('create');assert.equal(state.selected,null);assert.equal(new URL(href).searchParams.get('task'),null);})().catch(e=>{console.error(e);process.exitCode=1});
 """)

def test_latest_same_task_detail_response_wins():
 s=APP.read_text(encoding='utf8');code=s[s.index('async function updateDetail('):s.index("const container=$('#detail-content')",s.index('async function updateDetail('))]+'}'
 run(HARNESS+code+r"""
 state.selected='a';state.panel='detail';let waits=[],drawn=[];const api=()=>new Promise(r=>waits.push(r));const excelMode=()=>true,renderExcelDetail=d=>drawn.push(d.version);
 (async()=>{const old=updateDetail(),latest=updateDetail();waits[1]({id:'a',version:2});await latest;waits[0]({id:'a',version:1});await old;assert.deepEqual(drawn,[2]);})().catch(e=>{console.error(e);process.exitCode=1});
 """)

def test_back_routes_restore_without_writing_new_history():
 s=APP.read_text(encoding='utf8')
 restore=s[s.index('async function restoreNavigation('):s.index("window.addEventListener('popstate'")]
 code=function('function show(','function button(')+function('async function openTask(','function infoLine(')+restore
 run(HARNESS+code+r"""
 state.session={};let updates=0;const updateDetail=async()=>updates++,refresh=async()=>{};
 const newTask=()=>show('create');
 (async()=>{href='https://example.test/?task=a';await restoreNavigation();assert.equal(state.selected,'a');assert.equal(updates,1);href='https://example.test/?view=history';await restoreNavigation();assert.equal(state.selected,null);assert.equal(state.listFilter,'history');assert.equal(state.panel,'overview');href='https://example.test/?view=create';await restoreNavigation();assert.equal(state.panel,'create');assert.equal(history.calls.length,0);})().catch(e=>{console.error(e);process.exitCode=1});
 """)
