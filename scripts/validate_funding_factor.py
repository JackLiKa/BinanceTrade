#!/usr/bin/env python3
"""Contract-only cross-sectional funding factor validation.

Universe: liquid crypto USD-M perps.  Within each sector, short the highest
funding names and long the lowest/negative funding names; sector-neutral and
dollar-neutral.  Includes price returns, funding, fees and slippage.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "var" / "funding_factor"
CACHE.mkdir(parents=True, exist_ok=True)
SYMBOLS = [
    # majors / L1
    "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT",
    "AVAXUSDT", "TRXUSDT", "ATOMUSDT", "NEARUSDT", "APTUSDT", "SUIUSDT",
    "SEIUSDT", "TONUSDT", "ALGOUSDT", "EGLDUSDT", "XLMUSDT", "ETCUSDT",
    # L2
    "ARBUSDT", "OPUSDT", "POLUSDT", "IMXUSDT", "STRKUSDT", "ZKUSDT",
    # DeFi / oracle / infra
    "LINKUSDT", "DOTUSDT", "UNIUSDT", "AAVEUSDT", "MKRUSDT", "CRVUSDT",
    "LDOUSDT", "COMPUSDT", "SNXUSDT", "SUSHIUSDT", "YFIUSDT", "GRTUSDT",
    "FILUSDT", "ARUSDT", "RENDERUSDT", "TAOUSDT",
    # meme
    "DOGEUSDT", "SHIBUSDT", "PEPEUSDT", "WIFUSDT", "BONKUSDT", "FLOKIUSDT",
    # payments
    "LTCUSDT", "BCHUSDT",
    # gaming / metaverse
    "SANDUSDT", "MANAUSDT", "AXSUSDT", "GALAUSDT",
]
SECTORS = {
    "BTCUSDT": "L1", "ETHUSDT": "L1", "SOLUSDT": "L1", "BNBUSDT": "L1",
    "XRPUSDT": "支付", "ADAUSDT": "L1", "AVAXUSDT": "L1", "TRXUSDT": "L1",
    "ATOMUSDT": "L1", "NEARUSDT": "L1", "APTUSDT": "L1", "SUIUSDT": "L1",
    "SEIUSDT": "L1", "TONUSDT": "L1", "ALGOUSDT": "L1", "EGLDUSDT": "L1",
    "XLMUSDT": "支付", "ETCUSDT": "支付", "LTCUSDT": "支付", "BCHUSDT": "支付",
    "ARBUSDT": "L2", "OPUSDT": "L2", "POLUSDT": "L2", "IMXUSDT": "L2",
    "STRKUSDT": "L2", "ZKUSDT": "L2",
    "LINKUSDT": "DeFi", "DOTUSDT": "DeFi", "UNIUSDT": "DeFi", "AAVEUSDT": "DeFi",
    "MKRUSDT": "DeFi", "CRVUSDT": "DeFi", "LDOUSDT": "DeFi", "COMPUSDT": "DeFi",
    "SNXUSDT": "DeFi", "SUSHIUSDT": "DeFi", "YFIUSDT": "DeFi", "GRTUSDT": "DeFi",
    "FILUSDT": "基础设施", "ARUSDT": "基础设施", "RENDERUSDT": "基础设施", "TAOUSDT": "基础设施",
    "DOGEUSDT": "Meme", "SHIBUSDT": "Meme", "PEPEUSDT": "Meme",
    "WIFUSDT": "Meme", "BONKUSDT": "Meme", "FLOKIUSDT": "Meme",
    "SANDUSDT": "游戏", "MANAUSDT": "游戏", "AXSUSDT": "游戏", "GALAUSDT": "游戏",
}
START = pd.Timestamp("2021-01-01", tz="UTC")


def api(base: str, token: str, payload: dict[str, Any]) -> dict[str, Any]:
    last: Exception | None = None
    for attempt in range(6):
        try:
            r = httpx.post(f"{base.rstrip('/')}/api/binance/gateway",
                           headers={"Authorization": f"Bearer {token}"}, json=payload, timeout=30)
            r.raise_for_status()
            return r.json()
        except Exception as exc:  # noqa: BLE001
            last = exc
            import time
            time.sleep(2 + attempt * 2)
    raise last or RuntimeError("gateway failed")


def fetch_klines(base: str, token: str, symbol: str) -> pd.Series:
    path = CACHE / f"{symbol}_1d.json"
    if path.exists():
        rows = json.loads(path.read_text())
    else:
        rows = []
        start = int(START.timestamp() * 1000)
        end = int(pd.Timestamp.utcnow().timestamp() * 1000)
        while start < end:
            data = api(base, token, {"product": "usdm", "method": "GET", "path": "/fapi/v1/klines",
                                     "params": {"symbol": symbol, "interval": "1d", "startTime": start,
                                                "endTime": end, "limit": 1500}, "signed": False}).get("data") or []
            if not data:
                break
            rows.extend(data)
            last = int(data[-1][0])
            if last <= start:
                break
            start = last + 86_400_000
        seen = {int(r[0]): r for r in rows}
        rows = [seen[k] for k in sorted(seen)]
        path.write_text(json.dumps(rows))
    return pd.Series({
        pd.to_datetime(row[0], unit="ms", utc=True).normalize(): float(row[4])
        for row in rows if isinstance(row, (list, tuple)) and len(row) >= 5
    }).sort_index()


def fetch_funding(base: str, token: str, symbol: str) -> pd.Series:
    path = CACHE / f"{symbol}_funding.json"
    if path.exists():
        rows = json.loads(path.read_text())
    else:
        rows = []
        start = int(START.timestamp() * 1000)
        end = int(pd.Timestamp.utcnow().timestamp() * 1000)
        while start < end:
            data = api(base, token, {"product": "usdm", "method": "GET", "path": "/fapi/v1/fundingRate",
                                     "params": {"symbol": symbol, "startTime": start, "endTime": end,
                                                "limit": 1000}, "signed": False}).get("data") or []
            if not data:
                break
            rows.extend(data)
            last = int(data[-1]["fundingTime"])
            if last <= start:
                break
            start = last + 1
        seen = {int(r["fundingTime"]): r for r in rows}
        rows = [seen[k] for k in sorted(seen)]
        path.write_text(json.dumps(rows))
    daily: dict[pd.Timestamp, float] = {}
    for row in rows:
        day = pd.to_datetime(int(row["fundingTime"]), unit="ms", utc=True).normalize()
        daily[day] = daily.get(day, 0.0) + float(row.get("fundingRate") or 0)
    return pd.Series(daily).sort_index()


def positions_for(panel: pd.DataFrame, funding: pd.DataFrame, lookback: int, q: float, hold: int) -> pd.DataFrame:
    score = -funding.rolling(lookback, min_periods=1).mean()  # short high funding, long low
    hold_idx = np.arange(len(panel)) % hold == 0
    raw = pd.DataFrame(0.0, index=panel.index, columns=panel.columns)
    for i, (date, row) in enumerate(score.iterrows()):
        if not hold_idx[i]:
            continue
        for sector in set(SECTORS.values()):
            cols = [c for c in panel.columns if SECTORS.get(c) == sector]
            vals = row[cols].dropna()
            if len(vals) < 2:
                continue
            n = max(1, int(np.floor(len(vals) * q)))
            ordered = vals.sort_values()
            longs, shorts = ordered.index[:n], ordered.index[-n:]
            raw.loc[date, longs] = 1.0 / n
            raw.loc[date, shorts] = -1.0 / n
    # normalize dollar-neutral gross to 1
    gross = raw.abs().sum(axis=1).replace(0, np.nan)
    raw = raw.div(gross, axis=0).fillna(0.0)
    mask = pd.Series(hold_idx, index=raw.index)
    return raw.where(mask, np.nan).ffill().fillna(0.0).shift(1).fillna(0.0)


def backtest(panel: pd.DataFrame, funding: pd.DataFrame, start: str, end: str,
             lookback: int, q: float, hold: int, cost_bp: float) -> dict[str, Any] | None:
    p = panel.loc[start:end]
    f = funding.reindex(p.index).fillna(0.0)
    if len(p) < 200:
        return None
    pos = positions_for(p, f, lookback, q, hold)
    ret = p.pct_change()
    pnl = (pos * ret).sum(axis=1) - (pos * f).sum(axis=1)
    turnover = (pos - pos.shift(1).fillna(0)).abs().sum(axis=1)
    pnl -= turnover * cost_bp / 10_000
    eq = (1 + pnl).cumprod()
    return {
        "return": round(float(eq.iloc[-1] - 1), 4),
        "annual": round(float(eq.iloc[-1] ** (365 / len(pnl)) - 1), 4),
        "sharpe": round(float(pnl.mean() / pnl.std() * np.sqrt(365)), 3) if pnl.std() else 0,
        "max_dd": round(float((eq / eq.cummax() - 1).min()), 4),
        "turnover": round(float(turnover.sum()), 1),
        "days": len(pnl),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="https://bt.jacklika.com")
    parser.add_argument("--token", default=os.environ.get("BINANCETRADE_TOKEN", ""))
    parser.add_argument("--cost-bp", type=float, default=10.0)
    args = parser.parse_args()
    if not args.token:
        raise SystemExit("set BINANCETRADE_TOKEN or --token")
    closes, funds = {}, {}
    for s in SYMBOLS:
        try:
            c = fetch_klines(args.base, args.token, s)
            f = fetch_funding(args.base, args.token, s)
            if len(c) >= 120 and len(f) >= 60:
                closes[s] = c
                funds[s] = f
            print(s, len(c), len(f))
        except Exception as exc:  # noqa: BLE001
            print("skip", s, str(exc)[:120])
    panel = pd.DataFrame(closes).sort_index()
    panel = panel.loc[panel.index >= pd.Timestamp("2021-01-01", tz="UTC")]
    panel = panel.dropna(how="all")
    funding = pd.DataFrame(funds).reindex(panel.index).fillna(0.0)
    print("panel", panel.shape, panel.index.min().date(), panel.index.max().date())
    candidates = []
    for lookback in (1, 3, 7):
        for q in (0.2, 0.34):
            for hold in (1, 3, 5):
                res = backtest(panel, funding, "2021-01-01", "2022-12-31", lookback, q, hold, args.cost_bp)
                if res:
                    candidates.append({"lookback": lookback, "q": q, "hold": hold, **res})
    candidates.sort(key=lambda r: (r["sharpe"] - 0.3 * abs(r["max_dd"])), reverse=True)
    best = candidates[0]
    print("selected", best)
    val = backtest(panel, funding, "2023-01-01", "2023-12-31", best["lookback"], best["q"], best["hold"], args.cost_bp)
    test = backtest(panel, funding, "2024-01-01", str(panel.index.max().date()), best["lookback"], best["q"], best["hold"], args.cost_bp)
    passed = bool(val and test and val["sharpe"] >= 0.8 and test["sharpe"] >= 0.8
                  and val["return"] > 0 and test["return"] > 0 and test["max_dd"] >= -0.20)
    report = {
        "status": "PASS" if passed else "FAIL",
        "universe": SYMBOLS, "sectors": SECTORS,
        "train": "2021-01-01..2022-12-31", "validation": "2023", "test": "2024-01-01..2026-11-30",
        "selected": best, "validation_result": val, "test_result": test,
        "cost_bp": args.cost_bp,
        "notes": "Contract-only funding factor; sector/dollar neutral; not cash-and-carry.",
    }
    (CACHE / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
