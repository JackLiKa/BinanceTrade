#!/usr/bin/env python3
"""服务健康检查：探活各节点 → 写 SQLite → 定期导出 Excel。

节点：
  service_health   服务自身 /api/health
  trade_overview   /api/trade/overview（含 stop_online / risk_off）
  binance_node     交易节点 /api/binance/health（网关可达性）
  positions_sync   接口持仓数 vs 交易所非零持仓数
  tunnel_bt        https://bt.jacklika.com/（看板域名）
  tunnel_gt        https://gt.jacklika.com/api/health（原面板域名）
  dashboard_fresh  web/dist/dashboard.html 的 mtime 是否 < 10 分钟
  news_sync        news 表最新记录时间是否 < 15 分钟
  earnings_data    events 表未来财报条数
  disk / mem       磁盘与内存余量
  stop_orders      有持仓时是否每仓都有 STOP_MARKET

用法：
  python3 health_check.py            # 跑一轮并入库
  python3 health_check.py --report   # 只打印最近 50 条
  python3 health_check.py --xlsx     # 导出 Excel
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import sqlite3
import time
import urllib.error
import urllib.request
from datetime import datetime

BASE = "http://127.0.0.1:8000"
TOKEN = pathlib.Path("/home/wmac/astrbot/data/.gridtrade_token").read_text().strip()
DB = pathlib.Path("/home/wmac/astrbot/data/scripts/health.db")
XLSX = pathlib.Path("/home/wmac/astrbot/data/scripts/health_report.xlsx")
DASH = pathlib.Path("/home/ubuntu/binancetrade/web/dist/dashboard.html")
TRADE_DB = pathlib.Path("/home/ubuntu/binancetrade/var/trading.db")

DDL = """
CREATE TABLE IF NOT EXISTS checks (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, node TEXT NOT NULL, status TEXT NOT NULL,
  latency_ms INTEGER, detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_checks_ts ON checks(ts);
"""


def api(path: str, timeout: float = 10.0):
    req = urllib.request.Request(BASE + path, headers={"Authorization": f"Bearer {TOKEN}"})
    start = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode())
    return data, int((time.time() - start) * 1000)


UA = {"User-Agent": "Mozilla/5.0 (compatible; bt-health/1.0)"}


def http_probe(url: str, timeout: float = 10.0) -> tuple[int, int]:
    start = time.time()
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, int((time.time() - start) * 1000)
    except urllib.error.HTTPError as exc:
        return exc.code, int((time.time() - start) * 1000)
    except Exception:  # noqa: BLE001
        return 0, int((time.time() - start) * 1000)


def record(conn: sqlite3.Connection, node: str, status: str, latency: int | None, detail: str) -> None:
    conn.execute(
        "INSERT INTO checks(ts,node,status,latency_ms,detail) VALUES(?,?,?,?,?)",
        (time.time(), node, status, latency, detail[:500]),
    )
    mark = {"ok": "✓", "warn": "!", "fail": "✗"}.get(status, "?")
    print(f"  {mark} {node:16s} {status:5s} {str(latency or '-'):>5}ms  {detail[:80]}")


def run_once() -> dict[str, str]:
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB, timeout=15)
    conn.executescript(DDL)
    summary: dict[str, str] = {}

    # 1) 服务健康
    code, lat = http_probe(f"{BASE}/api/health")
    status = "ok" if code == 200 else "fail"
    record(conn, "service_health", status, lat, f"HTTP {code}")
    summary["service_health"] = status

    # 2) 交易总览
    try:
        ov, lat = api("/api/trade/overview")
        ok = isinstance(ov, dict) and "margin_balance" in ov
        detail = (f"equity={ov.get('margin_balance')} 持仓={ov.get('positions')} "
                  f"stop_online={ov.get('stop_online')} risk_off={ov.get('risk_off')}")
        status = "ok" if ok and ov.get("stop_online", True) else ("warn" if ok else "fail")
        record(conn, "trade_overview", status, lat, detail)
        summary["trade_overview"] = status
    except Exception as exc:  # noqa: BLE001
        record(conn, "trade_overview", "fail", None, str(exc)[:200])
        summary["trade_overview"] = "fail"

    # 3) 交易节点
    try:
        node, lat = api("/api/binance/health")
        health = (node or {}).get("health") or {}
        ok = bool(health.get("ok"))
        record(conn, "binance_node", "ok" if ok else "warn", lat,
               f"ok={health.get('ok')} configured={health.get('configured')} "
               f"trading={health.get('trading_enabled')} kill={health.get('kill_switch')}")
        summary["binance_node"] = "ok" if ok else "warn"
    except Exception as exc:  # noqa: BLE001
        record(conn, "binance_node", "fail", None, str(exc)[:200])
        summary["binance_node"] = "fail"

    # 4) 持仓一致性：接口持仓 vs 交易所非零持仓，数量必须一致
    try:
        pos, lat = api("/api/trade/positions")
        api_n = len(pos or [])
        exch_n = None
        try:
            req = urllib.request.Request(
                BASE + "/api/binance/gateway",
                data=json.dumps({"product": "usdm", "method": "GET",
                                 "path": "/fapi/v2/positionRisk", "params": {},
                                 "signed": True, "confirm": False}).encode(),
                headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                rows = json.loads(resp.read().decode()).get("data") or []
            exch_n = sum(1 for r in rows if abs(float(r.get("positionAmt") or 0)) > 0)
        except Exception:  # noqa: BLE001
            exch_n = None
        if exch_n is None:
            status = "warn"
            detail = f"接口持仓 {api_n} 个，交易所查询失败"
        elif exch_n == api_n:
            status, detail = "ok", f"接口与交易所均 {api_n} 个持仓"
        else:
            status, detail = "fail", f"不一致：接口 {api_n} 个 / 交易所 {exch_n} 个"
        record(conn, "positions_sync", status, lat, detail)
        summary["positions_sync"] = status
    except Exception as exc:  # noqa: BLE001
        record(conn, "positions_sync", "fail", None, str(exc)[:200])
        summary["positions_sync"] = "fail"

    # 5) 止损单覆盖
    try:
        algos, lat = api("/api/trade/algo-orders")
        stops = [a for a in (algos or []) if a.get("kind") == "止损"]
        pos, _ = api("/api/trade/positions")
        need = len(pos or [])
        status = "ok" if len(stops) >= need else "fail"
        record(conn, "stop_orders", status, lat, f"持仓 {need} 个，止损单 {len(stops)} 张")
        summary["stop_orders"] = status
    except Exception as exc:  # noqa: BLE001
        record(conn, "stop_orders", "fail", None, str(exc)[:200])
        summary["stop_orders"] = "fail"

    # 6) 隧道
    # gt.jacklika.com 的 DNS 已于迁移后移除，只保留 bt 域名
    for node, url in (("tunnel_bt", "https://bt.jacklika.com/"),):
        code, lat = http_probe(url, timeout=15)
        status = "ok" if code == 200 else "fail"
        record(conn, node, status, lat, f"HTTP {code} {url}")
        summary[node] = status

    # 7) 看板新鲜度
    if DASH.exists():
        age = time.time() - DASH.stat().st_mtime
        status = "ok" if age < 600 else "warn"
        record(conn, "dashboard_fresh", status, None, f"更新于 {int(age)} 秒前")
        summary["dashboard_fresh"] = status
    else:
        record(conn, "dashboard_fresh", "fail", None, "看板文件不存在")
        summary["dashboard_fresh"] = "fail"

    # 8) 新闻同步新鲜度 + 财报
    if TRADE_DB.exists():
        c = sqlite3.connect(f"file:{TRADE_DB}?mode=ro", uri=True)
        try:
            row = c.execute("SELECT MAX(ts) FROM news").fetchone()
            last = row[0] if row else None
            age = (time.time() - last) if last else None
            status = "ok" if age is not None and age < 900 else ("warn" if age is not None else "fail")
            record(conn, "news_sync", status, None, f"最新新闻 {int(age)} 秒前" if age else "无新闻记录")
            summary["news_sync"] = status
            fut = c.execute("SELECT COUNT(*) FROM events WHERE kind='财报' AND ts>?", (time.time(),)).fetchone()
            n = fut[0] if fut else 0
            record(conn, "earnings_data", "ok" if n > 0 else "warn", None, f"未来财报 {n} 条")
            summary["earnings_data"] = "ok" if n > 0 else "warn"
        except Exception as exc:  # noqa: BLE001
            record(conn, "news_sync", "fail", None, str(exc)[:150])
            summary["news_sync"] = "fail"
        finally:
            c.close()

    # 9) 磁盘与内存
    total, used, free = shutil.disk_usage("/")
    disk_pct = used / total * 100
    record(conn, "disk", "ok" if disk_pct < 90 else "warn", None, f"使用 {disk_pct:.1f}%")
    summary["disk"] = "ok" if disk_pct < 90 else "warn"
    mem_total = mem_avail = 0
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    mem_total = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    mem_avail = int(line.split()[1])
        if mem_total:
            avail_pct = mem_avail / mem_total * 100
            record(conn, "mem", "ok" if avail_pct > 10 else "warn", None,
                   f"可用 {mem_avail // 1024}MB / {mem_total // 1024}MB")
            summary["mem"] = "ok" if avail_pct > 10 else "warn"
    except Exception:  # noqa: BLE001
        summary["mem"] = "warn"

    conn.commit()
    conn.close()
    return summary


def export_xlsx(days: int = 30) -> pathlib.Path:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    conn = sqlite3.connect(DB)
    rows = conn.execute(
        "SELECT ts,node,status,latency_ms,detail FROM checks WHERE ts > ? ORDER BY ts",
        (time.time() - days * 86400,),
    ).fetchall()
    conn.close()

    wb = Workbook()
    ws = wb.active
    ws.title = "checks"
    headers = ["时间", "节点", "状态", "延迟ms", "详情"]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="1F3A5F")
        cell.font = Font(bold=True, color="FFFFFF")
    fills = {"ok": "E8F5E9", "warn": "FFF8E1", "fail": "FFEBEE"}
    for ts, node, status, latency, detail in rows:
        ws.append([datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S"), node, status, latency, detail])
        row_fill = PatternFill("solid", fgColor=fills.get(status, "FFFFFF"))
        for cell in ws[ws.max_row]:
            cell.fill = row_fill
    widths = (20, 18, 8, 10, 90)
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[chr(64 + i)].width = w
    ws.freeze_panes = "A2"

    ws2 = wb.create_sheet("summary")
    ws2.append(["节点", "ok", "warn", "fail", "最近状态"])
    for cell in ws2[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3A5F")
    nodes = [r[0] for r in conn.execute("SELECT DISTINCT node FROM checks")] if False else sorted({r[1] for r in rows})
    for node in nodes:
        stats = {"ok": 0, "warn": 0, "fail": 0}
        latest = None
        for _, n, s, _, _ in rows:
            if n == node:
                stats[s] = stats.get(s, 0) + 1
                latest = s
        ws2.append([node, stats["ok"], stats["warn"], stats["fail"], latest])
    ws2.column_dimensions["A"].width = 18
    for col in ("B", "C", "D", "E"):
        ws2.column_dimensions[col].width = 8

    wb.save(XLSX)
    return XLSX


def trim_alerts(keep: int = 500) -> None:
    """告警文件轮转：只留最近 keep 行，避免无限增长。"""
    path = pathlib.Path("/home/wmac/astrbot/data/trading/alerts.jsonl")
    if not path.exists():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-keep:]
        path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--xlsx", action="store_true")
    ap.add_argument("--days", type=int, default=30)
    args = ap.parse_args()

    if args.report:
        conn = sqlite3.connect(DB)
        for ts, node, status, latency, detail in conn.execute(
            "SELECT ts,node,status,latency_ms,detail FROM checks ORDER BY ts DESC LIMIT 50"
        ):
            print(f"{datetime.fromtimestamp(ts):%m-%d %H:%M:%S} {node:16s} {status:5s} {latency or '-':>5} {detail[:70]}")
        conn.close()
        return 0
    if args.xlsx:
        print("导出:", export_xlsx(args.days))
        return 0

    from zoneinfo import ZoneInfo
    trim_alerts()
    print(f"健康检查 @ {datetime.now(ZoneInfo('Asia/Shanghai')):%Y-%m-%d %H:%M:%S}（北京时间）")
    summary = run_once()
    bad = [k for k, v in summary.items() if v != "ok"]
    print("异常节点:", bad or "无")
    if bad:
        # 告警落盘，由 15 分钟汇报任务读取并转告；同一轮只写一条
        try:
            import pathlib as _pl
            alerts = _pl.Path("/home/wmac/astrbot/data/trading/alerts.jsonl")
            alerts.parent.mkdir(parents=True, exist_ok=True)
            with alerts.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "ts": time.time(),
                    "time": datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S"),
                    "nodes": bad,
                    "detail": {k: v for k, v in summary.items() if v != "ok"},
                }, ensure_ascii=False) + "\n")
        except Exception as exc:  # noqa: BLE001
            print("告警写入失败:", exc)
    # 每 12 次（约 1 小时）导出一次 Excel
    conn = sqlite3.connect(DB)
    n = conn.execute("SELECT COUNT(*) FROM checks").fetchone()[0]
    conn.close()
    if n % 12 == 0:
        print("导出:", export_xlsx(args.days))
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
