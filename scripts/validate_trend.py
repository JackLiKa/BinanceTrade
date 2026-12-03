#!/usr/bin/env python3
"""US stock-token trend + volatility-target validation.

US daily data is used for the long-history signal test; token execution is a
separate (shorter) problem.  Parameters are selected on the training window
only.  Costs are charged on turnover.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from binancetrade.api.pairs_paper import SECTORS

ROOT = Path(__file__).resolve().parent.parent
US = ROOT / "research" / "data" / "us_daily"
OUT = ROOT / "var" / "trend_validation"
OUT.mkdir(parents=True, exist_ok=True)


def load_panel() -> pd.DataFrame:
    data: dict[str, pd.Series] = {}
    for path in US.glob("*.csv"):
        frame = pd.read_csv(path, parse_dates=["date"]).set_index("date").sort_index()
        if len(frame) >= 2000:
            data[path.stem] = frame["close"]
    return pd.DataFrame(data).sort_index().ffill()


def metrics(pnl: pd.Series, equity: pd.Series) -> dict[str, float]:
    ann = equity.iloc[-1] ** (252 / max(len(pnl), 1)) - 1
    sharpe = pnl.mean() / pnl.std() * np.sqrt(252) if pnl.std() > 0 else 0.0
    dd = float((equity / equity.cummax() - 1).min())
    return {
        "total_return": round(float(equity.iloc[-1] - 1), 4),
        "annual_return": round(float(ann), 4),
        "sharpe": round(float(sharpe), 3),
        "max_drawdown": round(dd, 4),
        "days": len(pnl),
    }


def backtest(
    panel: pd.DataFrame,
    start: str,
    end: str,
    window: int,
    target_vol: float,
    max_gross: float,
    cost_bp: float,
    regime_filter: bool,
) -> dict[str, Any] | None:
    q = panel.loc[start:end]
    if len(q) < 300:
        return None
    returns = q.pct_change()
    high = q.rolling(window).max().shift(1)
    low = q.rolling(window).min().shift(1)
    raw = pd.DataFrame(
        np.where(q > high, 1.0, np.where(q < low, -1.0, np.nan)),
        index=q.index, columns=q.columns,
    )
    signal = raw.ffill().fillna(0.0)
    vol = returns.rolling(20).std() * np.sqrt(252)
    weight = (target_vol / vol).clip(upper=1.0)
    raw_pos = signal.shift(1).fillna(0.0) * weight
    gross = raw_pos.abs().sum(axis=1).replace(0, np.nan)
    pos = raw_pos.div(gross, axis=0).fillna(0.0) * max_gross
    if regime_filter:
        # SPY above its 200-day MA is the macro risk-on filter
        spy = panel["SPY"].loc[q.index]
        on = (spy > spy.rolling(200).mean()).shift(1).fillna(False)
        pos = pos.mul(on.astype(float), axis=0)
    pnl = (pos.shift(1).fillna(0.0) * returns).sum(axis=1)
    turnover = (pos - pos.shift(1).fillna(0.0)).abs().sum(axis=1)
    pnl = pnl - turnover * cost_bp / 10_000
    equity = (1 + pnl).cumprod()
    return {**metrics(pnl, equity), "turnover": round(float(turnover.sum()), 1), "gross": round(float(pos.abs().sum(axis=1).mean()), 3)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--train-end", default="2021-12-31")
    parser.add_argument("--test-end", default="2026-11-25")
    parser.add_argument("--cost-bp", type=float, default=10.0)
    args = parser.parse_args()
    panel = load_panel()
    if "SPY" not in panel:
        raise SystemExit("SPY missing from US data")
    dates = panel.dropna(how="all").index
    print("panel", panel.shape, dates.min().date(), dates.max().date())
    train_start = str(dates.min().date())
    train_end = pd.Timestamp(args.train_end)
    candidates = []
    for window in (50, 100, 200):
        for target_vol in (0.10, 0.15, 0.20):
            for max_gross in (0.5, 1.0):
                for regime in (False, True):
                    res = backtest(panel, train_start, str(train_end.date()), window, target_vol, max_gross, args.cost_bp, regime)
                    if res:
                        candidates.append({"window": window, "target_vol": target_vol, "max_gross": max_gross, "regime": regime, **res})
    if not candidates:
        raise SystemExit("no training result")
    candidates.sort(key=lambda r: (r["sharpe"] - 0.3 * abs(r["max_drawdown"])), reverse=True)
    best = candidates[0]
    print("best train", best)
    val = backtest(panel, "2022-01-01", "2023-12-31", best["window"], best["target_vol"], best["max_gross"], args.cost_bp, best["regime"])
    test = backtest(panel, "2024-01-01", args.test_end, best["window"], best["target_vol"], best["max_gross"], args.cost_bp, best["regime"])
    print("validation", val)
    print("test", test)
    passed = bool(
        val and test
        and val["sharpe"] > 0
        and test["sharpe"] >= 0.8
        and test["max_drawdown"] >= -0.20
        and test["total_return"] > 0
    )
    report = {
        "status": "PASS" if passed else "FAIL",
        "train_end": str(train_end.date()),
        "cost_bp": args.cost_bp,
        "selected": best,
        "validation_2022_2023": val,
        "test_2024_2026": test,
        "notes": "US daily signal test; token execution/funding still needs forward paper validation.",
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
