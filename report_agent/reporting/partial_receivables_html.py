"""Self-contained review preview; does not grant or persist approval."""
from decimal import Decimal
import html
import json


def render_partial_receivables(bundle,*,notes=()):
    def esc(value):return html.escape(str(value),quote=True)
    def fmt(value):return '未核实' if value is None else format(Decimal(value),',.2f')
    coverage=bundle['coverage'];cards=[]
    labels=['0–30天','31–60天','61–90天','91–120天','120天以上','未分类账龄']
    if coverage['negative_age_rows']:labels[0]='≤30天（含负值）'
    preview=bundle['scope_status']!='complete_bounded_result'
    for currency in bundle['currencies']:
        amount=currency['amounts']['outstandingAmount'];values=amount['buckets']+[amount['unknown_age']]
        maximum=max([abs(Decimal(v)) for v in values if v is not None]+[Decimal(1)])
        bars=[]
        for label,value in zip(labels,values):
            width=0 if value is None else min(100,float(abs(Decimal(value))/maximum*100))
            bars.append('<div class="barrow"><span>'+label+'</span><div class="track"><i style="width:'+str(width)+'%" class="'+('unknown' if label==labels[-1] else '')+'"></i></div><strong>'+fmt(value)+'</strong></div>')
        statuses={'pass':'内部核对通过','fail':'内部核对发现不一致','inconclusive':'内部核对尚不能确认'}
        cards.append('<article><div class="cardhead"><h2>'+esc(currency['currency_display'])+' · 原币</h2><span class="pill">'+statuses[amount['internal_check']]+'</span></div><p class="muted">'+('预览金额小计' if preview else '候选总未收金额')+'</p><p class="total">'+fmt(amount['total'])+'</p>'+''.join(bars)+
          '<p class="muted">已知账龄 '+fmt(amount['known_age'])+' ＋ 未分类 '+fmt(amount['unknown_age'])+' ＝ 总未收 '+fmt(amount['total'])+'</p>'+
          '<p class="muted">原五档合计 '+fmt(amount['existing_bucket_sum'])+'；与总额差额 '+fmt(amount['existing_bucket_gap'])+'。</p></article>')
    review={'pass':'通过','fail':'发现问题','inconclusive':'尚不能确认'}[bundle['approval']['business_validation']]
    notes_html=''.join('<li>'+esc(n)+'</li>' for n in [*bundle['disclosures'],*notes])
    scope_warning=('<div class="warning">当前是有界预览，可能截断。所有金额仅为已返回记录的小计，不能代表完整报表总额。</div>' if preview else '')
    if coverage['negative_age_rows']:
        scope_warning+='<div class="warning">'+str(coverage['negative_age_rows'])+'行负账龄，沿用原CASE首档但仍待核实。</div>'
    # JSON is data, never HTML. Enterprise values enter cells via textContent.
    data=json.dumps(bundle,ensure_ascii=False,default=str).replace('&','\\u0026').replace('<','\\u003c').replace('>','\\u003e').replace('\u2028','\\u2028').replace('\u2029','\\u2029')
    page='''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>M1 应收候选 · 主报表与待核实清单</title>
<style>body{margin:0;background:#f3f5f7;color:#1d2939;font:15px/1.6 system-ui,"Microsoft YaHei",sans-serif}main{max-width:1440px;margin:auto;padding:30px}h1{font-size:28px;margin:4px 0}h2{font-size:18px;margin:0}.muted{font-size:13px;color:#667085}.top{display:flex;justify-content:space-between;gap:20px;align-items:center}.pill{font-size:12px;border-radius:20px;padding:5px 10px;background:#eef1f5;color:#475467}.warning{border-left:4px solid #dc9109;background:#fff5dc;padding:14px 18px;margin:20px 0}.stats{display:flex;gap:14px;flex-wrap:wrap;margin:22px 0}.stat{background:white;border:1px solid #e1e6ed;border-radius:12px;padding:14px 22px;min-width:130px}.stat strong{display:block;font-size:25px}.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:18px}article,.panel{background:white;border:1px solid #e1e6ed;border-radius:14px;padding:20px;margin-bottom:18px}.cardhead{display:flex;justify-content:space-between;gap:8px;align-items:center}.total{font-size:25px;font-weight:650;margin:12px 0}.barrow{display:grid;grid-template-columns:90px 1fr 120px;gap:10px;align-items:center;font-size:12px;margin:9px 0}.barrow strong{text-align:right;font-variant-numeric:tabular-nums}.track{height:12px;background:#eef2f7;border-radius:4px;overflow:hidden}.track i{height:100%;display:block;background:#3275b9}.track i.unknown{background:#dc9109}nav,.filters{display:flex;gap:10px;flex-wrap:wrap;align-items:center;margin:18px 0}button,input,select{font:inherit;padding:8px 12px;border:1px solid #d0d5dd;background:white;border-radius:8px}button{cursor:pointer}button.active{background:#185c96;color:white}input{min-width:250px}table{border-collapse:collapse;width:100%;white-space:nowrap;font-size:13px}td,th{padding:10px 12px;border-bottom:1px solid #e9edf2;text-align:left}th{background:#f5f7fa;position:sticky;top:0}td.money{text-align:right;font-variant-numeric:tabular-nums}.tablewrap{overflow:auto;max-height:640px}.missing{color:#9a6700;background:#fff7e6}.pages{display:flex;justify-content:space-between;align-items:center;margin-top:14px}code{word-break:break-all;font-size:12px}ul{padding-left:22px}@media(max-width:600px){main{padding:14px}.top{display:block}.charts{display:block}.barrow{grid-template-columns:80px 1fr 110px}}</style></head><body><main>
<header class="top"><div><p class="muted">M1 · dataset-001 · 阶段性交付候选</p><h1>应收报表与已知缺口</h1><p class="muted">保留原查询记录，未知信息明确标注；各币种分别展示。</p></div><span class="pill">待人工审核</span></header>
<div class="warning">账龄日期暂用已授权的出货确认日期代理。金额、汇率、历史余额及业务口径仍待核实；本页不代表完整迁移成功。</div>
__SCOPE_WARNING__<section class="stats">__STATS__</section><section class="charts">__CHARTS__</section>
<nav><button id="tab-report" class="active">主报表</button><button id="tab-pending">待核实清单</button><button id="tab-notes">核验与说明</button></nav>
<section id="report-panel" class="panel"><div class="filters"><input id="search" placeholder="搜索客户、编码或币种"><select id="filter"><option value="all">全部记录</option><option value="unknown_age">日期未知</option><option value="unknown_region">区域未维护</option><option value="amount">金额缺失或异常</option></select><label><input id="all-columns" type="checkbox" style="min-width:0"> 查看原24列</label></div><p class="muted" id="table-caption"></p><div class="tablewrap"><table><thead id="head"></thead><tbody id="body"></tbody></table></div><div class="pages"><span id="page-label"></span><div><button id="prev">上一页</button> <button id="next">下一页</button></div></div></section>
<section id="notes-panel" class="panel" hidden><h2>核验与说明</h2><p>独立Review：__REVIEW__；人工决定：待审核。内部金额核对只验证候选结果的算术一致性。</p><ul>__NOTES__</ul><p class="muted">结果引用：<code>__REF__</code></p><p class="muted">候选SQL哈希：<code>__HASH__</code></p><p class="muted">本页基于已保存的只读查询结果，不会连接或修改数据库。审核批准仍由正式审核流程记录。</p></section>
<script id="report-data" type="application/json">__DATA__</script><script>
const bundle=JSON.parse(document.getElementById('report-data').textContent);
const names={code:'客户编码',name:'客户',cexchName:'币种',country:'国家',area:'区域',days:'账龄天数',outstandingAmount:'未收原币',outstandingAmountRMB:'未收折算RMB',iNatMoney:'iNatMoney'};
const flagNames={unknown_age:'日期未知',invalid_age:'账龄值异常',negative_age:'负账龄，待核实',unknown_region:'区域未维护',unknown_country:'国家未知',unknown_currency:'币种未知',unverified_outstandingAmount:'原币金额缺失或异常',unverified_outstandingAmountRMB:'折算金额缺失或异常',unverified_iNatMoney:'iNatMoney未取到值'};
let tab='report',page=0;const size=25;
function cell(tr,value,cls=''){const td=document.createElement('td');td.textContent=value;td.className=cls;tr.appendChild(td);}
function draw(){const query=document.getElementById('search').value.toLocaleLowerCase(),filter=document.getElementById('filter').value;
let rows=bundle.annotations.filter(a=>{const r=bundle.rows[a.row_index];return (tab!=='pending'||a.flags.length)&& (filter==='all'||(filter==='amount'?a.flags.some(f=>f.startsWith('unverified_')):a.flags.includes(filter)))&&[r.code,r.name,r.cexchName].some(v=>String(v??'').toLocaleLowerCase().includes(query));});
page=Math.min(page,Math.max(0,Math.ceil(rows.length/size)-1));const full=document.getElementById('all-columns').checked;
const columns=full?bundle.columns:['code','name','cexchName','country','area','days','outstandingAmount','outstandingAmountRMB'];
const head=document.getElementById('head');head.replaceChildren();const hr=document.createElement('tr');for(const k of [...columns,'待核实事项']){const th=document.createElement('th');th.textContent=names[k]??k;hr.appendChild(th);}head.appendChild(hr);
const body=document.getElementById('body');body.replaceChildren();for(const a of rows.slice(page*size,page*size+size)){const r=bundle.rows[a.row_index],tr=document.createElement('tr');for(const k of columns){let value=r[k],missing=value===null||value===undefined||value==='';if(k==='days'&&a.flags.includes('unknown_age')){value='日期未知';missing=true;}else if(k==='area'&&a.flags.includes('unknown_region')){value='区域未维护';missing=true;}else if(missing)value='未核实';cell(tr,String(value),missing?'missing':(/Amount|Money|^level/.test(k)?'money':''));}cell(tr,a.flags.map(f=>flagNames[f]??f).join('；')||'无字段缺失标记（业务口径仍待核实）');body.appendChild(tr);}
document.getElementById('table-caption').textContent=tab==='pending'?'此处列出已知字段缺失或异常；同一记录可有多项问题，不代表其他记录已经财务验收。':'原业务记录和值保留，缺失标记仅用于展示。';
document.getElementById('page-label').textContent=`共 ${rows.length} 条 · 第 ${rows.length?page+1:0}/${Math.ceil(rows.length/size)} 页`;
document.getElementById('prev').disabled=page===0;document.getElementById('next').disabled=(page+1)*size>=rows.length;}
for(const k of ['report','pending','notes'])document.getElementById('tab-'+k).onclick=()=>{tab=k;page=0;for(const b of ['report','pending','notes'])document.getElementById('tab-'+b).classList.toggle('active',k===b);document.getElementById('report-panel').hidden=k==='notes';document.getElementById('notes-panel').hidden=k!=='notes';if(k!=='notes')draw();};
for(const id of ['search','filter','all-columns'])document.getElementById(id).addEventListener('input',()=>{page=0;draw();});document.getElementById('prev').onclick=()=>{page--;draw();};document.getElementById('next').onclick=()=>{page++;draw();};draw();
</script></main></body></html>'''
    stats=''.join('<div class="stat"><span>'+label+'</span><strong>'+str(coverage[key])+'</strong></div>' for key,label in [('rows','原报表记录'),('known_age_rows','账龄已知'),('unknown_age_rows','日期未知'),('unknown_region_rows','区域未维护')])
    replacements={'__STATS__':stats,'__CHARTS__':''.join(cards),'__REVIEW__':review,'__NOTES__':notes_html,
                  '__SCOPE_WARNING__':scope_warning,
                  '__REF__':esc(bundle['source']['execution_ref']),'__HASH__':esc(bundle['source'].get('sql_sha256')),'__DATA__':data}
    # Replace template tokens once; do not interpret data as new template syntax.
    import re
    return re.sub('|'.join(re.escape(k) for k in replacements),lambda m:replacements[m.group()],page)
