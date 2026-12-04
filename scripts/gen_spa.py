#!/usr/bin/env python3
"""按「前端取数」重写看板：页面只做渲染，数据全部来自后端接口。

- 桌面版：/dashboard.html
- 手机版：/m.html（六个标签）
两者共用 /api/public/snapshot（5 秒刷新）与 /api/public/rounds（运行记录）。
页面本身不含任何业务数据，静态文件只生成一次，数据永远是最新的。
"""

from __future__ import annotations

import pathlib

DIST = pathlib.Path("/home/ubuntu/binancetrade/web/dist")

COMMON_JS = r"""
const BJ = 'Asia/Shanghai';
const fmtT = ts => ts ? new Date(ts * 1000).toLocaleString('zh-CN', {hour12:false, timeZone:BJ}) : '-';
const fmtShort = ts => ts ? new Date(ts * 1000).toLocaleTimeString('zh-CN', {hour12:false, timeZone:BJ}) : '-';
const num = (v, d=2) => (v===null||v===undefined||isNaN(Number(v))) ? '-' : Number(v).toFixed(d);
const sgn = (v, d=2, suf='') => {
  const n = Number(v||0);
  const cls = n>0 ? 'up' : (n<0 ? 'down' : 'sub');
  return `<span class="${cls}">${n>0?'+':''}${n.toFixed(d)}${suf}</span>`;
};
const esc = s => String(s??'').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const SESSION = {rth:'美股盘中', pre:'盘前', post:'盘后', closed:'休市'};
const setHTML = (id, html) => { const el = document.getElementById(id); if (el) el.innerHTML = html; };
const setText2 = (id, txt) => { const el = document.getElementById(id); if (el) el.textContent = txt; };
const KIND = {basis:'基差回归', intraday:'盘中趋势', sector_momentum:'板块动量',
              sector_reversion:'板块回归', event_momentum:'事件顺势', event_reversal:'事件反转',
              external:'手工/外部', bug:'缺陷产物(已排除)'};
const SIDE = {LONG:'多单', SHORT:'空单'};

async function fetchSnap() {
  const r = await fetch('/api/public/snapshot?t=' + Date.now());
  if (!r.ok) throw new Error('接口 ' + r.status);
  return r.json();
}
"""

