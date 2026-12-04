"""历史交易盈亏分析与可追踪数据（只读）。

给 /pnl.html 用：收益曲线、回撤、日盈亏、按标的/信号腿/方向/平仓原因汇总，
以及完整成交明细（含手续费、资金费、滑点、持仓时长）。

数据全部来自 trading.db 的 trades / equity_curve，不触碰任何下单逻辑。
"""

from __future__ import annotations

import statistics
import time
from datetime import datetime, timezone
from typing import Any

# 缺陷产物（旧版本 bug 平仓）与手工单/外部单默认排除，避免污染统计
# external = 交易所里由人工下单、非本系统信号开出的仓位
EXCLUDE_KINDS = ("bug", "external")


def _f(v: Any, d: float = 0.0) -> float:
    try:
        if v is None:
            return d
        return float(v)
    except (TypeError, ValueError):
        return d


class PnlMixin:
    """混入 TradingService，只依赖 self._connect()。"""

    def pnl_report(self, *, days: int = 0, symbol: str | None = None,
                   kind: str | None = None, side: str | None = None,
                   limit: int = 2000) -> dict[str, Any]:
        """历史成交的盈亏全景。days=0 表示全部历史。"""
        where = ["exit_ts IS NOT NULL"]
        args: list[Any] = []
        if days and days > 0:
            where.append("exit_ts > ?")
            args.append(time.time() - days * 86400)
        if symbol:
            where.append("symbol = ?")
            args.append(symbol.upper())
        if kind:
            where.append("COALESCE(kind,'unknown') = ?")
            args.append(kind)
        if side:
            where.append("UPPER(side) = ?")
            args.append(side.upper())
        sql_where = " AND ".join(where)

        cols = ("id,symbol,side,qty,entry_ts,entry_price,exit_ts,exit_price,"
                "pnl,roi_pct,exit_reason,holding_minutes,margin,notional,"
                "source_signal_id,source,kind,fees,funding_cost,pnl_net,"
                "tp_trigger,sl_trigger,slippage_bps")
        with self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                f"SELECT {cols} FROM trades WHERE {sql_where} ORDER BY exit_ts ASC", args)]
            kinds = [str(r[0]) for r in conn.execute(
                "SELECT DISTINCT COALESCE(kind,'unknown') FROM trades "
                "WHERE exit_ts IS NOT NULL ORDER BY 1")
                if str(r[0]) not in EXCLUDE_KINDS]
            wallet = [dict(r) for r in conn.execute(
                "SELECT ts, wallet, margin, available, upnl FROM equity_curve ORDER BY ts ASC")]
            open_rows = [dict(r) for r in conn.execute(
                "SELECT id,symbol,side,qty,entry_ts,entry_price,margin,notional,kind "
                "FROM trades WHERE exit_ts IS NULL ORDER BY entry_ts ASC")]
            open_rows = [r for r in open_rows if str(r.get("kind") or "") not in EXCLUDE_KINDS]

        trades = []
        for r in rows:
            k = str(r.get("kind") or "unknown")
            if k in EXCLUDE_KINDS:
                continue
            net = r.get("pnl_net")
            gross = _f(r.get("pnl"))
            trades.append({
                "id": r.get("id"),
                "symbol": r.get("symbol"),
                "side": str(r.get("side") or "").upper(),
                "qty": _f(r.get("qty")),
                "entry_ts": _f(r.get("entry_ts")),
                "entry": _f(r.get("entry_price")),
                "exit_ts": _f(r.get("exit_ts")),
                "exit": _f(r.get("exit_price")),
                "gross": round(gross, 6),
                "fees": round(_f(r.get("fees")), 6),
                "funding": round(_f(r.get("funding_cost")), 6),
                "net": round(_f(net if net is not None else gross), 6),
                "roi_pct": _f(r.get("roi_pct")),
                "exit_reason": r.get("exit_reason") or "",
                "hold_min": _f(r.get("holding_minutes")),
                "margin": _f(r.get("margin")),
                "notional": _f(r.get("notional")),
                "kind": k,
                "slippage_bps": _f(r.get("slippage_bps")),
                "signal_id": r.get("source_signal_id"),
                "source": r.get("source") or "",
            })

        return {
            "ts": time.time(),
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "filters": {"days": days, "symbol": symbol, "kind": kind, "side": side},
            "kinds": kinds,
            "summary": self._pnl_summary(trades),
            "curve": self._pnl_curve(trades),
            "wallet": self._wallet_curve(wallet),
            "daily": self._daily_pnl(trades),
            "by_symbol": self._group_pnl(trades, "symbol"),
            "by_kind": self._group_pnl(trades, "kind"),
            "by_side": self._group_pnl(trades, "side"),
            "by_exit": self._group_pnl(trades, "exit_reason"),
            "holding": self._holding_buckets(trades),
            "open": open_rows,
            "trades": trades[::-1][:max(1, min(limit, 5000))],
            "total": len(trades),
        }

    # -- 统计 ------------------------------------------------------------
    def _pnl_summary(self, trades: list[dict[str, Any]]) -> dict[str, Any]:
        if not trades:
            return {"trades": 0}
        nets = [t["net"] for t in trades]
        wins = [x for x in nets if x > 0]
        losses = [x for x in nets if x < 0]
        flat = len(nets) - len(wins) - len(losses)
        gross = sum(t["gross"] for t in trades)
        fees = sum(t["fees"] for t in trades)
        funding = sum(t["funding"] for t in trades)
        net = sum(nets)
        # 曲线回撤
        cum, peak, max_dd, max_dd_pct = 0.0, 0.0, 0.0, 0.0
        for x in nets:
            cum += x
            peak = max(peak, cum)
            dd = peak - cum
            if dd > max_dd:
                max_dd = dd
                max_dd_pct = (dd / peak * 100) if peak > 0 else 0.0
        holds = [t["hold_min"] for t in trades if t["hold_min"] > 0]
        win_sum = sum(wins)
        loss_sum = abs(sum(losses))
        # 每日序列算夏普（样本少时仅供参考）
        daily: dict[str, float] = {}
        for t in trades:
            key = datetime.fromtimestamp(t["exit_ts"], timezone.utc).strftime("%Y-%m-%d")
            daily[key] = daily.get(key, 0.0) + t["net"]
        dvals = list(daily.values())
        sharpe = 0.0
        if len(dvals) >= 3:
            sd = statistics.pstdev(dvals)
            if sd > 0:
                sharpe = statistics.fmean(dvals) / sd * (len(dvals) ** 0.5)
        avg_margin = statistics.fmean([t["margin"] for t in trades if t["margin"] > 0] or [0.0])
        return {
            "trades": len(trades),
            "wins": len(wins),
            "losses": len(losses),
            "flat": flat,
            "win_rate": round(len(wins) / len(trades) * 100, 1),
            "net": round(net, 4),
            "gross": round(gross, 4),
            "fees": round(fees, 4),
            "funding": round(funding, 4),
            "cost_pct": round((fees + funding) / abs(gross) * 100, 1) if gross else 0.0,
            "avg_win": round(statistics.fmean(wins), 4) if wins else 0.0,
            "avg_loss": round(statistics.fmean(losses), 4) if losses else 0.0,
            "best": round(max(nets), 4),
            "worst": round(min(nets), 4),
            "profit_factor": round(win_sum / loss_sum, 2) if loss_sum else (999.0 if win_sum else 0.0),
            "expectancy": round(net / len(trades), 4),
            "avg_roi_pct": round(statistics.fmean([t["roi_pct"] for t in trades]), 2),
            "avg_hold_min": round(statistics.fmean(holds), 1) if holds else 0.0,
            "avg_margin": round(avg_margin, 3),
            "max_dd": round(max_dd, 4),
            "max_dd_pct": round(max_dd_pct, 2),
            "sharpe_daily": round(sharpe, 2),
            "days_count": len(dvals),
            "first_ts": trades[0]["entry_ts"],
            "last_ts": trades[-1]["exit_ts"],
        }

    def _pnl_curve(self, trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cum, peak, out = 0.0, 0.0, []
        for t in trades:
            cum += t["net"]
            peak = max(peak, cum)
            out.append({"ts": t["exit_ts"], "cum": round(cum, 4),
                        "pnl": round(t["net"], 4), "dd": round(peak - cum, 4)})
        return out

    def _wallet_curve(self, wallet: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """账户权益（钱包余额+浮盈）历史，最多保留 3000 个采样点。"""
        pts = [{"ts": _f(w.get("ts")), "wallet": _f(w.get("wallet")),
                "upnl": _f(w.get("upnl")),
                "equity": round(_f(w.get("wallet")) + _f(w.get("upnl")), 4)}
               for w in wallet if _f(w.get("ts")) > 0]
        if len(pts) > 3000:
            step = len(pts) / 3000
            pts = [pts[int(i * step)] for i in range(3000)] + [pts[-1]]
        return pts

    def _daily_pnl(self, trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
        days: dict[str, dict[str, Any]] = {}
        for t in trades:
            key = datetime.fromtimestamp(t["exit_ts"], timezone.utc).strftime("%Y-%m-%d")
            d = days.setdefault(key, {"date": key, "pnl": 0.0, "trades": 0, "wins": 0})
            d["pnl"] += t["net"]
            d["trades"] += 1
            if t["net"] > 0:
                d["wins"] += 1
        out, cum = [], 0.0
        for key in sorted(days):
            d = days[key]
            cum += d["pnl"]
            out.append({"date": key, "pnl": round(d["pnl"], 4), "trades": d["trades"],
                        "win_rate": round(d["wins"] / d["trades"] * 100, 1),
                        "cum": round(cum, 4)})
        return out

    def _group_pnl(self, trades: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
        agg: dict[str, dict[str, Any]] = {}
        for t in trades:
            key = t.get(field) or "未知"
            a = agg.setdefault(key, {"key": key, "trades": 0, "wins": 0, "net": 0.0,
                                     "gross": 0.0, "fees": 0.0, "best": -1e18, "worst": 1e18,
                                     "roi": [], "hold": []})
            a["trades"] += 1
            a["net"] += t["net"]
            a["gross"] += t["gross"]
            a["fees"] += t["fees"] + t["funding"]
            a["best"] = max(a["best"], t["net"])
            a["worst"] = min(a["worst"], t["net"])
            a["roi"].append(t["roi_pct"])
            if t["hold_min"] > 0:
                a["hold"].append(t["hold_min"])
            if t["net"] > 0:
                a["wins"] += 1
        out = []
        for a in agg.values():
            out.append({
                "key": a["key"], "trades": a["trades"],
                "win_rate": round(a["wins"] / a["trades"] * 100, 1),
                "net": round(a["net"], 4), "gross": round(a["gross"], 4),
                "cost": round(a["fees"], 4),
                "avg_net": round(a["net"] / a["trades"], 4),
                "avg_roi_pct": round(statistics.fmean(a["roi"]), 2) if a["roi"] else 0.0,
                "avg_hold_min": round(statistics.fmean(a["hold"]), 1) if a["hold"] else 0.0,
                "best": round(a["best"], 4), "worst": round(a["worst"], 4),
            })
        out.sort(key=lambda x: -x["net"])
        return out

    def _holding_buckets(self, trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """持仓时长分组：短/中/长，看是否越拿越亏。"""
        buckets = [("≤30 分钟", 0, 30), ("30-120 分钟", 30, 120),
                   ("2-6 小时", 120, 360), ("6-24 小时", 360, 1440), (">24 小时", 1440, 1e9)]
        out = []
        for label, lo, hi in buckets:
            sel = [t for t in trades if lo < t["hold_min"] <= hi]
            if not sel:
                out.append({"label": label, "trades": 0, "net": 0.0, "win_rate": 0.0})
                continue
            net = sum(t["net"] for t in sel)
            wins = sum(1 for t in sel if t["net"] > 0)
            out.append({"label": label, "trades": len(sel), "net": round(net, 4),
                        "win_rate": round(wins / len(sel) * 100, 1),
                        "avg_net": round(net / len(sel), 4)})
        return out
