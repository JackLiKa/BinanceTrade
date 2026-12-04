#!/usr/bin/env python3
"""BinanceTrade 看板：账户 / 持仓 / 条件单 / 最新策略与推导 / 成交记录。

数据全部来自 BinanceTrade 服务（/api/trade/*），每 30 秒重生成一次。
"""

from __future__ import annotations

import datetime as dt
import html
import json
import pathlib
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

BASE = "http://127.0.0.1:8000"
BJT = ZoneInfo("Asia/Shanghai")  # 全站统一北京时间
TOKEN_FILE = pathlib.Path("/home/wmac/astrbot/data/.gridtrade_token")
OUT = pathlib.Path("/home/ubuntu/binancetrade/web/dist/dashboard.html")
MIRROR = pathlib.Path("/home/wmac/astrbot/data/trading/dashboard.html")

CSS = """
:root{--bg:#080d17;--card:#111a2b;--card2:#0d1524;--line:#1e2a40;--ink:#e8eef8;
--sub:#7c8da8;--up:#22c55e;--down:#ef4444;--warn:#f59e0b;--accent:#3b82f6}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 600px at 20% -10%,#13203a 0%,var(--bg) 60%);
color:var(--ink);font:14px/1.65 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;padding:20px}
h1{font-size:22px;margin:0 0 2px;letter-spacing:.5px}
h1 span{background:linear-gradient(90deg,#60a5fa,#22d3ee);-webkit-background-clip:text;background-clip:text;color:transparent}
.meta{color:var(--sub);font-size:12px;margin-bottom:16px}
.grid{display:grid;gap:12px}
.k4{grid-template-columns:repeat(auto-fit,minmax(210px,1fr))}
.k2{grid-template-columns:repeat(auto-fit,minmax(320px,1fr))}
.card{background:linear-gradient(180deg,var(--card),var(--card2));border:1px solid var(--line);
border-radius:14px;padding:14px 16px;box-shadow:0 6px 24px rgba(0,0,0,.25)}
.card h2{font-size:12px;letter-spacing:1.2px;text-transform:uppercase;color:var(--sub);margin:0 0 8px;font-weight:600}
.kpi{font-size:30px;font-weight:700;letter-spacing:.5px;line-height:1.2}
.kpi.sm{font-size:22px}
.sub{color:var(--sub);font-size:12px;margin-top:4px}
.up{color:var(--up)}.down{color:var(--down)}.warn{color:var(--warn)}.muted{color:var(--sub)}
.hero{background:linear-gradient(120deg,#0f2440,#132a46 55%,#0d1b2e);border:1px solid #24406b;border-radius:16px;
padding:16px 18px;margin-bottom:14px}
.hero .t{font-size:11px;letter-spacing:1.5px;color:#7fa7d8;text-transform:uppercase}
.hero .v{font-size:24px;font-weight:700;margin:4px 0 2px}
.hero .d{color:#a8c0dd;font-size:13px}
.pill{display:inline-block;font-size:11px;padding:2px 9px;border-radius:999px;border:1px solid #2b3f5e;color:#9fb6d4;margin-right:6px}
.pill.ok{color:#34d399;border-color:#1f5b46;background:#0d2b22}
.pill.bad{color:#f87171;border-color:#5c2626;background:#2a1212}
.pill.warn{color:#fbbf24;border-color:#5a4620;background:#241d0f}
.pill.acc{color:#93c5fd;border-color:#26456e;background:#0e1e33}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:8px 9px;border-bottom:1px solid #16223a;text-align:right;white-space:nowrap}
th:first-child,td:first-child{text-align:left}
th{color:var(--sub);font-weight:500;font-size:11px;letter-spacing:.6px;text-transform:uppercase}
tbody tr:hover{background:#0f1a2c}
.side-long{color:#34d399;font-weight:700}
.side-short{color:#f87171;font-weight:700}
.big{font-size:15px;font-weight:700}
.bar{position:relative;height:6px;background:#16223a;border-radius:4px;overflow:hidden;min-width:90px}
.bar i{position:absolute;top:0;bottom:0;background:linear-gradient(90deg,#f59e0b,#ef4444)}
.pb{position:relative;height:8px;margin-top:6px;border-radius:5px;min-width:110px;
background:linear-gradient(90deg,rgba(239,68,68,.35),#1b2740 50%,rgba(34,197,94,.35));border:1px solid #23324e}
.pb-fill{position:absolute;left:0;top:0;bottom:0;border-radius:4px;opacity:.85}
.pb-win .pb-fill{background:linear-gradient(90deg,rgba(34,197,94,.15),rgba(34,197,94,.65))}
.pb-loss .pb-fill{background:linear-gradient(90deg,rgba(239,68,68,.65),rgba(239,68,68,.15))}
.pb-neutral .pb-fill{background:#3b82f6}
.pb-dot{position:absolute;top:-3px;width:3px;height:14px;background:#e8eef8;border-radius:2px;
transform:translateX(-1.5px);box-shadow:0 0 6px rgba(232,238,248,.7)}
.ruler{position:relative;height:3px;margin-top:5px;border-radius:2px;min-width:96px;background:#16223a;overflow:hidden}
.r-fill{position:absolute;left:0;top:0;bottom:0;background:linear-gradient(90deg,#f59e0b,#ef4444)}
.r-tick{position:absolute;top:-1px;bottom:-1px;width:1px;background:#4a5b78}
.note{background:#0b1524;border-left:3px solid #2b4b78;border-radius:8px;padding:10px 12px;
color:#a9bed8;font-size:12.5px;line-height:1.75}
code{background:#0f1728;border:1px solid #1f2b41;border-radius:5px;padding:1px 6px;font-size:12px}
.empty{color:var(--sub);text-align:center;padding:14px 0}
footer{margin-top:16px;color:#5d6f8a;font-size:11.5px}
.news{padding:9px 0;border-bottom:1px solid #16223a}
.news:last-child{border-bottom:0}
.nh{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:3px}
.stars{color:#fbbf24;letter-spacing:1px;font-size:12px}
.nt{color:#cfdcee;font-size:13px;line-height:1.6}
.tablewrap{width:100%;overflow-x:auto;-webkit-overflow-scrolling:touch;border-radius:10px}
.tablewrap table{min-width:560px}
@media (max-width:760px){
  body{padding:12px}
  h1{font-size:18px}
  .kpi{font-size:24px}
  .kpi.sm{font-size:18px}
  .hero{padding:12px 14px}
  .hero .v{font-size:19px}
  .card{padding:12px}
  th,td{padding:6px 7px;font-size:12px}
  .tablewrap table{min-width:520px}
  .grid.k4{grid-template-columns:repeat(2,minmax(0,1fr))}
}
@media (max-width:420px){
  .grid.k4{grid-template-columns:1fr}
}
"""


