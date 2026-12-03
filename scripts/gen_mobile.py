#!/usr/bin/env python3
"""手机端 UI（独立一套，卡片式）。

与桌面端共用同一份数据（/api/public/snapshot），只是版式不同：
大字号 KPI、卡片式持仓（含止盈进度与止损余量）、折叠的交易与信号列表。

路由：/m.html。桌面端 dashboard.html 会在窄屏时自动跳到这里。
"""

from __future__ import annotations

import datetime
import html
import json
import pathlib
import urllib.request
from zoneinfo import ZoneInfo

BASE = "http://127.0.0.1:8000"
BJT = ZoneInfo("Asia/Shanghai")
OUT = pathlib.Path("/home/ubuntu/binancetrade/web/dist/m.html")


def api(path: str):
    with urllib.request.urlopen(BASE + path, timeout=25) as resp:
        return json.loads(resp.read().decode())


def ts(v):
    if not v:
        return "-"
    return datetime.datetime.fromtimestamp(float(v), BJT).strftime("%m-%d %H:%M")


def money(v, digits=2):
    if v is None:
        return "-"
    try:
        return f"{float(v):,.{digits}f}"
    except (TypeError, ValueError):
        return "-"


def signed(v, digits=2, suffix=""):
    if v is None:
        return "-"
    try:
        n = float(v)
    except (TypeError, ValueError):
        return "-"
    cls = "up" if n > 0 else ("down" if n < 0 else "flat")
    return f'<span class="{cls}">{n:+,.{digits}f}{suffix}</span>'


CSS = """
:root{--bg:#070c16;--card:#111a2b;--line:#1e2a40;--ink:#e9f0fa;--sub:#7f90aa;
--up:#22c55e;--down:#ef4444;--acc:#3b82f6}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:linear-gradient(180deg,#0b1424,#070c16 40%);color:var(--ink);
font:15px/1.6 -apple-system,"PingFang SC",sans-serif;padding:14px 14px 40px;
padding-bottom:calc(40px + env(safe-area-inset-bottom))}
h1{font-size:20px;margin:6px 0 2px}
.meta{color:var(--sub);font-size:11px;margin-bottom:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px;margin-bottom:12px}
.kpi{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.kpi div{background:#0e1727;border-radius:12px;padding:10px 12px}
.kpi .k{color:var(--sub);font-size:11px}
.kpi .v{font-size:20px;font-weight:700;margin-top:2px}
.pos{border:1px solid var(--line);border-radius:14px;padding:12px;margin-bottom:10px;background:#0e1727}
.pos .top{display:flex;justify-content:space-between;align-items:baseline}
.pos .sym{font-size:17px;font-weight:700}
.badge{font-size:11px;padding:2px 8px;border-radius:999px;border:1px solid #2b3f5e}
.long{color:var(--up);border-color:#1c4a33}.short{color:var(--down);border-color:#4a1f1f}
.row{display:flex;justify-content:space-between;font-size:12px;color:var(--sub);margin-top:6px}
.up{color:var(--up)}.down{color:var(--down)}.flat{color:var(--sub)}
.pb{position:relative;height:8px;margin-top:10px;border-radius:6px;
background:linear-gradient(90deg,rgba(239,68,68,.35),#1b2740 50%,rgba(34,197,94,.35));border:1px solid #23324e}
.pb-fill{position:absolute;left:0;top:0;bottom:0;border-radius:5px;opacity:.9}
.pb-win .pb-fill{background:linear-gradient(90deg,rgba(34,197,94,.2),rgba(34,197,94,.75))}
.pb-loss .pb-fill{background:linear-gradient(90deg,rgba(239,68,68,.75),rgba(239,68,68,.2))}
.pb-dot{position:absolute;top:-3px;width:3px;height:14px;background:#e8eef8;border-radius:2px;transform:translateX(-1.5px)}
.ruler{position:relative;height:3px;margin-top:6px;border-radius:2px;background:#16223a;overflow:hidden}
.r-fill{position:absolute;left:0;top:0;bottom:0;background:linear-gradient(90deg,#f59e0b,#ef4444)}
.legend{display:flex;justify-content:space-between;font-size:10px;color:var(--sub);margin-top:4px}
.item{padding:9px 0;border-bottom:1px solid #16223a;font-size:13px;display:flex;justify-content:space-between;gap:10px}
.item:last-child{border-bottom:0}
.item .l{color:var(--ink)}.item .r{color:var(--sub);font-size:12px;text-align:right}
h2{font-size:14px;margin:0 0 10px;color:#b9c9df;font-weight:600}
.btn{display:block;text-align:center;padding:11px;border-radius:12px;background:#1d4ed8;color:#fff;
text-decoration:none;font-size:14px;font-weight:600;margin-top:10px}
a{color:#5aa2ff;text-decoration:none}
.muted{color:var(--sub);font-size:12px}
details summary{cursor:pointer;color:#b9c9df;font-size:13px;padding:4px 0}
"""


