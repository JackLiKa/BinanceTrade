#!/usr/bin/env python3
"""Cache long US daily history from Nasdaq for tokenized-stock validation."""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import httpx
import pandas as pd

from binancetrade.api.config import Settings
from binancetrade.api.pairs_paper import SECTORS

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "research" / "data" / "us_daily"
OUT.mkdir(parents=True, exist_ok=True)
BASE = "https://api.nasdaq.com/api/quote"
UA = {"User-Agent": "Mozilla/5.0"}


def fetch(ticker: str, fromdate: str = "2015-01-01", todate: str = "2026-11-30") -> pd.DataFrame:
    for assetclass in ("stocks", "etf"):
        response = httpx.get(
            f"{BASE}/{ticker}/historical",
            params={"assetclass": assetclass, "fromdate": fromdate, "todate": todate, "limit": 5000},
            headers=UA, timeout=30,
        )
        if response.status_code != 200:
            continue
        rows = ((response.json().get("data") or {}).get("tradesTable") or {}).get("rows") or []
        if not rows:
            continue
        data = []
        for row in rows:
            try:
                data.append({
                    "date": pd.Timestamp(row["date"]),
                    "close": float(str(row["close"]).replace("$", "").replace(",", "")),
                    "volume": float(str(row["volume"]).replace(",", "")) if row.get("volume") else 0.0,
                })
            except Exception:
                continue
        frame = pd.DataFrame(data).drop_duplicates("date").sort_values("date")
        if len(frame) >= 200:
            return frame.set_index("date")
    return pd.DataFrame()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sleep", type=float, default=0.4)
    args = parser.parse_args()
    symbols = [s for s in Settings().pair_symbols if SECTORS.get(s) not in (None, "其他")]
    for n, symbol in enumerate(symbols, 1):
        ticker = symbol.removesuffix("USDT")
        path = OUT / f"{ticker}.csv"
        if path.exists():
            print(f"{n}/{len(symbols)} {ticker} cached")
            continue
        frame = fetch(ticker)
        if frame.empty:
            print(f"{n}/{len(symbols)} {ticker} NO DATA")
        else:
            frame.to_csv(path)
            print(f"{n}/{len(symbols)} {ticker} {len(frame)} rows {frame.index.min().date()}..{frame.index.max().date()}")
        time.sleep(args.sleep)


if __name__ == "__main__":
    main()
