"""Multi-pair paper portfolio.

Selects same-sector, correlated, cointegrated daily pairs; allocates equal
capital to each pair; tracks portfolio equity, weighted z and drawdown.
Paper only -- no exchange orders.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from ..research.pairs import coint_pvalue, estimate_beta, scan_pairs, spread_stats
from .binance_node import BinanceNodeClient, BinanceNodeError
from .pairs_paper import SECTORS


@dataclass(slots=True)
class PortfolioConfig:
    capital: float = 1000.0
    max_pairs: int = 6
    per_sector: int = 2
    min_days: int = 100
    min_corr: float = 0.7
    coint_p_max: float = 0.05
    lookback: int = 20
    entry_z: float = 2.0
    exit_z: float = 0.0
    stop_z: float = 4.0
    max_hold_days: int = 30
    fee_bps: float = 2.0
    poll_seconds: float = 10.0


@dataclass
class PairLeg:
    a: str
    b: str
    sector: str
    beta: float = 0.0
    z: float = 0.0
    coint_p: float = 1.0
    corr: float = 0.0
    capital: float = 0.0
    equity: float = 0.0
    position: int = 0
    hold_days: int = 0
    prev_a: float = 0.0
    prev_b: float = 0.0
    last_price_a: float = 0.0
    last_price_b: float = 0.0
    trades: list[dict[str, Any]] = field(default_factory=list)


class PairsPortfolio:
    def __init__(self, node: BinanceNodeClient, symbols: list[str]) -> None:
        self.node = node
        self.symbols = [s.upper() for s in symbols]
        self.config = PortfolioConfig()
        self.status = "stopped"
        self.pairs: list[PairLeg] = []
        self.equity = 0.0
        self.capital = 0.0
        self.points: list[dict[str, Any]] = []
        self.peak = 0.0
        self.max_dd = 0.0
        self.last_error: str | None = None
        self.last_tick_at: str | None = None
        self.started_at: str | None = None
        self._daily_date: Any = None
        self._panel: pd.DataFrame | None = None
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._scan_cache: list[dict[str, Any]] | None = None
        self._scan_cache_at = 0.0
        self._scan_key: tuple[Any, ...] | None = None
        self._panel_cache: pd.DataFrame | None = None

    # -- data ------------------------------------------------------------
    def _candles(self, symbol: str) -> pd.Series:
        payload = self.node.candles(symbol, interval="1d", limit=500)
        rows = payload.get("candles") or []
        ts, close = [], []
        for row in rows:
            if isinstance(row, dict):
                ts.append(int(row.get("t") or 0))
                close.append(float(row.get("c") or 0))
            elif isinstance(row, (list, tuple)) and len(row) >= 5:
                ts.append(int(row[0]))
                close.append(float(row[4]))
        return pd.Series(close, index=pd.to_datetime(ts, unit="s", utc=True)).sort_index()

    def _load_panel(self, symbols: list[str] | None = None) -> pd.DataFrame:
        data: dict[str, pd.Series] = {}
        for symbol in symbols or self.symbols:
            try:
                series = self._candles(symbol)
                if len(series) >= 30:
                    data[symbol] = series
            except BinanceNodeError:
                continue
        if len(data) < 2:
            raise ValueError("没有足够的日线数据")
        return pd.DataFrame(data).sort_index()

    # -- selection -------------------------------------------------------
    def scan(self, config: PortfolioConfig | None = None) -> list[dict[str, Any]]:
        cfg = config or self.config
        key = (cfg.max_pairs, cfg.per_sector, cfg.min_days, cfg.min_corr, cfg.coint_p_max, cfg.capital)
        if self._scan_cache is not None and key == self._scan_key and time.time() - self._scan_cache_at < 600:
            return [dict(row) for row in self._scan_cache]
        panel = self._load_panel()
        self._panel_cache = panel
        rows = scan_pairs(panel, min_corr=cfg.min_corr, coint_p_max=cfg.coint_p_max)
        selected: list[dict[str, Any]] = []
        used_sector: dict[str, int] = {}
        used_symbols: set[str] = set()
        for row in sorted(rows, key=lambda r: (float(r.get("coint_p", 1)), -float(r.get("corr", 0)))):
            if not row.get("eligible") or int(row.get("days") or 0) < cfg.min_days:
                continue
            sector_a = SECTORS.get(str(row["a"]), "其他")
            sector_b = SECTORS.get(str(row["b"]), "其他")
            if sector_a != sector_b:
                continue
            if used_sector.get(sector_a, 0) >= cfg.per_sector:
                continue
            if str(row["a"]) in used_symbols or str(row["b"]) in used_symbols:
                continue
            used_sector[sector_a] = used_sector.get(sector_a, 0) + 1
            used_symbols.add(str(row["a"]))
            used_symbols.add(str(row["b"]))
            selected.append({
                **row,
                "sector": sector_a,
                "same_sector": True,
                "capital": round(cfg.capital / max(1, min(cfg.max_pairs, len(rows))), 4),
            })
            if len(selected) >= cfg.max_pairs:
                break
        # allocation must be recomputed after the actual selection
        for row in selected:
            row["capital"] = round(cfg.capital / len(selected), 4)
        self._scan_cache = [dict(row) for row in selected]
        self._scan_cache_at = time.time()
        self._scan_key = key
        return selected

    def prepare(self, config: PortfolioConfig) -> dict[str, Any]:
        selected = self.scan(config)
        if not selected:
            raise ValueError("没有通过板块/相关性/协整/天数过滤的配对")
        return {"selected": selected, "pairs": len(selected)}

    # -- lifecycle -------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": self.status,
                "capital": round(self.capital, 4),
                "equity": round(self.equity, 4),
                "return_pct": round((self.equity / self.capital - 1) * 100, 4) if self.capital else 0,
                "max_drawdown_pct": round(self.max_dd * 100, 4),
                "portfolio_z": round(self._portfolio_z(), 4),
                "pairs": [
                    {
                        "a": leg.a, "b": leg.b, "sector": leg.sector,
                        "beta": round(leg.beta, 6), "corr": round(leg.corr, 4),
                        "coint_p": round(leg.coint_p, 6), "z": round(leg.z, 4),
                        "capital": round(leg.capital, 4), "equity": round(leg.equity, 4),
                        "position": leg.position, "hold_days": leg.hold_days,
                        "trades": leg.trades[-30:],
                    }
                    for leg in self.pairs
                ],
                "points": self.points[-500:],
                "last_error": self.last_error,
                "started_at": self.started_at,
                "last_tick_at": self.last_tick_at,
                "config": {k: getattr(self.config, k) for k in self.config.__slots__},
            }

    def _portfolio_z(self) -> float:
        total = sum(leg.capital for leg in self.pairs) or 1.0
        return sum(leg.z * leg.capital for leg in self.pairs) / total

    def start(self, config: PortfolioConfig | None = None) -> dict[str, Any]:
        with self._lock:
            if self.status == "running":
                raise ValueError("多配对组合已在运行")
            if config is not None:
                self.config = config
            selected = self.scan(self.config)
            if not selected:
                raise ValueError("没有通过板块/相关性/协整/天数过滤的配对")
            if len(selected) > self.config.max_pairs:
                selected = selected[: self.config.max_pairs]
            allocation = self.config.capital / len(selected)
            panel = self._panel_cache if self._panel_cache is not None else self._load_panel()
            self._panel = panel
            self.pairs = []
            for row in selected:
                a, b = str(row["a"]), str(row["b"])
                pair = panel[[a, b]].dropna()
                beta, z = spread_stats(pair[a], pair[b], lookback=self.config.lookback)
                last_z = float(z.iloc[-1]) if len(z) and np.isfinite(z.iloc[-1]) else 0.0
                leg = PairLeg(
                    a=a, b=b, sector=str(row.get("sector") or "其他"),
                    beta=beta, z=last_z,
                    coint_p=float(row.get("coint_p") or 1.0),
                    corr=float(row.get("corr") or 0.0),
                    capital=allocation, equity=allocation,
                    last_price_a=float(pair[a].iloc[-1]),
                    last_price_b=float(pair[b].iloc[-1]),
                    prev_a=float(pair[a].iloc[-1]),
                    prev_b=float(pair[b].iloc[-1]),
                )
                self.pairs.append(leg)
            self.capital = self.config.capital
            self.equity = self.capital
            self.peak = self.capital
            self.max_dd = 0.0
            self.points = []
            self.status = "running"
            self.last_error = None
            self.started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            self._daily_date = panel.index[-1].date()
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="pairs-portfolio", daemon=True)
            self._thread.start()
            return self.snapshot()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop.set()
            self.status = "stopped"
            return self.snapshot()

    # -- loop ------------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self.last_error = str(exc)[:300]
            if self._stop.wait(self.config.poll_seconds):
                return

    def _marks(self) -> dict[str, float]:
        marks: dict[str, float] = {}
        for symbol in sorted({leg.a for leg in self.pairs} | {leg.b for leg in self.pairs}):
            try:
                payload = self.node.snapshot(symbol)
                marks[symbol] = float(payload.get("mark_price") or 0)
            except BinanceNodeError:
                continue
        return marks

    def _tick(self) -> None:
        with self._lock:
            if self.status != "running":
                return
            marks = self._marks()
            if not marks:
                return
            today = pd.Timestamp.utcnow().date()
            new_day = self._daily_date != today
            if new_day:
                refreshed = self._load_panel(sorted({leg.a for leg in self.pairs} | {leg.b for leg in self.pairs}))
                for leg in self.pairs:
                    if leg.a in refreshed and leg.b in refreshed:
                        pair = refreshed[[leg.a, leg.b]].dropna()
                        beta, z = spread_stats(pair[leg.a], pair[leg.b], lookback=self.config.lookback)
                        leg.beta = beta
                        leg.z = float(z.iloc[-1]) if len(z) and np.isfinite(z.iloc[-1]) else leg.z
                        leg.prev_a = leg.last_price_a = float(pair[leg.a].iloc[-1])
                        leg.prev_b = leg.last_price_b = float(pair[leg.b].iloc[-1])
                self._daily_date = today
            for leg in self.pairs:
                price_a, price_b = marks.get(leg.a), marks.get(leg.b)
                if not price_a or not price_b:
                    continue
                if leg.position != 0 and leg.prev_a and leg.prev_b:
                    ret_a = price_a / leg.prev_a - 1
                    ret_b = price_b / leg.prev_b - 1
                    leg.equity *= 1 + leg.position * (ret_a - leg.beta * ret_b)
                leg.prev_a, leg.prev_b = price_a, price_b
                leg.last_price_a, leg.last_price_b = price_a, price_b
                if new_day:
                    leg.hold_days += 1
                    desired = leg.position
                    if leg.position == 0:
                        if leg.z > self.config.entry_z:
                            desired = -1
                        elif leg.z < -self.config.entry_z:
                            desired = 1
                    else:
                        close = abs(leg.z) > self.config.stop_z or leg.hold_days >= self.config.max_hold_days
                        if not close and leg.position > 0:
                            close = leg.z >= self.config.exit_z
                        if not close and leg.position < 0:
                            close = leg.z <= -self.config.exit_z
                        desired = 0 if close else leg.position
                    if desired != leg.position:
                        fee = abs(desired - leg.position) * self.config.fee_bps / 10000 * leg.equity
                        leg.equity -= fee
                        leg.position = desired
                        leg.hold_days = 0
                        leg.trades.append({
                            "ts": self.last_tick_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            "position": desired, "z": round(leg.z, 4),
                            "a": round(price_a, 4), "b": round(price_b, 4),
                            "fee": round(fee, 5), "equity": round(leg.equity, 4),
                        })
            self.equity = sum(leg.equity for leg in self.pairs)
            self.peak = max(self.peak, self.equity)
            self.max_dd = max(self.max_dd, 1 - self.equity / self.peak if self.peak else 0.0)
            self.points.append({"t": int(time.time()), "v": round(self.equity, 4)})
            self.last_tick_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