DESKTOP_JS = r"""
let SNAP = null;

function renderPositions(d) {
  const ps = d.positions || [];
  if (!ps.length) return '<div class="empty">当前空仓</div>';
  const rows = ps.map(p => {
    const e = Number(p.entry||0), m = Number(p.mark||0);
    const tp = p.tp?Number(p.tp):null, sl = p.sl?Number(p.sl):null;
    let w = 0, cls = 'pb-loss';
    if (tp && sl && m) {
      w = Math.max(0, Math.min(100, (m-sl)/((tp-sl)||1)*100));
      cls = ((m-e)*(p.side==='LONG'?1:-1) > 0) ? 'pb-win' : 'pb-loss';
    }
    const used = p.sl && e && m ? Math.max(0, Math.min(100, ((p.side==='LONG'?(e-m):(m-e))/(Math.abs(sl-e)||1))*100)) : 0;
    return `<tr>
      <td><b>${esc(p.symbol)}</b></td>
      <td class="${p.side==='LONG'?'long':'short'}">${SIDE[p.side]||p.side}</td>
      <td>${num(p.qty)}</td><td>${num(e)}</td><td>${num(m)}</td>
      <td>${sgn(p.upnl,2,' U')}</td><td>${sgn(p.roe_pct,2,'%')}</td>
      <td>${sl?num(sl)+`<div class="sub">距 ${sgn(p.sl_distance_pct,2,'%')}</div>`:'-'}
          <div class="ruler"><span class="r-fill" style="width:${used.toFixed(0)}%"></span></div></td>
      <td>${tp?num(tp):'-'}<div class="pb ${cls}"><span class="pb-fill" style="width:${w.toFixed(0)}%"></span><i class="pb-dot" style="left:${w.toFixed(0)}%"></i></div></td>
    </tr>`;
  }).join('');
  return `<table><thead><tr><th>标的</th><th>方向</th><th>数量</th><th>开仓</th><th>现价</th>
    <th>浮盈亏</th><th>收益率</th><th>止损 · 缓冲</th><th>止盈 · 进度</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function renderAlgos(d) {
  const a = d.algos || [];
  if (!a.length) return '<div class="empty">暂无挂单</div>';
  const rows = a.map(x => `<tr><td>${esc(x.symbol)}</td><td>${esc(x.action||'')}</td>
    <td><span class="pill ${x.kind==='止损'?'bad':'ok'}">${esc(x.kind||'')}</span></td>
    <td>${num(x.trigger,2)}</td><td>${sgn(x.distance_pct,2,'%')}</td>
    <td>${esc(x.status||'')}</td></tr>`).join('');
  return `<table><thead><tr><th>标的</th><th>动作</th><th>类型</th><th>触发价</th><th>距现价</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function renderPlan(d) {
  const p = d.plan || [];
  if (!p.length) return '<div class="empty">本轮无符合门槛的标的</div>';
  const rows = p.map(x => `<tr><td>${esc(x.sector||'')}</td><td><b>${esc(x.symbol)}</b></td>
    <td class="${x.side==='LONG'?'long':'short'}">${SIDE[x.side]||x.side}</td>
    <td>${(x.basis_pct===null||x.basis_pct===undefined)?'—':sgn(x.basis_pct,2,'%')}</td><td>${num((x.volume||0)/1e8,2)} 亿</td>
    <td>${sgn(x.funding,0,'%')}</td><td>${num(x.entry,2)}</td><td>${num(x.tp,2)}</td>
    <td>${num(x.sl,2)}</td><td>${num(x.risk_u,2)} U</td><td>${num(x.margin,2)}</td>
    <td>${x.status==='可开' ? '<span class="pill ok">可开</span>' : '<span class="pill bad">已拦截</span>'}</td></tr>`).join('');
  return `<table><thead><tr><th>板块</th><th>标的</th><th>方向</th><th>基差</th><th>成交额</th>
    <th>资金费</th><th>入场</th><th>止盈</th><th>止损</th><th>风险</th><th>保证金</th><th>状态</th></tr></thead>
    <tbody>${rows}</tbody></table>`;
}

function renderSignals(d) {
  const rows = (d.signals.rows||[]).slice(0, 10).map(s => `<tr>
    <td>${esc(s.symbol)}</td><td>${esc(s.sector||'')}</td>
    <td>${sgn(s.basis_pct,2,'%')}</td><td>${num((s.quote_volume||0)/1e8,2)} 亿</td>
    <td>${sgn(s.funding_apr,0,'%')}</td>
    <td>${s.triggered? '<span class="pill ok">已触发</span>' : '<span class="pill">未触发</span>'}</td>
    <td class="sub">${esc((s.skip_reason||'').slice(0,60))}</td></tr>`).join('');
  return `<table><thead><tr><th>标的</th><th>板块</th><th>基差</th><th>成交额</th>
    <th>资金费</th><th>状态</th><th>说明</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function renderTrades(d) {
  const rows = (d.trades||[]).map(t => `<tr><td>${fmtT(t.entry_ts)}</td><td>${esc(t.symbol)}</td>
    <td class="${t.side==='LONG'?'long':'short'}">${SIDE[t.side]||t.side}</td>
    <td>${num(t.entry_price)}</td><td>${t.exit_price?num(t.exit_price):'持仓中'}</td>
    <td>${t.exit_ts?fmtT(t.exit_ts):'-'}</td>
    <td>${sgn(t.pnl_net!==null&&t.pnl_net!==undefined?t.pnl_net:t.pnl,2,' U')}</td>
    <td class="sub">${esc(t.exit_reason||'-')}</td></tr>`).join('');
  return `<table><thead><tr><th>开仓时间</th><th>标的</th><th>方向</th><th>开仓价</th><th>平仓价</th>
    <th>平仓时间</th><th>净盈亏</th><th>退出原因</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function renderLegs(d) {
  const rows = (d.legs||[]).map(l => `<tr><td>${KIND[l.kind]||esc(l.kind)}</td><td>${l.trades}</td>
    <td>${num(l.win_rate,1)}%</td><td>${sgn(l.pnl,2,' U')}</td><td>${sgn(l.avg_pnl,3,' U')}</td></tr>`).join('');
  return `<table><thead><tr><th>信号腿</th><th>笔数</th><th>胜率</th><th>累计净盈亏</th><th>单笔均值</th></tr></thead><tbody>${rows}</tbody></table>`;
}

function renderNews(d) {
  const n = d.news || [];
  if (!n.length) return '<div class="empty">暂无新闻</div>';
  return n.map(x => `<div class="item"><span>${esc((x.title||'').slice(0,70))}</span>
    <span class="sub">${fmtShort(x.ts)}${Number(x.sentiment||0) ? (Number(x.sentiment) > 0 ? ' · 偏多 ' + x.sentiment : ' · 偏空 ' + Math.abs(x.sentiment)) : ''}</span></div>`).join('');
}

function renderRules(d) {
  const r = d.rules || {};
  const chip = (t) => `<span class="pill acc">${t}</span>`;
  return [
    chip(`最多 <b>${r.max_positions||3}</b> 仓 · 同板块 ≤ <b>${r.max_per_sector||2}</b>`),
    chip(`卫星 ≤ ${r.max_satellite||2} · 单笔风险 <b>${(r.risk_per_trade_pct||2).toFixed(0)}%</b> 权益`),
    chip(`基差门槛 核心 ${r.basis_core||2}% / 卫星 ${r.basis_satellite||2.5}%`),
    chip(`成交额 ≥ ${((r.volume_min||1e8)/1e8).toFixed(0)} 亿 · 薄盘 ${((r.thin_volume_min||1.5e7)/1e7).toFixed(0)}000 万且点差 ≤ ${r.thin_spread_max||0.1}%`),
    chip(`TP +${r.tp_pct||2}% / SL −${r.sl_pct||1.5}%（按 ATR 自适应）`),
    chip(`BTC 24h ±${r.extreme_btc_pct||8}% 暂停加密代理开仓`),
  ].join('');
}

function paint(d) {
  const ov = d.overview || {};
  document.getElementById('meta').innerHTML =
    `<a href="/reports.html">运行记录</a> ｜ <a href="/reviews.html">复盘工单</a> ｜ ${SESSION[d.session]||d.session} ｜ 更新 ${fmtT(d.ts)}（北京时间）`;
  setHTML('kpi', `
    <div class="card"><div class="k">权益</div><div class="v">${num(ov.margin_balance)} U</div>
      <div class="sub">钱包 ${num(ov.wallet_balance)} · 可用 ${num(ov.available_balance)}</div></div>
    <div class="card"><div class="k">未实现盈亏</div><div class="v">${sgn(ov.unrealized_pnl,2)}</div>
      <div class="sub">账户收益率 ${sgn(ov.account_return_pct,2,'%')}</div></div>
    <div class="card"><div class="k">持仓</div><div class="v">${ov.positions||0} / ${(d.rules||{}).max_positions||3}</div>
      <div class="sub">止损保护 ${ov.stop_online?'在线':'异常'} · 风控 ${ov.risk_off?'只平不开':'正常'}</div></div>
    <div class="card"><div class="k">最近一轮</div><div class="v">${fmtShort((d.last_run||{}).ts)}</div>
      <div class="sub">扫描 ${(d.last_run||{}).scanned||0} · 触发 ${(d.last_run||{}).triggered||0} · 开 ${(d.last_run||{}).opened||0} · 平 ${(d.last_run||{}).closed||0}</div></div>`);
  const rulesBox = document.getElementById('rules');
  if (rulesBox) rulesBox.innerHTML = renderRules(d);
  setHTML('positions', renderPositions(d));
  setHTML('algos', renderAlgos(d));
  setHTML('plan', renderPlan(d));
  setHTML('signals', renderSignals(d));
  setHTML('trades', renderTrades(d));
  setHTML('legs', renderLegs(d));
  setHTML('news', renderNews(d));
}

async function tick() {
  try { SNAP = await fetchSnap(); paint(SNAP); }
  catch (e) { setText2('meta', '接口读取失败：' + e.message); }
}
tick(); setInterval(tick, 5000);
"""