def api(path: str):
    token = TOKEN_FILE.read_text().strip()
    req = urllib.request.Request(BASE + path, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return {"__error": f"HTTP {exc.code} {exc.read().decode()[:200]}"}
    except Exception as exc:  # noqa: BLE001
        return {"__error": str(exc)}


def money(v, digits=2):
    try:
        return f"{float(v):,.{digits}f}"
    except (TypeError, ValueError):
        return "-"


def signed(v, digits=2, suffix=""):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "-"
    cls = "up" if x > 0 else ("down" if x < 0 else "muted")
    return f'<span class="{cls}">{x:+,.{digits}f}{suffix}</span>'


def badge_side(side_cn: str) -> str:
    cls = "side-long" if side_cn.startswith("多") else "side-short"
    return f'<span class="{cls}">{html.escape(side_cn)}</span>'


def ts_to_str(ts) -> str:
    try:
        return dt.datetime.fromtimestamp(float(ts), BJT).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return "-"


def build() -> str:
    ov = api("/api/trade/overview")
    pos = api("/api/trade/positions")
    algo = api("/api/trade/algo-orders")
    plan = api("/api/trade/plan")
    runs = api("/api/trade/runs?limit=3")
    sigs = api("/api/trade/signals?limit=40")
    trades = api("/api/trade/trades?limit=10")
    news = api("/api/trade/news/recent?limit=40")
    cands = api("/api/trade/candidates?status=proposed&limit=10")
    legs = api("/api/trade/stats/legs?days=30")

    errors = [f"{k}: {v['__error']}" for k, v in
              (("overview", ov), ("positions", pos), ("algo", algo), ("plan", plan)) if isinstance(v, dict) and "__error" in v]

    ov = ov if isinstance(ov, dict) and "__error" not in ov else {}
    pos = pos if isinstance(pos, list) else []
    algo = algo if isinstance(algo, list) else []
    plan = plan if isinstance(plan, list) else []
    runs = runs if isinstance(runs, list) else []
    sigs = sigs if isinstance(sigs, list) else []
    trades = trades if isinstance(trades, list) else []
    news = news if isinstance(news, list) else []
    cands = cands if isinstance(cands, list) else []
    legs_rows = (legs or {}).get("legs") if isinstance(legs, dict) else []

    equity = ov.get("margin_balance", 0)
    wallet = ov.get("wallet_balance", 0)
    avail = ov.get("available_balance", 0)
    upnl = ov.get("unrealized_pnl", 0)
    acct_roe = ov.get("account_return_pct", 0)
    pos_roe = ov.get("position_return_pct", 0)
    stop_online = ov.get("stop_online")
    risk_off = ov.get("risk_off")

    # ---- 最新策略 ----
    last_run = runs[0] if runs else {}
    trig = [s for s in sigs if s.get("triggered")]
    trig.sort(key=lambda s: -abs(s.get("basis_pct") or 0))
    latest_ts = last_run.get("ts")
    run_line = "-"
    if last_run:
        run_line = (
            f"扫描 {last_run.get('scanned', '-')} 个标的 · 触发 {last_run.get('triggered', '-')} 条 · "
            f"开仓 {last_run.get('opened', '-')} · 平仓 {last_run.get('closed', '-')} · "
            f"耗时 {money((last_run.get('duration_ms') or 0) / 1000, 1)} 秒"
        )

    if trig:
        head = f"{len(trig)} 条信号触发，最强是 {trig[0]['symbol']}（基差 {trig[0]['basis_pct']:+.2f}%）"
        head_cls = "warn"
    else:
        head = "无信号触发：全部标的基差未达 ±1.5% 门槛"
        head_cls = "muted"

    risk_pill = '<span class="pill ok">风控正常</span>' if not risk_off else '<span class="pill bad">风控中·只平不开</span>'
    stop_pill = ('<span class="pill ok">止损在线</span>' if stop_online
                 else '<span class="pill bad">止损缺失</span>')

    # ---- 今日头条（importance >= 2）----
    heads = [n for n in news if int(n.get("importance") or 0) >= 2][:8]
    if heads:
        rows = []
        for n in heads:
            imp = int(n.get("importance") or 0)
            stars = "★" * imp
            tags = str(n.get("tags") or "").split(",")
            tag_html = "".join(f'<span class="pill acc">{html.escape(t)}</span>' for t in tags if t)
            syms = str(n.get("symbols") or "")
            sym_html = "".join(
                f'<span class="pill warn">{html.escape(x.replace("USDT",""))}</span>'
                for x in syms.split(",") if x
            )
            ts = n.get("ts")
            when = ""
            try:
                when = dt.datetime.fromtimestamp(float(ts), BJT).strftime("%m-%d %H:%M")
            except (TypeError, ValueError):
                pass
            rows.append(
                f'<div class="news"><div class="nh"><span class="stars">{stars}</span>'
                f'<span class="muted">{when}</span>{tag_html}{sym_html}</div>'
                f'<div class="nt">{html.escape(str(n.get("title") or "")[:160])}</div></div>'
            )
        news_html = "".join(rows)
    else:
        news_html = '<div class="empty">暂无 importance ≥2 的新闻</div>'

    # ---- 按腿统计 ----
    leg_names = {"basis": "基差回归", "intraday": "盘中趋势", "sector_momentum": "板块动量",
                 "sector_reversion": "板块回归", "event_momentum": "事件顺势", "event_reversal": "事件反转"}
    if legs_rows:
        rows = []
        for lg in legs_rows:
            k = str(lg.get("kind") or "unknown")
            rows.append(
                f'<tr><td>{html.escape(leg_names.get(k, k))}</td>'
                f'<td>{lg.get("trades")}</td><td>{lg.get("win_rate")}%</td>'
                f'<td>{signed(lg.get("pnl"), 2, " U")}</td>'
                f'<td>{signed(lg.get("avg_pnl"), 3, " U")}</td></tr>'
            )
        legs_html = ("<table><thead><tr><th>信号腿</th><th>笔数</th><th>胜率</th><th>累计盈亏</th><th>单笔均值</th></tr></thead>"
                     f"<tbody>{''.join(rows)}</tbody></table>")
    else:
        legs_html = '<div class="empty">暂无已平仓交易</div>'

    # ---- 候选池 ----
    if cands:
        rows = []
        for c in cands:
            side = c.get("side") or "WATCH"
            cls = "side-long" if side == "LONG" else ("side-short" if side == "SHORT" else "muted")
            label = {"LONG": "做多", "SHORT": "做空", "WATCH": "观察"}.get(side, side)
            rows.append(
                f'<tr><td><b>{html.escape(str(c.get("ticker") or ""))}</b></td>'
                f'<td class="{cls}">{label}</td>'
                f'<td>{float(c.get("score") or 0):.1f}</td>'
                f'<td>{int(c.get("mentions") or 0)}</td>'
                f'<td class="muted" style="text-align:left;white-space:normal">{html.escape(str(c.get("reason") or "")[:110])}</td></tr>'
            )
        cand_html = ("<table><thead><tr><th>代码</th><th>方向</th><th>分数</th><th>提及</th><th>理由</th></tr></thead>"
                     f"<tbody>{''.join(rows)}</tbody></table>")
    else:
        cand_html = '<div class="empty">暂无新候选（每小时扫描一次重要新闻）</div>'

    # ---- 持仓 ----
    if pos:
        pos_rows = []
        for p in pos:
            qty = float(p.get("qty") or 0)
            entry = float(p.get("entry_price") or 0)
            mark = float(p.get("mark_price") or 0)
            stop = p.get("stop_price")
            tp = p.get("tp_price")
            dist_stop = None
            if stop and mark:
                dist_stop = (float(stop) / mark - 1) * 100
            # 距止损的细标尺：已消耗的缓冲比例 + 剩余空间（% 与 U）
            used_pct = 0.0
            remain_u = None
            if stop and entry and mark:
                long_side = (p.get("side") == "LONG" or p.get("side_cn") == "多单")
                adverse = (entry - mark) if long_side else (mark - entry)
                span = abs(float(stop) - entry) or 1
                used_pct = max(0.0, min(100.0, adverse / span * 100)) if adverse > 0 else 0.0
                remain_u = abs(float(stop) - mark) * qty
            # 止损→止盈 之间的位置条：左端止损、右端止盈、游标是现价
            bar_w = 0.0
            bar_cls = "pb-neutral"
            if stop and tp and mark:
                # 方向无关的摆法：左端永远是止损、右端永远是止盈，游标是现价
                s_px, t_px = float(stop), float(tp)
                span = (t_px - s_px) or 1
                bar_w = max(0.0, min(100.0, (mark - s_px) / span * 100))
                win = (mark - entry) * (1 if (p.get("side") == "LONG" or p.get("side_cn") == "多单") else -1)
                bar_cls = "pb-win" if win > 0 else "pb-loss"
            pos_rows.append(f"""<tr>
<td><span class="big">{html.escape(p.get('symbol', ''))}</span><div class="sub">{html.escape(p.get('leverage') and str(p.get('leverage')) + 'x' or '')}</div></td>
<td>{badge_side(p.get('side_cn') or ('多单' if p.get('side') == 'LONG' else '空单'))}</td>
<td>{money(qty)}</td><td>{money(entry)}</td><td>{money(mark)}</td>
<td>{signed(p.get('upnl'), 2, ' U')}</td>
<td class="big">{signed(p.get('roe_pct'), 2, '%')}</td>
<td>{money(p.get('liq_price'))}</td>
<td>{money(stop)}
<div class="ruler" title="已消耗止损缓冲 {used_pct:.0f}%"><span class="r-fill" style="width:{used_pct:.0f}%"></span><i class="r-tick" style="left:50%"></i></div>
<div class="sub">距 {('%.2f%%' % dist_stop) if dist_stop is not None else '-'}｜剩 {('%.2f U' % remain_u) if remain_u is not None else '-'}</div></td>
<td>{money(tp)}<div class="pb {bar_cls}"><span class="pb-fill" style="width:{bar_w:.0f}%"></span><i class="pb-dot" style="left:{bar_w:.0f}%"></i></div></td></tr>""")
        pos_html = ("<table><thead><tr><th>标的</th><th>方向</th><th>数量</th><th>开仓</th><th>现价</th>"
                    "<th>浮盈亏</th><th>收益率</th><th>强平</th><th>止损</th><th>止盈 · 进度</th></tr></thead>"
                    f"<tbody>{''.join(pos_rows)}</tbody></table>")
    else:
        pos_html = '<div class="empty">当前空仓</div>'

    # ---- 条件单 ----
    if algo:
        algo_rows = "".join(
            f"<tr><td>{html.escape(a.get('symbol', ''))}</td>"
            f"<td>{html.escape(a.get('action', ''))}</td>"
            f"<td><span class='pill {'bad' if a.get('kind') == '止损' else 'ok'}'>{html.escape(a.get('kind', ''))}</span></td>"
            f"<td>{money(a.get('trigger_price'))}</td>"
            f"<td>{signed(a.get('distance_pct'), 2, '%')}</td>"
            f"<td>全部仓位</td><td>{html.escape(str(a.get('status', '')))}</td></tr>"
            for a in algo
        )
        algo_html = ("<table><thead><tr><th>标的</th><th>动作</th><th>类型</th><th>触发价</th>"
                     f"<th>距现价</th><th>数量</th><th>状态</th></tr></thead><tbody>{algo_rows}</tbody></table>")
    else:
        algo_html = '<div class="empty">无条件单</div>'

    # ---- 策略推导 ----
    if plan:
        plan_rows = []
        for i, it in enumerate(sorted(plan, key=lambda x: -abs(x.get('basis') or 0)), 1):
            plan_rows.append(
                f"<tr><td>{i}</td><td>{html.escape(it.get('sector', ''))}</td>"
                f"<td><b>{html.escape(it.get('symbol', ''))}</b></td>"
                f"<td>{badge_side(it.get('side_cn') or ('多单' if it.get('side') == 'LONG' else '空单'))}</td>"
                f"<td>{signed(it.get('basis'), 2, '%')}</td>"
                f"<td>{money((it.get('vol') or 0) / 1e8)} 亿</td>"
                f"<td>{signed(it.get('funding'), 1, '%')}</td>"
                f"<td>{money(it.get('entry'))}</td><td>{money(it.get('tp'))}</td><td>{money(it.get('sl'))}</td>"
                f"<td>{money(it.get('tp_u'))} / {money(it.get('sl_u'))}</td>"
                f"<td>{money(it.get('margin'))}</td></tr>")
        plan_html = ("<table><thead><tr><th>#</th><th>板块</th><th>标的</th><th>方向</th><th>基差</th>"
                     "<th>成交额</th><th>资金费年化</th><th>入场</th><th>止盈</th><th>止损</th>"
                     f"<th>赚/亏 U</th><th>保证金</th></tr></thead><tbody>{''.join(plan_rows)}</tbody></table>")
    else:
        plan_html = '<div class="empty">当前没有达到门槛的候选</div>'

    # ---- 信号明细（含跳过原因）----
    if sigs:
        skip_rows = "".join(
            f"<tr><td>{html.escape(s.get('symbol', ''))}</td><td>{html.escape(s.get('sector', ''))}</td>"
            f"<td>{signed(s.get('basis_pct'), 2, '%')}</td><td>{signed(s.get('funding_apr'), 1, '%')}</td>"
            f"<td>{money((s.get('quote_volume') or 0) / 1e8)} 亿</td>"
            f"<td>{'是多' if (s.get('bias') or 0) > 0 else ('只空' if (s.get('bias') or 0) < 0 else '中性')}</td>"
            f"<td>{badge_side('多单' if s.get('side') == 'LONG' else '空单')}</td>"
            f"<td>{'✅' if s.get('triggered') else '—'}</td>"
            f"<td class='muted'>{html.escape(str(s.get('skip_reason') or ''))}</td></tr>"
            for s in sigs[:14]
        )
        sig_html = ("<table><thead><tr><th>标的</th><th>板块</th><th>基差</th><th>资金费年化</th><th>成交额</th>"
                    "<th>bias</th><th>方向</th><th>触发</th><th>跳过原因</th></tr></thead>"
                    f"<tbody>{skip_rows}</tbody></table>")
    else:
        sig_html = '<div class="empty">无信号记录</div>'

    # ---- 成交 ----
    if trades:
        tr_rows = "".join(
            f"<tr><td>{ts_to_str(t.get('entry_ts'))}</td><td>{html.escape(str(t.get('symbol', '')))}</td>"
            f"<td>{badge_side('多单' if t.get('side') == 'LONG' else '空单')}</td><td>{money(t.get('qty'))}</td>"
            f"<td>{money(t.get('entry_price'))}</td><td>{money(t.get('exit_price')) if t.get('exit_price') else '持仓中'}</td>"
            f"<td>{ts_to_str(t.get('exit_ts')) if t.get('exit_ts') else '-'}</td>"
            f"<td>{int(t.get('holding_minutes') or 0)}分</td>"
            f"<td title=\"毛盈亏 {t.get('pnl')}\">{signed(t.get('pnl_net') if t.get('pnl_net') is not None else t.get('pnl'), 2, ' U') if t.get('pnl') is not None else '-'}</td>"
            f"<td>{html.escape(str(t.get('exit_reason') or '-'))}</td></tr>"
            for t in trades
        )
        trade_html = ("<table><thead><tr><th>开仓时间</th><th>标的</th><th>方向</th><th>数量</th>"
                      f"<th>开仓价</th><th>平仓价</th><th>平仓时间</th><th>持仓</th><th>净盈亏</th><th>退出原因</th></tr></thead><tbody>{tr_rows}</tbody></table>")
    else:
        trade_html = '<div class="empty">暂无成交记录</div>'

    err_html = ""
    if errors:
        err_html = '<div class="note" style="border-left-color:#7f1d1d;color:#fca5a5">接口错误：' + \
                   html.escape("；".join(errors)) + "</div>"

    now = dt.datetime.now(BJT).strftime("%Y-%m-%d %H:%M:%S")
    return f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#080d17">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta http-equiv="refresh" content="30">
<title>BinanceTrade · 交易看板</title><style>{CSS}</style></head><body>
<script>
// 手机/窄屏自动切到手机版 UI；桌面保持表格版
if (window.matchMedia('(max-width: 899px)').matches) {{ location.replace('/m.html'); }}
</script>

<h1><span>BinanceTrade</span> 交易看板</h1>
<div class="meta">数据源 /api/trade/* · 30 秒自动刷新 · 生成于 {now}（北京时间）
 · <a href="/pnl.html" style="color:#60a5fa;text-decoration:none">历史盈亏 →</a></div>
{err_html}

<div class="hero">
  <div class="t">最新策略 · {ts_to_str(latest_ts)}（北京时间）</div>
  <div class="v">{head}</div>
  <div class="d">{run_line}</div>
  <div style="margin-top:8px">{risk_pill}{stop_pill}
    <span class="pill acc">门槛 核心 ≥2.0% / 卫星 ≥2.5%，成交额 ≥1 亿</span>
    <span class="pill acc">单仓 权益×5 · 最多 2 仓</span>
    <span class="pill acc">TP +2% / SL -1.5%</span></div>
</div>

<div class="card" style="margin-bottom:14px">
  <h2>今日头条 · importance ≥ 2</h2>
  {news_html}
</div>

<div class="grid k4" style="margin-bottom:14px">
  <div class="card"><h2>账户权益</h2><div class="kpi">{money(equity)} <span class="sub">U</span></div>
    <div class="sub">钱包 {money(wallet)} · 可用 {money(avail)}</div></div>
  <div class="card"><h2>账户收益率</h2><div class="kpi {('up' if float(acct_roe or 0) >= 0 else 'down')}">{float(acct_roe or 0):+.2f}%</div>
    <div class="sub">保证金余额 ÷ 钱包余额 − 1</div></div>
  <div class="card"><h2>未实现盈亏</h2><div class="kpi sm">{signed(upnl, 2, ' U')}</div>
    <div class="sub">持仓收益率 {float(pos_roe or 0):+.2f}%</div></div>
  <div class="card"><h2>持仓 / 条件单</h2><div class="kpi sm">{len(pos)} <span class="sub">/</span> {len(algo)}</div>
    <div class="sub">触发信号 {len(trig)} 条</div></div>
</div>

<div class="card" style="margin-bottom:14px">
  <h2>按信号腿统计 · 近 30 天</h2>
  <div class="tablewrap">{legs_html}</div>
</div>

<div class="card" style="margin-bottom:14px">
  <h2>手机客户端</h2>
  <p><a class="btn" href="/download/" style="display:inline-block;padding:8px 16px;border-radius:9px;
  background:#1d4ed8;color:#fff;text-decoration:none;font-size:13px">下载最新版 Android APK</a>
  <span class="muted" style="font-size:12px;color:#7c8da8"> · 与网页端同一套数据与逻辑，仅壳层不同</span></p>
</div>

<div class="card" style="margin-bottom:14px">
  <h2>新候选池 · 新闻驱动 <a href="/candidates.html" style="float:right;font-size:12px;color:#60a5fa;text-decoration:none">手动审批 →</a></h2>
  <div class="tablewrap">{cand_html}</div>
</div>

<div class="card" style="margin-bottom:14px"><h2>当前持仓</h2><div class="tablewrap">{pos_html}</div></div>
<div class="card" style="margin-bottom:14px"><h2>交易所端条件单</h2><div class="tablewrap">{algo_html}</div></div>

<div class="card" style="margin-bottom:14px">
  <h2>最新策略推导 · 候选与计算</h2>
  <div class="tablewrap">{plan_html}</div>
  <div class="note" style="margin-top:12px">
    <b>推导链：</b>① 取 Binance 永续最新价与美股收盘价 → <code>基差 =(永续/现货−1)×100</code>；
    ② 过滤：<b>核心标的</b>（NVDA/MU/AMD/TSM/ETN/VRT）<code>|基差| ≥ 2.0%</code>，<b>卫星标的</b> <code>≥ 2.5%</code>，且 <code>24h 成交额 ≥ 1 亿美元</code>；
    ③ 方向由板块 bias 决定（+1 只多 / −1 只空 / 0 跟随基差回归）；
    ④ 单笔风险预算 = 权益 1%，由 ATR 止损距离反推仓位；同时最多 2 仓，其中<b>卫星仓位最多 1 个</b>且不与已有持仓同板块；<br>④‴ <b>多周期</b>：4h EMA20 定多空方向、1h EMA9/21 定入场时机、15m 定买点；关键支撑压力位定攻防（距反向位 <0.8% 不开，止损放关键位外侧、止盈收在内侧）；<br>④″ <b>空头方向闸</b>：做空必须有理由（套利盘主导｜重大利空｜板块走弱｜公司暴雷｜大盘下行 QQQ≤−0.3%），否则只做多；<br>④′ 两层补充信号：<b>板块离散度双引擎</b>（同质配对内：费率拥挤→回归腿；不拥挤且强者恒强→动量腿）、<b>事件反转</b>（45 分钟内重要新闻 + 5 分钟异动 ≥1.2%，反向抢反弹，SL 1.0%/TP 1.5%）；
    ⑤ 开仓即以 algo 条件单挂 TP +2% / SL −1.5%（closePosition=全部仓位）。
  </div>
</div>

<div class="card" style="margin-bottom:14px"><h2>本轮信号明细（含跳过原因）</h2><div class="tablewrap">{sig_html}</div></div>
<div class="card"><h2>最近成交</h2><div class="tablewrap">{trade_html}</div></div>

<footer>全部数字取自服务端接口返回，无本地估算。收益率口径：单仓 = 未实现盈亏 ÷ 该仓保证金；账户 = 保证金余额 ÷ 钱包 − 1。</footer>
</body></html>"""


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    html_text = build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(html_text, encoding="utf-8")
    try:
        MIRROR.write_text(html_text, encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    print(f"written {OUT} (+mirror)")
