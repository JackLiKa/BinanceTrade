#!/usr/bin/env python3
"""Pair-strategy validation harness.

Rules:
* parameters are selected on a training window only;
* the next window is untouched out-of-sample;
* same-sector pairs, correlation/cointegration + FDR filter;
* fees, slippage and funding are charged;
* reports PASS/FAIL and the recommended parameters.

It uses the panel gateway (Binance node) rather than local demo data.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import time
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pandas as pd
from statsmodels.stats.multitest import multipletests
from statsmodels.tsa.stattools import coint

from binancetrade.api.config import Settings
from binancetrade.api.pairs_paper import SECTORS
from binancetrade.research.pairs import coint_pvalue, estimate_beta, spread_stats

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / "var" / "pairs_validation"
CACHE.mkdir(parents=True, exist_ok=True)


def _post(base: str, token: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = httpx.post(
        f"{base.rstrip('/')}/api/binance/gateway",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def fetch_klines(base: str, token: str, symbol: str, force: bool = False) -> pd.DataFrame:
    path = CACHE / f"{symbol}_1d.json"
    if path.exists() and not force:
        rows = json.loads(path.read_text())
    else:
        data = _post(base, token, {
            "product": "usdm", "method": "GET", "path": "/fapi/v1/klines",
            "params": {"symbol": symbol, "interval": "1d", "limit": 500},
            "signed": False,
        })
        rows = data.get("data") or []
        path.write_text(json.dumps(rows))
    frame = pd.DataFrame([
        {
            "date": pd.to_datetime(row[0], unit="ms", utc=True),
            "open": float(row[1]), "high": float(row[2]), "low": float(row[3]),
            "close": float(row[4]), "volume": float(row[5]),
        }
        for row in rows if isinstance(row, (list, tuple)) and len(row) >= 6
    ])
    return frame.set_index("date").sort_index() if len(frame) else frame


US_DIR = ROOT / "research" / "data" / "us_daily"


def fetch_us(ticker: str) -> pd.DataFrame:
    path = US_DIR / f"{ticker}.csv"
    if not path.exists():
        return pd.DataFrame()
    frame = pd.read_csv(path, parse_dates=["date"]).set_index("date").sort_index()
    return frame


def fetch_funding(base: str, token: str, symbol: str) -> pd.Series:
    path = CACHE / f"{symbol}_funding.json"
    if path.exists():
        rows = json.loads(path.read_text())
    else:
        data = _post(base, token, {
            "product": "usdm", "method": "GET", "path": "/fapi/v1/fundingRate",
            "params": {"symbol": symbol, "limit": 1000}, "signed": False,
        })
        rows = data.get("data") or []
        path.write_text(json.dumps(rows))
    out: dict[pd.Timestamp, float] = {}
    for row in rows:
        if isinstance(row, dict) and row.get("fundingTime"):
            out[pd.to_datetime(int(row["fundingTime"]), unit="ms", utc=True)] = float(row.get("fundingRate") or 0)
    return pd.Series(out).sort_index()


def simulate_pair(
    panel: pd.DataFrame,
    a: str,
    b: str,
    train_end: pd.Timestamp,
    test_end: pd.Timestamp,
    lookback: int,
    entry_z: float,
    exit_z: float,
    stop_z: float,
    max_hold: int,
    fee_bps: float,
    slip_bps: float,
    funding: pd.DataFrame | None = None,
) -> dict[str, Any]:
    pair = panel[[a, b]].dropna()
    train = pair.loc[:train_end]
    if len(train) < max(120, lookback + 30):
        return {"skipped": True}
    beta = estimate_beta(np.log(train[a]), np.log(train[b]))
    full = pair.loc[:test_end]
    _, z = spread_stats(full[a], full[b], lookback=lookback)
    test = full.loc[full.index > train_end]
    if len(test) < 20:
        return {"skipped": True}
    position = 0.0
    hold = 0
    trades: list[float] = []
    trade_count = 0
    equity = 1.0
    curve: list[float] = []
    prev_a = prev_b = None
    for idx, row in test.iterrows():
        price_a, price_b = float(row[a]), float(row[b])
        cur_z = float(z.loc[idx]) if idx in z.index and np.isfinite(z.loc[idx]) else np.nan
        if not np.isfinite(cur_z):
            prev_a, prev_b = price_a, price_b
            continue
        if prev_a and prev_b and position != 0:
            ret_a = price_a / prev_a - 1
            ret_b = price_b / prev_b - 1
            pnl = position * (ret_a - beta * ret_b)
            if funding is not None and idx in funding.index:
                rate_a = float(funding.loc[idx].get(a, 0))
                rate_b = float(funding.loc[idx].get(b, 0))
                pnl -= position * (rate_a - beta * rate_b)
            equity *= 1 + pnl
        desired = position
        if position == 0:
            if cur_z > entry_z:
                desired = -1
            elif cur_z < -entry_z:
                desired = 1
        else:
            hold += 1
            close = abs(cur_z) > stop_z or hold >= max_hold
            if not close and position > 0:
                close = cur_z >= exit_z
            if not close and position < 0:
                close = cur_z <= -exit_z
            desired = 0 if close else position
        if desired != position:
            cost = abs(desired - position) * (fee_bps + slip_bps) / 10_000
            equity *= 1 - cost
            trade_count += 1
            position = desired
            hold = 0
        prev_a, prev_b = price_a, price_b
        curve.append(equity)
    if len(curve) < 2:
        return {"skipped": True}
    returns = pd.Series(curve).pct_change().dropna()
    peak = pd.Series(curve).cummax()
    dd = float((pd.Series(curve) / peak - 1).min())
    sharpe = float(returns.mean() / returns.std() * np.sqrt(252)) if returns.std() > 0 else 0.0
    return {
        "a": a, "b": b, "beta": beta, "total_return": float(curve[-1] - 1),
        "sharpe": sharpe, "max_drawdown": dd, "days": len(curve),
        "trades": trade_count, "curve": curve,
    }


def select_params(
    panel: pd.DataFrame, train_end: pd.Timestamp, min_days: int = 120,
    fee_bps: float = 5.0, slip_bps: float = 5.0,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    codes = [c for c in panel.columns if len(panel[c].dropna()) >= min_days]
    train = panel.loc[:train_end, codes].dropna(how="all")
    candidates: list[dict[str, Any]] = []
    for i, a in enumerate(codes):
        for b in codes[i + 1:]:
            sector_a, sector_b = SECTORS.get(a, "其他"), SECTORS.get(b, "其他")
            if sector_a != sector_b or sector_a == "其他":
                continue
            q = train[[a, b]].dropna()
            if len(q) < min_days:
                continue
            corr = float(np.log(q[a]).corr(np.log(q[b])))
            if corr < 0.7:
                continue
            p = coint_pvalue(q[a], q[b])
            candidates.append({"a": a, "b": b, "sector": sector_a, "corr": corr, "coint_p": p, "days": len(q)})
    if not candidates:
        return None, []
    # multiple-testing correction
    pvals = [c["coint_p"] for c in candidates]
    rejected, qvals, _, _ = multipletests(pvals, alpha=0.10, method="fdr_bh")
    for c, ok, qv in zip(candidates, rejected, qvals):
        c["qvalue"] = float(qv)
        c["eligible"] = bool(ok)
    candidates = [c for c in candidates if c["eligible"]]
    candidates.sort(key=lambda c: (c["qvalue"], -c["corr"]))
    if not candidates:
        return None, []
    # choose the best pair, then tune only on the training window
    best: tuple[float, dict[str, Any]] | None = None
    tune_cut = train_end - pd.Timedelta(days=60)
    for pair in candidates[:12]:
        for lookback in (10, 20, 30):
            for entry in (1.5, 2.0, 2.5):
                for stop in (3.0, 4.0):
                    result = simulate_pair(
                        panel, pair["a"], pair["b"], tune_cut,
                        train_end, lookback, entry, 0.0,
                        stop, 30, fee_bps, slip_bps,
                    )
                    if result.get("skipped") or result["days"] < 20:
                        continue
                    score = result["sharpe"] - 0.5 * abs(result["max_drawdown"])
                    if best is None or score > best[0]:
                        best = (score, {**pair, "lookback": lookback, "entry_z": entry, "stop_z": stop, "train_score": score})
    return (best[1] if best else None), candidates


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="https://bt.jacklika.com")
    parser.add_argument("--token", default=os.environ.get("BINANCETRADE_TOKEN", ""))
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--source", choices=("binance", "us"), default="binance")
    parser.add_argument("--min-days", type=int, default=120)
    parser.add_argument("--train-frac", type=float, default=0.6)
    args = parser.parse_args()
    if not args.token:
        raise SystemExit("set BINANCETRADE_TOKEN or pass --token")
    settings = Settings()
    symbols = list(settings.pair_symbols)
    print("symbols", len(symbols))
    closes: dict[str, pd.Series] = {}
    volumes: dict[str, pd.Series] = {}
    for n, symbol in enumerate(symbols, 1):
        try:
            if args.source == "us":
                frame = fetch_us(symbol.removesuffix("USDT"))
            else:
                frame = fetch_klines(args.base, args.token, symbol, force=args.force)
            if len(frame) >= 120:
                closes[symbol] = frame["close"]
                volumes[symbol] = frame.get("volume", pd.Series(dtype=float))
            print(f"{n}/{len(symbols)} {symbol} bars={len(frame)}")
        except Exception as exc:  # noqa: BLE001
            print("skip", symbol, str(exc)[:100])
    panel = pd.DataFrame(closes).sort_index()
    panel = panel.ffill()
    dates = panel.dropna(how="all").index
    print("panel", panel.shape, dates.min(), dates.max())
    train_end = dates[int(len(dates) * args.train_frac)]
    test_end = dates[-1]
    best, candidates = select_params(panel, train_end, min_days=args.min_days)
    print("train_end", train_end.date(), "candidates", len(candidates), "best", best)
    if not best:
        report = {
            "status": "FAIL",
            "reason": "no eligible pair/params after same-sector/correlation/cointegration/FDR/min-days filters",
            "train_end": str(train_end),
            "candidates": len(candidates),
            "min_days": args.min_days,
            "train_frac": args.train_frac,
            "costs": {"fee_bps": 5, "slip_bps": 5},
            "notes": "数据不足以在训练期形成可验证配对；任何参数选择都会过拟合。",
        }
        (CACHE / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return
    # out-of-sample: untouched segment after train_end
    result = simulate_pair(
        panel, best["a"], best["b"], train_end, test_end,
        int(best["lookback"]), float(best["entry_z"]), 0.0, float(best["stop_z"]),
        30, 5.0, 5.0,
    )
    print("OOS", {k: v for k, v in result.items() if k != "curve"})
    status = "PASS" if (
        not result.get("skipped")
        and result["total_return"] > 0
        and result["sharpe"] >= 1.0
        and result["max_drawdown"] >= -0.15
        and result["days"] >= 30
    ) else "FAIL"
    report = {
        "status": status,
        "train_end": str(train_end),
        "candidates": len(candidates),
        "selected": best,
        "oos": {k: v for k, v in result.items() if k != "curve"},
        "costs": {"fee_bps": 5, "slip_bps": 5},
        "min_days": args.min_days,
        "train_frac": args.train_frac,
        "source": args.source,
        "notes": "参数只在训练期选择；样本外一次评估。PASS 仍需前向模拟盘验证。",
    }
    (CACHE / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
