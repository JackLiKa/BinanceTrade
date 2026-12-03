#!/usr/bin/env python3
"""High-vol tech leaders: US signal + token execution validation."""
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
US = ROOT / "research" / "data" / "us_daily"
TOKEN_CACHE = ROOT / "var" / "pairs_validation"
FUND_CACHE = ROOT / "var" / "tech_trend"
FUND_CACHE.mkdir(parents=True, exist_ok=True)
OUT = ROOT / "var" / "tech_trend"
OUT.mkdir(parents=True, exist_ok=True)
TICKERS = ["NVDA", "AMD", "AVGO", "TSM", "MU", "TSLA", "META", "GOOGL"]


def load_us() -> pd.DataFrame:
    data = {}
    for t in TICKERS:
        frame = pd.read_csv(US / f"{t}.csv", parse_dates=["date"]).set_index("date").sort_index()
        data[t] = frame["close"]
    return pd.DataFrame(data).sort_index().ffill()


def load_token() -> dict[str, pd.Series]:
    out = {}
    for t in TICKERS:
        path = TOKEN_CACHE / f"{t}USDT_1d.json"
        if not path.exists():
            continue
        rows = json.loads(path.read_text())
        series = pd.Series({
            pd.to_datetime(row[0], unit="ms", utc=True).normalize(): float(row[4])
            for row in rows if isinstance(row, (list, tuple)) and len(row) >= 5
        }).sort_index()
        series.index = series.index.tz_localize(None)
        if len(series) >= 80:
            out[t] = series
    return out


def fetch_funding(base: str, token: str, symbol: str) -> pd.Series:
    path = FUND_CACHE / f"{symbol}_funding.json"
    if path.exists():
        rows = json.loads(path.read_text())
    else:
        response = httpx.post(
            f"{base.rstrip('/')}/api/binance/gateway",
            headers={"Authorization": f"Bearer {token}"},
            json={"product": "usdm", "method": "GET", "path": "/fapi/v1/fundingRate",
                  "params": {"symbol": symbol, "limit": 1000}, "signed": False},
            timeout=30,
        )
        rows = response.json().get("data") or []
        path.write_text(json.dumps(rows))
    out = {}
    for row in rows:
        if isinstance(row, dict) and row.get("fundingTime"):
            out[pd.to_datetime(int(row["fundingTime"]), unit="ms", utc=True).normalize()] = float(row.get("fundingRate") or 0)
    return pd.Series(out).sort_index()


def signal_positions(panel: pd.DataFrame, window: int, target_vol: float, max_gross: float) -> pd.DataFrame:
    returns = panel.pct_change()
    high = panel.rolling(window).max().shift(1)
    low = panel.rolling(window).min().shift(1)
    raw = pd.DataFrame(
        np.where(panel > high, 1.0, np.where(panel < low, -1.0, np.nan)),
        index=panel.index, columns=panel.columns,
    ).ffill().fillna(0.0)
    vol = returns.rolling(20).std() * np.sqrt(252)
    weight = (target_vol / vol).clip(upper=1.0)
    pos = raw.shift(1).fillna(0.0) * weight
    gross = pos.abs().sum(axis=1).replace(0, np.nan)
    return pos.div(gross, axis=0).fillna(0.0) * max_gross


def backtest_panel(panel: pd.DataFrame, start: str, end: str, window: int, target_vol: float,
                   max_gross: float, cost_bp: float) -> dict[str, Any] | None:
    q = panel.loc[start:end]
    if len(q) < 250:
        return None
    pos = signal_positions(q, window, target_vol, max_gross)
    pnl = (pos.shift(1).fillna(0) * q.pct_change()).sum(axis=1)
    turnover = (pos - pos.shift(1).fillna(0)).abs().sum(axis=1)
    pnl -= turnover * cost_bp / 10_000
    equity = (1 + pnl).cumprod()
    return {
        "return": round(float(equity.iloc[-1] - 1), 4),
        "annual": round(float(equity.iloc[-1] ** (252 / len(pnl)) - 1), 4),
        "sharpe": round(float(pnl.mean() / pnl.std() * np.sqrt(252)), 3) if pnl.std() else 0.0,
        "max_dd": round(float((equity / equity.cummax() - 1).min()), 4),
        "trades": int(turnover.sum() > 0),
        "days": len(pnl),
    }