def render() -> str:
    snap = api("/api/public/snapshot")
    ov = snap.get("overview") or {}
    pos = snap.get("positions") or []
    trades = snap.get("trades") or []
    sig = (snap.get("signals") or {}).get("rows") or []
    cands = snap.get("candidates") or []
    legs = snap.get("legs") or []
    news = snap.get("news") or []
    session_cn = {"rth": "美股盘中", "pre": "盘前", "post": "盘后", "closed": "休市"}.get(
        str(snap.get("session")), str(snap.get("session")))

    pos_html = []
    for p in pos:
        side = p.get("side") or ""
        cls = "long" if side == "LONG" else "short"
        cn = "多" if side == "LONG" else "空"
        entry, mark = p.get("entry") or 0, p.get("mark") or 0
        tp, sl = p.get("tp"), p.get("sl")
        width = 0.0
        win = False
        if tp and sl and mark:
            span = (float(tp) - float(sl)) or 1
            width = max(0.0, min(100.0, (mark - float(sl)) / span * 100))
            win = (mark - entry) * (1 if side == "LONG" else -1) > 0
        fill_cls = "pb-win" if win else "pb-loss"
        used = 0.0
        remain = None
        if sl and entry and mark:
            adverse = (entry - mark) if side == "LONG" else (mark - entry)
            span2 = abs(float(sl) - entry) or 1
            used = max(0.0, min(100.0, adverse / span2 * 100)) if adverse > 0 else 0.0
            remain = abs(float(sl) - mark) * float(p.get("qty") or 0)
        pos_html.append(f"""
        <div class="pos">
          <div class="top"><span class="sym">{html.escape(p.get('symbol',''))}</span>
            <span class="badge {cls}">{cn} {money(p.get('qty'),2)}</span></div>
          <div class="row"><span>开 {money(entry)} → 现 {money(mark)}</span>
            <span>{signed(p.get('upnl'),2,' U')} · {signed(p.get('roe_pct'),2,'%')}</span></div>
          <div class="pb {fill_cls}"><span class="pb-fill" style="width:{width:.0f}%"></span>
            <i class="pb-dot" style="left:{width:.0f}%"></i></div>
          <div class="legend"><span>止损 {money(sl)}</span><span>止盈 {money(tp)}</span></div>
          <div class="ruler"><span class="r-fill" style="width:{used:.0f}%"></span></div>
          <div class="legend"><span>距止损 {p.get('sl_distance_pct')}%</span>
            <span>剩余空间 {money(remain)} U</span></div>
        </div>""")
    if not pos_html:
        pos_html = ['<div class="muted">当前空仓</div>']

    trade_html = "".join(
        f'<div class="item"><span class="l">{html.escape(t.get("symbol",""))} '
        f'{"多" if t.get("side")=="LONG" else "空"} · {t.get("exit_reason") or "持仓中"}</span>'
        f'<span class="r">{signed(t.get("pnl_net") if t.get("pnl_net") is not None else t.get("pnl"),2," U")}'
        f'<br>{ts(t.get("exit_ts"))}</span></div>' for t in trades[:6])

    sig_html = "".join(
        f'<div class="item"><span class="l">{html.escape(s.get("symbol",""))} '
        f'{signed(s.get("basis_pct"),2,"%")}</span>'
        f'<span class="r">{"触发" if s.get("triggered") else (s.get("skip_reason") or "")[:18]}</span></div>'
        for s in sig[:8])

    cand_rows = "".join(
        f'<div class="item"><span class="l">{html.escape(c.get("ticker",""))} · '
        f'{ {"LONG":"做多","SHORT":"做空","WATCH":"观察"}.get(c.get("side"), c.get("side")) }</span>'
        f'<span class="r">{c.get("score")} 分 / {c.get("mentions")} 次</span></div>' for c in cands[:5]) or \
        '<div class="muted">暂无候选</div>'

    leg_rows = "".join(
        f'<div class="item"><span class="l">{html.escape(l.get("kind",""))}</span>'
        f'<span class="r">{l.get("trades")} 笔 · 胜率 {l.get("win_rate")}% · {signed(l.get("pnl"),2," U")}</span></div>'
        for l in legs) or '<div class="muted">暂无已平仓</div>'

    news_rows = "".join(
        f'<div class="item"><span class="l">{html.escape(str(n.get("title") or ""))[:46]}</span>'
        f'<span class="r">{ts(n.get("ts"))}</span></div>' for n in news[:4]) or '<div class="muted">暂无新闻</div>'

    now = datetime.datetime.now(BJT).strftime("%m-%d %H:%M:%S")
    return f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#070c16">
