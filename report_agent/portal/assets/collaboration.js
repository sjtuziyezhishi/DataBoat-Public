'use strict';
async function assignProblem(d,context){
 const members=await api('/api/members');
 const old=document.getElementById('assign-dialog');if(old)old.remove();
 const overlay=node('div',undefined,'assignment-overlay');overlay.id='assign-dialog';
 const form=node('form',undefined,'assignment-dialog card');form.append(node('h2','指派问题 · @成员'),node('p',d.title+' · '+context,'muted'));
 const role=node('select');for(const name of ['Finance','IT']){const o=node('option',name);o.value=name;role.append(o);}
 const person=node('select');person.setAttribute('aria-label','指派成员');
 const options=()=>{person.replaceChildren();for(const m of members.filter(m=>m.role===role.value)){const o=node('option',m.name+' · '+m.role);o.value=m.username;person.append(o);}};
 role.addEventListener('change',options);role.value='IT';options();
 const text=node('textarea');text.rows=4;text.required=true;text.placeholder='请说明要核对的问题，以及希望得到什么答复';text.value=context;
 const due=node('input');due.type='date';due.setAttribute('aria-label','处理期限（可选）');
 const save=node('button','发送指派','primary');save.type='submit';const key=crypto.randomUUID();
 form.append(node('span','角色'),role,node('span','具体成员'),person,node('span','问题说明'),text,node('span','期限（可选）'),due,save,button('取消',()=>overlay.remove()));overlay.append(form);document.body.append(overlay);
 form.addEventListener('submit',async e=>{e.preventDefault();save.disabled=true;try{
  const r=await api('/api/issues',{action:'create',task_id:d.id,candidate_sha256:d.candidate?.sha256||null,assignee:person.value,context,text:text.value,due:due.value,idempotency_key:key});
  if(!r.saved)throw Error('未收到保存回执');overlay.remove();toast('已指派，已投递到成员个人空间');await refreshPersonal();
 }catch(err){toast(err.message);}finally{save.disabled=false;}});
}
async function openPersonal(){state.selected=null;show('personal');state.personalSignature='';await refreshPersonal();}
$('#my-space').addEventListener('click',()=>openPersonal().catch(e=>toast(e.message)));
async function refreshPersonal(){
 if(!state.session)return;const items=await api('/api/my-issues'),me=state.session.username;
 const pending=items.filter(i=>i.state!=='closed'&&(i.assignee===me||i.state==='replied')).length;
 $('#my-issue-count').textContent=pending;
 if($('#personal-panel').hidden)return;const signature=JSON.stringify(items);if(signature===state.personalSignature)return;state.personalSignature=signature;
 const root=$('#personal-content');root.replaceChildren();root.append(node('p','当前成员：'+state.session.reviewer+'。站内指派与催办保存于服务端。','muted'));
 for(const [title,test] of [['待我处理',i=>i.assignee===me&&i.state!=='closed'],['我发起的问题',i=>i.creator===me&&i.state!=='closed'],['已关闭',i=>i.state==='closed']]){
  const section=node('section',undefined,'card');section.append(node('h3',title));const rows=items.filter(test);if(!rows.length)section.append(node('p','暂无事项','muted'));
  for(const item of rows){const card=node('article',undefined,'assignment-item');card.append(node('h3',item.context.title+' · 第'+item.context.revision+'版'),node('p',item.context.problem),node('p','发起：'+item.creator+' → @'+item.assignee+' · '+({open:'待处理',replied:'已回复，待发起人核对',closed:'已关闭'}[item.state])+(item.context.due?' · 期限 '+item.context.due:''),'muted'));
   card.append(button('打开对应报表',()=>openTask(item.task_id)));
   for(const e of item.events)card.append(node('p',new Date(e.created*1000).toLocaleString('zh-CN')+' · '+e.actor+' · '+({create:'发起问题',reply:'回复',remind:'催办',close:'确认关闭',reopen:'重新打开'}[e.action])+'：'+(e.text||'—'),'assignment-event'));
   const act=async(action,text='')=>{const r=await api('/api/issues',{action,issue_id:item.id,text,idempotency_key:crypto.randomUUID()});if(!r.saved)throw Error('未确认保存');toast('处理记录已保存');state.personalSignature='';await refreshPersonal();};
   if(item.state!=='closed'){const input=node('textarea'),key='issue-reply:'+item.id;input.rows=3;input.placeholder='核对结果、依据或仍缺少的信息';input.value=state.drafts[key]||'';input.addEventListener('input',()=>state.drafts[key]=input.value);card.append(input,button('回复并标记已处理',async()=>{if(!input.value.trim())throw Error('请填写回复');await act('reply',input.value);delete state.drafts[key];}));}
   if(state.session.role==='it'&&item.events.some(e=>e.action==='reply'))card.append(button('核对后采纳答复，重新准备方案',async()=>{const d=await api('/api/tasks/'+item.task_id);if(d.candidate?.sha256!==item.context.candidate_sha256)throw Error('报表候选已更新，请先打开新版本核对答复是否仍适用');const text=item.events.filter(e=>e.action==='reply').map(e=>e.actor+'：'+e.text).join('\n');await api('/api/tasks/'+item.task_id+'/plan-guidance',{candidate_sha256:d.candidate.sha256,notes:'问题：'+item.context.problem+'\n经IT采纳的成员答复：\n'+text,idempotency_key:crypto.randomUUID()});await api('/api/tasks/'+item.task_id+'/prepare',{});toast('已保存采纳依据并排队重新准备方案');await openTask(item.task_id);}));
   if(item.creator===me){if(item.state!=='closed')card.append(button('催办',()=>act('remind','请核对该问题并回复')),button('核对后关闭',()=>act('close')));else card.append(button('重新打开',()=>act('reopen')));}
   section.append(card);
  }root.append(section);
 }
}

if(state.session){if(state.session.personal&&!new URL(location.href).searchParams.has("task"))openPersonal().catch(e=>toast(e.message));else refreshPersonal().catch(e=>toast(e.message));}
