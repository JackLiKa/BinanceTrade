#!/usr/bin/env python3
"""手机版看板（/m.html）生成器。

只生成手机版：底部 8 个标签（概览/持仓/成交/信号/头条/记录/盈亏/设置），
页面本身不含业务数据，数据全部由浏览器向 /api/public/* 拉取。

注意：当前线上 m.html 的原生成器是 astrbot 侧的 gen_spa.py（dash_loop.sh 每 60 秒
重写一次），本脚本与其手机版模板保持一致；App 下载入口的改动也需同步到该生成器，
否则会被下一次自动重写覆盖。
"""

from __future__ import annotations

import pathlib

OUT = pathlib.Path("/home/ubuntu/binancetrade/web/dist/m.html")
MIRROR = pathlib.Path("/home/wmac/astrbot/data/trading/m.html")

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

// 上次快照本地缓存：重开页面先秒出上次数据，再后台刷新（隧道延迟下体验差别很大）
const SNAP_CACHE = 'bt_snap_v1';
function cacheSave(d) { try { localStorage.setItem(SNAP_CACHE, JSON.stringify(d)); } catch (e) {} }
function cacheLoad() { try { const s = localStorage.getItem(SNAP_CACHE); return s ? JSON.parse(s) : null; } catch (e) { return null; } }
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
  const n = (d.news || []).slice(0, 5);
  if (!n.length) return '<div class="empty">暂无新闻</div>';
  return n.map(x => {
    const imp = Number(x.importance || 0);
    const senti = Number(x.sentiment || 0);
    return `<div class="nw"><div class="nh"><span class="stars">${'★'.repeat(Math.min(3, imp)) || '·'}</span>
      <span class="sub">${fmtShort(x.ts)}</span>
      ${senti ? `<span class="${senti > 0 ? 'up' : 'down'}" style="font-size:11px">${senti > 0 ? '偏多 ' + senti : '偏空 ' + Math.abs(senti)}</span>` : ''}</div>
      <div class="nt">${esc(x.title || '')}</div></div>`;
  }).join('');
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
  setHTML('news', newsList(d));
}

async function tick() {
  try { SNAP = await fetchSnap(); cacheSave(SNAP); paint(SNAP); }
  catch (e) { document.getElementById('meta').textContent = '接口读取失败：' + e.message; }
}
function go(k) {
  document.querySelectorAll('main section').forEach(s => s.hidden = (s.id !== 'tab-' + k));
  document.querySelectorAll('nav button').forEach(b => b.classList.toggle('on', b.dataset.tab === k));
  window.scrollTo(0,0);
  if (k === 'rounds') loadRounds();
  if (k === 'news') loadNews();
  if (k === 'pnl') loadPnl();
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
        <div style="margin-top:4px;line-height:1.55">${esc(n.title || '')}</div>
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
// 页面不可见时停轮询，回到前台立刻刷新一次（省流量、避免后台抢占）
let _loopTimer = null;
function startLoop() {
  if (_loopTimer) clearInterval(_loopTimer);
  _loopTimer = setInterval(tick, 5000);
}
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { if (_loopTimer) { clearInterval(_loopTimer); _loopTimer = null; } }
  else { tick(); startLoop(); }
});
(function firstPaint() {
  const c = cacheLoad();
  if (c) { SNAP = c; paint(SNAP); setText2('meta', '已显示上次数据，正在刷新…'); }
})();

// ---------- App 下载 / 更新入口 ----------
const APP_BANNER_OFF = 'bt_app_banner_off';
const APP_BTN_FALLBACK = '下载 / 更新安卓 App';
function setAppVersion(v) {
  const title = document.getElementById('app-banner-title');
  const btn = document.getElementById('about-download');
  if (title) title.textContent = v ? `安卓 App v${v} 可直接安装 →` : '安卓 App 可直接安装 →';
  if (btn) btn.textContent = v ? `下载 / 更新安卓 App（v${v}）` : APP_BTN_FALLBACK;
}
function dismissAppBanner() {
  try { localStorage.setItem(APP_BANNER_OFF, '1'); } catch (e) {}
  const el = document.getElementById('app-banner');
  if (el) el.hidden = true;
}
async function initAppDownload() {
  let off = false;
  try { off = localStorage.getItem(APP_BANNER_OFF) === '1'; } catch (e) {}
  const banner = document.getElementById('app-banner');
  if (banner) banner.hidden = off;
  try {
    const r = await fetch('/download/latest.json?t=' + Date.now(), { cache: 'no-store' });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const d = await r.json();
    setAppVersion(d && d.version ? String(d.version) : '');
  } catch (e) {
    setAppVersion('');
  }
}
initAppDownload();
tick();
startLoop();