MOBILE_JS = r"""
let SNAP = null;

function posCards(d) {
  const ps = d.positions || [];
  if (!ps.length) return '<div class="empty">当前空仓</div>';
  return ps.map(p => {
    const e = Number(p.entry||0), m = Number(p.mark||0);
    const tp = p.tp?Number(p.tp):null, sl = p.sl?Number(p.sl):null;
    let w = 0, cls = 'pb-loss';
    if (tp && sl && m) {
      w = Math.max(0, Math.min(100, (m-sl)/((tp-sl)||1)*100));
      cls = ((m-e)*(p.side==='LONG'?1:-1) > 0) ? 'pb-win' : 'pb-loss';
    }
    const used = p.sl && e && m ? Math.max(0, Math.min(100, ((p.side==='LONG'?(e-m):(m-e))/(Math.abs(sl-e)||1))*100)) : 0;
    return `<div class="pos">
      <div class="top"><span class="sym">${esc(p.symbol)}</span>
        <span class="badge ${p.side==='LONG'?'long':'short'}">${(SIDE[p.side]||p.side)} ${num(p.qty)}</span></div>
      <div class="row"><span>开 ${num(e)} → 现 ${num(m)}</span>
        <span>${sgn(p.upnl,2,' U')} · ${sgn(p.roe_pct,2,'%')}</span></div>
      <div class="pb ${cls}"><span class="pb-fill" style="width:${w.toFixed(0)}%"></span>
        <i class="pb-dot" style="left:${w.toFixed(0)}%"></i></div>
      <div class="legend"><span>止损 ${num(sl)}（${sgn(p.sl_distance_pct,2,'%')}）</span>
        <span>止盈 ${num(tp)}（${sgn(p.tp_distance_pct,2,'%')}）</span></div>
      <div class="ruler"><span class="r-fill" style="width:${used.toFixed(0)}%"></span></div>
      <div class="legend"><span>止损缓冲已用 ${used.toFixed(0)}%</span><span></span></div>
    </div>`;
  }).join('');
}

function tradeList(d) {
  const t = d.trades || [];
  if (!t.length) return '<div class="empty">暂无成交</div>';
  return t.slice(0,12).map(x => `<div class="item"><span class="l">${esc(x.symbol)} ${SIDE[x.side]||x.side}
    · ${esc(x.exit_reason||'持仓中')}<br><span class="sub">${fmtT(x.exit_ts)}</span></span>
    <span class="r nowrap">${sgn(x.pnl_net!==null&&x.pnl_net!==undefined?x.pnl_net:x.pnl,2,' U')}<br>
    <span class="sub">${num(x.exit_price)}</span></span></div>`).join('');
}

function signalList(d) {
  const s = (d.signals.rows||[]).slice(0,12);
  if (!s.length) return '<div class="empty">暂无信号</div>';
  return s.map(x => `<div class="item"><span class="l">${esc(x.symbol)}<br>
    <span class="sub">${esc(x.sector||'')}</span></span>
    <span class="r nowrap">${(x.basis_pct===null||x.basis_pct===undefined)?'—':sgn(x.basis_pct,2,'%')}<br><span class="sub">${x.triggered?'已触发':esc((x.skip_reason||'').slice(0,14))}</span></span></div>`).join('');
}

function planList(d) {
  const p = d.plan || [];
  if (!p.length) return '<div class="empty">本轮无符合门槛的标的</div>';
  const bTxt = (v) => (v === null || v === undefined) ? '—' : sgn(v, 2, '%');
  return p.map(x => {
    const why = (x.skip_reason || '').split('；')[0];
    const ok = x.status === '可开';
    return `<div class="item plan" style="align-items:flex-start">
      <div class="l">
        <div class="sym">${esc(x.symbol)}<span class="badge ${x.side==='LONG'?'long':'short'}">${SIDE[x.side]||x.side}</span></div>
        <div class="line">基差 ${bTxt(x.basis_pct)} · 风险 ${num(x.risk_u,2)} U</div>
        <div class="why">${ok ? '<span class="up">可开</span>' : '已拦截'}${why ? ' · ' + esc(why) : ''}</div>
      </div>
      <div class="r">
        <div class="nowrap">入 ${num(x.entry)}</div>
        <div class="line nowrap">止损 ${num(x.sl)}</div>
        <div class="line nowrap">止盈 ${num(x.tp)}</div>
      </div>
    </div>`;
  }).join('');
}

function legList(d) {
  const l = d.legs || [];
  if (!l.length) return '<div class="empty">暂无统计</div>';
  return l.map(x => `<div class="item"><span class="l">${KIND[x.kind]||esc(x.kind)}</span>
    <span class="r">${x.trades} 笔 · 胜率 ${num(x.win_rate,1)}%<br>${sgn(x.pnl,2,' U')}</span></div>`).join('');
}

function newsList(d) {
  const n = d.news || [];
  if (!n.length) return '<div class="empty">暂无新闻</div>';
  return n.slice(0,5).map(x => `<div class="item"><span class="l">${esc((x.title||'').slice(0,44))}</span>
    <span class="r">${fmtShort(x.ts)}</span></div>`).join('');
}

function paint(d) {
  const ov = d.overview || {};
  setText2('meta', `${SESSION[d.session]||d.session} · 更新 ${fmtT(d.ts)}（北京时间）`);
  setHTML('kpi', `
    <div><div class="k">权益</div><div class="v">${num(ov.margin_balance)} U</div></div>
    <div><div class="k">可用</div><div class="v">${num(ov.available_balance)} U</div></div>
    <div><div class="k">未实现</div><div class="v">${sgn(ov.unrealized_pnl,2)}</div></div>
    <div><div class="k">持仓</div><div class="v">${ov.positions||0} / ${(d.rules||{}).max_positions||3}</div></div>`);
  setHTML('risk', `<span>止损保护：${ov.stop_online?'在线':'异常'}</span><span>风控：${ov.risk_off?'只平不开':'正常'}</span>`);
  setHTML('positions', posCards(d));
  setHTML('positions2', posCards(d));
  setHTML('trades', tradeList(d));
  setHTML('signals', signalList(d));
  setHTML('plan', planList(d));
  setHTML('legs', legList(d));
}

async function tick() {
  try { SNAP = await fetchSnap(); paint(SNAP); }
  catch (e) { document.getElementById('meta').textContent = '接口读取失败：' + e.message; }
}
function go(k) {
  document.querySelectorAll('main section').forEach(s => s.hidden = (s.id !== 'tab-' + k));
  document.querySelectorAll('nav button').forEach(b => b.classList.toggle('on', b.dataset.tab === k));
  window.scrollTo(0,0);
  if (k === 'rounds') loadRounds();
  if (k === 'news') loadNews();
}
async function loadNews() {
  const box = document.getElementById('news-page');
  const meta = document.getElementById('news-meta');
  const onlyKey = document.getElementById('news-key').checked;
  box.innerHTML = '<div class="empty">读取中…</div>';
  try {
    const d = await (await fetch('/api/public/news?limit=40' + (onlyKey ? '&only_key=true' : '') + '&t=' + Date.now())).json();
    const rows = d.rows || [];
    meta.textContent = `共 ${rows.length} 条 · 更新 ${fmtT(d.ts)}`;
    box.innerHTML = rows.length ? rows.map(n => {
      const imp = Number(n.importance || 0);
      const stars = '★'.repeat(Math.min(3, imp));
      const senti = Number(n.sentiment || 0);
      const cls = senti > 0 ? 'up' : (senti < 0 ? 'down' : 'sub');
      return `<div class="item" style="display:block;padding:11px 0">
        <div style="display:flex;justify-content:space-between;gap:10px">
          <span class="${imp >= 2 ? 'up' : 'sub'}" style="font-size:11px">${stars || '·'}</span>
          <span class="sub" style="font-size:11px;white-space:nowrap">${fmtShort(n.ts)}</span>
        </div>
        <div style="margin-top:4px;line-height:1.55">${esc((n.title || '').slice(0, 160))}</div>
        <div class="sub" style="font-size:11px;margin-top:3px">
          ${esc(n.source || '')}${n.symbols ? ' · ' + esc(n.symbols) : ''}
          <span class="${cls}">${senti > 0 ? '偏多 ' + senti : (senti < 0 ? '偏空 ' + Math.abs(senti) : '中性')}</span>
        </div></div>`;
    }).join('') : '<div class="empty">暂无新闻</div>';
  } catch (e) { box.innerHTML = '<div class="empty">读取失败：' + e.message + '</div>'; }
}

async function loadRounds() {
  const box = document.getElementById('rounds');
  box.innerHTML = '<div class="empty">读取中…</div>';
  try {
    const d = await (await fetch('/api/public/rounds?limit=8&t='+Date.now())).json();
    const rows = (d.rounds||[]).map(r => `<div class="round">
      <div class="row" style="color:#cfdcee;font-weight:600"><span>${fmtT(r.ts)}</span>
      <span>扫描 ${r.scanned} · 触发 ${r.triggered} · 开 ${r.opened} · 平 ${r.closed}</span></div>
      ${(r.steps||[]).slice(0,6).map(s=>`<div class="step">· ${esc(s)}</div>`).join('')}</div>`).join('');
    box.innerHTML = rows || '<div class="empty">暂无记录</div>';
  } catch (e) { box.innerHTML = '<div class="empty">读取失败：'+e.message+'</div>'; }
}
tick(); setInterval(tick, 5000);
"""

