"""Private, receipt-based comparison; execution never implies business accuracy."""
from copy import deepcopy
from html import escape
from decimal import Decimal,InvalidOperation

ARCHITECTURES={'pipeline_a':'A · 流水线','supervisor_b':'B · Supervisor','monolithic_c':'C · 单 Agent'}
MODES={'expert':'有 Data Expert','planner_direct':'无 Data Expert'}


def build_comparison(controls,preparation,cells,verification):
    seen=set();items=[];pack_hashes={}
    for raw in cells:
        item=deepcopy(raw);identity=item['cell'];mode=item['preparation']
        if identity in seen:raise ValueError('duplicate experiment cell')
        seen.add(identity)
        if item['controls_fingerprint']!=controls['fingerprint']:raise ValueError('mixed experiment controls')
        snapshot=item.get('candidate_snapshot_hash')
        if snapshot and controls.get('candidate_snapshot_hash') and snapshot!=controls['candidate_snapshot_hash']:raise ValueError('mixed candidate snapshots')
        if mode not in MODES or item['architecture'] not in ARCHITECTURES:raise ValueError('unknown experiment arm')
        if identity!=mode+'__'+item['architecture']:raise ValueError('cell identity mismatch')
        pack=item.get('evidence_pack_hash')
        if pack:
            if mode in pack_hashes and pack_hashes[mode]!=pack:raise ValueError('preparation pack was not reused')
            pack_hashes[mode]=pack
        prep=preparation[mode];generation=item.get('generation_tokens')
        valid_generation=type(generation) is int and generation>=0
        if generation is not None and not valid_generation:raise ValueError('invalid token usage')
        if type(prep.get('tokens')) is not int or prep['tokens']<0:raise ValueError('invalid preparation usage')
        if not valid_generation:item['generation_tokens']=generation=0
        item['standalone_tokens']=generation+prep['tokens']
        item['amortized_tokens']=generation+prep['tokens']/3
        item['usage_complete']=bool(valid_generation and item.get('usage_complete',False) and prep.get('usage_complete',False))
        item['verification']=deepcopy(verification.get(identity,{}))
        review_usage=item['verification'].get('review_usage')
        if review_usage and all(type(review_usage.get(k)) is int and review_usage[k]>=0 for k in ['input_tokens','output_tokens']):
            item['independent_review_tokens']=review_usage['input_tokens']+review_usage['output_tokens']
        else:item['independent_review_tokens']=0 if item['state']!='candidate_generated' else None
        items.append(item)
    items.sort(key=lambda x:(list(MODES).index(x['preparation']),list(ARCHITECTURES).index(x['architecture'])))
    approved=[c for c in items if c.get('human_approved') is not None]
    total=sum(p['tokens'] for p in preparation.values())+sum(c.get('generation_tokens',0) for c in items)
    review_total=sum(c['independent_review_tokens'] or 0 for c in items)
    return {'controls':deepcopy(controls),'preparation':deepcopy(preparation),'cells':items,'planned_cells':6,
            'completed_cells':len(items),'generated_candidates':sum(c['state']=='candidate_generated' for c in items),
            'execution_successes':sum(c['verification'].get('status')=='succeeded' for c in items),
            'actual_generation_and_preparation_tokens':total,'recorded_independent_review_tokens':review_total,'recorded_all_model_tokens':total+review_total,
            'usage_complete':all(c['usage_complete'] for c in items) and all(p.get('usage_complete',False) for p in preparation.values()),
            'human_accuracy':sum(c['human_approved'] is True for c in approved)/len(approved) if approved else None,
            'human_labels':len(approved),'scope':'M1 dataset-001; N=1 per cell; generation/preselection ablation, not full CPT or end-to-end investigation ablation'}