<title>BinanceTrade · 手机版</title><style>{CSS}</style></head><body>
<h1>BinanceTrade</h1>
<div class="meta">{session_cn} · 更新 {now}（北京时间）</div>

<div class="card"><div class="kpi">
  <div><div class="k">权益</div><div class="v">{money(ov.get('margin_balance'))} U</div></div>
  <div><div class="k">可用</div><div class="v">{money(ov.get('available_balance'))} U</div></div>
  <div><div class="k">未实现</div><div class="v">{signed(ov.get('unrealized_pnl'),2)}</div></div>
  <div><div class="k">持仓</div><div class="v">{ov.get('positions')} / 2</div></div>
</div>
<div class="row" style="margin-top:10px"><span>止损保护 {('在线' if ov.get('stop_online') else '异常')}</span>
<span>风控 {('只平不开' if ov.get('risk_off') else '正常')}</span></div></div>

<div class="card"><h2>持仓</h2>{''.join(pos_html)}</div>

<div class="card"><h2>最近成交</h2>{trade_html}</div>

<details class="card"><summary>最新信号（{len(sig)} 条）</summary>{sig_html}</details>
<details class="card"><summary>候选池（{len(cands)} 条待批）</summary>{cand_rows}
  <a class="btn" href="/candidates.html">去审批</a></details>
<details class="card"><summary>按信号腿统计</summary>{leg_rows}</details>
<details class="card"><summary>今日头条</summary>{news_rows}</details>

<div class="card"><h2>手机客户端</h2>
<a class="btn" href="/download/">下载最新版 Android APK</a>
<div class="muted" style="margin-top:8px">与网页端同一套数据与逻辑，仅界面不同</div></div>

<script>
// 宽屏自动切到桌面版
if (window.matchMedia('(min-width: 900px)').matches) location.replace('/dashboard.html');
setTimeout(()=>location.reload(), 30000);
</script></body></html>"""


def main() -> int:
    OUT.write_text(render(), encoding="utf-8")
    mirror = pathlib.Path("/home/wmac/astrbot/data/trading/m.html")
    if mirror.parent.exists():
        mirror.write_text(OUT.read_text(encoding="utf-8"), encoding="utf-8")
    print("written", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
