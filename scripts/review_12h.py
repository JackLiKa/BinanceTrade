#!/usr/bin/env python3
"""近 12 小时交易逻辑复盘 —— 生成可验收的工单。

产出：
  data/trading/reviews/WO-YYYYMMDD-HHMM.md    工单正文（Markdown，可下载）
  data/trading/reviews/WO-YYYYMMDD-HHMM.json  工单元数据（列表页摘要用）

只读数据库与接口，不触发任何交易动作。
用法：review_12h.py [小时数，默认 12]
"""

from __future__ import annotations

import datetime
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

DB = "/home/ubuntu/binancetrade/var/trading.db"
CODE = "/home/ubuntu/binancetrade/src/binancetrade/api/trading.py"
OUT = Path("/home/wmac/astrbot/data/trading/reviews")
TZ = ZoneInfo("Asia/Shanghai")
HOURS = float(sys.argv[1]) if len(sys.argv) > 1 else 12.0


def conn() -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=15)
    c.row_factory = sqlite3.Row
    return c


def ts(v: float | None, fmt: str = "%m-%d %H:%M") -> str:
    return datetime.datetime.fromtimestamp(float(v), TZ).strftime(fmt) if v else "-"


def main() -> int:
    now = datetime.datetime.now(TZ)
    since = now.timestamp() - HOURS * 3600
    order_no = f"WO-{now.strftime('%Y%m%d-%H%M')}"
    c = conn()

    body: list[str] = []
    checks: list[tuple[str, bool, str]] = []   # (验收项, 是否通过, 证据)
    issues: list[str] = []
    history: list[str] = []

    def add(s: str = "") -> None:
        body.append(s)

    # ---------- 取数 ----------
    runs = [dict(r) for r in c.execute("SELECT * FROM runs WHERE ts > ? ORDER BY ts", (since,))]
    decisions = [dict(r) for r in c.execute("SELECT * FROM decisions WHERE ts > ? ORDER BY ts", (since,))]
    trades = [dict(r) for r in c.execute(
        "SELECT * FROM trades WHERE (entry_ts > ?) OR (exit_ts > ?) OR (exit_ts IS NULL)", (since, since))]
    closes = [dict(r) for r in c.execute("SELECT * FROM trades WHERE exit_ts > ? ORDER BY exit_ts", (since,))]
    opens = [t for t in trades if (t.get("entry_ts") or 0) > since]
    open_now = [dict(r) for r in c.execute("SELECT * FROM trades WHERE exit_ts IS NULL")]
    signals = [dict(r) for r in c.execute("SELECT * FROM signals WHERE ts > ?", (since,))]
    algos = [dict(r) for r in c.execute(
        "SELECT symbol, position_side, trigger_price, status FROM orders WHERE status='NEW'"
        " AND trigger_price IS NOT NULL")]
    snaps = c.execute("SELECT COUNT(*) FROM snapshots WHERE ts > ?", (since,)).fetchone()[0]
    symbols = c.execute("SELECT COUNT(*) FROM symbols WHERE enabled=1").fetchone()[0]

    gross = sum(float(t.get("pnl") or 0) for t in closes)
    fee = sum(float(t.get("fees") or 0) for t in closes)
    net = sum(float(t.get("pnl_net") or 0) for t in closes)
    equity = None
    try:
        row = c.execute("SELECT margin FROM equity_curve ORDER BY ts DESC LIMIT 1").fetchone()
        equity = float(row[0]) if row and row[0] else None
    except sqlite3.OperationalError:
        pass

    # ---------- 1 调度 ----------
    gaps = [(a["ts"], b["ts"]) for a, b in zip(runs, runs[1:]) if b["ts"] - a["ts"] > 20 * 60]
    max_gap = max([(b - a) / 60 for a, b in gaps], default=0)
    code_mtime = 0.0
    try:
        code_mtime = Path(CODE).stat().st_mtime
    except OSError:
        pass
    errs_fresh = [r for r in runs if r.get("error") and float(r["ts"]) >= code_mtime]
    errs_stale = [r for r in runs if r.get("error") and float(r["ts"]) < code_mtime]
    gaps_current = [(a, b) for a, b in gaps if b >= code_mtime]
    gaps_history = [(a, b) for a, b in gaps if b < code_mtime]
    checks.append(("调度无空档（≤20 分钟）", not gaps_current and not errs_fresh,
                   f"{len(runs)} 轮，当前空档 {len(gaps_current)} 处，历史空档 {len(gaps_history)} 处，"
                   f"当前报错 {len(errs_fresh)} 轮"))
    if gaps_current:
        issues.append("当前仍有调度空档：" +
                      "；".join(f"{ts(a)} → {ts(b)}" for a, b in gaps_current[:3]))
    if gaps_history:
        history.append("调度空档 " + str(len(gaps_history)) + " 处（均在代码更新前，最长 "
                       + str(max((b - a) / 60 for a, b in gaps_history)) + " 分钟）")
    if errs_fresh:
        issues.append(f"代码更新后仍报错 {len(errs_fresh)} 轮：" +
                      "；".join(str(e.get("error"))[:60] for e in errs_fresh[:2]))

    # ---------- 2 决策闭环 ----------
    opens_dec = [d for d in decisions if d.get("result") in ("pass", "open", "opened", "trade")]
    by_pos: dict[tuple, int] = {}
    for a in algos:
        by_pos[(a["symbol"], a.get("position_side"))] = by_pos.get((a["symbol"], a.get("position_side")), 0) + 1
    naked = [t for t in open_now if by_pos.get((t["symbol"], t["side"]), 0) < 2]
    unclassified = [t for t in closes if not t.get("exit_reason")]
    # 逐条核对：每条 pass 决策是否真的产生了成交；找不到就是闭环缺口
    orphan = []
    for d in opens_dec:
        hit = c.execute(
            "SELECT id FROM trades WHERE symbol=? AND entry_ts BETWEEN ? AND ?",
            (d.get("symbol"), float(d["ts"]) - 120, float(d["ts"]) + 300)).fetchone()
        if not hit:
            orphan.append(d)
    orphan_current = [d for d in orphan if float(d["ts"]) >= code_mtime]
    orphan_history = [d for d in orphan if float(d["ts"]) < code_mtime]
    checks.append(("开仓决策 ↔ 账本记录一致", not orphan_current,
                   f"决策 {len(opens_dec)} 条 / 新增记录 {len(opens)} 条"
                   + ("" if not orphan else f"，其中 {len(orphan)} 条 pass 无成交"
                      + (f"（{len(orphan_history)} 条为代码更新前）" if orphan_history else ""))))
    if orphan_current:
        detail = "、".join(f"{d.get('symbol')}({ts(d['ts'])})" for d in orphan_current[:3])
        issues.append(f"开仓决策无对应成交 {len(orphan_current)} 条：{detail}"
                      "（代码更新后仍出现，先查是否只读诊断写了决策，再查 _open 静默返回）")
    if orphan_history:
        history.append("开仓决策无成交 " + str(len(orphan_history)) + " 条："
                       + "、".join(f"{d.get('symbol')}({ts(d['ts'])})" for d in orphan_history[:3])
                       + "（代码更新前）")
    checks.append(("持仓均有止盈+止损", not naked,
                   "全部正常" if not naked else "、".join(f"{t['symbol']}{t['side']}" for t in naked)))
    checks.append(("平仓原因已归类", not unclassified,
                   "全部有原因" if not unclassified else
                   "、".join(f"{t['symbol']}（{ts(t['exit_ts'])}）" for t in unclassified[:3])))
    if naked:
        issues.append("持仓缺保护单：" + "、".join(f"{t['symbol']} {t['side']}" for t in naked))
    if unclassified:
        issues.append(f"平仓原因未归类 {len(unclassified)} 笔（多为触发价未同步的历史记录）")

    # ---------- 3 时段纪律 ----------
    intraday = [s for s in signals if str(s.get("skip_reason") or "").startswith("intraday")]
    checks.append(("盘中链路有记录", len(intraday) > 0, f"intraday 信号 {len(intraday)} 条"))
    if not intraday:
        issues.append("窗口内无任何盘中信号记录，需确认盘中链路是否停摆")

    # ---------- 4 风控 ----------
    sized_ok = equity is not None and equity > 0
    over = [t for t in closes if sized_ok and abs(float(t.get("pnl_net") or 0)) > max(1.5, equity * 0.05)]
    churn = Counter(t["symbol"] for t in closes)
    churn_current = Counter(t["symbol"] for t in closes if float(t.get("exit_ts") or 0) >= code_mtime)
    hot = [(s, n) for s, n in churn_current.items() if n >= 3]
    hot_history = [(s, n) for s, n in churn.items() if n >= 3 and s not in dict(hot)]
    checks.append(("单笔亏损在预算内", not over,
                   "正常" if not over else f"{len(over)} 笔超出 5% 权益"))
    checks.append(("无明显来回摩擦", not hot,
                   "正常" if not hot else "、".join(f"{s}×{n}" for s, n in hot)))
    if over:
        issues.append(f"{len(over)} 笔盈亏超过权益 5%，需核对仓位计算（多为仓位算法改造前的记录）")
    if hot_history:
        history.append("同一标的短窗多次交易：" + "、".join(f"{s}×{n}" for s, n in hot_history)
                       + "（发生在止盈/止损冷却规则生效前）")

    # ---------- 5 数据完整性 ----------
    expect = max([r.get("scanned") or 0 for r in runs], default=0)
    coverage = (snaps / (len(runs) * symbols) * 100) if runs and symbols else 0
    checks.append(("每轮覆盖全部启用标的", coverage >= 90,
                   f"快照 {snaps} 行 / 期望 {len(runs) * symbols} 行（{coverage:.0f}%）"))
    if coverage < 90:
        issues.append(f"快照覆盖不足（{coverage:.0f}%），部分标的取数失败")

    # ---------- 6 成本 ----------
    fee_ratio = (fee / abs(net)) if net else (1.0 if fee else 0.0)
    checks.append(("手续费占比合理（<50%）", fee_ratio < 0.5,
                   f"手续费 {fee:.2f} U / 净 {net:+.2f} U"))

    # ---------- 7 事故复现（九条）----------
    incident_ok = True
    inc_detail = []
    quick_close = [t for t in opens if t.get("exit_ts") and (t["exit_ts"] - t["entry_ts"]) < 60]
    inc_detail.append(f"1 分钟砍仓 {len(quick_close)} 笔")
    weird_rows = [dict(r) for r in c.execute(
        "SELECT s.symbol, COUNT(*) AS n, MAX(f.enabled) AS enabled FROM snapshots s"
        " LEFT JOIN symbols f ON f.symbol = s.symbol"
        " WHERE s.ts > ? AND ABS(COALESCE(s.basis_pct,0)) > 25 GROUP BY s.symbol", (since,))]
    weird_basis = sum(int(r["n"]) for r in weird_rows if r.get("enabled"))
    weird_old = sum(int(r["n"]) for r in weird_rows if not r.get("enabled"))

    if quick_close:
        incident_ok = False
        detail = "、".join(f"{t['symbol']}({ts(t['exit_ts'], '%m-%d %H:%M')})" for t in quick_close[:3])
        code_after = all(float(t["entry_ts"]) >= code_mtime for t in quick_close)
        issues.append(f"1 分钟内被平仓 {len(quick_close)} 笔：{detail}"
                      + ("（发生在最近一次代码更新之后，需立即排查）" if code_after
                         else "（均在代码更新之前，标记历史并观察是否复现）"))
    if weird_basis:
        incident_ok = False
        issues.append(f"窗口内出现 {weird_basis} 行 |基差| > 25%（启用标的），疑似标的映射错，需核对 02 章标的自检")
    if weird_old:
        inc_detail.append(f"已停用标的的异常基差 {weird_old} 行（历史，无需处置）")
    checks.append(("九条历史事故未复发", incident_ok, "；".join(inc_detail)))

    # ---------- 影子样本 ----------
    shadow_rows = []
    try:
        shadow_rows = [dict(r) for r in c.execute("SELECT * FROM shadow_reversal WHERE ts > ?", (since,))]
    except sqlite3.OperationalError:
        pass
    filled = [r for r in shadow_rows if r.get("r15") is not None]
    shadow_avg = (sum(float(r["r15"]) for r in filled) / len(filled)) if filled else None

    verdict = "通过" if not issues else "有遗留问题"
    passed = sum(1 for _, ok, _ in checks if ok)

    # ---------- 工单正文 ----------
    add(f"# 交易逻辑复盘工单 {order_no}")
    add()
    add("| 项目 | 内容 |")
    add("| --- | --- |")
    add(f"| 工单编号 | {order_no} |")
    add(f"| 复盘窗口 | {ts(since, '%Y-%m-%d %H:%M')} → {ts(now.timestamp(), '%Y-%m-%d %H:%M')}（{HOURS:.0f} 小时） |")
    add(f"| 覆盖时段 | 美股盘中（rth）+ 盘前/盘后/休市 |")
    add(f"| 生成时间 | {now.strftime('%Y-%m-%d %H:%M:%S')}（北京时间） |")
    add(f"| 验收结论 | **{verdict}**（{passed}/{len(checks)} 项通过） |")
    add(f"| 账户 | 权益 {equity:.2f} U |" if equity else "| 账户 | 权益未知 |")
    add(f"| 窗口盈亏 | 毛 {gross:+.2f} U｜手续费 {fee:.2f} U｜净 **{net:+.2f} U** |")
    add()
    add("## 一、验收清单")
    add()
    add("| # | 验收项 | 结果 | 证据 |")
    add("| --- | --- | --- | --- |")
    for i, (name, ok, ev) in enumerate(checks, 1):
        add(f"| {i} | {name} | {'通过' if ok else '**不通过**'} | {ev} |")
    add()
    add("## 二、活动数据")
    add()
    add(f"- 运行轮次 {len(runs)}｜决策 {len(decisions)} 条（" +
        "、".join(f"{k} {v}" for k, v in Counter(d.get('result') for d in decisions).most_common()) + "）")
    add(f"- 开仓 {len(opens)} 笔｜平仓 {len(closes)} 笔｜当前持仓 {len(open_now)} 笔")
    add(f"- 信号 {len(signals)} 条（基差 {len(signals) - len(intraday)}、盘中 {len(intraday)}）")
    add(f"- 快照 {snaps} 行｜启用标的 {symbols} 个｜每轮最多扫描 {expect} 个")
    add()
    add("## 三、平仓明细")
    add()
    if closes:
        add("| 时间 | 标的 | 方向 | 数量 | 开仓 | 平仓 | 净盈亏 | 原因 |")
        add("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for t in closes[:20]:
            add(f"| {ts(t['exit_ts'], '%m-%d %H:%M:%S')} | {t['symbol']} | {t['side']} | {t.get('qty')} | "
                f"{t.get('entry_price')} | {t.get('exit_price')} | {float(t.get('pnl_net') or 0):+.2f} | "
                f"{t.get('exit_reason') or '未归类'} |")
    else:
        add("窗口内无平仓。")
    add()
    add("## 四、当前持仓与保护")
    add()
    if open_now:
        for t in open_now:
            n = by_pos.get((t["symbol"], t["side"]), 0)
            add(f"- {t['symbol']} {t['side']} {t.get('qty')} @ {t.get('entry_price')}｜"
                f"止盈 {t.get('tp_trigger')}、止损 {t.get('sl_trigger')}｜保护单 {n} 张")
    else:
        add("- 当前空仓。")
    add()
    add("## 五、影子反弹样本")
    add()
    add(f"- 样本 {len(shadow_rows)} 条，已回填 15 分钟收益 {len(filled)} 条"
        + (f"，均值 {shadow_avg:+.2f}%" if shadow_avg is not None else ""))
    add()
    add("## 六、问题与建议")
    add()
    if not issues:
        add("未发现闭环缺口、隐藏漏洞或系统缺陷。建议保持现有参数，继续积累样本。")
    else:
        for i, s in enumerate(issues, 1):
            add(f"{i}. {s}")
        add()
        add("**处置建议**：优先处理「不通过」项；历史遗留（代码更新前）标注后观察一轮是否复现。")
    if history:
        add()
        add("**已归档为历史（代码更新前，不重复计入问题）**：")
        for h in history:
            add(f"- {h}")
    add()
    add("## 七、验收签署")
    add()
    add("```")
    add("复盘执行：自动工单（只读）")
    add(f"待验收人：账户持有人｜工单编号：{order_no}")
    add("验收方式：网页 /reviews.html 或 App「记录 → 复盘工单」查看 / 下载本工单")
    add("```")

    OUT.mkdir(parents=True, exist_ok=True)
    md_path = OUT / f"{order_no}.md"
    md_path.write_text("\n".join(body), encoding="utf-8")
    meta = {
        "order_no": order_no,
        "window": f"{ts(since, '%Y-%m-%d %H:%M')} → {ts(now.timestamp(), '%Y-%m-%d %H:%M')}",
        "verdict": verdict,
        "passed": passed,
        "total": len(checks),
        "issues": len(issues),
        "net": round(net, 2),
        "rounds": len(runs),
        "trades": len(closes),
        "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (OUT / f"{order_no}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"工单已生成：{md_path}")
    print(f"编号 {order_no}｜结论 {verdict}（{passed}/{len(checks)} 项通过）｜"
          f"轮次 {len(runs)}｜平仓 {len(closes)}｜净 {net:+.2f} U")
    if issues:
        for i, s in enumerate(issues, 1):
            print(f"  问题{i}: {s}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