"""
MOBILE_CSS = """
:root{--bg:#070c16;--card:#111a2b;--line:#1e2a40;--ink:#e9f0fa;--sub:#7f90aa;
--up:#22c55e;--down:#ef4444;--acc:#2f6fed}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:linear-gradient(180deg,#0b1424,#070c16 38%);color:var(--ink);
font:15px/1.6 -apple-system,"PingFang SC",sans-serif}
header{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:14px 16px 8px}
header>div{min-width:0}
h1{font-size:19px;margin:0;font-weight:700}
.meta{color:var(--sub);font-size:11px;margin-top:2px}
.appbtn{flex:0 0 auto;display:inline-flex;align-items:center;justify-content:center;
min-height:42px;padding:0 16px;border-radius:999px;background:var(--acc);color:#fff;
font-size:13.5px;font-weight:700;text-decoration:none;white-space:nowrap;
box-shadow:0 4px 14px rgba(47,111,237,.35)}
.appbtn:active{transform:scale(.97)}
main{padding:4px 14px 96px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px;margin-bottom:12px}
.appbanner{display:flex;align-items:center;gap:10px;padding:12px 12px 12px 14px;margin-bottom:12px;
background:linear-gradient(135deg,rgba(47,111,237,.32),rgba(47,111,237,.10));
border:1px solid rgba(47,111,237,.62);border-radius:16px;box-shadow:0 6px 20px rgba(47,111,237,.14)}
.appbanner[hidden]{display:none}
.appbanner-main{flex:1 1 auto;min-width:0;display:block;color:var(--ink);text-decoration:none}
.ab-title{display:block;font-size:15px;font-weight:700;line-height:1.45}
.ab-sub{display:block;font-size:11.5px;color:#a9c6ff;margin-top:2px}
.ab-close{flex:0 0 auto;width:40px;height:40px;margin:0;padding:0;border-radius:50%;
border:1px solid rgba(169,198,255,.28);background:rgba(7,12,22,.35);color:#cfe0ff;
font-size:20px;line-height:1;font-family:inherit;display:flex;align-items:center;
justify-content:center;cursor:pointer}
.ab-close:active{background:rgba(7,12,22,.62)}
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
h2 a.more{float:right;font-size:11.5px;color:#5aa2ff;text-decoration:none;font-weight:500}
.nw{padding:9px 0;border-bottom:1px solid #16223a}
.nw:last-child{border-bottom:0}
.nh{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:3px}
.stars{color:#fbbf24;letter-spacing:1px;font-size:11.5px}
.nt{color:#cfdcee;font-size:13px;line-height:1.6;white-space:normal;word-break:break-word}
.round{border-left:2px solid #24344e;padding:2px 0 2px 10px;margin-bottom:14px}
.step{color:#a9bcd6;font-size:12.5px;margin-top:4px}
nav{position:fixed;left:0;right:0;bottom:0;display:grid;grid-template-columns:repeat(8,1fr);
background:rgba(12,19,32,.96);border-top:1px solid var(--line);padding:8px 2px calc(8px + env(safe-area-inset-bottom))}
nav button{background:none;border:0;color:var(--sub);font-size:10px;padding:6px 0;display:flex;
flex-direction:column;align-items:center;gap:3px;font-family:inherit;
max-width:100%;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.pnl2{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:10px}
.pnl2>div{background:#0d1626;border:1px solid #16223a;border-radius:12px;padding:10px 11px;min-width:0}
.pnl2 .k{color:var(--sub);font-size:11px}
.pnl2 .v{font-size:18px;font-weight:700;margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.chips{display:flex;gap:8px;overflow-x:auto;padding:0 0 4px;margin-bottom:8px;-webkit-overflow-scrolling:touch}
.chips button{flex:0 0 auto;background:#0d1626;border:1px solid var(--line);color:var(--sub);
border-radius:999px;padding:5px 12px;font-size:12px;font-family:inherit}
.chips button.on{background:var(--acc);border-color:var(--acc);color:#fff}
.chartbox{border:1px solid var(--line);border-radius:12px;background:#0d1626;padding:8px;overflow:hidden}
.chartbox svg{display:block;width:100%;height:168px}
.legend2{display:flex;justify-content:space-between;font-size:10.5px;color:var(--sub);margin-top:6px}
nav button.on{color:#6ea8ff}
.btn{display:block;text-align:center;padding:12px;border-radius:12px;background:var(--acc);color:#fff;
font-size:14px;font-weight:600;margin-top:12px;text-decoration:none}
"""
MOBILE_HTML = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#070c16"><title>BinanceTrade · 手机版</title>
<style>__CSS__</style></head><body>
<header><div><h1>BinanceTrade</h1><div class="meta" id="meta">接口读取中…</div></div>
<a class="appbtn" href="/download/">↓ 装 App</a></header>
<main>
  <section id="tab-overview">
    <div class="appbanner" id="app-banner" hidden>
      <a class="appbanner-main" href="/download/">
        <span class="ab-title" id="app-banner-title">安卓 App 可直接安装 →</span>
        <span class="ab-sub">点击下载 / 更新到最新版</span>
      </a>
      <button class="ab-close" type="button" aria-label="关闭下载提示" onclick="dismissAppBanner()">×</button>
    </div>
    <div class="card"><div id="kpi"></div><div class="row" id="risk"></div></div>
    <div class="card"><h2>今日头条 <a class="more" href="/news.html">查看全部 →</a></h2><div id="news"></div></div>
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
  <section id="tab-pnl" hidden>
    <div class="card">
      <div class="chips" id="pnl-days">
        <button data-d="0" class="on" onclick="loadPnl(0)">全部</button>
        <button data-d="7" onclick="loadPnl(7)">近 7 天</button>
        <button data-d="30" onclick="loadPnl(30)">近 30 天</button>
      </div>
      <div class="pnl2" id="pnl-cards"><div><div class="k">读取中</div><div class="v">—</div></div></div>
      <div class="legend2" id="pnl-meta"></div>
    </div>
    <div class="card">
      <h2>累计盈亏曲线</h2>
      <div class="chartbox" id="pnl-chart"></div>
    </div>
    <div class="card"><h2>按天</h2><div id="pnl-daily"></div></div>
    <div class="card"><h2>最近成交</h2><div id="pnl-trades"></div></div>
    <div class="card"><a class="btn" href="/pnl.html">完整盈亏页 →</a></div>
  </section>
  <section id="tab-settings" hidden>
    <div class="card"><h2>按信号腿统计</h2><div id="legs"></div></div>
    <div class="card"><h2>关于</h2>
      <a class="btn" id="about-download" href="/download/">下载 / 更新安卓 App</a>
      <div class="row"><span>数据源</span><span>与网页看板同一接口</span></div>
      <a class="btn" href="/reviews.html">复盘工单（可下载）</a>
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
  <button data-tab="pnl" onclick="go('pnl')">￥ 盈亏</button>
  <button data-tab="settings" onclick="go('settings')">··· 设置</button>
</nav>
<script>__JS__</script>
</body></html>"""

def build_mobile() -> str:
    return MOBILE_HTML.replace("__CSS__", MOBILE_CSS).replace("__JS__", COMMON_JS + MOBILE_JS)


def main() -> int:
    html = build_mobile()
    OUT.write_text(html, encoding="utf-8")
    if MIRROR.parent.exists():
        try:
            MIRROR.write_text(html, encoding="utf-8")
        except PermissionError as exc:
            print("mirror write skipped:", MIRROR, exc)
    print("written", OUT, len(html), "bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