def token_execution(us: pd.DataFrame, token: dict[str, pd.Series], window: int, target_vol: float,
                    max_gross: float, cost_bp: float, funding: dict[str, pd.Series]) -> dict[str, Any]:
    # US signal at date t, token trade on next available token close.
    us_signal = signal_positions(us, window, target_vol, max_gross)
    rows = []
    for t, series in token.items():
        sig = us_signal[t].reindex(us.index)
        # map each token date to last known US date
        mapped = pd.Series(index=series.index, dtype=float)
        for date in series.index:
            prior = us.index[us.index <= date]
            mapped.loc[date] = sig.loc[prior[-1]] if len(prior) else 0.0
        mapped = mapped.fillna(0.0).shift(1).fillna(0.0)
        ret = series.pct_change().fillna(0.0)
        pnl = mapped * ret
        # funding: long pays positive funding, short receives -> subtract pos*rate
        fund = funding.get(t)
        if fund is not None:
            rates = fund.reindex(series.index).fillna(0.0)
            pnl = pnl - mapped * rates
        turnover = mapped.diff().abs().fillna(abs(mapped)).sum()
        pnl = pnl - turnover * cost_bp / 10_000
        eq = (1 + pnl).cumprod()
        rows.append({
            "ticker": t, "days": len(series), "return": float(eq.iloc[-1] - 1),
            "sharpe": float(pnl.mean() / pnl.std() * np.sqrt(252)) if pnl.std() else 0.0,
            "mdd": float((eq / eq.cummax() - 1).min()),
        })
    frame = pd.DataFrame(rows)
    if frame.empty:
        return {"status": "no token data", "pairs": []}
    # equal weight across tokens
    avg_return = float(frame["return"].mean())
    avg_sharpe = float(frame["sharpe"].mean())
    return {"status": "ok", "avg_return": round(avg_return, 4), "avg_sharpe": round(avg_sharpe, 3), "tokens": rows}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="https://bt.jacklika.com")
    parser.add_argument("--token", default=os.environ.get("BINANCETRADE_TOKEN", ""))
    parser.add_argument("--cost-bp", type=float, default=10.0)
    args = parser.parse_args()
    us = load_us()
    print("US", us.shape, us.index.min().date(), us.index.max().date())
    train_candidates = []
    for window in (50, 100, 200):
        for target in (0.15, 0.20, 0.25):
            res = backtest_panel(us, "2016-11-28", "2021-12-31", window, target, 1.0, args.cost_bp)
            if res:
                train_candidates.append({"window": window, "target_vol": target, **res})
    train_candidates.sort(key=lambda r: (r["sharpe"] - 0.3 * abs(r["max_dd"])), reverse=True)
    best = train_candidates[0]
    print("selected", best)
    val = backtest_panel(us, "2022-01-01", "2023-12-31", best["window"], best["target_vol"], 1.0, args.cost_bp)
    test = backtest_panel(us, "2024-01-01", "2026-11-25", best["window"], best["target_vol"], 1.0, args.cost_bp)
    token = load_token()
    funding = {}
    for t in token:
        try:
            funding[t] = fetch_funding(args.base, args.token, f"{t}USDT")
        except Exception as exc:  # noqa: BLE001
            print("funding skip", t, str(exc)[:80])
    execution = token_execution(us, token, best["window"], best["target_vol"], 1.0, args.cost_bp, funding)
    passed = bool(
        val and test and execution.get("status") == "ok"
        and val["sharpe"] >= 0.8 and test["sharpe"] >= 0.8
        and test["max_dd"] >= -0.20 and execution.get("avg_sharpe", -9) > 0
    )
    report = {
        "status": "PASS" if passed else "FAIL",
        "selected_train": best,
        "validation_2022_2023": val,
        "test_2024_2026": test,
        "token_execution_2026": execution,
        "cost_bp": args.cost_bp,
        "notes": "US signal selected on train; token execution overlaps only 2026 listings and includes funding.",
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