DESKTOP_CSS = """
:root{--bg:#080d17;--card:#111a2b;--line:#1e2a40;--ink:#e8eef8;--sub:#7c8da8;
--up:#22c55e;--down:#ef4444;--acc:#3b82f6}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1000px 500px at 20% -10%,#13203a,#080d17 60%);
color:var(--ink);font:14px/1.6 -apple-system,"PingFang SC",sans-serif;padding:22px 26px 60px}
h1{font-size:22px;margin:0 0 4px}
.meta{color:var(--sub);font-size:12px;margin-bottom:16px}
a{color:#5aa2ff;text-decoration:none}
.card{background:linear-gradient(180deg,#111a2b,#0d1524);border:1px solid var(--line);border-radius:14px;padding:16px}
.grid{display:grid;gap:14px}
.k4{grid-template-columns:repeat(4,1fr)}
.k2{grid-template-columns:1fr 1fr}
.k{color:var(--sub);font-size:12px}
.v{font-size:24px;font-weight:700;margin:2px 0}
.sub{color:var(--sub);font-size:12px}
h2{font-size:14px;color:#b9c9df;margin:0 0 12px;font-weight:600}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:8px;border-bottom:1px solid #16223a;text-align:left;vertical-align:top}
th{color:var(--sub);font-size:11px;text-transform:uppercase;letter-spacing:.5px}
.up{color:var(--up)}.down{color:var(--down)}
.long{color:var(--up);font-weight:600}.short{color:var(--down);font-weight:600}
.pill{font-size:11px;padding:1px 8px;border-radius:999px;border:1px solid #2b3f5e;color:#9fb6d4}
.pill.ok{color:#22c55e;border-color:#1c4a33}.pill.bad{color:#ef4444;border-color:#4a1f1f}
.item{display:flex;justify-content:space-between;gap:12px;padding:7px 0;border-bottom:1px solid #16223a}
.item:last-child{border-bottom:0}
.empty{color:var(--sub);padding:8px 0}
.pb{position:relative;height:8px;margin-top:6px;border-radius:5px;min-width:110px;
background:linear-gradient(90deg,rgba(239,68,68,.35),#1b2740 50%,rgba(34,197,94,.35));border:1px solid #23324e}
.pb-fill{position:absolute;left:0;top:0;bottom:0;border-radius:4px;opacity:.85}
.pb-win .pb-fill{background:linear-gradient(90deg,rgba(34,197,94,.2),rgba(34,197,94,.75))}
.pb-loss .pb-fill{background:linear-gradient(90deg,rgba(239,68,68,.75),rgba(239,68,68,.2))}
.pb-dot{position:absolute;top:-3px;width:3px;height:14px;background:#e8eef8;border-radius:2px;transform:translateX(-1.5px)}
.ruler{position:relative;height:3px;margin-top:5px;border-radius:2px;background:#16223a;overflow:hidden;min-width:96px}
.r-fill{position:absolute;left:0;top:0;bottom:0;background:linear-gradient(90deg,#f59e0b,#ef4444)}
.tablewrap{overflow-x:auto}
@media(max-width:900px){body{padding:12px}.k4,.k2{grid-template-columns:1fr 1fr}}
"""