def render_comparison(result):
    e=lambda v:escape(str(v),quote=True)
    fmt=lambda v:f'{v:,.0f}'
    def money_text(value):
        try:
            number=Decimal(str(value))
            return e(f'{number:,.2f}') if number.is_finite() else e(value)
        except (ValueError,InvalidOperation):return e(value)
    complete=result['usage_complete'];maximum=max([c['standalone_tokens'] for c in result['cells']]+[1])
    cards=[];rows=[];money=[]
    for c in result['cells']:
        v=c['verification'];prep=result['preparation'][c['preparation']]['tokens']
        title=MODES[c['preparation']]+' × '+ARCHITECTURES[c['architecture']]
        total=c['standalone_tokens'];prefix='' if c['usage_complete'] else '至少 '
        status={'candidate_generated':'生成候选','generation_failed':'未形成合格候选','not_run_preparation_failed':'准备失败，未运行'}.get(c['state'],c['state'])
        execution={'succeeded':'只读执行成功','failed':'只读执行失败','not_run':'未执行'}.get(v.get('status'),'待执行')
        timed_out=v.get('status')=='failed' and v.get('error_type')=='TimeoutError'
        if timed_out:execution='只读执行超时'
        if v.get('cap_reached'):execution+='（触及行数上限）'
        url=c.get('native_preview','')
        preview=f'<p><a href="{e(url)}">查看这组 FineReport →</a></p>' if url.startswith('/webroot/decision/view/report?viewlet=') else ''
        cards.append(f'<article><div class="eyebrow">{e(MODES[c["preparation"]])}</div><h3>{e(ARCHITECTURES[c["architecture"]])}</h3><div class="cost">{prefix}{fmt(total)}<small> Token</small></div><div class="bar"><i style="width:{100*prep/maximum:.3f}%"></i><b style="width:{100*c.get("generation_tokens",0)/maximum:.3f}%"></b></div><p>{e(status)} · {e(execution)}</p><p class="muted">{prefix}准备 {fmt(prep)} + 生成 {fmt(c.get("generation_tokens",0))}<br>三架构摊销后 {prefix}{fmt(c["amortized_tokens"])} Token</p>{preview}</article>')
        val=lambda key:e(v[key]) if v.get(key) is not None else '—'
        review=v.get('review_gate') or ('执行超时，尚未审核' if timed_out else '待独立审核')
        review={'inconclusive':'证据不足，待人工','pass':'自动审核通过','fail':'已证明存在问题'}.get(review,review)
        human='无候选可审核' if c['state']!='candidate_generated' else ('已批准' if c.get('human_approved') is True else '未批准' if c.get('human_approved') is False else '待人工审核')
        failure=c.get('failure_reason',c.get('error_type',''))
        elapsed=c.get('generation_wall_seconds');elapsed=f'{elapsed:.1f}s' if isinstance(elapsed,(int,float)) else '—'
        rows.append(f'<tr><th>{e(title)}</th><td>{e(status)}<br><small>{e(failure)}</small></td><td>{e(execution)}</td><td>{val("row_count")}</td><td>{val("column_count")}</td><td>{val("days_null")}</td><td>{val("area_null")}</td><td>{val("inatmoney_null")}</td><td>{e(review)}</td><td>{fmt(c["independent_review_tokens"]) if c["independent_review_tokens"] is not None else "—"}</td><td>{human}</td><td>{elapsed}</td></tr>')
        for currency,amounts in v.get('currency_amounts',{}).items():
            money.append(f'<tr><th>{e(title)}</th><td>{e(currency)}</td><td>{money_text(amounts.get("total","—"))}</td><td>{money_text(amounts.get("unknown_age","—"))}</td><td>{money_text(amounts.get("converted_rmb","—"))}</td></tr>')
    actual=('' if complete else '至少 ')+fmt(result['actual_generation_and_preparation_tokens'])
    money_section=('<h2>金额结果对照</h2><p class="muted">按币种分别列示，不跨币种相加。这些是候选实际查询结果的汇总，不是企业认可的标准答案。金额显示保留两位，原始数值保留在私有JSON。各组在不同时间只读执行，数据库期间变化也可能影响差异。</p><div class="table"><table><thead><tr><th>配置</th><th>币种</th><th>原币未收总额</th><th>未知账龄原币金额</th><th>折算RMB总额</th></tr></thead><tbody>'+''.join(money)+'</tbody></table></div>') if money else ''
    expert=result['preparation'].get('expert',{})
    prep_note='<p class="muted">本次 Expert 选中了 '+e(expert['selected_schema_count'])+' 个元数据引用；它的准备消耗计入上方成本，不代表业务数据行数。</p>' if 'selected_schema_count' in expert else ''
    if result.get('preview_notice'):prep_note+='<p class="muted">'+e(result['preview_notice'])+' <a href="https://help.fanruan.com/finereport/doc-view-281.html">FineReport官方注册说明</a></p>'
    lookup={c['cell']:c for c in result['cells']};pairs=[]
    for architecture,title in ARCHITECTURES.items():
        left=lookup.get('expert__'+architecture);right=lookup.get('planner_direct__'+architecture)
        if left and right and left['usage_complete'] and right['usage_complete'] and right['standalone_tokens']:
            delta=(left['standalone_tokens']/right['standalone_tokens']-1)*100
            pairs.append(f'<tr><th>{e(title)}</th><td>{fmt(left["standalone_tokens"])}</td><td>{fmt(right["standalone_tokens"])}</td><td>{delta:+.1f}%</td></tr>')
    paired_section=('<h2>同一架构：有／无 Expert 的成对结果</h2><p class="muted">包含准备成本的单独运行 Token 差异。负值表示本轮更少，正值表示更多；失败配置同样计入成本，不能把低成本直接当作好效果。N=1，尚无显著性结论。</p><div class="table"><table><thead><tr><th>架构</th><th>有 Expert</th><th>无 Expert</th><th>有 vs 无 Token 差异</th></tr></thead><tbody>'+''.join(pairs)+'</tbody></table></div>') if pairs else ''
    return '''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>M1 六组消融实验对比</title><style>
    *{box-sizing:border-box}body{margin:0;background:#f5f6fa;color:#17233d;font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif}main{max-width:1440px;margin:auto;padding:42px 32px}h1{font-size:36px;line-height:1.2;margin:12px 0}h2{margin-top:38px}.eyebrow{color:#5463ac;font-size:13px;font-weight:700;letter-spacing:.08em}.intro{max-width:1000px;color:#536078}.stats{display:flex;gap:15px;flex-wrap:wrap;margin:28px 0}.stat{padding:16px 24px;background:white;border:1px solid #e1e5ef;border-radius:12px;min-width:180px}.stat strong{font-size:27px;display:block}.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:18px}article{background:white;padding:22px;border:1px solid #e1e5ef;border-radius:14px}h3{margin:8px 0}.cost{font-size:29px;font-weight:700}.cost small{font-size:13px;font-weight:400}.bar{height:16px;display:flex;background:#f0f2f8;border-radius:4px;overflow:hidden;margin:18px 0}.bar i{background:#b2a8e8}.bar b{background:#4767df}.muted,small{color:#667289;font-size:12px}.table{overflow:auto;background:white;border:1px solid #e1e5ef;border-radius:12px}table{border-collapse:collapse;width:100%;font-size:13px;white-space:nowrap}th,td{padding:15px 12px;border-bottom:1px solid #e8ebf3;text-align:left}thead{background:#edf0f8}tbody th{white-space:normal;min-width:180px;max-width:230px}td:nth-child(2){white-space:normal;min-width:160px;max-width:260px}td small{overflow-wrap:anywhere}aside{background:#eaf0ff;border-left:4px solid #4767df;padding:18px 22px;border-radius:6px}.legend{font-size:13px;color:#65708a}.legend i{display:inline-block;width:12px;height:12px;margin-right:6px;background:#b2a8e8}.legend b{display:inline-block;width:12px;height:12px;margin:0 6px 0 18px;background:#4767df}code{word-break:break-all}.footer{margin-top:28px;font-size:12px;color:#667289}@media(max-width:900px){.grid{grid-template-columns:1fr}main{padding:24px 16px}h1{font-size:28px}}
    </style><main><div class="eyebrow">EVOQUERY · CONTROLLED RESEARCH PILOT</div><h1>同一示例任务，六种 Agent 配置</h1><p class="intro">冻结同一份 U8 原 SQL、U9 候选证据、模型和参数。比较独立 Data Expert 预筛选与下层三种架构的实际结果；不提供前一版候选 SQL，不引入人工 U9 答案。</p>'''+f'''<div class="stats"><div class="stat">完成实验格<strong>{result['completed_cells']} / 6</strong></div><div class="stat">通过框架输出门<strong>{result['generated_candidates']}</strong></div><div class="stat">只读执行成功<strong>{result['execution_successes']}</strong></div><div class="stat">已获人工标签<strong>{result['human_labels']}</strong></div><div class="stat">已回执准备＋生成 Token<strong>{actual}</strong></div><div class="stat">含独立审核的已记录Token<strong>{fmt(result["recorded_all_model_tokens"])}</strong></div></div><aside><b>这是什么实验？</b> 单案例、每格一次的探索性消融。成功执行 SQL 不代表业务正确；目前没有人工 Gold 标签，不能计算最终正确率，也不能据此宣布哪种架构普遍更优。独立核验与人工批准均单列。</aside>{prep_note}<h2>Token 成本对比</h2><p class="legend"><i></i>Data Expert 准备成本<b></b>架构生成成本（含内部咨询性审查与重试）</p><p class="muted">每张卡显示单独运行该配置的成本。Expert 只实际运行一次，由三个架构复用；顶部实际总量只计一次准备成本。独立 Review Token 在下表单列，并计入含审核总量。历史数据库探索与本体编译成本是固定输入的形成成本，本轮未重复计入。缓存 Token 未折算为费用。</p><div class="grid">{''.join(cards)}</div>{paired_section}<h2>产出与核验对照</h2><div class="table"><table><thead><tr><th>配置</th><th>候选生成</th><th>只读执行</th><th>行数</th><th>字段数</th><th>账龄空值</th><th>区域空值</th><th>金额空值</th><th>独立审核</th><th>独立审核Token</th><th>人工结论</th><th>生成墙钟时间</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>{money_section}<h2>如何读这些数字</h2><p>首先看是否产出可执行、兼容原字段的候选，再看同一业务结果中的缺失和金额是否一致，最后比较完整 Token 消耗。少 Token 但没有可用结果不算更优；缺失较少也可能来自错误填充，必须独立核验。</p><p>本轮固定了共同证据候选集，研究的是“是否由 Expert 筛选”和“A/B/C 编排”的差异，没有测试自动探索整个数据库的能力。A 为 Requirement → Planner → Worker → 咨询性审查；B 当前增加 Supervisor 调用，但仍强制固定 Planner → Worker → Reviewer，不代表自由调度；C 在一次单 Agent 输出中完成同一产物合同。</p><div class="footer">Scope: synthetic report · U8/U9 只读<br>Controls fingerprint: <code>{e(result['controls']['fingerprint'])}</code><br>历史漏传原SQL的运行不纳入此比较。— 表示未得到或不适用，不能当作0。</div></main></html>'''
