"""Paper-trading engine for the imported pair-trading strategy.

This is self-contained and separate from the grid paper engine: it runs two
legs on mark prices, uses the article's z-score rules and records simulated
trades/fees.  No real orders are ever sent.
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


SECTORS: dict[str, str] = {
    # semiconductors
    "NVDAUSDT": "半导体", "AMDUSDT": "半导体", "AVGOUSDT": "半导体", "QCOMUSDT": "半导体",
    "TSMUSDT": "半导体", "INTCUSDT": "半导体", "MUUSDT": "半导体", "ARMUSDT": "半导体",
    "ASMLUSDT": "半导体", "MRVLUSDT": "半导体", "AMATUSDT": "半导体", "LRCXUSDT": "半导体",
    "KLACUSDT": "半导体", "TXNUSDT": "半导体", "SMCIUSDT": "半导体", "SNDKUSDT": "半导体",
    "WDCUSDT": "半导体", "STMUSDT": "半导体", "SMHUSDT": "半导体ETF", "SOXXUSDT": "半导体ETF",
    # mega tech / software / internet
    "GOOGLUSDT": "科技互联网", "METAUSDT": "科技互联网", "AAPLUSDT": "科技硬件",
    "MSFTUSDT": "软件云", "AMZNUSDT": "电商云", "NFLXUSDT": "流媒体", "CRMUSDT": "软件云",
    "ADBEUSDT": "软件云", "NOWUSDT": "软件云", "IBMUSDT": "IT服务", "ORCLUSDT": "软件云",
    "CSCOUSDT": "网络设备", "TEAMUSDT": "软件云", "ZMUSDT": "软件云", "DDOGUSDT": "软件云",
    "SNOWUSDT": "软件云", "PANWUSDT": "网络安全", "CRWDUSDT": "网络安全", "NETUSDT": "网络安全",
    "SHOPUSDT": "电商软件", "ACNUSDT": "IT服务", "BABAUSDT": "中概电商", "PDDUSDT": "中概电商",
    "MELIUSDT": "拉美电商", "NUUSDT": "拉美金融", "SONYUSDT": "消费电子娱乐",
    # finance
    "JPMUSDT": "银行", "BACUSDT": "银行", "GSUSDT": "银行", "MSUSDT": "银行",
    "BRKBUSDT": "综合金融", "VUSDT": "支付", "PYPLUSDT": "支付", "SOFIUSDT": "金融科技",
    "HOODUSDT": "券商", "IBKRUSDT": "券商", "COINUSDT": "加密金融", "MSTRUSDT": "加密金融",
    # energy / materials / commodities
    "XOMUSDT": "能源", "CVXUSDT": "能源", "OXYUSDT": "能源", "EQTUSDT": "天然气",
    "XLEUSDT": "能源ETF", "URNMUSDT": "铀矿ETF", "CCJUSDT": "铀矿", "GDXUSDT": "黄金ETF",
    # healthcare
    "AMGNUSDT": "生物医药", "JNJUSDT": "医疗健康", "PFEUSDT": "制药", "MRKUSDT": "制药",
    "ABBVUSDT": "制药", "LLYUSDT": "制药", "UNHUSDT": "医疗保险", "MDTUSDT": "医疗器械",
    "MRNAUSDT": "生物医药", "VKTXUSDT": "生物医药", "HIMSUSDT": "医疗平台", "TEMUSDT": "医疗数据",
    "XBIUSDT": "生物科技ETF",
    # consumer / retail / autos / media
    "WMTUSDT": "零售", "COSTUSDT": "零售", "HDUSDT": "家装零售", "NKEUSDT": "消费品牌",
    "MCDUSDT": "餐饮", "KOUSDT": "饮料", "DISUSDT": "影视娱乐", "EBAYUSDT": "电商",
    "RIVNUSDT": "电动车", "TSLAUSDT": "电动车", "GMEUSDT": "游戏零售",
    # industrial / ETFs / other
    "CATUSDT": "工业", "GEVUSDT": "电力设备", "ETNUSDT": "电力设备", "VRTUSDT": "数据中心",
    "SPYUSDT": "宽基ETF", "QQQUSDT": "科技ETF", "IWMUSDT": "小盘ETF", "IGVUSDT": "软件ETF",
    "IBITUSDT": "比特币ETF", "SKHYUSDT": "存储", "SPCXUSDT": "航天科技",
}


@dataclass(slots=True)
class PairPaperConfig:
    symbol_a: str = "GOOGLUSDT"
    symbol_b: str = "SPCXUSDT"
    capital: float = 1000.0
    interval: str = "1d"
    lookback: int = 20
    entry_z: float = 2.0
    exit_z: float = 0.0
    stop_z: float = 4.0
    max_hold: int = 30
    min_corr: float = 0.7
    coint_p_max: float = 0.05
    allow_weak_pair: bool = False
    fee_bps: float = 2.0
    poll_seconds: float = 5.0


@dataclass
class PairState:
    status: str = "stopped"
    symbol_a: str = ""
    symbol_b: str = ""
    beta: float = 0.0
    corr: float = 0.0
    coint_p: float = 1.0
    z: float = 0.0
    position: int = 0
    equity: float = 0.0
    capital: float = 0.0
    trades: list[dict[str, Any]] = field(default_factory=list)
    points: list[dict[str, Any]] = field(default_factory=list)
    last_error: str | None = None
    started_at: str | None = None
    last_tick_at: str | None = None
    prices_a: float = 0.0
    prices_b: float = 0.0


class PairPaper:
    def __init__(self, node: BinanceNodeClient, symbols: list[str]) -> None:
        self.node = node
        self.symbols = [s.replace("_", "").upper() for s in symbols]
        self.config = PairPaperConfig()
        self.state = PairState()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._closes: pd.DataFrame | None = None
        self._prev_marks: tuple[float, float] | None = None
        self._hold = 0
        self._hold_days = 0
        self._daily_date = None
        self._last_trade_side = 0
        self._scan_cache: dict[str, Any] | None = None
        self._scan_cache_at = 0.0

    # -- data ------------------------------------------------------------
    def _candles(self, symbol: str, interval: str | None = None) -> pd.Series:
        payload = self.node.candles(
            symbol.replace("_", ""), interval=interval or self.config.interval, limit=500
        )
        rows = payload.get("candles") or []
        if rows and isinstance(rows[0], dict):
            ts = [int(r.get("t") or r.get("time") or 0) for r in rows]
            close = [float(r.get("c") or r.get("close") or 0) for r in rows]
        else:
            ts = [int(r[0]) for r in rows if isinstance(r, (list, tuple)) and len(r) >= 5]
            close = [float(r[4]) for r in rows if isinstance(r, (list, tuple)) and len(r) >= 5]
        return pd.Series(close, index=pd.to_datetime(ts, unit="s", utc=True)).sort_index()

    def _load(self) -> pd.DataFrame:
        a = self._candles(self.config.symbol_a)
        b = self._candles(self.config.symbol_b)
        panel = pd.DataFrame({"a": a, "b": b}).dropna()
        if len(panel) < max(30, self.config.lookback + 5):
            raise ValueError("K线不足，无法计算配对 z-score")
        return panel

    # -- scan/control ----------------------------------------------------
    def scan(self, interval: str = "1d") -> dict[str, Any]:
        if self._scan_cache is not None and time.time() - self._scan_cache_at < 300:
            return self._scan_cache
        panels: dict[str, pd.Series] = {}
        skipped: list[str] = []
        for symbol in self.symbols:
            try:
                panels[symbol] = self._candles(symbol, interval=interval)
            except BinanceNodeError:
                skipped.append(symbol)
        if len(panels) < 2:
            return {"ok": False, "error": "没有足够的股票代币日线", "pairs": [], "skipped": skipped}
        panel = pd.DataFrame(panels).dropna(how="all")
        pairs = scan_pairs(
            panel, min_corr=self.config.min_corr, coint_p_max=self.config.coint_p_max
        )
        for row in pairs:
            sector_a = SECTORS.get(str(row["a"]), "其他")
            sector_b = SECTORS.get(str(row["b"]), "其他")
            row["sector_a"] = sector_a
            row["sector_b"] = sector_b
            row["same_sector"] = sector_a == sector_b
        result = {
            "ok": True,
            "pairs": pairs,
            "min_corr": self.config.min_corr,
            "coint_p_max": self.config.coint_p_max,
            "bars": len(panel),
            "interval": interval,
            "skipped": skipped,
        }
        self._scan_cache = result
        self._scan_cache_at = time.time()
        return result

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            s = self.state
            return {
                "status": s.status,
                "symbol_a": s.symbol_a,
                "symbol_b": s.symbol_b,
                "beta": round(s.beta, 6),
                "corr": round(s.corr, 4),
                "coint_p": round(s.coint_p, 6),
                "z": round(s.z, 4),
                "position": s.position,
                "equity": round(s.equity, 4),
                "capital": s.capital,
                "return_pct": round((s.equity / s.capital - 1) * 100, 4) if s.capital else 0,
                "prices_a": s.prices_a,
                "prices_b": s.prices_b,
                "trades": list(s.trades[-100:]),
                "points": list(s.points[-500:]),
                "last_error": s.last_error,
                "started_at": s.started_at,
                "last_tick_at": s.last_tick_at,
                "config": {k: getattr(self.config, k) for k in self.config.__slots__},
            }

    def start(self, config: PairPaperConfig | None = None) -> dict[str, Any]:
        with self._lock:
            if self.state.status == "running":
                raise ValueError("配对模拟盘已在运行")
            if config is not None:
                self.config = config
            panel = self._load()
            self._closes = panel
            beta, z = spread_stats(panel["a"], panel["b"], lookback=self.config.lookback)
            corr = float(np.log(panel["a"]).corr(np.log(panel["b"])))
            coint_p = coint_pvalue(panel["a"], panel["b"])
            current_z = float(z.iloc[-1]) if len(z) and np.isfinite(z.iloc[-1]) else 0.0
            if corr < self.config.min_corr and not self.config.allow_weak_pair:
                raise ValueError(
                    f"相关性 {corr:.3f} < {self.config.min_corr:.2f}；"
                    "文章要求同行业强相关。若仅研究可开启 allow_weak_pair。"
                )
            if coint_p >= self.config.coint_p_max and not self.config.allow_weak_pair:
                raise ValueError(
                    f"协整 p={coint_p:.4f} >= {self.config.coint_p_max:.2f}；"
                    "日线价差没有通过协整检验。若仅研究可开启 allow_weak_pair。"
                )
            self.state = PairState(
                status="running",
                symbol_a=self.config.symbol_a,
                symbol_b=self.config.symbol_b,
                beta=beta,
                corr=corr,
                coint_p=coint_p,
                z=current_z,
                equity=self.config.capital,
                capital=self.config.capital,
                started_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                prices_a=float(panel["a"].iloc[-1]),
                prices_b=float(panel["b"].iloc[-1]),
            )
            self._prev_marks = (self.state.prices_a, self.state.prices_b)
            self._hold = 0
            self._hold_days = 0
            self._daily_date = panel.index[-1].date()
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="pairs-paper", daemon=True)
            self._thread.start()
            return self.snapshot()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop.set()
            self.state.status = "stopped"
            self.state.position = 0
            return self.snapshot()

    # -- loop ------------------------------------------------------------
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self.state.last_error = str(exc)[:300]
            if self._stop.wait(self.config.poll_seconds):
                return

    def _tick(self) -> None:
        with self._lock:
            if self.state.status != "running":
                return
            config = self.config
        # use public snapshot endpoint for both legs
        marks: list[float] = []
        for symbol in (self.state.symbol_a, self.state.symbol_b):
            payload = self.node.snapshot(symbol)
            marks.append(float(payload.get("mark_price") or 0))
        if not all(marks):
            raise RuntimeError("无法获取两边标记价")
        price_a, price_b = marks
        with self._lock:
            prev = self._prev_marks
            s = self.state
            if self._closes is None:
                return
            if config.interval.endswith("d"):
                # Daily mode: only refresh the panel when UTC date changes.
                today = pd.Timestamp.utcnow().date()
                if self._daily_date != today:
                    fresh = self._load()
                    self._closes = fresh
                    self._daily_date = today
                    self._hold_days += 1
            else:
                last_ts = self._closes.index[-1] + pd.Timedelta(minutes=1)
                self._closes.loc[last_ts] = {"a": price_a, "b": price_b}
                if len(self._closes) > 500:
                    self._closes = self._closes.iloc[-500:]
            beta, z = spread_stats(self._closes["a"], self._closes["b"], lookback=config.lookback)
            current_z = float(z.iloc[-1]) if len(z) and np.isfinite(z.iloc[-1]) else s.z
            s.beta, s.z, s.prices_a, s.prices_b = beta, current_z, price_a, price_b
            s.last_tick_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            desired = s.position
            if s.position == 0:
                if current_z > config.entry_z:
                    desired = -1
                elif current_z < -config.entry_z:
                    desired = 1
            else:
                self._hold += 1 if not config.interval.endswith("d") else 0
                held = self._hold_days if config.interval.endswith("d") else self._hold
                close = abs(current_z) > config.stop_z or held >= config.max_hold
                if not close and s.position > 0:
                    close = current_z >= config.exit_z
                if not close and s.position < 0:
                    close = current_z <= -config.exit_z
                desired = 0 if close else s.position
            # mark-to-market on price change
            if prev and s.position != 0:
                ret_a = price_a / prev[0] - 1
                ret_b = price_b / prev[1] - 1
                s.equity *= 1 + s.position * (ret_a - beta * ret_b)
            self._prev_marks = (price_a, price_b)
            if desired != s.position:
                if desired == 0:
                    self._hold = 0
                else:
                    self._hold = 0
                fee = abs(desired - s.position) * config.fee_bps / 10000 * s.equity
                s.equity -= fee
                s.position = desired
                s.trades.append({
                    "ts": s.last_tick_at,
                    "position": desired,
                    "z": round(current_z, 4),
                    "price_a": price_a,
                    "price_b": price_b,
                    "fee": round(fee, 6),
                    "equity": round(s.equity, 4),
                })
            s.points.append({"t": int(time.time()), "v": round(s.equity, 4)})