MOBILE_CSS = """
:root{--bg:#070c16;--card:#111a2b;--line:#1e2a40;--ink:#e9f0fa;--sub:#7f90aa;
--up:#22c55e;--down:#ef4444;--acc:#2f6fed}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:linear-gradient(180deg,#0b1424,#070c16 38%);color:var(--ink);
font:15px/1.6 -apple-system,"PingFang SC",sans-serif}
header{padding:14px 16px 8px}h1{font-size:19px;margin:0;font-weight:700}
.meta{color:var(--sub);font-size:11px;margin-top:2px}
main{padding:4px 14px 96px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px;margin-bottom:12px}
h2{font-size:13px;color:#b9c9df;margin:0 0 10px;font-weight:600}
#kpi{display:grid;grid-template-columns:1fr 1fr;gap:10px}
#kpi>div{background:#0d1626;border-radius:12px;padding:11px 12px}
#kpi .k{color:var(--sub);font-size:11px}
#kpi .v{font-size:21px;font-weight:700;margin-top:3px}
.row{display:flex;justify-content:space-between;align-items:baseline;font-size:12.5px;color:var(--sub);margin-top:8px}
.pos{border:1px solid var(--line);border-radius:14px;padding:12px;background:#0d1626;margin-bottom:10px}
.pos .top{display:flex;justify-content:space-between;align-items:baseline}
.sym{font-size:17px;font-weight:700}
.badge{font-size:11px;padding:2px 9px;border-radius:999px;border:1px solid #2b3f5e}
.badge.long{color:var(--up);border-color:#1c4a33}.badge.short{color:var(--down);border-color:#4a1f1f}
.up{color:var(--up)}.down{color:var(--down)}.sub{color:var(--sub)}
.pb{position:relative;height:8px;margin-top:12px;border-radius:6px;
background:linear-gradient(90deg,rgba(239,68,68,.32),#1b2740 50%,rgba(34,197,94,.32));border:1px solid #22314b}
.pb-fill{position:absolute;left:0;top:0;bottom:0;border-radius:5px;opacity:.9}
.pb-win .pb-fill{background:linear-gradient(90deg,rgba(34,197,94,.2),rgba(34,197,94,.8))}
.pb-loss .pb-fill{background:linear-gradient(90deg,rgba(239,68,68,.8),rgba(239,68,68,.2))}
.pb-dot{position:absolute;top:-3px;width:3px;height:14px;background:#e8eef8;border-radius:2px;transform:translateX(-1.5px)}
.ruler{position:relative;height:3px;margin-top:6px;border-radius:2px;background:#16223a;overflow:hidden}
.r-fill{position:absolute;left:0;top:0;bottom:0;background:linear-gradient(90deg,#f59e0b,#ef4444)}
.legend{display:flex;justify-content:space-between;font-size:10.5px;color:var(--sub);margin-top:5px}
.item{padding:10px 0;border-bottom:1px solid #16223a;display:flex;justify-content:space-between;gap:12px;font-size:13px}
.nowrap{white-space:nowrap}
.ell{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:62vw}
.item .l{flex:1 1 auto;min-width:0}
.item .r{flex:0 0 auto;white-space:nowrap;text-align:right}
.plan .sym{font-size:15px;font-weight:700;display:flex;align-items:center;gap:6px;white-space:nowrap}
.plan .line{font-size:12px;color:var(--sub);margin-top:3px;white-space:nowrap}
.plan .why{font-size:11px;color:#8a9cb6;margin-top:3px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.item:last-child{border-bottom:0}
.item .r{color:var(--sub);font-size:12px;text-align:right;white-space:nowrap}
.empty{color:var(--sub);font-size:13px;padding:6px 0}
.round{border-left:2px solid #24344e;padding:2px 0 2px 10px;margin-bottom:14px}
.step{color:#a9bcd6;font-size:12.5px;margin-top:4px}
nav{position:fixed;left:0;right:0;bottom:0;display:grid;grid-template-columns:repeat(7,1fr);
background:rgba(12,19,32,.96);border-top:1px solid var(--line);padding:8px 4px calc(8px + env(safe-area-inset-bottom))}
nav button{background:none;border:0;color:var(--sub);font-size:11px;padding:6px 0;display:flex;
flex-direction:column;align-items:center;gap:3px;font-family:inherit}
nav button.on{color:#6ea8ff}
.btn{display:block;text-align:center;padding:12px;border-radius:12px;background:var(--acc);color:#fff;
font-size:14px;font-weight:600;margin-top:12px;text-decoration:none}
"""

