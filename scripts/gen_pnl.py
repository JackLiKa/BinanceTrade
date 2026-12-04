"""生成历史交易盈亏页 /pnl.html（自包含，无外部依赖）。

数据源：GET /api/public/pnl（只读，与看板同源）
输出：/home/wmac/astrbot/data/trading/pnl.html

用法：python scripts/gen_pnl.py [输出目录]
"""

from __future__ import annotations

import pathlib
import sys
import os
import tempfile

OUT_DIR = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "/home/wmac/astrbot/data/trading")

HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>历史盈亏 · BinanceTrade</title>
<style>
:root{--bg:#0b0e14;--card:#141a24;--card2:#1b2331;--line:#25303f;--fg:#e8eef7;--dim:#8797ab;
--up:#33d69f;--down:#ff5c7a;--acc:#5aa9ff;--warn:#ffc857}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,"PingFang SC","Microsoft YaHei",system-ui,sans-serif}
a{color:var(--acc);text-decoration:none}
.wrap{max-width:1180px;margin:0 auto;padding:16px 14px 60px}
header{display:flex;flex-wrap:wrap;gap:10px;align-items:center;justify-content:space-between;margin-bottom:14px}
h1{font-size:17px;margin:0;font-weight:600}
.sub{color:var(--dim);font-size:12px}
.tools{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
button,select{background:var(--card2);color:var(--fg);border:1px solid var(--line);border-radius:8px;
padding:6px 10px;font-size:13px;cursor:pointer}
button:hover{border-color:var(--acc)}
button.on{background:var(--acc);color:#08101c;border-color:var(--acc);font-weight:600}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(132px,1fr));gap:10px;margin-bottom:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 12px}
.card .k{color:var(--dim);font-size:12px;margin-bottom:4px}
.card .v{font-size:19px;font-weight:600;font-variant-numeric:tabular-nums}
.card .n{color:var(--dim);font-size:11px;margin-top:2px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px;margin-bottom:14px}
.panel h2{font-size:13px;margin:0 0 10px;color:var(--dim);font-weight:600;letter-spacing:.04em}
.up{color:var(--up)}.down{color:var(--down)}.dim{color:var(--dim)}.warn{color:var(--warn)}
nav{display:flex;gap:12px;font-size:12px}
svg{display:block;width:100%;height:auto;overflow:visible}
table{width:100%;border-collapse:collapse;font-size:13px;font-variant-numeric:tabular-nums}
th,td{padding:7px 8px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th{color:var(--dim);font-weight:500;font-size:12px;cursor:pointer;user-select:none;position:sticky;top:0;background:var(--card)}
th:first-child,td:first-child{text-align:left}
tbody tr:hover{background:#1a2230}
.scroll{max-height:520px;overflow:auto}
.two{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media(max-width:760px){.two{grid-template-columns:1fr}}
.tag{display:inline-block;padding:1px 6px;border-radius:6px;background:#20293a;color:var(--dim);font-size:11px}
.empty{color:var(--dim);text-align:center;padding:22px 0}
</style>
</head>
<body>
<div class="wrap">
<header>
  <div>
    <h1>历史交易盈亏</h1>
    <div class="sub" id="sub">加载中…</div>
    <nav><a href="/dashboard.html">总看板</a><a href="/reports.html">报告</a><a href="/m.html">移动版</a></nav>
  </div>
  <div class="tools">
    <span id="ranges"></span>
    <select id="fkind"><option value="">全部信号腿</option></select>
    <button id="csv">导出 CSV</button>
    <button id="refresh">刷新</button>
  </div>
</header>

<div class="cards" id="cards"></div>

<div class="panel">
  <h2>累计净盈亏（含手续费/资金费/滑点）</h2>
  <div id="curve"></div>
</div>

<div class="panel">
  <h2>新闻驱动 shadow（只记录，不下单） <span class="dim" id="shadowMeta"></span></h2>
  <div class="cards" id="shadowCards"></div>
  <div id="shadowCurve"></div>
  <div class="scroll" style="margin-top:8px">
    <table id="shadowTbl"><thead></thead><tbody></tbody></table>
  </div>
</div>

<div class="two">
  <div class="panel"><h2>账户权益（钱包+浮盈）</h2><div id="wallet"></div></div>
  <div class="panel"><h2>每日净盈亏</h2><div id="daily"></div></div>
</div>

<div class="two">
  <div class="panel"><h2>按标的</h2><div class="scroll" id="bysym"></div></div>
  <div class="panel"><h2>按信号腿 / 方向</h2><div class="scroll" id="bykind"></div></div>
</div>

<div class="two">
  <div class="panel"><h2>按平仓原因</h2><div class="scroll" id="byexit"></div></div>
  <div class="panel"><h2>持仓时长分组</h2><div class="scroll" id="hold"></div></div>
</div>

<div class="panel">
  <h2>成交明细 <span class="dim" id="cnt"></span></h2>
  <div class="scroll"><table id="tbl"><thead></thead><tbody></tbody></table></div>
</div>
</div>

<script>
const api = '/api/public/pnl';
let DATA = null, DAYS = 0, KIND = '', SORT = {key:'exit_ts', dir:-1};

const fmtU = v => (v>=0?'+':'') + v.toFixed(2) + ' U';
const cls = v => v>0?'up':(v<0?'down':'dim');
const pct = v => (v>=0?'+':'') + v.toFixed(2) + '%';
const money = v => v.toFixed(2);
const dts = ts => { const d=new Date(ts*1000); return d.toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}); };
const dshort = ts => { const d=new Date(ts*1000); return (d.getMonth()+1)+'/'+d.getDate(); };
const esc = s => String(s==null?'':s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));

function card(k,v,n,vcls){ return `<div class="card"><div class="k">${k}</div>
  <div class="v ${vcls||''}">${v}</div><div class="n">${n||''}</div></div>`; }

function renderCards(s){
  if(!s.trades){ document.getElementById('cards').innerHTML = card('暂无成交','—',''); return; }
  document.getElementById('cards').innerHTML = [
    card('净盈亏', fmtU(s.net), `毛利 ${fmtU(s.gross)} · 成本 ${money(s.fees+s.funding)}`, cls(s.net)),
    card('胜率', s.win_rate.toFixed(1)+'%', `${s.wins}胜 / ${s.losses}负 / ${s.trades}笔`),
    card('盈亏比', s.profit_factor.toFixed(2), `均盈 ${money(s.avg_win)} / 均亏 ${money(s.avg_loss)}`),
    card('期望值', fmtU(s.expectancy), '每笔平均净收益', cls(s.expectancy)),
    card('最大回撤', money(s.max_dd)+' U', `相对累计峰值 ${s.max_dd_pct.toFixed(0)}%`, 'down'),
    card('成本占比', s.cost_pct.toFixed(0)+'%', '手续费+资金费 / 毛利', s.cost_pct>30?'warn':''),
    card('平均 ROI', pct(s.avg_roi_pct), `平均持仓 ${Math.round(s.avg_hold_min)} 分钟`, cls(s.avg_roi_pct)),
    card('最好 / 最差', `${money(s.best)} / ${money(s.worst)}`, `日均夏普 ${s.sharpe_daily}`, ''),
  ].join('');
}

// 通用折线/面积图
function lineChart(el, pts, opts){
  const o = Object.assign({w:1000,h:260,pad:34,fmt:money,zero:true}, opts||{});
  if(!pts.length){ el.innerHTML='<div class="empty">暂无数据</div>'; return; }
  const xs = pts.map(p=>p.x), ys = pts.map(p=>p.y);
  let y0 = Math.min(...ys), y1 = Math.max(...ys);
  if(o.zero){ y0 = Math.min(y0,0); y1 = Math.max(y1,0); }
  if(y1===y0){ y1=y0+1; }
  const x0 = Math.min(...xs), x1 = Math.max(...xs);
  const sx = v => o.pad + (x1===x0?0:(v-x0)/(x1-x0))*(o.w-2*o.pad);
  const sy = v => o.h-o.pad - (v-y0)/(y1-y0)*(o.h-2*o.pad);
  const path = pts.map((p,i)=>(i?'L':'M')+sx(p.x).toFixed(1)+' '+sy(p.y).toFixed(1)).join(' ');
  const area = `M${sx(xs[0]).toFixed(1)} ${sy(o.zero?0:y0).toFixed(1)} ` +
    pts.map(p=>`L${sx(p.x).toFixed(1)} ${sy(p.y).toFixed(1)}`).join(' ') +
    ` L${sx(xs[xs.length-1]).toFixed(1)} ${sy(o.zero?0:y0).toFixed(1)} Z`;
  const last = ys[ys.length-1];
  const color = (o.color||(last>=0?'var(--up)':'var(--down)'));
  const grid = [0,.25,.5,.75,1].map(f=>{ const y=o.pad+f*(o.h-2*o.pad); const v=y1-(y1-y0)*f;
    return `<line x1="${o.pad}" y1="${y.toFixed(1)}" x2="${o.w-o.pad}" y2="${y.toFixed(1)}"
      stroke="#25303f" stroke-width="1"/>
      <text x="${o.pad-6}" y="${(y+4).toFixed(1)}" fill="#8797ab" font-size="11" text-anchor="end">${o.fmt(v)}</text>`;}).join('');
  const xlab = [0,.33,.66,1].map(f=>{ const i=Math.min(pts.length-1,Math.round(f*(pts.length-1)));
    return `<text x="${sx(xs[i]).toFixed(1)}" y="${o.h-8}" fill="#8797ab" font-size="11" text-anchor="middle">${o.xlabel?o.xlabel(pts[i].x):dshort(pts[i].x)}</text>`;}).join('');
  el.innerHTML = `<svg viewBox="0 0 ${o.w} ${o.h}" preserveAspectRatio="none">
    <defs><linearGradient id="g${o.id||'a'}" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="${color}" stop-opacity=".28"/>
      <stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>
    ${grid}<path d="${area}" fill="url(#g${o.id||'a'})"/>
    <path d="${path}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round"/>
    ${o.zero?`<line x1="${o.pad}" y1="${sy(0).toFixed(1)}" x2="${o.w-o.pad}" y2="${sy(0).toFixed(1)}" stroke="#3a475c" stroke-dasharray="3 3"/>`:''}
    ${xlab}</svg>`;
}

// 柱状图（日盈亏）
function barChart(el, pts){
  if(!pts.length){ el.innerHTML='<div class="empty">暂无数据</div>'; return; }
  const w=1000,h=260,pad=34, xs=pts.map(p=>p.x), ys=pts.map(p=>p.y);
  let y0=Math.min(...ys,0), y1=Math.max(...ys,0); if(y1===y0) y1=y0+1;
  const sx=v=>pad+(xs.length===1?0:(v-xs[0])/(xs[1]-xs[0]||1))*0+ (pad+((xs.indexOf(v))/(Math.max(1,xs.length-1)))*(w-2*pad));
  const bw=Math.max(1.5,(w-2*pad)/xs.length*0.6);
  const sy=v=>h-pad-(v-y0)/(y1-y0)*(h-2*pad);
  const bars=pts.map((p,i)=>{ const x=pad+(i/(Math.max(1,xs.length-1)))*(w-2*pad);
    const y=sy(p.y), z=sy(0); const top=Math.min(y,z), hh=Math.max(1,Math.abs(z-y));
    return `<rect x="${(x-bw/2).toFixed(1)}" y="${top.toFixed(1)}" width="${bw.toFixed(1)}" height="${hh.toFixed(1)}"
      fill="${p.y>=0?'var(--up)':'var(--down)'}" opacity=".85" rx="1"/>`;}).join('');
  el.innerHTML = `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
    <line x1="${pad}" y1="${sy(0).toFixed(1)}" x2="${w-pad}" y2="${sy(0).toFixed(1)}" stroke="#3a475c"/>
    ${bars}
    <text x="${pad-6}" y="${(sy(y1)+4).toFixed(1)}" fill="#8797ab" font-size="11" text-anchor="end">${money(y1)}</text>
    <text x="${pad-6}" y="${(sy(y0)+4).toFixed(1)}" fill="#8797ab" font-size="11" text-anchor="end">${money(y0)}</text>
    <text x="${pad}" y="${h-8}" fill="#8797ab" font-size="11">${pts[0].label}</text>
    <text x="${w-pad}" y="${h-8}" fill="#8797ab" font-size="11" text-anchor="end">${pts[pts.length-1].label}</text>
  </svg>`;
}

function table(el, rows, cols){
  if(!rows.length){ el.innerHTML='<div class="empty">暂无数据</div>'; return; }
  const head = cols.map(c=>`<th>${c.t}</th>`).join('');
  const body = rows.map(r=>'<tr>'+cols.map(c=>`<td class="${c.cls?c.cls(r):''}">${c.v(r)}</td>`).join('')+'</tr>').join('');
  el.innerHTML = `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

const COLS = [
  {t:'标的', v:r=>esc(r.symbol)},
  {t:'笔数', v:r=>r.trades},
  {t:'胜率', v:r=>r.win_rate.toFixed(0)+'%'},
  {t:'净盈亏', v:r=>fmtU(r.net), cls:r=>cls(r.net)},
  {t:'成本', v:r=>money(r.cost||0)},
  {t:'均笔', v:r=>fmtU(r.avg_net), cls:r=>cls(r.avg_net)},
  {t:'均ROI', v:r=>pct(r.avg_roi_pct||0), cls:r=>cls(r.avg_roi_pct||0)},
];

function renderShadow(s){
  s = s || {};
  const box = document.getElementById('shadowCards');
  const meta = document.getElementById('shadowMeta');
  if(!s.total){
    box.innerHTML = card('暂无记录','—','等待美股 RTH + 放量触发');
    document.getElementById('shadowCurve').innerHTML='<div class="empty">还没有已结算的 shadow</div>';
    document.getElementById('shadowTbl').querySelector('thead').innerHTML='';
    document.getElementById('shadowTbl').querySelector('tbody').innerHTML='';
    meta.textContent='';
    return;
  }
  meta.textContent = `更新于 ${new Date((s.updated_at||0)*1000).toLocaleString('zh-CN')}`;
  box.innerHTML = [
    card('累计记录', s.total, `${s.open} 持仓 / ${s.settled} 已结算`),
    card('胜率', (s.win_rate||0).toFixed(1)+'%', `${s.settled} 笔已结算`, (s.win_rate||0)>=50?'up':'down'),
    card('平均每笔', pct(s.avg_ret_pct||0), '已结算样本', cls(s.avg_ret_pct||0)),
    card('累计盈亏', pct(s.total_ret_pct||0), '按 ret% 简单累加', cls(s.total_ret_pct||0)),
  ].join('');
  const curve = (s.curve||[]).map(p=>({x:p.ts,y:p.cum}));
  lineChart(document.getElementById('shadowCurve'), curve,
    {id:'s', fmt:v=>v.toFixed(2)+'%', color:'var(--acc)'});
  const rows = s.latest || [];
  const cols = [
    {t:'触发时间', v:r=>dts(r.trigger_ts)},
    {t:'标的', v:r=>`${esc(r.symbol)}<div class="dim" style="font-size:11px">${esc(r.ticker||'')}</div>`},
    {t:'方向', v:r=>`<span class="tag">${esc(r.side)}</span>`},
    {t:'分数', v:r=>(r.score==null?'—':Number(r.score).toFixed(1))},
    {t:'情绪', v:r=>(r.sentiment>0?'+':'')+(r.sentiment||0)},
    {t:'参考入场', v:r=>r.entry_ref==null?'—':money(r.entry_ref)},
    {t:'出场/现价', v:r=>{
      if(r.status==='settled' && r.exit_price!=null) return money(r.exit_price);
      if(r.status==='open' && r.mark_price!=null) return money(r.mark_price)+' <span class="dim">现</span>';
      return '—';
    }},
    {t:'盈亏%', v:r=>{
      const v = r.status==='settled'?r.ret_pct:(r.status==='open'?r.ret_pct_live:null);
      return v==null?'—':pct(v);
    }, cls:r=>cls(r.status==='settled'?(r.ret_pct||0):(r.ret_pct_live||0))},
    {t:'结果', v:r=>{
      if(r.status==='open') return '<span class="tag">持仓中</span>';
      if(r.status==='skipped') return '<span class="tag warn" title="'+esc(r.reason||'')+'">跳过</span>';
      const m={win:'胜',lose:'负',flat:'平'};
      return `<span class="${r.outcome==='win'?'up':(r.outcome==='lose'?'down':'dim')}">${m[r.outcome]||esc(r.outcome||'—')}</span>`;
    }},
  ];
  const t = document.getElementById('shadowTbl');
  t.querySelector('thead').innerHTML = '<tr>'+cols.map(c=>`<th>${c.t}</th>`).join('')+'</tr>';
  t.querySelector('tbody').innerHTML = rows.map(r=>'<tr>'+cols.map(c=>
    `<td class="${c.cls?c.cls(r):''}">${c.v(r)}</td>`).join('')+'</tr>').join('')
    || '<tr><td colspan="9" class="empty">暂无记录</td></tr>';
}

function render(d){
  DATA = d;
  const s = d.summary;
  document.getElementById('sub').textContent =
    `${d.total} 笔已平仓 · 生成于 ${new Date(d.generated_at).toLocaleString('zh-CN')} · 自动刷新 60s`;
  renderCards(s);
  renderShadow(d.shadow);
  lineChart(document.getElementById('curve'),
    d.curve.map(p=>({x:p.ts,y:p.cum})), {id:'c', fmt:money});
  lineChart(document.getElementById('wallet'),
    d.wallet.map(p=>({x:p.ts,y:p.equity})), {id:'w', color:'var(--acc)', zero:false, fmt:money});
  barChart(document.getElementById('daily'),
    d.daily.map(p=>({x:p.date,y:p.pnl,label:p.date.slice(5)})));
  table(document.getElementById('bysym'), d.by_symbol, COLS);
  table(document.getElementById('bykind'),
    d.by_kind.concat(d.by_side.map(x=>Object.assign({},x,{key:'方向 '+x.key}))), COLS);
  table(document.getElementById('byexit'), d.by_exit, COLS);
  table(document.getElementById('hold'), d.holding, [
    {t:'持仓时长', v:r=>esc(r.label)},
    {t:'笔数', v:r=>r.trades},
    {t:'胜率', v:r=>r.win_rate.toFixed(0)+'%'},
    {t:'净盈亏', v:r=>fmtU(r.net), cls:r=>cls(r.net)},
    {t:'均笔', v:r=>r.avg_net?fmtU(r.avg_net):'—', cls:r=>cls(r.avg_net||0)},
  ]);
  // 筛选下拉
  const sel = document.getElementById('fkind');
  if(sel.options.length <= 1 && d.kinds && d.kinds.length){
    d.kinds.forEach(k=>{ const o=document.createElement('option'); o.value=k; o.textContent=k; sel.appendChild(o); });
  }
  renderTrades();
}

function renderTrades(){
  if(!DATA) return;
  const rows = (DATA.trades||[]).slice().sort((a,b)=>{
    const k=SORT.key; const va=a[k], vb=b[k];
    if(typeof va==='string') return SORT.dir*String(va).localeCompare(String(vb));
    return SORT.dir*((va||0)-(vb||0));
  });
  document.getElementById('cnt').textContent = `共 ${rows.length} 笔`;
  const cols = [
    {t:'平仓时间', k:'exit_ts', v:r=>dts(r.exit_ts)},
    {t:'标的', k:'symbol', v:r=>esc(r.symbol)},
    {t:'方向', k:'side', v:r=>`<span class="tag">${r.side}</span>`},
    {t:'腿', k:'kind', v:r=>esc(r.kind)},
    {t:'开仓', k:'entry', v:r=>money(r.entry)},
    {t:'平仓', k:'exit', v:r=>money(r.exit)},
    {t:'净盈亏', k:'net', v:r=>fmtU(r.net), cls:r=>cls(r.net)},
    {t:'毛利', k:'gross', v:r=>money(r.gross), cls:r=>cls(r.gross)},
    {t:'手续费', k:'fees', v:r=>money(r.fees)},
    {t:'ROI', k:'roi_pct', v:r=>pct(r.roi_pct), cls:r=>cls(r.roi_pct)},
    {t:'持仓', k:'hold_min', v:r=>Math.round(r.hold_min)+'m'},
    {t:'原因', k:'exit_reason', v:r=>esc(r.exit_reason)},
  ];
  const t = document.getElementById('tbl');
  t.querySelector('thead').innerHTML = '<tr>'+cols.map(c=>
    `<th data-k="${c.k}">${c.t}${SORT.key===c.k?(SORT.dir<0?' ↓':' ↑'):''}</th>`).join('')+'</tr>';
  t.querySelector('tbody').innerHTML = rows.map(r=>'<tr>'+cols.map(c=>
    `<td class="${c.cls?c.cls(r):''}">${c.v(r)}</td>`).join('')+'</tr>').join('')
    || '<tr><td colspan="12" class="empty">暂无成交</td></tr>';
  t.querySelectorAll('th').forEach(th=>th.onclick=()=>{
    const k=th.dataset.k; SORT = {key:k, dir: SORT.key===k? -SORT.dir : -1}; renderTrades();
  });
}

async function load(){
  const q = new URLSearchParams({days:DAYS});
  if(KIND) q.set('kind', KIND);
  try{
    const r = await fetch(api + '?' + q.toString(), {cache:'no-store'});
    if(!r.ok) throw new Error('HTTP '+r.status);
    render(await r.json());
  }catch(e){
    document.getElementById('sub').textContent = '拉取失败：' + e.message;
  }
}

function buildRanges(){
  const box = document.getElementById('ranges');
  const opts = [[0,'全部'],[1,'今天'],[7,'7天'],[30,'30天']];
  box.innerHTML = opts.map(([d,l],i)=>
    `<button data-days="${d}" class="${i===0?'on':''}">${l}</button>`).join(' ');
  box.querySelectorAll('button').forEach(b=>b.onclick=()=>{
    DAYS = parseInt(b.dataset.days,10);
    box.querySelectorAll('button').forEach(x=>x.classList.toggle('on', x===b));
    load();
  });
}

document.getElementById('fkind').onchange = e => { KIND = e.target.value; load(); };
document.getElementById('refresh').onclick = load;
document.getElementById('csv').onclick = () => {
  if(!DATA) return;
  const head = ['平仓时间','标的','方向','腿','开仓','平仓','净盈亏','毛利','手续费','资金费','ROI%','持仓分钟','平仓原因'];
  const lines = [head.join(',')].concat((DATA.trades||[]).map(r=>[
    new Date(r.exit_ts*1000).toISOString(), r.symbol, r.side, r.kind, r.entry, r.exit,
    r.net, r.gross, r.fees, r.funding, r.roi_pct, Math.round(r.hold_min),
    '"'+(r.exit_reason||'')+'"'].join(',')));
  const blob = new Blob(["\ufeff"+lines.join('\n')], {type:'text/csv;charset=utf-8'});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'binancetrade_pnl_'+new Date().toISOString().slice(0,10)+'.csv';
  a.click(); URL.revokeObjectURL(a.href);
};

buildRanges(); load();
setInterval(load, 60000);
</script>
</body>
</html>
"""


def write_page(out_dir: pathlib.Path | None = None) -> pathlib.Path:
    """原子写：先写同目录临时文件再 replace。

    /home/wmac/astrbot/data/trading 是 777，但 pnl.html 属主可能不是当前
    生成用户；直接 truncate 会 EACCES，而目录内 rename 不受文件属主限制。
    """
    target_dir = pathlib.Path(out_dir or OUT_DIR)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / "pnl.html"
    fd, tmp_name = tempfile.mkstemp(prefix=".pnl-", suffix=".html", dir=target_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(HTML)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


def main() -> None:
    target = write_page()
    print(f"wrote {target} ({target.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
