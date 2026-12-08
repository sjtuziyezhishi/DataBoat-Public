/* DataBoat UI integration: visual shell from the supplied ai-2-html prototype.
 * All candidates, task states and reports come from authenticated server APIs.
 * No demo candidates, sample balances or simulated completion timers.
 */
state.unsaved={};state.flowBusy={};
function isFieldSelectionStatus(text){return text==='等待IT逐字段核对推荐候选，尚未生成SQL或查询数据库。';}
function reportWarnings(d){
 const items=d.report_url?(d.pending||[]):(d.pending?.length?d.pending:(d.candidate?.planning_pending||[]));
 return items.filter(text=>!isFieldSelectionStatus(text));
}
function warningReply(d,q){
 const box=node('div',undefined,'warning-reply');box.append(node('p',q.text));
 const row=node('div',undefined,'warning-reply-controls'),role=node('select');role.setAttribute('aria-label','回复角色');
 for(const [v,label]of [['it','IT'],['finance','财务']]){const option=node('option',label);option.value=v;role.append(option);}role.value=state.session.role==='it'?'it':'finance';
 const key='warning:'+d.id+':'+d.candidate.sha256+':'+q.id;
 const input=node('textarea');input.rows=2;input.placeholder='请输入你对这一项的回复或确认依据';input.setAttribute('aria-label','待确认项回复');input.value=state.drafts[key]||'';input.addEventListener('input',()=>state.drafts[key]=input.value);
 const save=button('保存回复',async()=>{if(!input.value.trim())throw Error('请先填写回复');save.disabled=true;try{const receipt=await api('/api/tasks/'+d.id+'/warning-answer',{candidate_sha256:d.candidate.sha256,bundle_sha256:d.bundle_sha256,warning_id:q.id,role:role.value,answer:input.value,idempotency_key:crypto.randomUUID()});if(!receipt.saved)throw Error('服务端未确认保存');delete state.drafts[key];state.detailKey='';toast('回复已保存，可刷新回看');await updateDetail();}finally{save.disabled=false;}},'primary');row.append(role,input,save);box.append(row);
 for(const a of (d.warning_answers||[]).filter(a=>a.warning_id===q.id&&a.candidate_sha256===d.candidate.sha256&&a.bundle_sha256===(d.bundle_sha256||'')))box.append(node('p',(a.role==='it'?'IT':'财务')+' · '+a.reviewer+' · '+new Date(a.created*1000).toLocaleString('zh-CN')+'：'+a.answer,'saved-warning-answer'));
 return box;
}
function markFieldDirty(id){state.unsaved[id]=true;for(const b of document.querySelectorAll('[data-generate="'+id+'"],[data-submit="'+id+'"]'))b.disabled=true;}
async function generateExcelFlow(id){
 if(state.unsaved[id])throw Error('请先保存全部标注');
 if(state.flowBusy[id])return;state.flowBusy[id]=true;
 try{
  let d=await api('/api/tasks/'+id);
  if(!Object.keys(d.field_selection?.consensus||{}).length)throw Error('请先保存至少一个已核对字段');
  await api('/api/tasks/'+id+'/generate',{});toast('后台正在准备方案、查询数据并生成 HTML，完成后将在下方显示');
 }finally{state.flowBusy[id]=false;state.detailKey='';await updateDetail();}
}
function simpleFieldPanel(d){
 const panel=node('section',undefined,'card clean-fields');panel.append(node('h3','字段标注'));
 const optionsByRef=new Map((d.candidate.column_options||[]).map(option=>[option.ref_id,option]));
 const optionsByPath=new Map([...optionsByRef.values()].map(option=>[(option.table+'.'+option.name).toLowerCase(),option]));
 const sources=new Map(),summary=node('section',undefined,'field-sources-summary');
 const updateSummary=()=>{
  const groups=new Map();
  for(const f of d.requirement.fields){
   const source=sources.get(f.id);if(!source)continue;
   if(!groups.has(source.table))groups.set(source.table,[]);
   groups.get(source.table).push([source.name,f.label]);
  }
  summary.replaceChildren(node('h4',groups.size?'已选来源 · '+groups.size+' 张表':'已选来源'));
  if(!groups.size){summary.append(node('p','选择字段后，这里会显示对应的数据库表和列。','muted'));return;}
  const list=node('ul',undefined,'field-source-groups');
  for(const [table,fields] of groups){
   const group=node('li'),columns=node('ul',undefined,'field-source-columns');
   for(const [column,label] of fields){
    const item=node('li');item.append(node('code',column),node('span',' → '+label));columns.append(item);
   }
   group.append(node('code',table,'field-source-group-name'),columns);list.append(group);
  }
  summary.append(list);
 };
 panel.append(summary);
 const diagnostics=d.field_diagnostics||{fields:[],report:[]};
 if(diagnostics.fields.length){const summary=node('div',undefined,'field-issue-summary');summary.append(node('strong',diagnostics.fields.length+' 个字段待核对'));for(const issue of diagnostics.fields){summary.append(button('查看：'+issue.label,()=>{const target=document.getElementById('field-'+d.id+'-'+issue.field_id);if(target){target.scrollIntoView({behavior:'smooth',block:'center'});target.focus({preventScroll:true});}},'field-issue-link'));}panel.append(summary);}
 const reportIssues=diagnostics.report.filter(text=>!isFieldSelectionStatus(text));
 if(reportIssues.length){const note=node('div',undefined,'notice warning');note.append(node('strong','方案说明与生成状态'));for(const text of reportIssues)note.append(node('p',text));panel.append(note);}
 const table=node('table'),head=node('tr');['Excel 字段','查找方式','U9 来源表 / 字段'].forEach(t=>head.append(node('th',t)));table.append(head);const writers=[],controls=[];
 for(const f of d.requirement.fields){
  const key=d.id+':it:'+f.id,record=d.field_selection?.roles?.it?.[f.id];
  const recommended=excelModeChoices(d.candidate,f.id,'agent');
  const saved=optionsByRef.get(record?.selection?.ref_id);
  const initial=record?.decision==='rejected'?'':(recommended.find(c=>c.recommendation_origin!=='catalog_investigation')?.ref_id||'');
  const draft=state.fieldDrafts[key]||{mode:saved&&!recommended.some(c=>c.ref_id===saved.ref_id)?'manual':'agent',ref:saved?.ref_id||initial,manual:saved?saved.table+'.'+saved.name:'',notes:record?.notes||''};
  const method=node('select');method.setAttribute('aria-label',f.label+' 查找方式');for(const [v,t]of [['agent','Agent 推荐'],['manual','手动输入']]){const o=node('option',t);o.value=v;method.append(o);}method.value=['agent','manual'].includes(draft.mode)?draft.mode:'agent';
  const select=node('select');select.setAttribute('aria-label',f.label+' 选择字段');const placeholder=node('option',recommended.length?'请选择字段':'暂无推荐，请手动输入');placeholder.value='';select.append(placeholder);for(const c of recommended){const source=optionsByRef.get(c.ref_id);const o=node('option',source.table+'.'+source.name);o.value=c.ref_id;select.append(o);}select.value=draft.ref;
  const manual=node('input');manual.setAttribute('aria-label',f.label+' 手动输入');manual.placeholder='表名.字段名';manual.value=draft.manual;
  const path=node('div',undefined,'field-source-path');
  const sync=()=>{
   const isManual=method.value==='manual';select.hidden=isManual;manual.hidden=!isManual;
   const entered=manual.value.trim();
   const source=isManual?optionsByPath.get(entered.toLowerCase()):optionsByRef.get(select.value);
   sources.set(f.id,source);path.replaceChildren();
   if(source){
    path.append(node('span','来源表'),node('code',source.table,'field-source-table'),
      node('span','物理列'),node('code',source.name,'field-source-column'));
   }else path.append(node('span',isManual&&entered?'尚未匹配到已登记的完整字段路径':'尚未选择来源字段','muted'));
  };sync();
  const remember=()=>{Object.assign(draft,{mode:method.value,ref:select.value,manual:manual.value});state.fieldDrafts[key]=draft;markFieldDirty(d.id);sync();updateSummary();};
  method.addEventListener('change',remember);select.addEventListener('change',remember);manual.addEventListener('input',remember);
  const row=node('tr'),value=node('td'),m=node('td');value.append(select,manual,path);
  row.id='field-'+d.id+'-'+f.id;row.tabIndex=-1;
  const issue=diagnostics.fields.find(x=>x.field_id===f.id);if(issue){row.classList.add('field-issue',issue.severity==='error'?'field-error':'field-warning');value.append(node('strong',issue.severity==='error'?'需要修正':'待核对','field-issue-label'));for(const reason of issue.messages)value.append(node('p',reason,'field-issue-reason'));}
  if(recommended.some(c=>c.recommendation_origin==='catalog_investigation'))value.append(node('p','目录检索线索 · 待核对来源或计算规则，尚非直接业务映射','notice warning'));
  if(d.candidate.fields.find(item=>item.field_id===f.id)?.refinement_status==='queued')value.append(node('p','后台正在重搜该字段','muted'));
  if(recommended.length){const reject=button('退回所选候选',async()=>{
    const ref=select.value;if(!ref)throw Error('请选择需要退回的候选');
    await api('/api/tasks/'+d.id+'/answer',{candidate_sha256:d.candidate.sha256,field_id:f.id,decision:'rejected',
      rejected_ref_id:ref,notes:draft.notes||'当前候选不符合该字段',idempotency_key:crypto.randomUUID()});
    delete state.fieldDrafts[key];state.detailKey='';await updateDetail();
  },'secondary');reject.disabled=['queued','running'].includes(d.status);value.append(reject);}
  m.append(method);row.append(node('td',f.label),m,value);table.append(row);controls.push(method,select,manual);
  writers.push({key,label:f.label,ready:()=>!!(method.value==='manual'?manual.value.trim():select.value),body:()=>{const body={candidate_sha256:d.candidate.sha256,field_id:f.id,decision:'accepted',notes:draft.notes,idempotency_key:crypto.randomUUID()};if(method.value==='manual'){body.manual_field=manual.value.trim();}else{body.ref_id=select.value;}return body;}});
 }
 updateSummary();const wrap=node('div',undefined,'table-wrap');wrap.append(table);panel.append(wrap);
 const footer=node('div',undefined,'actions'),message=node('span',undefined,'muted');
 const save=button('保存全部标注',async()=>{
  const jobs=writers.filter(w=>w.ready()).map(w=>[w,w.body()]);if(!jobs.length)throw Error('请选择至少一个已核对字段');state.savingFields=true;save.disabled=true;controls.forEach(c=>c.disabled=true);let count=0;
  try{for(const [w,body]of jobs){const result=await api('/api/tasks/'+d.id+'/answer',body);if(!result.saved)throw Error('服务端未确认保存');delete state.fieldDrafts[w.key];count++;message.textContent='已保存 '+count+' / '+jobs.length;}
   state.unsaved[d.id]=false;toast('所选标注已保存，可以生成 HTML');state.detailKey='';state.savingFields=false;await updateDetail();
  }catch(e){state.unsaved[d.id]=true;throw Error('已保存 '+count+' 项；'+e.message);}finally{state.savingFields=false;save.disabled=false;controls.forEach(c=>c.disabled=false);}
 },'primary');save.disabled=['queued','running'].includes(d.status)||!!state.flowBusy[d.id];footer.append(save,message);
 if(Object.keys(d.field_selection?.consensus||{}).length){const generate=button(d.field_selection.complete?'生成 HTML':'先生成已确认字段',()=>generateExcelFlow(d.id),'primary');generate.dataset.generate=d.id;generate.disabled=!!state.unsaved[d.id]||['queued','running'].includes(d.status)||!!state.flowBusy[d.id];footer.append(generate);}
 panel.append(footer);return panel;
}
async function excelActionDetail(d){
 if(state.unsaved[d.id])throw Error('请先保存全部标注');
 if(!['it','finance','operator','admin'].includes(state.session?.role))throw Error('当前账号不能确认报表');
 const current=await api('/api/tasks/'+d.id);
 if(current.candidate?.sha256!==d.candidate.sha256||current.bundle_sha256!==d.bundle_sha256)throw Error('报表版本已变化，请刷新后确认');
 if(!current.field_selection?.complete||!excelApplied(current))throw Error('请先保存并应用全部字段');
 if(['queued','running'].includes(current.status))throw Error('本版仍在生成，请完成后再确认');
 return current;
}
async function submitExcelSnapshot(d){
 if(state.flowBusy[d.id])return;
 state.flowBusy[d.id]=true;
 try{
  const current=await excelActionDetail(d);
  if(!current.report_url||!['full','partial'].includes(current.delivery_scope)
    ||!['rows_available','query_executed_empty'].includes(current.retrieval_status))throw Error('业务取数尚未完成，暂不能提交检查');
  const receipt=await api('/api/tasks/'+d.id+'/submit-report',{candidate_sha256:current.candidate.sha256,bundle_sha256:current.bundle_sha256,idempotency_key:crypto.randomUUID()});
  if(!receipt.saved)throw Error('提交尚未收到保存回执');
  toast(current.delivery_scope==='partial'?'当前样本已提交供检查，尚未通过完整业务验收':'已提交，用户可以检查这份报表');
 }finally{state.flowBusy[d.id]=false;state.detailKey='';await updateDetail();}
}
async function confirmExcelPlan(d){
 if(state.flowBusy[d.id])return;
 state.flowBusy[d.id]=true;
 try{
  const current=await excelActionDetail(d);
  if(!current.candidate.query_contract?.source_expression
    ||current.candidate.planning_pending?.length||current.candidate.missing?.some(m=>m.code!=='semantic_confirmation_pending')
    ||current.requirement?.unknowns?.length||current.requirement?.scope?.organization?.state!=='confirmed'
    ||!['rows_available','query_executed_empty'].includes(current.retrieval_status))throw Error('取数或方案仍有待核对事项，请先修订后确认');
  if(!current.confirmation?.approved_scopes?.it?.includes('report')){
   const receipt=await api('/api/tasks/'+d.id+'/answer',{candidate_sha256:current.candidate.sha256,decision:'accepted',notes:'确认当前已保存字段、范围与候选取数方案；重新生成后另行查看、提交和验收。',idempotency_key:crypto.randomUUID()});
   if(!receipt.saved)throw Error('候选确认尚未收到保存回执');
  }
  const job=await api('/api/tasks/'+d.id+'/generate',{});
  if(!job.job_id)throw Error('生成任务尚未收到排队回执');
  toast('方案确认已保存，重新生成已排队；请查看新报表后再提交检查');
 }finally{state.flowBusy[d.id]=false;state.detailKey='';await updateDetail();}
}
function renderReportConflicts(d){
 const section=node('section',undefined,'report-conflicts');
 section.append(node('h3','请选择报表取数口径'));
 for(const conflict of d.report_conflicts){
  const card=node('section',undefined,'report-conflict');
  card.append(node('h4',conflict.label),node('p',conflict.summary));
  const source=node('p',undefined,'muted');source.append('已保存来源 ',node('code',conflict.source.replace(/^schema:u9:column:/,'')));card.append(source);
  const facts=node('ul');for(const fact of conflict.facts)facts.append(node('li',fact));card.append(facts);
  const key=d.id+':conflict:'+conflict.id;
  let selected=state.drafts[key]||conflict.choice_id||'';
  const form=node('fieldset');form.append(node('legend','处理方式'));
  for(const option of conflict.options){
   const radio=node('input');radio.type='radio';radio.name='conflict-'+conflict.id;radio.value=option.id;radio.checked=selected===option.id;
   const entry=node('label',undefined,'report-conflict-option'),copy=node('span');
   copy.append(node('strong',option.label),node('small',option.effect));entry.append(radio,copy);form.append(entry);
   radio.addEventListener('change',()=>{selected=option.id;state.drafts[key]=option.id;save.disabled=false;});
  }
  const save=button('保存选择并重新生成',async()=>{
   state.flowBusy[d.id]=true;form.disabled=true;save.disabled=true;
   try{
    const receipt=await api('/api/tasks/'+d.id+'/resolve-conflict',{
     candidate_sha256:d.candidate.sha256,bundle_sha256:d.bundle_sha256,
     selection_sha256:d.field_selection.sha256,conflict_id:conflict.id,
     option_id:selected,idempotency_key:crypto.randomUUID()});
    if(!receipt.saved)throw Error(receipt.message);
    delete state.drafts[key];toast(receipt.message);
   }finally{state.flowBusy[d.id]=false;form.disabled=false;save.disabled=!selected;state.detailKey='';await updateDetail();}
  },'primary');
  form.disabled=!!state.unsaved[d.id]||!!state.flowBusy[d.id]||['queued','running'].includes(d.status);
  save.disabled=form.disabled||!selected;
  if(conflict.choice_id){
   const applied=conflict.options.find(o=>o.id===conflict.choice_id);
   if(applied)card.append(node('p','已保存选择 · '+applied.label,'muted'));
  }
  form.append(save);
  card.append(form);section.append(card);
 }
 return section;
}
function renderExcelDetail(d){
 const container=$('#detail-content');container.replaceChildren();const heading=node('div',undefined,'section-heading');heading.append(node('h2',d.title),button('修改并建立下一版',()=>newTask(d),'secondary'));container.append(heading);
 if(d.parent_id)heading.append(button('查看上一版',()=>openTask(d.parent_id),'secondary'));
 const submitted=(d.submissions||[]).some(s=>s.candidate_sha256===d.candidate?.sha256&&s.bundle_sha256===d.bundle_sha256);
 const done=(d.final_reviews||[]).some(r=>r.bundle_sha256===d.bundle_sha256&&r.decision==='accepted');
 const phase=done?3:submitted?2:d.report_url?1:0;
 const steps=node('div',undefined,'steps');['字段标注','生成报表','用户检查','完成'].forEach((t,i)=>{const step=node('div',undefined,'step'+(i<=phase?' on active':''));step.append(node('div',undefined,'dot'),node('em',t));steps.append(step);});container.append(steps);
 if(['queued','running'].includes(d.status)||state.flowBusy[d.id])container.append(node('p','正在处理，完成后自动显示。','note'));
 if(d.candidate?.field_recommendation)container.append(simpleFieldPanel(d));else{
  container.append(node('p',['queued','running'].includes(d.status)?'Agent 正在检索并推荐所选字段，完成后自动显示；当前尚未出推荐结果。':'Agent 推荐尚未完成，原字段和标注已保留。','note'));
  container.append(button('刷新推荐状态',()=>{state.detailKey='';return updateDetail();}));
  if(!['queued','running'].includes(d.status))container.append(button('准备字段候选',()=>enqueue(d,'prepare'),'primary'));
 }
 const preview=node('section',undefined,'card report-preview');preview.append(node('h3','交互式报表预览'));
 if(d.report_conflicts?.length)preview.append(renderReportConflicts(d));
 if(d.delivery_plan){const plan=node('details');plan.append(node('summary','本次报表方案 · '+d.delivery_plan.fields.length+' 个字段'));const table=node('table');for(const f of d.delivery_plan.fields){const row=node('tr');row.append(node('th',f.label),node('td',f.physical_field||'尚未选择'));table.append(row);}plan.append(table);preview.append(plan);}
 if(d.retrieval_status==='not_retrieved'&&(d.report_url||d.retrieval_diagnostic))preview.append(node('p',d.retrieval_diagnostic?.message||'尚无查询快照。','notice warning'));
 if(['partial_columns_available','partial_columns_empty'].includes(d.retrieval_status))
  preview.append(node('p','已执行部分字段查询，返回 '+d.row_count+' 行；另有 '+d.unretrieved_columns.length+' 个字段未取数。','notice warning'));
 if(d.retrieval_status==='rows_available')preview.append(node('p','已取得查询结果：'+d.row_count+' 条；'+(d.delivery_scope==='partial'?'当前为有界样本。':'请核对业务口径。'),'notice'));
 if(d.retrieval_status==='query_executed_empty')preview.append(node('p','查询已执行，当前筛选条件下返回0条记录。','notice'));
 if(d.report_url){const open=node('a','打开独立报表网页 ↗','primary');open.href=d.report_url;open.target='_blank';open.rel='noopener';preview.append(open);const frame=node('iframe');frame.className='preview';frame.src=d.report_url;frame.title='生成的 HTML 报表';frame.setAttribute('sandbox','allow-scripts allow-same-origin allow-downloads');preview.append(frame);
  if(!d.confirmation?.approved_scopes?.it?.includes('report')){const confirm=button('确认方案并重新生成',()=>confirmExcelPlan(d),'secondary');confirm.disabled=!!state.unsaved[d.id]||!excelApplied(d)||!!state.flowBusy[d.id]||['queued','running'].includes(d.status);preview.append(confirm);}
  if(d.delivery_scope==='partial')preview.append(node('p','当前仅提交样本供检查，不代表完整业务验收通过。','muted'));
  const submit=button(submitted?'已提交，等待用户检查':d.delivery_scope==='partial'?'提交当前样本供检查':'确认并提交此 HTML',()=>submitExcelSnapshot(d),'primary');submit.dataset.submit=d.id;submit.disabled=submitted||!!state.unsaved[d.id]||!excelApplied(d)||!!state.flowBusy[d.id]||['queued','running'].includes(d.status)||!['rows_available','query_executed_empty'].includes(d.retrieval_status);preview.append(submit);
  if(submitted)preview.append(excelFinalReview(d));
 }else preview.append(node('p','保存全部标注后，点击“生成 HTML”，报表会显示在这里。','muted'));
 const conflictLabels=new Set((d.report_conflicts||[]).map(c=>c.label));
 const warnings=(d.warning_questions||[]).filter(q=>!isFieldSelectionStatus(q.text)&&
  ![...conflictLabels].some(label=>q.text.startsWith(label+'：等待选择处理口径。')||q.text.startsWith(label+'：已采用「')||q.text.startsWith(label+'：已选择暂留空。')));
 if(warnings.length){const details=node('details');details.open=true;details.append(node('summary','待核对警告 · '+warnings.length+' 项'));for(const q of warnings)details.append(warningReply(d,q));preview.append(details);}
 if(d.jobs?.some(j=>j.error))preview.append(node('p','处理暂未完成，请查看通知。已保存的字段不会丢失。','error'));
 container.append(preview);
}
const previousSetupExcel=setupExcel;
setupExcel=function(){previousSetupExcel();$('.intro').hidden=true;$('#page-title').textContent='报表任务台';$('#new-task').textContent='新建任务';$('#overview').firstChild.textContent='正在进行 ';};
const previousNewExcelTask=newExcelTask;
newExcelTask=function(parent=null){previousNewExcelTask(parent);$('#create-title').textContent='新建任务';const input=$('#create-form input[type=file]'),drop=input.closest('label');drop.className='drop';input.hidden=true;for(const child of [...drop.childNodes])if(child!==input)child.remove();const copy=node('div');copy.append(node('strong','把 Excel 拖到这里'),node('span','或点击选择文件'));drop.append(copy);drop.addEventListener('dragover',e=>{e.preventDefault();drop.classList.add('over');});drop.addEventListener('dragleave',()=>drop.classList.remove('over'));drop.addEventListener('drop',e=>{e.preventDefault();drop.classList.remove('over');const file=e.dataTransfer?.files?.[0];if(!file)return;const dt=new DataTransfer();dt.items.add(file);input.files=dt.files;input.dispatchEvent(new Event('change',{bubbles:true}));});const submit=$('#create-form button[type=submit]');submit.textContent='确认字段，准备候选';};
const historyButton=button('历史任务',()=>{state.listFilter='history';state.selected=null;show('overview');refresh();},'nav');$('#overview').after(historyButton);
$('#overview').addEventListener('click',()=>{state.listFilter='active';refresh();});
const previousRefresh=refresh;
async function refreshExcelWorkspace(){
 if(!state.session||state.refreshingWorkspace)return;state.refreshingWorkspace=true;
 try{
  const tasks=await api('/api/tasks');$('#connection-text').textContent='已连接服务';$('#task-count').textContent=tasks.length;
  if(!$('#overview-panel').hidden){
   const visible=tasks.filter(t=>state.listFilter==='history'?t.workflow_stage==='complete':t.workflow_stage!=='complete');
   const signature=JSON.stringify([state.listFilter||'active',visible]);
   if(signature!==state.taskListSignature){const list=$('#task-list');list.replaceChildren();
    for(const t of visible){const card=button('',()=>openTask(t.id),'task task-progress');card.append(node('h3',t.title),node('p',({editing:'字段标注',data_pending:'方案已保存，取数待恢复',generated:'报表已生成，待提交',user_review:'等待用户检查',complete:'已完成'}[t.workflow_stage]||'处理中')+' · '+t.revision,'muted'));list.append(card);}
    if(!list.children.length)list.append(node('p','暂无任务','empty'));state.taskListSignature=signature;
   }
  }
  await refreshNotifications();if(typeof refreshPersonal==='function')await refreshPersonal();
  const editing=document.activeElement?.closest('#detail-content input,#detail-content textarea,#detail-content select')
   && (state.unsaved[state.selected]||Object.values(state.drafts).some(Boolean));
  if(state.selected&&!editing)await updateDetail();
 }catch{$('#connection-text').textContent='连接中，稍后重试';}finally{state.refreshingWorkspace=false;}
}
refresh=function(){return excelMode()?refreshExcelWorkspace():previousRefresh();};
document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
window.addEventListener('focus',()=>refresh());
function setActivityHidden(hidden){document.body.classList.toggle('activity-hidden',hidden);$('#toggle-activity').textContent=hidden?'显示通知':'隐藏通知';$('#toggle-activity').setAttribute('aria-expanded',String(!hidden));localStorage.setItem('databoat-activity-hidden',hidden?'1':'0');}
$('#toggle-activity').addEventListener('click',()=>setActivityHidden(!document.body.classList.contains('activity-hidden')));
$('.activity-heading').append(button('收起',()=>setActivityHidden(true),'secondary'));
setActivityHidden(localStorage.getItem('databoat-activity-hidden')==='1');
for(const b of document.querySelectorAll('[data-ui-view]'))b.addEventListener('click',()=>{document.querySelectorAll('[data-ui-view]').forEach(x=>x.classList.toggle('active',x===b));if(state.selected){state.detailKey='';updateDetail();}else{show('overview');refresh();}});
