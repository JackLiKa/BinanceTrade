"""Pair-trading primitives imported from the referenced strategy.

The article's rules are:
* same-industry, strongly correlated pair;
* hedge ratio beta from log-price OLS;
* z-score of log(A) - beta*log(B);
* enter at |z| > entry, exit at z back to 0, stop at |z| > 4,
  time-stop after max_hold days.
No scipy/statsmodels requirement: beta and z-score are plain OLS.
"""

from __future__ import annotations

import math
from typing import Iterable

import numpy as np
import pandas as pd
from statsmodels.tsa.stattools import coint


def estimate_beta(log_a: Iterable[float], log_b: Iterable[float]) -> float:
    a = np.asarray(list(log_a), dtype=float)
    b = np.asarray(list(log_b), dtype=float)
    if len(a) < 2 or len(b) != len(a):
        return 0.0
    variance = float(np.var(b))
    if variance <= 1e-18:
        return 0.0
    return float(np.cov(a, b, bias=True)[0, 1] / variance)


def spread_stats(a: pd.Series, b: pd.Series, lookback: int = 20) -> tuple[float, pd.Series]:
    log_a, log_b = np.log(a), np.log(b)
    beta = estimate_beta(log_a, log_b)
    spread = log_a - beta * log_b
    mean = spread.rolling(lookback, min_periods=lookback).mean()
    std = spread.rolling(lookback, min_periods=lookback).std()
    z = (spread - mean) / std.replace(0, np.nan)
    return beta, z


def generate_signals(
    z: pd.Series,
    entry_z: float = 2.0,
    exit_z: float = 0.0,
    stop_z: float = 4.0,
    max_hold: int = 30,
) -> pd.Series:
    position = pd.Series(0.0, index=z.index)
    hold = 0
    for i in range(1, len(z)):
        prev = position.iloc[i - 1]
        cur = z.iloc[i]
        hold = hold + 1 if prev != 0 else 0
        if not math.isfinite(float(cur)):
            position.iloc[i] = 0.0
            continue
        if prev == 0:
            position.iloc[i] = -1.0 if cur > entry_z else 1.0 if cur < -entry_z else 0.0
        else:
            close = abs(cur) > stop_z or hold >= max_hold
            if not close and prev > 0:
                close = cur >= exit_z
            if not close and prev < 0:
                close = cur <= -exit_z
            position.iloc[i] = 0.0 if close else prev
    return position


def coint_pvalue(a: pd.Series, b: pd.Series) -> float:
    """Engle-Granger cointegration p-value on log prices."""
    pair = pd.DataFrame({"a": a, "b": b}).dropna()
    if len(pair) < 30:
        return 1.0
    try:
        _, pvalue, _ = coint(np.log(pair["a"].values), np.log(pair["b"].values))
        return float(pvalue)
    except Exception:
        return 1.0


def scan_pairs(
    panel: pd.DataFrame,
    min_corr: float = 0.7,
    coint_p_max: float = 0.05,
) -> list[dict[str, float | str]]:
    """Rank pairs by log-price correlation; the article's first filter."""
    log_p = np.log(panel.replace(0, np.nan))
    out: list[dict[str, float | str]] = []
    codes = list(log_p.columns)
    for i, a in enumerate(codes):
        for b in codes[i + 1 :]:
            pair = log_p[[a, b]].dropna()
            if len(pair) < 20:
                continue
            corr = float(pair[a].corr(pair[b]))
            pvalue = coint_pvalue(pair[a], pair[b]) if corr >= min_corr else 1.0
            out.append({
                "a": a,
                "b": b,
                "corr": round(corr, 4),
                "coint_p": round(pvalue, 6),
                "eligible": corr >= min_corr and pvalue < coint_p_max,
                "days": len(pair),
            })
    return sorted(out, key=lambda row: float(row["corr"]), reverse=True)