DESKTOP_HTML = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>BinanceTrade · 交易看板</title>
<style>__CSS__</style></head><body>
<h1>BinanceTrade 交易看板</h1>
<div class="meta" id="meta">接口读取中…</div>

<div class="card" id="rules" style="margin-bottom:14px;font-size:12px;line-height:2"></div>

<div class="grid k4" id="kpi" style="margin-bottom:14px"></div>

<div class="card" style="margin-bottom:14px"><h2>当前持仓</h2>
  <div class="tablewrap" id="positions"></div></div>

<div class="grid k2" style="margin-bottom:14px">
  <div class="card"><h2>条件单</h2><div class="tablewrap" id="algos"></div></div>
  <div class="card"><h2>本轮交易计划</h2><div class="tablewrap" id="plan"></div></div>
</div>

<div class="card" style="margin-bottom:14px"><h2>最新信号（最近一次扫描）</h2>
  <div class="tablewrap" id="signals"></div></div>

<div class="card" style="margin-bottom:14px"><h2>最近成交</h2>
  <div class="tablewrap" id="trades"></div></div>

<div class="grid k2">
  <div class="card"><h2>按信号腿统计（近 30 天）</h2><div class="tablewrap" id="legs"></div></div>
  <div class="card"><h2>今日头条</h2><div id="news"></div></div>
