#!/usr/bin/env python3
"""BTC/ETH/SOL trend + volatility target validation.

Data: Binance USD-M daily klines + funding rates via the panel gateway.
Rules: Donchian long/short, volatility target, costs + funding.
Parameter selection only on the training window; validation and test are
untouched.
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
CACHE = ROOT / "var" / "crypto_trend"
CACHE.mkdir(parents=True, exist_ok=True)
OUT = CACHE
SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
START = pd.Timestamp("2019-01-01", tz="UTC")


def api(base: str, token: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = httpx.post(
        f"{base.rstrip('/')}/api/binance/gateway",
        headers={"Authorization": f"Bearer {token}"},
        json=payload, timeout=30,
    )
    response.raise_for_status()
    return response.json()


def fetch_klines(base: str, token: str, symbol: str) -> pd.DataFrame:
    path = CACHE / f"{symbol}_1d.json"
    if path.exists():
        rows = json.loads(path.read_text())
    else:
        rows = []
        start = int(START.timestamp() * 1000)
        end = int(pd.Timestamp.utcnow().timestamp() * 1000)
        while start < end:
            data = api(base, token, {
                "product": "usdm", "method": "GET", "path": "/fapi/v1/klines",
                "params": {"symbol": symbol, "interval": "1d", "startTime": start,
                           "endTime": end, "limit": 1500}, "signed": False,
            }).get("data") or []
            if not data:
                break
            rows.extend(data)
            last = int(data[-1][0])
            if last <= start:
                break
            start = last + 86_400_000
        # dedupe
        seen = {}
        for row in rows:
            seen[int(row[0])] = row
        rows = [seen[k] for k in sorted(seen)]
        path.write_text(json.dumps(rows))
    frame = pd.DataFrame([{
        "date": pd.to_datetime(row[0], unit="ms", utc=True),
        "close": float(row[4]), "volume": float(row[5]),
    } for row in rows if isinstance(row, (list, tuple)) and len(row) >= 6])
    return frame.set_index("date").sort_index()


def fetch_funding(base: str, token: str, symbol: str) -> pd.Series:
    path = CACHE / f"{symbol}_funding.json"
    if path.exists():
        rows = json.loads(path.read_text())
    else:
        rows = []
        start = int(START.timestamp() * 1000)
        end = int(pd.Timestamp.utcnow().timestamp() * 1000)
        while start < end:
            data = api(base, token, {
                "product": "usdm", "method": "GET", "path": "/fapi/v1/fundingRate",
                "params": {"symbol": symbol, "startTime": start, "endTime": end, "limit": 1000},
                "signed": False,
            }).get("data") or []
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


def backtest(panel: pd.DataFrame, funding: pd.DataFrame, start: str, end: str,
             window: int, target_vol: float, max_gross: float, cost_bp: float) -> dict[str, Any] | None:
    q = panel.loc[start:end]
    f = funding.reindex(q.index).fillna(0.0)
    if len(q) < 250:
        return None
    ret = q.pct_change()
    high = q.rolling(window).max().shift(1)
    low = q.rolling(window).min().shift(1)
    raw = pd.DataFrame(np.where(q > high, 1.0, np.where(q < low, -1.0, np.nan)),
                       index=q.index, columns=q.columns).ffill().fillna(0.0)
    vol = ret.rolling(20).std() * np.sqrt(365)
    weight = (target_vol / vol).clip(upper=1.0)
    pos = raw.shift(1).fillna(0.0) * weight
    gross = pos.abs().sum(axis=1).replace(0, np.nan)
    pos = pos.div(gross, axis=0).fillna(0.0) * max_gross
    pnl = (pos.shift(1).fillna(0.0) * ret).sum(axis=1)
    # funding: long pays positive funding, short receives
    pnl -= (pos * f).sum(axis=1)
    turnover = (pos - pos.shift(1).fillna(0.0)).abs().sum(axis=1)
    pnl -= turnover * cost_bp / 10_000
    equity = (1 + pnl).cumprod()
    return {
        "return": round(float(equity.iloc[-1] - 1), 4),
        "annual": round(float(equity.iloc[-1] ** (365 / len(pnl)) - 1), 4),
        "sharpe": round(float(pnl.mean() / pnl.std() * np.sqrt(365)), 3) if pnl.std() else 0,
        "max_dd": round(float((equity / equity.cummax() - 1).min()), 4),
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
    closes: dict[str, pd.Series] = {}
    funds: dict[str, pd.Series] = {}
    for symbol in SYMBOLS:
        frame = fetch_klines(args.base, args.token, symbol)
        closes[symbol] = frame["close"]
        funds[symbol] = fetch_funding(args.base, args.token, symbol)
        print(symbol, "bars", len(frame), frame.index.min().date() if len(frame) else None, frame.index.max().date() if len(frame) else None,
              "funding", len(funds[symbol]))
    panel = pd.DataFrame(closes).dropna()
    funding = pd.DataFrame(funds).reindex(panel.index).fillna(0.0)
    print("panel", panel.shape, panel.index.min().date(), panel.index.max().date())
    train_start = str(max(panel.index.min(), pd.Timestamp("2021-01-01", tz="UTC")).date())
    train_candidates = []
    for window in (50, 100, 200):
        for target in (0.15, 0.20, 0.25):
            for gross in (0.5, 1.0):
                res = backtest(panel, funding, train_start, "2022-12-31", window, target, gross, args.cost_bp)
                if res:
                    train_candidates.append({"window": window, "target_vol": target, "max_gross": gross, **res})
    if not train_candidates:
        raise SystemExit("no training result")
    train_candidates.sort(key=lambda r: (r["sharpe"] - 0.3 * abs(r["max_dd"])), reverse=True)
    best = train_candidates[0]
    print("selected", best)
    val = backtest(panel, funding, "2023-01-01", "2023-12-31", best["window"], best["target_vol"], best["max_gross"], args.cost_bp)
    test = backtest(panel, funding, "2024-01-01", str(panel.index.max().date()), best["window"], best["target_vol"], best["max_gross"], args.cost_bp)
    passed = bool(
        val and test and val["sharpe"] >= 0.8 and test["sharpe"] >= 0.8
        and test["max_dd"] >= -0.20 and test["return"] > 0 and val["return"] > 0
    )
    report = {
        "status": "PASS" if passed else "FAIL",
        "symbols": SYMBOLS,
        "train_start": train_start,
        "train_end": "2022-12-31",
        "validation": val,
        "test": test,
        "selected": best,
        "cost_bp": args.cost_bp,
        "notes": "Daily Donchian + volatility target; funding included; parameters selected on train only.",
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