</div>

<script>__JS__</script>
</body></html>"""

MOBILE_HTML = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#070c16"><title>BinanceTrade · 手机版</title>
<style>__CSS__</style></head><body>
<header><h1>BinanceTrade</h1><div class="meta" id="meta">接口读取中…</div></header>
<main>
  <section id="tab-overview">
    <div class="card"><div id="kpi"></div><div class="row" id="risk"></div></div>
    <div class="card"><h2>当前持仓</h2><div id="positions"></div></div>
  </section>
  <section id="tab-positions" hidden><div class="card"><h2>持仓详情</h2><div id="positions2"></div></div></section>
  <section id="tab-trades" hidden><div class="card"><h2>最近成交（净盈亏）</h2><div id="trades"></div></div></section>
  <section id="tab-signals" hidden>
    <div class="card"><h2>交易计划</h2><div id="plan"></div></div>
    <div class="card"><h2>最新信号</h2><div id="signals"></div></div>
    <div class="card"><a class="btn" href="/candidates.html">去审批候选</a></div>
  </section>
  <section id="tab-rounds" hidden><div class="card"><h2>最近几轮决策</h2><div id="rounds"></div></div>
    <div class="card"><a class="btn" href="/reports.html">查看完整运行记录</a></div></section>
  <section id="tab-news" hidden>
    <div class="card">
      <div class="row" style="margin:0 0 8px"><span class="sub" id="news-meta">读取中…</span>
        <label class="sub"><input type="checkbox" id="news-key" onchange="loadNews()"> 只看重要</label></div>
      <div id="news-page"></div>
    </div>
  </section>
  <section id="tab-settings" hidden>
    <div class="card"><h2>按信号腿统计</h2><div id="legs"></div></div>
    <div class="card"><h2>关于</h2>
      <div class="row"><span>数据源</span><span>与网页看板同一接口</span></div>
      <a class="btn" href="/reviews.html">复盘工单（可下载）</a>
      <a class="btn" href="/download/">检查更新 / 下载安装包</a>
      <div class="row"><span>桌面版</span><a href="/dashboard.html">打开 →</a></div>
    </div>
  </section>
</main>
<nav>
  <button data-tab="overview" class="on" onclick="go('overview')">◎ 概览</button>
  <button data-tab="positions" onclick="go('positions')">◈ 持仓</button>
  <button data-tab="trades" onclick="go('trades')">≡ 成交</button>
  <button data-tab="signals" onclick="go('signals')">⚡ 信号</button>
  <button data-tab="news" onclick="go('news')">▤ 头条</button>
  <button data-tab="rounds" onclick="go('rounds')">◷ 记录</button>
  <button data-tab="settings" onclick="go('settings')">··· 设置</button>
</nav>
<script>__JS__</script>
</body></html>"""


def main() -> int:
    desktop = DESKTOP_HTML.replace("__CSS__", DESKTOP_CSS).replace("__JS__", COMMON_JS + DESKTOP_JS)
    mobile = MOBILE_HTML.replace("__CSS__", MOBILE_CSS).replace("__JS__", COMMON_JS + MOBILE_JS)
    (DIST / "dashboard.html").write_text(desktop, encoding="utf-8")
    (DIST / "m.html").write_text(mobile, encoding="utf-8")
    for name, html in (("dashboard.html", desktop), ("m.html", mobile)):
        mirror = pathlib.Path("/home/wmac/astrbot/data/trading") / name
        if mirror.parent.exists():
            mirror.write_text(html, encoding="utf-8")
    print("written dashboard.html", len(desktop), "bytes; m.html", len(mobile), "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
