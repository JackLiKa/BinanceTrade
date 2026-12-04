"""US-stock-token sector-rotation short-term trading module.

All market/account numbers come from Binance USDⓈ-M and qt.gtimg.cn.  Every
write goes through the node gateway and is persisted with its raw JSON.
Paper/demo values are never used.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

import httpx

from .binance_node import BinanceNodeClient, BinanceNodeError
from .pnl import PnlMixin
from .trading_extra import EXCLUDED_SYMBOLS, ExtraMixin, session_mode
from .trading_sync import SyncMixin

SECTOR_DEFAULT: dict[str, tuple[list[str], int]] = {
    "算力租赁": (["CRWVUSDT"], -1),
    "半导体": (["NVDAUSDT", "TSMUSDT", "AMDUSDT", "MUUSDT", "MRVLUSDT", "ALABUSDT"], 0),
    "电力设备": (["ETNUSDT", "VRTUSDT", "GEVUSDT"], 1),
    "软件云": (["ORCLUSDT", "PLTRUSDT"], 0),
    "加密相关": (["COINUSDT", "MSTRUSDT", "HOODUSDT"], 0),
    "叙事太空": (["SPCXUSDT"], 0),
    "硬件": (["DELLUSDT"], 0),
}
BIAS_DEFAULT = {
    "CRWVUSDT": -1,
    "ETNUSDT": 1, "VRTUSDT": 1, "GEVUSDT": 1,
}
LEVERAGE = 10
POSITION_MULT = 5
MAX_POSITIONS = 3
MIN_QTY = 0.01
MIN_NOTIONAL = 5.0
BASIS_THRESHOLD = 2.0          # 核心标的门槛
SATELLITE_THRESHOLD = 2.5      # 卫星标的门槛
CORE_SYMBOLS = {
    "NVDAUSDT", "MUUSDT", "AMDUSDT", "TSMUSDT", "ETNUSDT", "VRTUSDT",
}
MAX_SATELLITE_POSITIONS = 2
SECTOR_GAP_MIN = 1.2        # 板块内相对偏离门槛（百分点）
SECTOR_GAP_MOMENTUM_MIN = 2.0   # 动量腿要求的基差差
SECTOR_GAP_REL_MIN = 3.0        # 动量腿要求的 20 日相对强度
# 只有「同质可比」的标的之间，价差才可能是错价；不同质的折价是结构性折价
# 时段差异：盘中价差靠套利压得很紧，盘外（暗盘）报价更松、噪声更大
MAX_SPREAD_PCT = 0.15      # 买卖价差超过 0.15% 直接不做（点差成本吃掉边际）
SESSION_EXTRA_THRESHOLD = {"rth": 0.0, "pre": 0.6, "post": 0.6, "closed": 1.0}
RV_PAIRS = [
    ("MUUSDT", "WDCUSDT"), ("MUUSDT", "SNDKUSDT"),
    ("NVDAUSDT", "AMDUSDT"), ("AMDUSDT", "TSMUSDT"),
    ("ETNUSDT", "VRTUSDT"), ("GEVUSDT", "VRTUSDT"),
    ("COINUSDT", "HOODUSDT"), ("ORCLUSDT", "PLTRUSDT"),
]
STRUCTURAL_LAG_PCT = 8.0    # 20 日相对落后超过这个幅度，视为结构性落后，不做补涨
SECTOR_GAP_ABS_MIN = 1.5    # 同时要求绝对基差至少这么大
EVENT_REVERSAL_MOVE = 1.2   # 5 分钟异动幅度（%）：超过即视为过度反应，可做反转
EVENT_MOMENTUM_MAX_MOVE = 0.8   # 顺势腿要求「还没跑完」：5 分钟移动小于这个值才进
EVENT_OVERREACT_MOVE = 2.0      # 反转腿要求「已经砸过头」：5 分钟移动超过这个值
MIN_BASIS_FUNDING_RATIO = 3.0   # 基差至少是单期(8h)资金费的 3 倍
MIN_BOOK_NOTIONAL = 5000.0      # 一档买卖合计名义低于 5000 U 视为太薄
MAX_BOOK_IMBALANCE = 0.85       # 买卖盘不平衡超过 0.85 视为单边挂单陷阱
EVENT_REVERSAL_TP = 1.5
EVENT_REVERSAL_SL = 1.0
EVENT_WINDOW_MIN = 45       # 只认最近 45 分钟内的新闻
VOLUME_MIN = 100_000_000.0
# —— 极端行情模式：BTC 24h 波动超过该阈值时，暂停加密代理标的开新仓 ——
EXTREME_BTC_PCT = 8.0
CRYPTO_PROXY = {"COINUSDT", "MSTRUSDT", "HOODUSDT", "CRCLUSDT"}
# —— 高基差例外：基差足够极端时允许薄盘半仓介入 ——
HIGH_BASIS_PCT = 4.0
# 薄盘分级：卫星/能源类永续普遍不足 1 亿，单独开一档半仓权限
THIN_VOLUME_MIN = 15_000_000.0
THIN_SPREAD_MAX = 0.10
THIN_SYMBOLS = {"RKLBUSDT"}
HIGH_BASIS_MIN_VOLUME = 50_000_000.0
TP_PCT = 2.0
SHORT_CONFIRM_REQUIRED = True    # 空头必须获得确认，否则不开
# --- 换仓（机会成本）参数 -------------------------------------------------
ROTATE_EDGE_GAP = 1.0        # 候选基差强度需比最弱持仓高出的百分点
ROTATE_WEAK_RATIO = 1.0      # 弱仓「距止盈空间 ÷ 距止损空间」低于此值视为没性价比
ROTATE_MAX_PROFIT_U = 0.5    # 弱仓浮盈超过此值不平（不砍利润）
ROTATE_MIN_HOLD_SECONDS = 600  # 持仓不足 10 分钟不换，避免来回交手续费
ROTATE_COST_MULTIPLE = 3.0   # 收益差至少覆盖 3 倍往返成本
EXTREME_BTC_MOVE_PCT = 8.0    # BTC 24h 波动超过此值视为极端行情
EXTREME_BETA_PERIOD = "15m"     # 极端行情下用 15 分钟重估 beta
SCALEOUT_RATIO = 0.5         # 剩余空间比低于此值考虑分批减仓
SCALEOUT_MIN_PROFIT_U = 0.3  # 浮盈达到此金额才减仓
# --- 加密相关标的的币价调整 ---------------------------------------------
CRYPTO_BETA_SYMBOLS = {"MSTRUSDT", "COINUSDT", "HOODUSDT"}
BTC_SYMBOL = "BTCUSDT"
BTC_MIN_MOVE_PCT = 1.0     # BTC 自美股上次收盘以来移动不足 1% 视为噪声，不调整
BTC_ADJ_MIN_PCT = 0.5      # 调整量小于 0.5% 不改动，避免抖动
BETA_MIN, BETA_MAX = 0.5, 2.5
# --- 多周期与关键位 -----------------------------------------------------
HTF_DIRECTION_EMA = 20       # 4h EMA20 定方向
MTF_TIMING = (9, 21)         # 1h EMA9/21 定时机
MIN_ROOM_PCT = 0.8           # 到反向关键位至少留 0.8% 空间（否则风险回报不够）
LEVEL_PROXIMITY_PCT = 0.25   # 距关键位 0.25% 内视为贴近
SL_BUFFER_PCT = 0.15         # 止损放在关键位外侧的缓冲
TP_BUFFER_PCT = 0.10         # 止盈放在关键位内侧的缓冲
SHORT_BLOWUP_WORDS = ["下调", "亏损", "诉讼", "制裁", "违约", "召回", "停产", "调查",
                      "退市", "减值", "暴雷", "下调评级", "指引下修"]
# --- 风险预算与成本模型 -------------------------------------------------
RISK_PER_TRADE_PCT = 2.0     # 每笔最大亏损 = 权益的 2%（2026-12-04 由 1% 上调，连续两周正收益后再议 3%）
ATR_SL_MULT = 1.2            # 止损 = 1.2 × 15m ATR
ATR_TP_MULT = 1.8            # 止盈 = 1.8 × 15m ATR
SL_MIN_PCT, SL_MAX_PCT = 0.8, 3.0
TP_MIN_PCT, TP_MAX_PCT = 1.2, 6.0
FEE_TAKER = 0.0005           # 0.05% 单边（保守按 taker 计）
SIGNAL_HORIZONS = (5, 15, 30, 60)   # 信号影子收益观察窗口（分钟）
SL_PCT = 1.5
# 定仓用止损下限（2026-12-04 FIX-20261204-01）：ATR 把止损压到 0.8% 时，
# 旧公式 risk/(0.8%) 会把名义放大到 2.5 倍权益，一旦真实止损距离更宽，
# 实际亏损就变成计划的 1.9 倍（TSLA 10:12 计划 0.55U 实亏 1.03U）。定仓一律按 ≥1% 计。
RISK_SL_FLOOR_PCT = 1.0
RISK_REASON = "单日亏损超过权益20%：只平不开"
US_QUOTE_URL = "https://qt.gtimg.cn/q=us{code}"
# 币安合约符号 → 美股正股代码的显式覆盖。
# STXXUSDT 是希捷科技 TradFi 永续，行情源必须查 STX 正股；
# 而 qt.gtimg.cn 的 usSTXX 是「2 倍做多希捷 ETF」，绝不能拿来算基差。
US_TICKER_OVERRIDE = {"STXXUSDT": "STX"}


def us_ticker(symbol: str) -> str:
    """合约符号转美股代码：命中覆盖表用覆盖值，否则沿用去掉 USDT 的旧行为。"""
    return US_TICKER_OVERRIDE.get(symbol, symbol.removesuffix("USDT"))


DDL = """
CREATE TABLE IF NOT EXISTS symbols (
  symbol TEXT PRIMARY KEY, sector TEXT NOT NULL, bias INTEGER NOT NULL DEFAULT 0,
  enabled INTEGER NOT NULL DEFAULT 1, note TEXT,
  tp_pct REAL NOT NULL DEFAULT 2.0, sl_pct REAL NOT NULL DEFAULT 1.5,
  fund_score INTEGER NOT NULL DEFAULT 0, event_soon INTEGER NOT NULL DEFAULT 0,
  earnings_date TEXT
);
CREATE TABLE IF NOT EXISTS snapshots (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, symbol TEXT NOT NULL,
  perp_last REAL, us_close REAL, basis_pct REAL, funding_apr REAL,
  quote_volume REAL, session TEXT, raw_json TEXT
);
CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, symbol TEXT NOT NULL, sector TEXT,
  basis_pct REAL, funding_apr REAL, quote_volume REAL, bias INTEGER,
  side TEXT, triggered INTEGER, skip_reason TEXT
);
CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY, ts REAL NOT NULL, symbol TEXT, side TEXT, position_side TEXT,
  type TEXT, qty REAL, price REAL, trigger_price REAL, close_position INTEGER,
  request_json TEXT, response_json TEXT, exchange_order_id TEXT, algo_id TEXT,
  status TEXT, error TEXT, source_signal_id INTEGER
);
CREATE TABLE IF NOT EXISTS trades (
  id INTEGER PRIMARY KEY, symbol TEXT, side TEXT, qty REAL,
  entry_ts REAL, entry_price REAL, exit_ts REAL, exit_price REAL,
  tp_trigger REAL, sl_trigger REAL, pnl REAL, roi_pct REAL,
  exit_reason TEXT, holding_minutes REAL, margin REAL, notional REAL, note TEXT,
  source_signal_id INTEGER, source TEXT
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, ts REAL, duration_ms INTEGER, scanned INTEGER,
  triggered INTEGER, opened INTEGER, closed INTEGER, equity REAL,
  available REAL, error TEXT, skipped_json TEXT
);
CREATE TABLE IF NOT EXISTS equity_curve (
  ts REAL PRIMARY KEY, wallet REAL, margin REAL, available REAL, upnl REAL
);
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY, ts REAL, symbol TEXT, side TEXT,
  result TEXT, reasons TEXT, snapshot TEXT
);
"""


def _num(value: Any, default: float | None = None) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _round_qty(qty: float, step: float = MIN_QTY) -> float:
    if not step or step <= 0:
        return math.floor(qty * 100) / 100
    return math.floor(qty / step + 1e-9) * step


def _size_plan(equity: float, sl_pct: float) -> dict[str, Any]:
    """统一定仓口径（FIX-20261204-01）。

    2026-12-04 之前有两套算法：_pre_trade_checks 用 equity×POSITION_MULT 记快照，
    _open 用 risk/sl 真下单，于是 AMD 12-03 22:52 的快照写 136.8（5 倍权益）、
    实盘只会开 36 U，快照与实盘对不上，追溯时无法判断到底按哪个口径下的单。
    现在所有路径（快照 / 实盘 / 计划）都调这一个函数，返回里带 binding 说明是哪一层限制生效。
    """
    equity = max(0.0, float(equity or 0.0))
    sl_raw = float(sl_pct or SL_PCT)
    sl_use = max(sl_raw, RISK_SL_FLOOR_PCT)
    risk_budget = equity * RISK_PER_TRADE_PCT / 100
    cap_notional = equity * POSITION_MULT
    risk_notional = risk_budget / (sl_use / 100) if sl_use > 0 else cap_notional
    if risk_notional <= cap_notional:
        notional, binding = risk_notional, "risk_budget"
    else:
        notional, binding = cap_notional, "position_mult"
    return {
        "equity": round(equity, 4),
        "sl_pct_raw": round(sl_raw, 4),
        "sl_pct_used": round(sl_use, 4),
        "risk_budget": round(risk_budget, 4),
        "cap_notional": round(cap_notional, 2),
        "notional": round(notional, 2),
        "binding": binding,
        # 按定仓口径的最大计划亏损，用于事后核对「实际亏损是否超预算」
        "planned_risk": round(notional * sl_use / 100, 4),
    }


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time(), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TradingService(PnlMixin, ExtraMixin, SyncMixin):
    def __init__(self, node: BinanceNodeClient, var_dir: Path) -> None:
        self.node = node
        self.var_dir = Path(var_dir)
        self.var_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.var_dir / "trading.db"
        self.audit_dir = self.var_dir / "audit"
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._reconcile_thread: threading.Thread | None = None
        self._thread: threading.Thread | None = None
        self._consecutive_failures = 0
        self._paused = False
        self._risk_off = False
        self._control_path = self.var_dir / "trade_control.json"
        self._kill = False
        self._paused = False
        self._control_reason: str | None = None
        self._last_skips: list[dict[str, Any]] = []
        self._init_db()
        self._seed_fundamentals()
        try:
            self.start_news_sync()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.start_sync()
        except Exception:
            pass
        self._seed_symbols()
        self._load_control()

    # -- infrastructure --------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=20)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(DDL)
            # migrate databases created by v0.3.5
            for statement in (
                "ALTER TABLE trades ADD COLUMN source_signal_id INTEGER",
                "ALTER TABLE trades ADD COLUMN source TEXT",
                "ALTER TABLE trades ADD COLUMN kind TEXT",
                "ALTER TABLE trades ADD COLUMN fees REAL",
                "ALTER TABLE trades ADD COLUMN funding_cost REAL",
                "ALTER TABLE trades ADD COLUMN pnl_net REAL",
                "ALTER TABLE trades ADD COLUMN slippage_bps REAL",
                "ALTER TABLE runs ADD COLUMN skipped_json TEXT",
                "ALTER TABLE symbols ADD COLUMN tp_pct REAL NOT NULL DEFAULT 2.0",
                "ALTER TABLE symbols ADD COLUMN sl_pct REAL NOT NULL DEFAULT 1.5",
                "ALTER TABLE symbols ADD COLUMN fund_score INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE symbols ADD COLUMN event_soon INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE symbols ADD COLUMN earnings_date TEXT",
            ):
                try:
                    conn.execute(statement)
                except sqlite3.OperationalError:
                    pass
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_trades_source_signal "
                "ON trades(source_signal_id) WHERE source_signal_id IS NOT NULL"
            )

    def _load_control(self) -> None:
        if not self._control_path.exists():
            return
        try:
            data = json.loads(self._control_path.read_text(encoding="utf-8"))
            self._kill = bool(data.get("kill", False))
            self._paused = bool(data.get("paused", False))
            self._control_reason = data.get("reason")
            self._risk_day = data.get("risk_day")
        except Exception:
            return

    def _save_control(self) -> None:
        self._control_path.write_text(json.dumps({
            "kill": self._kill, "paused": self._paused,
            "reason": self._control_reason, "ts": time.time(),
            "risk_day": getattr(self, "_risk_day", None),
        }, ensure_ascii=False), encoding="utf-8")

    def set_kill(self, enable: bool) -> dict[str, Any]:
        """enable=False means risk-off: protect/close only, no new entries."""
        with self._lock:
            self._kill = not enable
            if enable:
                self._risk_off = False
            self._control_reason = None if enable else "manual kill: 只平不开"
            self._save_control()
            self._audit("control.kill", {"enable": enable, "reason": self._control_reason})
            return {"kill": self._kill, "paused": self._paused, "reason": self._control_reason}

    def _seed_fundamentals(self) -> None:
        """把代码里的基本面常量一次性写回 symbols 表（只在整表都是默认值时执行）。"""
        try:
            from .trading_extra import FUNDAMENTALS

            with self._connect() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) AS n FROM symbols WHERE fund_score<>0 OR event_soon<>0"
                ).fetchone()
                if row and int(row["n"] or 0) > 0:
                    return
                for symbol, cfg in FUNDAMENTALS.items():
                    conn.execute(
                        "UPDATE symbols SET fund_score=?, event_soon=?, "
                        "note=CASE WHEN note IS NULL OR note='' THEN ? ELSE note END "
                        "WHERE symbol=?",
                        (int(cfg.get("score", 0)), 1 if cfg.get("event_soon") else 0,
                         str(cfg.get("note", ""))[:300], symbol),
                    )
        except Exception:  # noqa: BLE001
            return

    def _seed_symbols(self) -> None:
        with self._connect() as conn:
            for sector, (symbols, bias) in SECTOR_DEFAULT.items():
                for symbol in symbols:
                    conn.execute(
                        "INSERT OR IGNORE INTO symbols(symbol,sector,bias,enabled) VALUES(?,?,?,1)",
                        (symbol, sector, BIAS_DEFAULT.get(symbol, bias)),
                    )

    def _audit(self, event: str, payload: dict[str, Any]) -> None:
        path = self.audit_dir / f"{datetime.now(timezone.utc).strftime('%Y%m%d')}.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": _iso(), "event": event, **payload}, ensure_ascii=False) + "\n")

    # 行情缓存：只缓存公共 GET，盘中高频重复调用（K 线/盘口/资金费）不必每次打接口
    _GW_TTL = {
        "/fapi/v1/klines": 45.0,
        "/fapi/v1/depth": 5.0,
        "/fapi/v1/premiumIndex": 20.0,
        "/fapi/v1/ticker/24hr": 8.0,
        "/futures/data/openInterestHist": 60.0,
        "/futures/data/takerlongshortRatio": 30.0,
        "/futures/data/globalLongShortAccountRatio": 30.0,
    }
    _GW_CACHE: dict[str, tuple[float, Any]] = {}

    def _gw(self, method: str, path: str, params: dict[str, Any] | None = None, *,
            signed: bool = False, confirm: bool = False) -> Any:
        ttl = self._GW_TTL.get(path)
        cache_key = ""
        if method == "GET" and not signed and ttl:
            cache_key = path + "|" + json.dumps(params or {}, sort_keys=True, ensure_ascii=False)
            hit = self._GW_CACHE.get(cache_key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
        payload = {
            "product": "usdm", "method": method, "path": path,
            "params": params or {}, "signed": signed, "confirm": confirm,
        }
        try:
            response = self.node.gateway(payload)
        except BinanceNodeError:
            raise
        data = None
        if isinstance(response, dict) and response.get("ok") is True:
            data = response.get("data")
        elif isinstance(response, dict) and response.get("data") is not None:
            data = response.get("data")
        if cache_key and data is not None:
            if len(self._GW_CACHE) > 2000:
                type(self)._GW_CACHE.clear()
            self._GW_CACHE[cache_key] = (time.time(), data)
        return data if data is not None else response

    def _read(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._gw("GET", path, params, signed=True)

    # -- market data -----------------------------------------------------
    def _us_quote(self, symbol: str) -> tuple[float | None, dict[str, Any]]:
        # 明确排除的标的不查美股行情：STXUSDT 是 Stacks 代币，去掉 USDT 会误取希捷 STX。
        if symbol in EXCLUDED_SYMBOLS:
            return None, {"error": f"EXCLUDED: {EXCLUDED_SYMBOLS[symbol]}"}
        code = us_ticker(symbol)
        try:
            response = httpx.get(US_QUOTE_URL.format(code=code), timeout=10)
            response.raise_for_status()
            text = response.content.decode("gbk", errors="replace")
            raw = text.split('="', 1)[1].rsplit('"', 1)[0] if '="' in text else ""
            fields = raw.split("~")
            close = _num(fields[3]) if len(fields) > 3 else None
            prev = _num(fields[4]) if len(fields) > 4 else None
            quote_ts = None
            age_min = None
            if len(fields) > 29 and fields[29]:
                try:
                    qt = datetime.strptime(fields[29].strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
                    # gtimg 给的是美东时间，这里按美东→UTC 粗换算（3–10 月 EDT=UTC-4，其余 EST=UTC-5）
                    offset = 4 if 3 <= qt.month <= 10 else 5
                    quote_ts = qt.replace(tzinfo=None).timestamp() + offset * 3600
                    age_min = round((time.time() - quote_ts) / 60, 1)
                except Exception:  # noqa: BLE001
                    quote_ts = None
            return close, {"raw": raw, "prev_close": prev,
                           "pe": _num(fields[39]) if len(fields) > 39 else None,
                           "quote_time": fields[29] if len(fields) > 29 else None,
                           "age_minutes": age_min}
        except Exception as exc:  # noqa: BLE001
            return None, {"error": str(exc)[:300]}

    def _contract_filters(self) -> dict[str, dict[str, float]]:
        try:
            info = self._gw("GET", "/fapi/v1/exchangeInfo", signed=False)
            out: dict[str, dict[str, float]] = {}
            for row in info.get("symbols") or []:
                filters = {f.get("filterType"): f for f in row.get("filters") or []}
                step = _num((filters.get("LOT_SIZE") or {}).get("stepSize"), 0.01) or 0.01
                tick = _num((filters.get("PRICE_FILTER") or {}).get("tickSize"), 0.01) or 0.01
                min_qty = _num((filters.get("LOT_SIZE") or {}).get("minQty"), step) or step
                min_notional = _num((filters.get("MIN_NOTIONAL") or {}).get("notional"), 5.0) or 5.0
                out[str(row.get("symbol"))] = {
                    "step": step, "tick": tick, "min_qty": min_qty,
                    "min_notional": min_notional,
                }
            return out
        except Exception:
            return {}

    def _scan_symbol(self, row: dict[str, Any], filters: dict[str, Any],
                     session_pre: str, now: float) -> dict[str, Any]:
        """单个标的的扫描（纯取数，不写库），便于并发执行。"""
        symbol = row["symbol"]
        try:
            ticker = self._gw("GET", "/fapi/v1/ticker/24hr", {"symbol": symbol}, signed=False)
            premium = self._gw("GET", "/fapi/v1/premiumIndex", {"symbol": symbol}, signed=False)
        except Exception as exc:  # noqa: BLE001
            return {"symbol": symbol, "sector": row["sector"], "error": str(exc)[:300]}
        us_close, us_raw = self._us_quote(symbol)
        perp = _num(ticker.get("lastPrice")) or _num(premium.get("markPrice"))
        volume = _num(ticker.get("quoteVolume"), 0.0) or 0.0
        funding = _num(premium.get("lastFundingRate"), 0.0) or 0.0
        basis = ((perp / us_close - 1) * 100) if perp and us_close else None
        basis_raw = basis
        basis, adj_info = self._adjust_basis_for_crypto(symbol, basis, session_pre)
        funding_apr = funding * 3 * 365 * 100
        bias = int(row["bias"] or 0)
        side = "LONG" if bias > 0 else "SHORT" if bias < 0 else (
            "LONG" if basis is not None and basis < 0 else "SHORT" if basis is not None else None
        )
        session = session_pre
        age_min = (us_raw or {}).get("age_minutes")
        stale = bool(session == "rth" and age_min is not None and age_min > 15)
        threshold = (BASIS_THRESHOLD if symbol in CORE_SYMBOLS else SATELLITE_THRESHOLD)
        threshold += SESSION_EXTRA_THRESHOLD.get(session, 0.0)
        # 高基差例外：成交额不足但基差极端 → 允许触发，数量减半
        high_basis_exempt = bool(
            basis is not None and abs(basis) >= HIGH_BASIS_PCT
            and volume >= HIGH_BASIS_MIN_VOLUME)
        thin_ok = bool(symbol in THIN_SYMBOLS and volume >= THIN_VOLUME_MIN)
        triggered = int(
            basis is not None and abs(basis) >= threshold
            and (volume >= VOLUME_MIN or high_basis_exempt or thin_ok)
            and session != "closed"
        )
        reason = None
        if basis is None:
            reason = "美股报价缺失"
        elif abs(basis) < threshold:
            reason = f"|basis|={abs(basis):.2f}% < {threshold}%（{'核心' if symbol in CORE_SYMBOLS else '卫星'}）"
        elif volume < VOLUME_MIN and (high_basis_exempt or thin_ok):
            reason = None
        elif volume < VOLUME_MIN:
            reason = f"成交额 {volume:.0f} < {VOLUME_MIN:.0f}"
        elif stale:
            reason = f"美股报价过期 {age_min:.0f} 分钟（盘中必须有实时价）"
            triggered = 0
        elif abs(basis) > 25:
            reason = f"|basis|={abs(basis):.1f}% 异常，疑似标的映射错误，跳过"
            triggered = 0
        elif session == "closed":
            reason = f"休市时段不做基差（|basis|={abs(basis):.2f}% 仅代表开盘跳空预期）"
            triggered = 0
        raw_json = json.dumps({"ticker": ticker, "premium": premium, "us": us_raw,
                               "basis_raw": basis_raw, "basis_adjust": adj_info},
                              ensure_ascii=False)
        return {
            "symbol": symbol, "sector": row["sector"],
            "tp_pct": float(row["tp_pct"]) if row.get("tp_pct") is not None else TP_PCT,
            "sl_pct": float(row["sl_pct"]) if row.get("sl_pct") is not None else SL_PCT,
            "perp_last": perp, "us_close": us_close, "basis_pct": basis, "raw_basis": basis_raw,
            "funding_apr": funding_apr, "quote_volume": volume, "bias": bias,
            "side": side, "triggered": bool(triggered), "skip_reason": reason,
            "filters": filters.get(symbol, {}), "raw_json": raw_json, "us": us_raw,
            "ts": now, "session": session,
        }

    def scan(self) -> dict[str, Any]:
        with self._lock:
            with self._connect() as conn:
                symbols = [dict(row) for row in conn.execute(
                    "SELECT symbol,sector,bias,enabled,tp_pct,sl_pct FROM symbols"
                    " WHERE enabled=1 ORDER BY sector,symbol"
                )]
            filters = self._contract_filters()
            now = time.time()
            session_pre = self._us_session()
            # 并发扫描：22 个标的串行约 35 秒，并发后压到 5 秒级
            results: list[dict[str, Any]] = []
            with ThreadPoolExecutor(max_workers=8, thread_name_prefix="scan") as pool:
                futures = [pool.submit(self._scan_symbol, row, filters, session_pre, now)
                           for row in symbols]
                for fut in futures:
                    try:
                        results.append(fut.result())
                    except Exception as exc:  # noqa: BLE001
                        results.append({"symbol": "?", "error": str(exc)[:200]})
            out: list[dict[str, Any]] = []
            with self._connect() as conn:
                for r in results:
                    if r.get("error"):
                        out.append({"symbol": r.get("symbol"), "sector": r.get("sector"),
                                    "error": r["error"]})
                        continue
                    conn.execute(
                        "INSERT INTO snapshots(ts,symbol,perp_last,us_close,basis_pct,funding_apr,"
                        "quote_volume,session,raw_json) VALUES(?,?,?,?,?,?,?,?,?)",
                        (now, r["symbol"], r["perp_last"], r["us_close"], r["basis_pct"],
                         r["funding_apr"], r["quote_volume"], "US", r["raw_json"]),
                    )
                    cur = conn.execute(
                        "INSERT INTO signals(ts,symbol,sector,basis_pct,funding_apr,quote_volume,"
                        "bias,side,triggered,skip_reason) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (now, r["symbol"], r["sector"], r["basis_pct"], r["funding_apr"],
                         r["quote_volume"], r["bias"], r["side"], int(r["triggered"]),
                         r["skip_reason"]),
                    )
                    r["signal_id"] = cur.lastrowid
                    r.pop("ts", None)
                    r.pop("session", None)
                    r.pop("raw_basis", None)
                    out.append(r)
            try:
                self.shadow_scan()
            except Exception:  # noqa: BLE001
                pass
            gap_hits = self._sector_gap_layer(out)
            event_hits = self._event_reversal_layer(out)
            if gap_hits or event_hits:
                # 把新增触发的信号回写到 signals 表，保持单一数据源
                with self._connect() as conn:
                    for row in out:
                        if row.get("signal_kind") and row.get("triggered"):
                            conn.execute(
                                "UPDATE signals SET triggered=1, side=?, skip_reason=? WHERE id=?",
                                (row.get("side"), row.get("skip_reason"), row.get("signal_id")),
                            )
            return {"ts": now, "scanned": len(out),
                    "triggered": sum(1 for x in out if x.get("triggered")),
                    "sector_gap": gap_hits, "event_reversal": event_hits, "rows": out}

    # -- account/positions ------------------------------------------------
    def account(self) -> dict[str, Any]:
        return self._read("/fapi/v2/account") or {}

    def positions(self) -> list[dict[str, Any]]:
        rows = self._read("/fapi/v2/positionRisk") or []
        return [r for r in rows if abs(_num(r.get("positionAmt"), 0.0) or 0.0) > 0]

    def open_orders(self) -> list[dict[str, Any]]:
        return self._read("/fapi/v1/openOrders") or []

    def open_algo_orders(self) -> list[dict[str, Any]]:
        data = self._read("/fapi/v1/openAlgoOrders") or []
        return data.get("orders", []) if isinstance(data, dict) else data

    # -- execution plan ---------------------------------------------------
    def plan(self, scan: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        scan = scan or self.scan()
        account = self.account()
        equity = _num(account.get("totalMarginBalance"), 0.0) or 0.0
        rows = []
        for row in scan["rows"]:
            if not row.get("triggered") or not row.get("side"):
                continue
            entry = row["perp_last"]
            tp_pct = float(row.get("tp_pct") or TP_PCT)
            sl_pct = float(row.get("sl_pct") or SL_PCT)
            risk_budget = equity * RISK_PER_TRADE_PCT / 100
            notional = min(risk_budget / (sl_pct / 100), equity * POSITION_MULT) if sl_pct else equity * POSITION_MULT
            tp = entry * (1 + tp_pct / 100 if row["side"] == "LONG" else 1 - tp_pct / 100)
            sl = entry * (1 - sl_pct / 100 if row["side"] == "LONG" else 1 + sl_pct / 100)
            filters = row.get("filters") or {}
            qty = _round_qty(notional / entry, filters.get("step", MIN_QTY)) if entry else 0
            half = bool(float(row.get("quote_volume") or 0) < VOLUME_MIN)  # 高基差例外：薄盘半仓
            if half:
                qty = _round_qty(qty * 0.5, filters.get("step", MIN_QTY))
            rows.append({
                "sector": row["sector"], "symbol": row["symbol"], "side": row["side"],
                "side_cn": "多单" if row["side"] == "LONG" else "空单",
                "entry": round(entry, 2), "tp": round(tp, 2), "sl": round(sl, 2),
                "tp_u": round(abs(tp - entry) * qty, 2),
                "sl_u": round(abs(sl - entry) * qty, 2),
                "margin": round((qty * entry) / LEVERAGE, 2),
                "notional": round(qty * entry, 2), "qty": qty,
                "basis": round(row["basis_pct"], 2), "vol": round(row["quote_volume"], 2),
                "funding": round(row["funding_apr"], 2),
                "signal_id": row["signal_id"], "half_size": half,
                "reason_half": "高基差例外·半仓（成交额不足）+ 基差极端" if half else None,
            })
        return rows

    # -- order writes -----------------------------------------------------
    def _order(self, **kwargs: Any) -> dict[str, Any]:
        params = {k: v for k, v in kwargs.items() if v is not None}
        self._audit("order.write.before", {"request": params, "path": "/fapi/v1/order"})
        response = self._gw("POST", "/fapi/v1/order", params, signed=True, confirm=True)
        self._audit("order.write.after", {"request": params, "response": response})
        return response

    def _algo(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._audit("algo.write.before", {"method": method, "request": params})
        response = self._gw(method, "/fapi/v1/algoOrder", params, signed=True, confirm=True)
        self._audit("algo.write.after", {"method": method, "request": params, "response": response})
        return response

    def _save_order(self, *, symbol: str, side: str, position_side: str, type_: str,
                    qty: float, price: float | None, trigger: float | None,
                    close_position: bool, request: dict[str, Any], response: Any,
                    algo_id: str | None, status: str, error: str | None,
                    source_signal_id: int | None) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO orders(ts,symbol,side,position_side,type,qty,price,trigger_price,close_position,"
                "request_json,response_json,exchange_order_id,algo_id,status,error,source_signal_id)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (time.time(), symbol, side, position_side, type_, qty, price, trigger, int(close_position),
                 json.dumps(request, ensure_ascii=False), json.dumps(response, ensure_ascii=False),
                 str((response or {}).get("orderId") or "") if isinstance(response, dict) else "",
                 str((response or {}).get("algoId") or "") if isinstance(response, dict) else algo_id or "",
                 status, error, source_signal_id),
            )
            return int(cur.lastrowid)

    def ensure_protection(self, position: dict[str, Any]) -> bool:
        symbol = str(position.get("symbol"))
        side = str(position.get("positionSide") or ("LONG" if float(position.get("positionAmt") or 0) > 0 else "SHORT"))
        close_side = "SELL" if side == "LONG" else "BUY"
        mark = _num(position.get("markPrice"), 0.0) or 0.0
        algos = self.open_algo_orders()
        has_stop = any(
            str(a.get("symbol")) == symbol and str(a.get("positionSide")) == side
            and str(a.get("type") or a.get("orderType") or "") == "STOP_MARKET"
            and bool(a.get("closePosition"))
            for a in algos
        )
        has_tp = any(
            str(a.get("symbol")) == symbol and str(a.get("positionSide")) == side
            and str(a.get("type") or a.get("orderType") or "") == "TAKE_PROFIT_MARKET"
            and bool(a.get("closePosition"))
            for a in algos
        )
        if has_stop and has_tp:
            return True
        filters = self._contract_filters().get(symbol, {})
        tick = filters.get("tick", 0.01)
        source = None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id AS signal_id FROM signals WHERE symbol=? ORDER BY id DESC LIMIT 1", (symbol,)
            ).fetchone()
            source = int(row["signal_id"]) if row else None
        sym_cfg = {}
        with self._connect() as conn:
            cfg_row = conn.execute(
                "SELECT tp_pct, sl_pct FROM symbols WHERE symbol=?", (symbol,)
            ).fetchone()
            if cfg_row:
                sym_cfg = {"tp": float(cfg_row["tp_pct"] or TP_PCT), "sl": float(cfg_row["sl_pct"] or SL_PCT)}
        for typ, pct in (
            ("TAKE_PROFIT_MARKET", sym_cfg.get("tp", TP_PCT)),
            ("STOP_MARKET", sym_cfg.get("sl", SL_PCT)),
        ):
            exists = has_tp if typ == "TAKE_PROFIT_MARKET" else has_stop
            if exists or not mark:
                continue
            # 方向必须分开算：止盈在盈利侧、止损在亏损侧，两者对多空是相反的
            if typ == "TAKE_PROFIT_MARKET":
                trigger = mark * (1 + pct / 100 if side == "LONG" else 1 - pct / 100)
            else:
                trigger = mark * (1 - pct / 100 if side == "LONG" else 1 + pct / 100)
            trigger = round(round(trigger / tick) * tick, 8)
            params = {
                "symbol": symbol, "side": close_side, "positionSide": side,
                "type": typ, "algoType": "CONDITIONAL", "triggerPrice": str(trigger),
                "closePosition": "true", "workingType": "MARK_PRICE",
                "clientAlgoId": f"gtp{int(time.time()*1000)}{'t' if typ.startswith('TAKE') else 's'}"[:36],
            }
            try:
                response = self._algo("POST", params)
                self._save_order(symbol=symbol, side=close_side, position_side=side, type_=typ,
                                 qty=0.0, price=None, trigger=trigger, close_position=True,
                                 request=params, response=response, algo_id=str(response.get("algoId") or ""),
                                 status="NEW", error=None, source_signal_id=source)
            except Exception as exc:  # noqa: BLE001
                self._save_order(symbol=symbol, side=close_side, position_side=side, type_=typ,
                                 qty=0.0, price=None, trigger=trigger, close_position=True,
                                 request=params, response={}, algo_id="", status="ERROR",
                                 error=str(exc), source_signal_id=source)
                return False
        # 把实际挂出的止盈/止损触发价同步进未平仓记录，否则归档时会把止损误判成「手动」
        try:
            live_algos = self.open_algo_orders()
            def _trig(kind: str) -> float | None:
                for a in live_algos:
                    if (str(a.get("symbol")) == symbol and str(a.get("positionSide")) == side
                            and str(a.get("type") or a.get("orderType") or "") == kind):
                        return _num(a.get("triggerPrice"), 0.0) or None
                return None
            tp_now, sl_now = _trig("TAKE_PROFIT_MARKET"), _trig("STOP_MARKET")
            if tp_now or sl_now:
                with self._connect() as conn:
                    conn.execute(
                        "UPDATE trades SET tp_trigger=COALESCE(?,tp_trigger),"
                        " sl_trigger=COALESCE(?,sl_trigger)"
                        " WHERE symbol=? AND side=? AND exit_ts IS NULL",
                        (tp_now, sl_now, symbol, side))
        except Exception:  # noqa: BLE001
            pass

        # verify both within 10 seconds
        deadline = time.time() + 10
        while time.time() < deadline:
            current = self.open_algo_orders()
            stops = any(str(a.get("symbol")) == symbol and str(a.get("positionSide")) == side
                        and str(a.get("type") or a.get("orderType") or "") == "STOP_MARKET" for a in current)
            tps = any(str(a.get("symbol")) == symbol and str(a.get("positionSide")) == side
                      and str(a.get("type") or a.get("orderType") or "") == "TAKE_PROFIT_MARKET" for a in current)
            if stops and tps:
                return True
            time.sleep(1)
        return False

# -- 交易纪律：开仓前独立思考清单 --------------------------------------
    # -- 时段与量价确认 ----------------------------------------------
    @staticmethod
    def _us_session(now: datetime | None = None) -> str:
        """返回 rth / pre / post / closed。DST 按「3月第二个周日—11月第一个周日」，
        并排除美股主要休市日（2026）。"""
        now = now or datetime.now(timezone.utc)
        if now.weekday() >= 5:
            return "closed"
        # 2026 年美股休市日（UTC 日期）
        holidays = {
            "01-01", "01-19", "02-16", "04-03", "05-25",
            "06-19", "07-03", "09-07", "11-26", "12-25",
        }
        if now.strftime("%m-%d") in holidays:
            return "closed"

        def nth_sunday(year: int, month: int, n: int) -> int:
            first = datetime(year, month, 1)
            offset = (6 - first.weekday()) % 7
            return 1 + offset + (n - 1) * 7

        year = now.year
        dst_start = datetime(year, 3, nth_sunday(year, 3, 2), tzinfo=timezone.utc)
        dst_end = datetime(year, 11, nth_sunday(year, 11, 1), tzinfo=timezone.utc)
        dst = dst_start <= now < dst_end
        open_h, close_h = (13.5, 20.0) if dst else (14.5, 21.0)
        hour = now.hour + now.minute / 60
        if open_h <= hour < close_h:
            return "rth"
        if hour < open_h:
            return "closed" if hour < open_h - 5 else "pre"
        return "post" if hour < close_h + 4 else "closed"

    def _volume_confirm(self, symbol: str, window: int = 5) -> float:
        """最近 N 分钟成交额 ÷「同一时段」的历史每分均量，<0.3 视为量能不配合。

        用同时段基准而不是 24h 均值：否则盘中永远偏高、夜盘永远偏低，阈值没有统一含义。
        """
        try:
            ks = self._gw("GET", "/fapi/v1/klines",
                          {"symbol": symbol, "interval": "1m", "limit": window + 1}, signed=False) or []
            recent = sum(float(k[7] or 0) for k in ks[-window:]) / max(1, len(ks[-window:]))
            hist = self._gw("GET", "/fapi/v1/klines",
                            {"symbol": symbol, "interval": "15m", "limit": 672}, signed=False) or []
            now_session = self._us_session()
            same = []
            for k in hist:
                bar_ts = int(k[0]) / 1000
                if self._us_session(datetime.fromtimestamp(bar_ts, timezone.utc)) == now_session:
                    same.append(float(k[7] or 0) / 15)   # 该根 15m 的每分钟均额
            avg = sum(same) / len(same) if same else 0.0
            if not avg:
                return 1.0
            return round(recent / avg, 2)
        except Exception:  # noqa: BLE001
            return 1.0

    # -- 信号影子记录：不看是否成交，只记录信号出现后的走势 ----------------
    def record_signal_outcomes(self, batch: int = 40) -> int:
        """给到期（5/15/30/60 分钟）的信号补记影子收益，用于验证阈值。"""
        now = time.time()
        written = 0
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS signal_outcomes ("
                " signal_id INTEGER, horizon INTEGER, symbol TEXT, side TEXT, kind TEXT,"
                " entry REAL, price REAL, ret_pct REAL, ts REAL,"
                " PRIMARY KEY(signal_id, horizon));"
            )
            due = conn.execute(
                "SELECT s.id, s.ts, s.symbol, s.side, s.basis_pct,"
                " CASE WHEN s.skip_reason LIKE 'intraday%' THEN 'intraday'"
                "      WHEN s.skip_reason LIKE '%动量腿%' THEN 'sector_momentum'"
                "      WHEN s.skip_reason LIKE '%回归腿%' THEN 'sector_reversion'"
                "      WHEN s.skip_reason LIKE '%顺势腿%' THEN 'event_momentum'"
                "      WHEN s.skip_reason LIKE '%反转腿%' THEN 'event_reversal'"
                "      ELSE 'basis' END AS kind"
                " FROM signals s WHERE s.ts > ? AND s.ts < ? ORDER BY s.ts DESC LIMIT ?",
                (now - 3 * 86400, now - 5 * 60, batch),
            ).fetchall()
        last_seen: dict[tuple[str, str], float] = {}
        for sid, ts, symbol, side, basis, kind in due:
            key = (str(symbol), str(side))
            prev = last_seen.get(key)
            # 同一标的同一方向 60 分钟内重复触发的信号只算一次，避免样本虚高
            if prev is not None and abs(prev - ts) < 3600:
                continue
            last_seen[key] = ts
            for horizon in SIGNAL_HORIZONS:
                if now - ts < horizon * 60:
                    continue
                done = sqlite3.connect("file:/home/ubuntu/binancetrade/var/trading.db?mode=ro", uri=True)
                try:
                    has = done.execute("SELECT 1 FROM signal_outcomes WHERE signal_id=? AND horizon=?",
                                       (sid, horizon)).fetchone()
                finally:
                    done.close()
                if has:
                    continue
                # 必须取「信号出现后第 horizon 分钟」那一刻的价格，不能用当前价（会造成前视偏差）
                try:
                    target_ms = int((ts + horizon * 60) * 1000)
                    ks = self._gw("GET", "/fapi/v1/klines",
                                  {"symbol": symbol, "interval": "1m",
                                   "startTime": target_ms - 60_000, "endTime": target_ms, "limit": 2},
                                  signed=False) or []
                    if not ks:
                        continue
                    price = float(ks[-1][4])
                except Exception:  # noqa: BLE001
                    continue
                last_snap = self._connect()
                with last_snap as conn:
                    row = conn.execute(
                        "SELECT perp_last FROM snapshots WHERE symbol=? AND ts<=? ORDER BY ts DESC LIMIT 1",
                        (symbol, ts)).fetchone()
                entry = float(row["perp_last"]) if row and row["perp_last"] else 0.0
                if not entry or not price:
                    continue
                ret = (price / entry - 1) * 100 * (1 if side == "LONG" else -1)
                with self._connect() as conn:
                    conn.execute(
                        "INSERT OR IGNORE INTO signal_outcomes(signal_id,horizon,symbol,side,kind,entry,price,ret_pct,ts)"
                        " VALUES(?,?,?,?,?,?,?,?,?)",
                        (sid, horizon, symbol, side, kind, entry, price, round(ret, 4), now),
                    )
                written += 1
        return written

    def signal_edge(self, days: int = 14) -> dict[str, Any]:
        """按腿、按方向、按窗口统计影子收益，判断信号是否有正期望。"""
        since = time.time() - days * 86400
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS signal_outcomes ("
                " signal_id INTEGER, horizon INTEGER, symbol TEXT, side TEXT, kind TEXT,"
                " entry REAL, price REAL, ret_pct REAL, ts REAL,"
                " PRIMARY KEY(signal_id, horizon));"
            )
            rows = conn.execute(
                "SELECT kind, side, horizon, AVG(ret_pct) AS avg_ret, COUNT(*) AS n,"
                " SUM(CASE WHEN ret_pct > 0 THEN 1 ELSE 0 END) AS wins"
                " FROM signal_outcomes WHERE ts > ? GROUP BY kind, side, horizon"
                " ORDER BY kind, horizon", (since,)
            ).fetchall()
        out = []
        for r in rows:
            n = int(r["n"] or 0)
            out.append({
                "kind": r["kind"], "side": r["side"], "horizon": int(r["horizon"]),
                "avg_ret_pct": round(float(r["avg_ret"] or 0), 4), "samples": n,
                "win_rate": round(int(r["wins"] or 0) / n * 100, 1) if n else 0.0,
            })
        return {"days": days, "edge": out}

    # -- 聚合快照（供看板/外部实时拉取）--------------------------------
    _SNAP_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
    SNAPSHOT_TTL = 5.0   # 秒，短缓存避免外部高频轮询打爆币安接口

    _SNAP_LOCK = threading.Lock()

    def dashboard_snapshot(self, trade_limit: int = 8, signal_limit: int = 12,
                           news_limit: int = 3) -> dict[str, Any]:
        """stale-while-revalidate：命中后立刻返回旧数据，过期的部分后台刷新。

        以前 TTL 到期后请求要同步等币安 3 次往返（实测 3 秒），页面 5 秒轮询
        几乎每次都在等；现在只有服务刚启动的第一次会等，之后都是毫秒级。
        """
        cached = self._SNAP_CACHE
        data = cached.get("data")
        if data is not None:
            if time.time() - cached.get("ts", 0.0) >= self.SNAPSHOT_TTL:
                self._kick_snapshot_refresh(trade_limit, signal_limit, news_limit)
            return data
        return self._build_snapshot(trade_limit, signal_limit, news_limit)

    def _kick_snapshot_refresh(self, trade_limit: int, signal_limit: int,
                               news_limit: int) -> None:
        if not self._SNAP_LOCK.acquire(blocking=False):
            return  # 已有一轮在刷新，别叠加
        def _work() -> None:
            try:
                self._build_snapshot(trade_limit, signal_limit, news_limit)
            except Exception:  # noqa: BLE001
                pass
            finally:
                self._SNAP_LOCK.release()
        threading.Thread(target=_work, name="snap-refresh", daemon=True).start()

    def _build_snapshot(self, trade_limit: int = 8, signal_limit: int = 12,
                        news_limit: int = 3) -> dict[str, Any]:
        # 三次币安读取只做一次，overview 复用同一批结果（原来重复读 5 次）
        account = self.account()
        algos = self.open_algo_orders()
        position_rows = self.positions()
        ov = self.overview(account=account, positions=position_rows, algos=algos)
        pos_out = []
        for p in position_rows:
            symbol = str(p.get("symbol"))
            side = str(p.get("positionSide") or "")
            amt = abs(_num(p.get("positionAmt"), 0.0) or 0.0)
            entry = _num(p.get("entryPrice"), 0.0) or 0.0
            mark = _num(p.get("markPrice"), 0.0) or 0.0
            upnl = _num(p.get("unRealizedProfit"), 0.0) or 0.0
            tp = sl = None
            for a in algos:
                if str(a.get("symbol")) != symbol or str(a.get("positionSide")) != side:
                    continue
                kind = str(a.get("type") or a.get("orderType") or "")
                trig = _num(a.get("triggerPrice"), 0.0) or 0.0
                if kind == "TAKE_PROFIT_MARKET":
                    tp = trig
                elif kind == "STOP_MARKET":
                    sl = trig
            pos_out.append({
                "symbol": symbol, "side": side, "qty": round(amt, 6),
                "entry": round(entry, 4), "mark": round(mark, 4),
                "upnl": round(upnl, 4),
                "roe_pct": round(upnl / (entry * amt) * 100, 2) if entry and amt else 0.0,
                "tp": round(tp, 4) if tp else None, "sl": round(sl, 4) if sl else None,
                "tp_distance_pct": round((tp / mark - 1) * 100, 2) if tp and mark else None,
                "sl_distance_pct": round((sl / mark - 1) * 100, 2) if sl and mark else None,
                "protected": bool(tp and sl),
            })
        with self._connect() as conn:
            trades = [dict(r) for r in conn.execute(
                "SELECT symbol,side,qty,entry_ts,entry_price,exit_ts,exit_price,pnl,pnl_net,"
                "fees,funding_cost,slippage_bps,exit_reason,holding_minutes,kind "
                "FROM trades ORDER BY id DESC LIMIT ?", (trade_limit,))]
            last_ts = conn.execute("SELECT MAX(ts) FROM signals").fetchone()[0]
            signals = [dict(r) for r in conn.execute(
                "SELECT symbol,sector,basis_pct,funding_apr,quote_volume,side,triggered,skip_reason "
                "FROM signals WHERE ts=? ORDER BY ABS(COALESCE(basis_pct,0)) DESC LIMIT ?",
                (last_ts, signal_limit))] if last_ts else []
            curve = [dict(r) for r in conn.execute(
                "SELECT ts, margin FROM equity_curve ORDER BY ts DESC LIMIT 24")][::-1]
        payload = {
            "ts": time.time(),
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "session": self._us_session(),
            "overview": ov,
            "positions": pos_out,
            "trades": trades,
            "signals": {"ts": last_ts, "rows": signals},
            "candidates": self.candidates_view("proposed", 10),
            "legs": self.stats_legs(30).get("legs", []),
            "news": self.news_recent(news_limit),
            "equity_curve": curve,
            "algos": self._algo_view(positions=position_rows, algos=algos),
            "plan": self._plan_rows(account=account),
            "last_run": self._last_run_info(),
            # 规则随接口下发，页面不再写死数字（改配置页面自动跟着变）
            "rules": {
                "max_positions": MAX_POSITIONS,
                "max_satellite": MAX_SATELLITE_POSITIONS,
                "max_per_sector": 2,
                "risk_per_trade_pct": RISK_PER_TRADE_PCT,
                "position_mult": POSITION_MULT,
                "basis_core": BASIS_THRESHOLD,
                "basis_satellite": SATELLITE_THRESHOLD,
                "volume_min": VOLUME_MIN,
                "thin_symbols": sorted(THIN_SYMBOLS),
                "thin_volume_min": THIN_VOLUME_MIN,
                "thin_spread_max": THIN_SPREAD_MAX,
                "extreme_btc_pct": EXTREME_BTC_PCT,
                "tp_pct": TP_PCT,
                "sl_pct": SL_PCT,
            },
        }
        self._SNAP_CACHE = {"ts": time.time(), "data": payload}
        return payload

    # -- 加密相关标的的币价调整 ------------------------------------------
    def _last_us_close_ts(self) -> float:
        """美股上一次收盘（16:00 ET）的时间戳，用于量 BTC 在该时点之后的涨跌。"""
        now = datetime.now(timezone.utc)
        year = now.year

        def nth_sunday(month: int, n: int) -> int:
            first = datetime(year, month, 1, tzinfo=timezone.utc)
            offset = (6 - first.weekday()) % 7
            return 1 + offset + (n - 1) * 7

        dst = datetime(year, 3, nth_sunday(3, 2), tzinfo=timezone.utc) <= now <             datetime(year, 11, nth_sunday(11, 1), tzinfo=timezone.utc)
        close_hour = 20 if dst else 21          # UTC
        close = now.replace(hour=close_hour, minute=0, second=0, microsecond=0)
        while close > now or close.weekday() >= 5:
            close -= timedelta(days=1)
            if close.weekday() >= 5:
                close = close.replace(hour=close_hour)
        return close.timestamp()

    def _btc_move_since_close(self) -> float:
        """BTC 自美股上次收盘以来的涨跌幅（%）。"""
        try:
            close_ts = self._last_us_close_ts()
            ks = self._gw("GET", "/fapi/v1/klines",
                          {"symbol": BTC_SYMBOL, "interval": "1h",
                           "startTime": int(close_ts * 1000), "limit": 200}, signed=False) or []
            if len(ks) < 2:
                return 0.0
            return (float(ks[-1][4]) / float(ks[0][1]) - 1) * 100
        except Exception:  # noqa: BLE001
            return 0.0

    def _crypto_beta(self, symbol: str) -> float:
        """回归估 beta（标的 vs BTC）。极端行情下改用 15 分钟粒度，因为相关性结构会变。"""
        interval = EXTREME_BETA_PERIOD if self._btc_volatility().get("extreme") else "4h"
        limit = 96 if interval == "15m" else 40
        try:
            ks = self._gw("GET", "/fapi/v1/klines",
                          {"symbol": symbol, "interval": interval, "limit": limit}, signed=False) or []
            kb = self._gw("GET", "/fapi/v1/klines",
                          {"symbol": BTC_SYMBOL, "interval": interval, "limit": limit}, signed=False) or []
            n = min(len(ks), len(kb))
            if n < 12:
                return 1.0
            rx, ry = [], []
            for i in range(1, n):
                rx.append(float(kb[i][4]) / float(kb[i - 1][4]) - 1)
                ry.append(float(ks[i][4]) / float(ks[i - 1][4]) - 1)
            mx = sum(rx) / len(rx)
            my = sum(ry) / len(ry)
            cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
            var = sum((a - mx) ** 2 for a in rx)
            beta = cov / var if var else 1.0
            # 拟合优度：R² 太低说明该标的与 BTC 的联动不成立，此时不应调整
            vy = sum((b - my) ** 2 for b in ry)
            r2 = (cov * cov) / (var * vy) if var and vy else 0.0
            self._beta_r2 = float(r2)
            return max(BETA_MIN, min(BETA_MAX, beta))
        except Exception:  # noqa: BLE001
            self._beta_r2 = 0.0
            return 1.0

    def _adjust_basis_for_crypto(self, symbol: str, basis: float | None,
                                 session: str) -> tuple[float | None, dict[str, Any]]:
        """休市时段把基差里的币价成分剔掉。返回 (调整后基差, 说明)。"""
        info: dict[str, Any] = {"applied": False}
        if basis is None or symbol not in CRYPTO_BETA_SYMBOLS or session == "rth":
            return basis, info
        btc_move = self._btc_move_since_close()
        info["btc_move_pct"] = round(btc_move, 2)
        if abs(btc_move) < BTC_MIN_MOVE_PCT:
            return basis, info
        beta = self._crypto_beta(symbol)
        r2 = float(getattr(self, "_beta_r2", 0.0))
        info["beta"] = round(beta, 3)
        info["beta_r2"] = round(r2, 3)
        if r2 < 0.3:                 # 联动不显著：宁可不动，避免用错误的 beta 造出新噪声
            info["skip_reason"] = f"beta 拟合度不足（R²={r2:.2f}），不做调整"
            return basis, info
        adj = ((1 + basis / 100) / (1 + beta * btc_move / 100) - 1) * 100
        info["adjusted"] = round(adj, 2)
        if abs(adj) > abs(basis):        # 模型不合理：调整后更极端，保留原值
            return basis, info
        if abs(basis - adj) < BTC_ADJ_MIN_PCT:
            return basis, info
        info["applied"] = True
        return adj, info

    # -- 标的映射自检 ----------------------------------------------------
    def validate_symbols(self, threshold_pct: float = 25.0, disable: bool = True) -> dict[str, Any]:
        """逐标的核对「永续价 vs 美股现价」，偏离过大判为映射错误并停用。"""
        rows = self.symbols()
        checked, bad = 0, []
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS symbol_checks ("
                " symbol TEXT PRIMARY KEY, perp REAL, us_price REAL, deviation_pct REAL,"
                " ok INTEGER, note TEXT, ts REAL);"
            )
        for row in rows:
            symbol = str(row.get("symbol"))
            try:
                ticker = self._gw("GET", "/fapi/v1/ticker/24hr", {"symbol": symbol}, signed=False) or {}
                perp = _num(ticker.get("lastPrice"), 0.0) or 0.0
                us_close, _raw = self._us_quote(symbol)
                if not perp or not us_close:
                    continue
                dev = (perp / us_close - 1) * 100
                ok = abs(dev) <= threshold_pct
                note = "" if ok else f"偏离 {dev:+.1f}%，疑似标的映射错误"
                checked += 1
                if not ok:
                    bad.append({"symbol": symbol, "perp": perp, "us": us_close,
                                "deviation_pct": round(dev, 2)})
                    if disable:
                        with self._connect() as conn:
                            conn.execute("UPDATE symbols SET enabled=0 WHERE symbol=?", (symbol,))
                        self._audit("symbol.mapping_error", {"symbol": symbol, "dev": round(dev, 2)})
                with self._connect() as conn:
                    conn.execute(
                        "INSERT OR REPLACE INTO symbol_checks(symbol,perp,us_price,deviation_pct,ok,note,ts)"
                        " VALUES(?,?,?,?,?,?,?)",
                        (symbol, perp, us_close, round(dev, 2), int(ok), note, time.time()),
                    )
            except Exception:  # noqa: BLE001
                continue
        return {"checked": checked, "bad": bad, "ts": time.time()}

    # -- 数据保留（必须在服务进程内执行，否则会产生属主错误的 WAL 文件）----
    def prune_data(self, snapshots_days: int = 14, decisions_days: int = 30,
                   runs_days: int = 90, news_days: int = 90) -> dict[str, int]:
        plan = [("snapshots", snapshots_days), ("signals", snapshots_days),
                ("signal_outcomes", decisions_days), ("decisions", decisions_days),
                ("runs", runs_days), ("news", news_days)]
        removed: dict[str, int] = {}
        with self._connect() as conn:
            for table, days in plan:
                try:
                    cur = conn.execute(f"DELETE FROM {table} WHERE ts < ?",
                                       (time.time() - days * 86400,))
                    removed[table] = cur.rowcount
                except Exception as exc:  # noqa: BLE001
                    removed[table] = -1
                    self._audit("prune.failed", {"table": table, "error": str(exc)[:120]})
        return {"removed": removed, "ts": time.time()}

    # -- 实时对账（独立于调度，成交结束数秒内落库）------------------------
    def reconcile_trades(self) -> dict[str, int]:
        """把交易所真实持仓与 trades 表对齐：平掉的立刻归档，新开的立刻建档。"""
        try:
            positions = self.positions()
        except Exception as exc:  # noqa: BLE001
            self._audit("reconcile.positions_failed", {"error": str(exc)[:120]})
            return {"closed": 0, "created": 0}
        created = 0
        for pos in positions:
            try:
                if self._ensure_trade_for_position(pos):
                    created += 1
            except Exception:  # noqa: BLE001
                continue
        closed = 0
        try:
            closed = self._watch_trades(positions)
        except Exception as exc:  # noqa: BLE001
            self._audit("reconcile.watch_failed", {"error": str(exc)[:120]})
        return {"closed": closed, "created": created}

    def _reconcile_loop(self) -> None:
        """每 5 秒对账一次，与 15 分钟交易调度完全解耦。"""
        self._stop.wait(3)
        while not self._stop.is_set():
            try:
                self.reconcile_trades()
            except Exception:  # noqa: BLE001
                pass
            self._stop.wait(5)

    # -- 运行记录：任务执行 + 每轮推理链 ---------------------------------
    def record_task_run(self, summary: str, steps: list | None = None,
                        status: str = "ok", kind: str = "cron") -> dict[str, Any]:
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS task_runs ("
                " id INTEGER PRIMARY KEY, ts REAL, kind TEXT, status TEXT,"
                " summary TEXT, steps TEXT);"
            )
            cur = conn.execute(
                "INSERT INTO task_runs(ts,kind,status,summary,steps) VALUES(?,?,?,?,?)",
                (time.time(), kind, status, summary[:800],
                 json.dumps(steps or [], ensure_ascii=False)[:6000]),
            )
            return {"id": cur.lastrowid, "ts": time.time()}

    def task_reports(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS task_runs ("
                " id INTEGER PRIMARY KEY, ts REAL, kind TEXT, status TEXT,"
                " summary TEXT, steps TEXT);"
            )
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM task_runs ORDER BY id DESC LIMIT ?", (limit,))]
        for r in rows:
            try:
                r["steps"] = json.loads(r.get("steps") or "[]")
            except Exception:  # noqa: BLE001
                r["steps"] = []
        return rows

    def round_reports(self, limit: int = 8) -> list[dict[str, Any]]:
        """把每轮决策还原成人能读的推理链：扫了什么、谁触发、卡在哪、做了什么。"""
        with self._connect() as conn:
            runs = [dict(r) for r in conn.execute(
                "SELECT * FROM runs ORDER BY ts DESC LIMIT ?", (limit + 1,))]
        out: list[dict[str, Any]] = []
        for i, run in enumerate(runs[:limit]):
            start = float(run["ts"])
            end = float(runs[i - 1]["ts"]) if i > 0 else (start + 900)
            with self._connect() as conn:
                signals = [dict(r) for r in conn.execute(
                    "SELECT symbol, side, basis_pct, quote_volume, triggered, skip_reason"
                    " FROM signals WHERE ts BETWEEN ? AND ? ORDER BY ABS(COALESCE(basis_pct,0)) DESC",
                    (start - 30, start + 60))]
                decisions = [dict(r) for r in conn.execute(
                    "SELECT symbol, side, result, reasons FROM decisions"
                    " WHERE ts BETWEEN ? AND ? ORDER BY id", (start, end))]
                orders = [dict(r) for r in conn.execute(
                    "SELECT symbol, side, position_side, type, qty, price, status, error"
                    " FROM orders WHERE ts BETWEEN ? AND ? ORDER BY id", (start, end))]
                trades = [dict(r) for r in conn.execute(
                    "SELECT symbol, side, exit_price, pnl_net, exit_reason FROM trades"
                    " WHERE exit_ts BETWEEN ? AND ?", (start, end))]
            triggered = [s for s in signals if s.get("triggered")]
            steps: list[str] = []
            steps.append(f"扫描 {run.get('scanned', 0)} 个标的，用时 {run.get('duration_ms', 0)} 毫秒")
            if triggered:
                for s in triggered[:5]:
                    steps.append(
                        f"{s['symbol']} 触发：基差 {float(s.get('basis_pct') or 0):+.2f}%、"
                        f"成交额 {float(s.get('quote_volume') or 0)/1e8:.2f} 亿，方向 {s.get('side')}")
            else:
                steps.append("本轮没有标的达到门槛")
            for d in decisions[:6]:
                verdict = "通过" if d.get("result") == "pass" else "未通过"
                steps.append(f"{d.get('symbol') or '-'} 闸门{verdict}：{(d.get('reasons') or '全部校验通过')[:80]}")
            for o in orders[:6]:
                state = {"NEW": "已提交", "ERROR": "被拒", "FILLED": "已成交"}.get(str(o.get("status")), str(o.get("status")))
                steps.append(f"下单 {o.get('symbol')} {o.get('type')} {state}"
                             + (f"（{str(o.get('error'))[:40]}）" if o.get("error") else ""))
            for t in trades:
                steps.append(f"平仓 {t.get('symbol')} {t.get('exit_reason')} "
                             f"净 {float(t.get('pnl_net') or 0):+.2f} U")
            if run.get("error"):
                steps.append(f"本轮报错：{str(run.get('error'))[:120]}")
            out.append({
                "ts": start, "scanned": run.get("scanned"), "triggered": run.get("triggered"),
                "opened": run.get("opened"), "closed": run.get("closed"),
                "duration_ms": run.get("duration_ms"), "error": run.get("error"),
                "triggered_symbols": [{"symbol": s["symbol"], "side": s.get("side"),
                                       "basis_pct": s.get("basis_pct")} for s in triggered[:5]],
                "steps": steps,
            })
        return out

    # -- 分批减仓：利润落袋，不让单笔回吐 ---------------------------------
    def _scale_out(self, positions: list[dict[str, Any]]) -> int:
        done = 0
        for pos in positions:
            q = self._position_quality(pos)
            if q["ratio"] >= SCALEOUT_RATIO or q["upnl"] < SCALEOUT_MIN_PROFIT_U:
                continue
            qty = self._pos_qty(pos)
            half = _round_qty(qty / 2, MIN_QTY)
            if half <= 0:
                continue
            try:
                with self._connect() as conn:
                    conn.execute("UPDATE trades SET note='scale_out' WHERE symbol=? AND side=?"
                                 " AND exit_ts IS NULL", (q["symbol"], q["side"]))
                self._close_position(q["symbol"], q["side"], half)
                self._audit("scale_out", {"symbol": q["symbol"], "qty": half, "ratio": q["ratio"]})
                with self._connect() as conn:
                    conn.execute(
                        "INSERT INTO decisions(ts,symbol,side,result,reasons,snapshot) VALUES(?,?,?,?,?,?)",
                        (time.time(), q["symbol"], q["side"], "scale_out",
                         f"分批减仓：剩余空间比 {q['ratio']} < {SCALEOUT_RATIO}、浮盈 {q['upnl']:+.2f} U，平掉一半锁定利润",
                         json.dumps(q, ensure_ascii=False)))
                done += 1
            except Exception as exc:  # noqa: BLE001
                self._audit("scale_out.failed", {"symbol": q["symbol"], "error": str(exc)[:120]})
        return done

    # -- 换仓：机会成本比较 ----------------------------------------------
    def _position_quality(self, pos: dict[str, Any]) -> dict[str, Any]:
        """量化一个持仓的「性价比」：还剩下多少空间 / 还要承担多少风险。"""
        mark = _num(pos.get("mark_price"), 0.0) or 0.0
        tp = _num(pos.get("tp_price"), 0.0) or 0.0
        sl = _num(pos.get("stop_price"), 0.0) or 0.0
        room_tp = abs(tp - mark) / mark * 100 if tp and mark else 0.0
        room_sl = abs(sl - mark) / mark * 100 if sl and mark else 0.0
        ratio = room_tp / room_sl if room_sl else 0.0
        return {"symbol": str(pos.get("symbol")), "side": str(pos.get("side")),
                "room_tp_pct": round(room_tp, 2), "room_sl_pct": round(room_sl, 2),
                "ratio": round(ratio, 2), "upnl": _num(pos.get("upnl"), 0.0) or 0.0}

    @staticmethod
    def _pos_qty(pos: dict) -> float:
        """兼容交易所字段：positionAmt / position_amt 都认，避免取到 0 导致换仓失效。"""
        for key in ("positionAmt", "position_amt", "positionAmount"):
            if pos.get(key) is not None:
                return abs(_num(pos.get(key), 0.0) or 0.0)
        return 0.0

    def _try_rotation(self, candidates: list[dict[str, Any]],
                      positions: list[dict[str, Any]], dry_run: bool = False
                      ) -> dict[str, Any] | None:
        """用最强候选替换最弱持仓。dry_run=True 只评估不执行。"""
        if not candidates or not positions:
            return None
        with self._connect() as conn:
            open_rows = {str(r["symbol"]): dict(r) for r in conn.execute(
                "SELECT * FROM trades WHERE exit_ts IS NULL")}
        ranked = []
        for pos in positions:
            q = self._position_quality(pos)
            row = open_rows.get(q["symbol"]) or {}
            q["entry_ts"] = float(row.get("entry_ts") or 0)
            q["kind"] = str(row.get("kind") or "")
            ranked.append(q)
        ranked.sort(key=lambda q: q["ratio"])
        weakest = ranked[0]

        best = None
        for cand in candidates:
            # 统一维度：基差信号看 |基差|，盘中信号看目标空间（TP 距离），避免拿 0 去比
            if str(cand.get("signal_kind") or "") == "intraday" or cand.get("reason"):
                entry = float(cand.get("entry") or 0.0) or 0.0
                tp = float(cand.get("tp") or 0.0) or 0.0
                edge = abs(tp - entry) / entry * 100 if entry else 0.0
            else:
                edge = abs(float(cand.get("basis") or 0.0))
            if best is None or edge > best[0]:
                best = (edge, cand)
        if best is None:
            return None
        cand_edge, cand = best
        held_room = float(weakest.get("room_tp_pct") or 0.0)   # 弱仓还剩多少空间可赚
        cand_basis = cand_edge
        held_basis = held_room
        edge_gap = cand_edge - held_room
        cost_pct = 0.12  # 往返成本（手续费 0.1% + 点差/滑点 0.02%）
        hold_sec = time.time() - weakest["entry_ts"] if weakest["entry_ts"] else 1e9
        reasons = []
        if edge_gap < ROTATE_EDGE_GAP:
            reasons.append(f"强度差 {edge_gap:.2f} < {ROTATE_EDGE_GAP}")
        if weakest["ratio"] >= ROTATE_WEAK_RATIO:
            reasons.append(f"弱仓空间比 {weakest['ratio']} ≥ {ROTATE_WEAK_RATIO}")
        if weakest["upnl"] > ROTATE_MAX_PROFIT_U:
            reasons.append(f"弱仓浮盈 {weakest['upnl']:+.2f} 超过 {ROTATE_MAX_PROFIT_U}")
        if hold_sec < ROTATE_MIN_HOLD_SECONDS:
            reasons.append(f"持仓仅 {hold_sec/60:.0f} 分钟，太短不换")
        if edge_gap < cost_pct * ROTATE_COST_MULTIPLE:
            reasons.append(f"强度差不足以覆盖 {ROTATE_COST_MULTIPLE} 倍成本 {cost_pct*ROTATE_COST_MULTIPLE:.2f}%")
        if reasons:
            if not dry_run:
                self._record_skip(None, "换仓评估未执行：" + "；".join(reasons), cand.get("symbol"))
            return ({"dry": True, "would_rotate": False, "candidate": cand.get("symbol"),
                     "weakest": weakest.get("symbol"), "edge": round(cand_edge, 2),
                     "room": round(held_room, 2), "gap": round(edge_gap, 2),
                     "reasons": reasons} if dry_run else None)

        # 换仓也必须过同一套开仓前校验（FIX-20261204-03）：
        # 2026-12-04 之前这里是直接调 _open，止盈冷却/24h 次数/净值止损三条限制形同不存在。
        # 先校验再平弱仓，避免「平了旧仓却开不了新仓」的空窗。
        try:
            ok_gate, gate_why, _gate_snap = self._pre_trade_checks(cand, self.account(), record=False)
        except Exception as exc:  # noqa: BLE001
            ok_gate, gate_why = False, [f"换仓校验异常：{str(exc)[:120]}"]
        if not ok_gate:
            self._record_skip(cand.get("signal_id"),
                              "换仓前校验未通过：" + "；".join(gate_why),
                              cand.get("symbol"), result="rotate_blocked")
            self._audit("rotate.gate_blocked",
                        {"candidate": cand.get("symbol"), "reasons": gate_why,
                         "weakest": weakest.get("symbol")})
            return ({"dry": True, "would_rotate": False, "reasons": gate_why} if dry_run else None)

        # 先平弱仓，再开强仓
        qty_now = 0.0
        for pos in positions:
            if str(pos.get("symbol")) == weakest["symbol"]:
                qty_now = self._pos_qty(pos)
                break
        if not qty_now:
            if not dry_run:
                self._record_skip(None, f"换仓中止：{weakest['symbol']} 数量为 0", cand.get("symbol"))
            return ({"dry": True, "would_rotate": False, "reasons": [f"{weakest['symbol']} 数量为 0"]}
                    if dry_run else None)
        try:
            with self._connect() as conn:
                conn.execute("UPDATE trades SET note='rotate' WHERE symbol=? AND side=?"
                             " AND exit_ts IS NULL", (weakest["symbol"], weakest["side"]))
            self._close_position(weakest["symbol"], weakest["side"], qty_now)
        except Exception as exc:  # noqa: BLE001
            self._audit("rotate.close_failed", {"symbol": weakest["symbol"], "error": str(exc)[:120]})
            self._record_skip(None, f"换仓失败：平 {weakest['symbol']} 出错 {exc}", cand.get("symbol"))
            return None
        time.sleep(1.0)
        opened = self._open(cand, self.account())
        detail = {
            "closed": weakest["symbol"], "closed_ratio": weakest["ratio"],
            "opened": cand.get("symbol"), "candidate_basis": round(cand_basis, 2),
            "held_basis": round(held_basis, 2), "edge_gap": round(edge_gap, 2),
            "success": bool(opened),
        }
        self._audit("rotate.executed", detail)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO decisions(ts,symbol,side,result,reasons,snapshot) VALUES(?,?,?,?,?,?)",
                (time.time(), str(cand.get("symbol") or ""), str(cand.get("side") or ""),
                 "rotate", f"换仓：平 {weakest['symbol']}（空间比 {weakest['ratio']}）→ 开 {cand.get('symbol')}"
                           f"（基差 {cand_basis:.2f}% vs {held_basis:.2f}%）",
                 json.dumps(detail, ensure_ascii=False)))
        return detail

    def _plan_rows(self, limit: int = 6,
                   account: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """按最新一次扫描给出可直接下单的计划（不含下单动作）。"""
        with self._connect() as conn:
            last_ts = conn.execute("SELECT MAX(ts) FROM signals").fetchone()[0]
            if not last_ts:
                return []
            rows = [dict(r) for r in conn.execute(
                "SELECT s.symbol, s.sector, s.side, s.basis_pct, s.quote_volume, s.funding_apr,"
                " s.triggered, s.skip_reason, f.tp_pct, f.sl_pct"
                " FROM signals s LEFT JOIN symbols f ON f.symbol = s.symbol"
                " WHERE s.ts = ? AND s.triggered = 1 ORDER BY ABS(COALESCE(s.basis_pct,0)) DESC LIMIT ?",
                (last_ts, limit))]
            marks = {r["symbol"]: r["perp_last"] for r in conn.execute(
                "SELECT symbol, perp_last FROM snapshots WHERE ts = ?", (last_ts,))}
            # 兜底：本次没有快照的标的取最近一次有效价，避免计划里出现 0.00
            for r in conn.execute(
                    "SELECT symbol, perp_last FROM snapshots WHERE perp_last IS NOT NULL"
                    " AND symbol NOT IN (SELECT symbol FROM snapshots WHERE ts = ?)"
                    " GROUP BY symbol HAVING ts = MAX(ts)", (last_ts,)):
                marks.setdefault(r["symbol"], r["perp_last"])
        account = self.account() if account is None else account
        equity = _num(account.get("totalMarginBalance"), 0.0) or 0.0
        out = []
        for r in rows:
            entry = _num(marks.get(r["symbol"]), 0.0) or 0.0
            if entry <= 0:
                continue          # 没有可用价格就不给计划，免得出现 0.00 的假计划
            sl_pct = float(r.get("sl_pct") or SL_PCT)
            tp_pct = float(r.get("tp_pct") or TP_PCT)
            notional = min(equity * RISK_PER_TRADE_PCT / 100 / (sl_pct / 100), equity * POSITION_MULT)
            qty = _round_qty(notional / entry, MIN_QTY) if entry else 0.0
            long_side = r["side"] == "LONG"
            out.append({
                "symbol": r["symbol"], "sector": r["sector"], "side": r["side"],
                "basis_pct": r["basis_pct"], "volume": r["quote_volume"], "funding": r["funding_apr"],
                "entry": round(entry, 4),
                "tp": round(entry * (1 + tp_pct / 100 if long_side else 1 - tp_pct / 100), 4),
                "sl": round(entry * (1 - sl_pct / 100 if long_side else 1 + sl_pct / 100), 4),
                "qty": qty, "margin": round(qty * entry / LEVERAGE, 2),
                "risk_u": round(qty * entry * sl_pct / 100, 2),
                "skip_reason": r.get("skip_reason"),
                "status": "已拦截" if (r.get("skip_reason") or "").strip() else "可开",
            })
        return out

    def _last_run_info(self) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT ts, scanned, triggered, opened, closed, error, duration_ms"
                " FROM runs ORDER BY ts DESC LIMIT 1").fetchone()
        return dict(row) if row else {}

    def _btc_volatility(self) -> dict[str, Any]:
        """BTC 24 小时涨跌幅，用于识别极端行情。"""
        try:
            t = self._gw("GET", "/fapi/v1/ticker/24hr", {"symbol": BTC_SYMBOL}, signed=False) or {}
            pct = float(t.get("priceChangePercent") or 0)
            return {"pct": round(pct, 2), "extreme": abs(pct) >= EXTREME_BTC_MOVE_PCT}
        except Exception:  # noqa: BLE001
            return {"pct": 0.0, "extreme": False}

    _BTC_CACHE: dict[str, tuple[float, float]] = {"ts": (0.0, 0.0)}

    def _btc_24h_pct(self) -> float:
        """BTC 24 小时涨跌幅（%，60 秒缓存），用于极端行情模式。"""
        ts, val = self._BTC_CACHE["ts"]
        if time.time() - ts < 60:
            return val
        try:
            tk = self._gw("GET", "/fapi/v1/ticker/24hr", {"symbol": "BTCUSDT"}, signed=False)
            val = float(tk.get("priceChangePercent") or 0.0)
        except Exception:  # noqa: BLE001
            val = 0.0
        type(self)._BTC_CACHE["ts"] = (time.time(), val)
        return val

    def _algo_view(self, positions: list[dict[str, Any]] | None = None,
                   algos: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """把交易所的算法单整理成看板可用字段（可复用已有读取结果）。"""
        positions = self.positions() if positions is None else positions
        algos = self.open_algo_orders() if algos is None else algos
        marks = {str(p.get("symbol")): _num(p.get("markPrice"), 0.0)
                 for p in positions}
        out = []
        for a in (algos or []):
            sym = str(a.get("symbol") or "")
            typ = str(a.get("orderType") or a.get("type") or "")
            kind = "止损" if typ == "STOP_MARKET" else ("止盈" if typ == "TAKE_PROFIT_MARKET" else typ)
            trig = _num(a.get("triggerPrice") or a.get("stopPrice"), 0.0)
            mark = marks.get(sym) or 0.0
            out.append({
                "symbol": sym, "kind": kind, "trigger": trig or None,
                "distance_pct": round((trig / mark - 1) * 100, 2) if (mark and trig) else None,
                "status": str(a.get("algoStatus") or a.get("status") or "NEW"),
                "action": "平" + ("多" if str(a.get("positionSide")) == "LONG" else "空"),
            })
        return out

    # -- 多周期方向与关键支撑压力位 --------------------------------------
    def _structure(self, symbol: str) -> dict[str, Any]:
        """返回 4h 方向、1h 时机、以及最近支撑/压力位。"""
        out: dict[str, Any] = {"symbol": symbol}
        try:
            k4 = self._gw("GET", "/fapi/v1/klines",
                          {"symbol": symbol, "interval": "4h", "limit": 120}, signed=False) or []
            k1 = self._gw("GET", "/fapi/v1/klines",
                          {"symbol": symbol, "interval": "1h", "limit": 160}, signed=False) or []
        except Exception as exc:  # noqa: BLE001
            out["error"] = str(exc)[:120]
            return out
        if len(k4) < 30 or len(k1) < 40:
            out["error"] = "K 线不足"
            return out

        closes4 = [float(k[4]) for k in k4]
        ema4 = _ema_calc(closes4[-40:], HTF_DIRECTION_EMA)
        slope4 = (ema4 - _ema_calc(closes4[-46:-6], HTF_DIRECTION_EMA)) / ema4 * 100 if len(closes4) >= 46 else 0.0
        px4 = closes4[-1]
        if px4 > ema4 and slope4 > 0.05:
            direction = 1
        elif px4 < ema4 and slope4 < -0.05:
            direction = -1
        else:
            direction = 0
        out["htf"] = {"ema20_4h": round(ema4, 4), "price_4h": round(px4, 4),
                      "slope_pct": round(slope4, 3), "direction": direction}

        closes1 = [float(k[4]) for k in k1]
        ema9 = _ema_calc(closes1[-30:], MTF_TIMING[0])
        ema21 = _ema_calc(closes1[-60:], MTF_TIMING[1])
        timing = 1 if closes1[-1] > ema9 > ema21 else (-1 if closes1[-1] < ema9 < ema21 else 0)
        out["mtf"] = {"ema9_1h": round(ema9, 4), "ema21_1h": round(ema21, 4), "timing": timing}

        # 摆动高低点：左右各 2 根确认
        def pivots(bars: list) -> tuple[list[float], list[float]]:
            highs, lows = [], []
            for i in range(2, len(bars) - 2):
                h = float(bars[i][2])
                l = float(bars[i][3])
                if h >= max(float(bars[i-1][2]), float(bars[i-2][2]), float(bars[i+1][2]), float(bars[i+2][2])):
                    highs.append(h)
                if l <= min(float(bars[i-1][3]), float(bars[i-2][3]), float(bars[i+1][3]), float(bars[i+2][3])):
                    lows.append(l)
            return highs, lows

        price = closes4[-1]
        highs, lows = pivots(k4[-80:])
        highs1, lows1 = pivots(k1[-120:])
        all_highs = highs + highs1
        all_lows = lows + lows1
        resistances = sorted([h for h in all_highs if h > price * 1.0005])
        supports = sorted([l for l in all_lows if l < price * 0.9995], reverse=True)
        nearest_res = resistances[0] if resistances else None
        nearest_sup = supports[0] if supports else None
        out["levels"] = {
            "price": round(price, 4),
            "resistance": round(nearest_res, 4) if nearest_res else None,
            "support": round(nearest_sup, 4) if nearest_sup else None,
            "room_up_pct": round((nearest_res / price - 1) * 100, 2) if nearest_res else None,
            "room_down_pct": round((1 - nearest_sup / price) * 100, 2) if nearest_sup else None,
        }
        return out

    # -- 空头方向闸 ------------------------------------------------------
    def _market_regime(self) -> dict[str, Any]:
        """用 QQQ 当日涨跌判断大盘方向（qt.gtimg.cn，GBK 编码）。"""
        out = {"qqq_pct": None, "trend": 0}
        try:
            raw = urllib.request.urlopen(
                urllib.request.Request("https://qt.gtimg.cn/q=usQQQ",
                                       headers={"User-Agent": "Mozilla/5.0"}),
                timeout=8).read().decode("gbk", "replace")
            fields = raw.split('"')[1].split("~")
            cur, prev = float(fields[3]), float(fields[4])
            pct = (cur / prev - 1) * 100 if prev else 0.0
            out["qqq_pct"] = round(pct, 3)
            out["trend"] = -1 if pct <= -0.3 else (1 if pct >= 0.3 else 0)
        except Exception as exc:  # noqa: BLE001
            out["error"] = str(exc)[:120]
        return out

    def _short_gate(self, symbol: str, row: dict[str, Any] | None) -> tuple[bool, list[str], dict]:
        """判断这笔空单是否有足够理由。返回 (是否允许, 命中的确认项, 快照)。"""
        hits: list[str] = []
        snap: dict[str, Any] = {"symbol": symbol}
        row = row or {}

        # 1) 套利盘主导：基差够大且资金费率拥挤
        basis = abs(float(row.get("basis") or 0.0))
        funding = abs(float(row.get("funding") or 0.0))
        snap["arbitrage"] = {"basis": round(basis, 2), "funding_apr": round(funding, 0)}
        if basis >= BASIS_THRESHOLD and funding >= 100:
            hits.append(f"套利盘主导（基差 {basis:.2f}%、费率年化 {funding:.0f}%）")

        # 2)(4) 重大利空 / 公司暴雷
        try:
            news = self.news_recent(60)
        except Exception:  # noqa: BLE001
            news = []
        try:
            from .trading_extra import COMPANY_MAP as company_map
            rev = {v + "USDT": k for k, v in company_map.items()}
        except Exception:  # noqa: BLE001
            rev = {}
        keyword = rev.get(symbol, "")
        cutoff6 = time.time() - 6 * 3600
        for item in news:
            if float(item.get("ts") or 0) < cutoff6:
                continue
            if int(item.get("importance") or 0) < 3:
                continue
            title = str(item.get("title") or "")
            if keyword and keyword.lower() not in title.lower():
                continue
            if int(item.get("sentiment") or 0) < 0:
                hits.append(f"重大利空（{title[:36]}）")
                break
        for item in news:
            if float(item.get("ts") or 0) < time.time() - 24 * 3600:
                continue
            title = str(item.get("title") or "")
            if keyword and keyword.lower() not in title.lower():
                continue
            if any(w in title for w in SHORT_BLOWUP_WORDS):
                hits.append(f"公司暴雷（{title[:36]}）")
                break
        try:
            evs = self._upcoming_events(symbol, hours=24)
            if evs:
                hits.append(f"24 小时内事件（{evs[0].get('kind')}）")
        except Exception:  # noqa: BLE001
            pass

        # 3) 板块走弱
        try:
            ks = self._gw("GET", "/fapi/v1/klines",
                          {"symbol": symbol, "interval": "15m", "limit": 2}, signed=False) or []
            move = (float(ks[-1][4]) / float(ks[-2][1]) - 1) * 100 if len(ks) >= 2 else 0.0
            snap["move_15m"] = round(move, 2)
            if move <= -0.5:
                hits.append(f"本标的 15m {move:+.2f}% 走弱")
        except Exception:  # noqa: BLE001
            pass

        # 5) 大盘下行
        regime = self._market_regime()
        snap["market"] = regime
        if regime["trend"] < 0:
            hits.append(f"大盘下行（QQQ {regime['qqq_pct']:+.2f}%）")

        allowed = bool(hits) or not SHORT_CONFIRM_REQUIRED
        return allowed, hits, snap

    # -- 板块离散度：动量腿 / 回归腿 --------------------------------
    def _sector_gap_layer(self, rows: list[dict[str, Any]]) -> int:
        """同质配对内的板块离散度：按拥挤度自动在动量腿与回归腿之间切换。

        休市时段关闭：此时 d 是两个「开盘跳空预期」之差，不是真实错价。
        """
        if self._us_session() == "closed":
            return 0
        index = {str(r.get("symbol")): r for r in rows if not r.get("error")}
        seen: set[tuple[str, str]] = set()
        hits = 0
        for a, b in RV_PAIRS:
            pair = tuple(sorted((a, b)))
            if pair in seen:
                continue
            seen.add(pair)
            ra, rb = index.get(a), index.get(b)
            if not ra or not rb:
                continue
            if ra.get("basis_pct") is None or rb.get("basis_pct") is None:
                continue
            if ra.get("triggered") or rb.get("triggered"):
                continue
            vol_ok = (float(ra.get("quote_volume") or 0) >= VOLUME_MIN
                      and float(rb.get("quote_volume") or 0) >= VOLUME_MIN)
            if not vol_ok:
                continue

            d = float(ra["basis_pct"]) - float(rb["basis_pct"])
            rich, poor = (ra, rb) if d > 0 else (rb, ra)
            funding_apr = max(abs(float(ra.get("funding_apr") or 0)),
                              abs(float(rb.get("funding_apr") or 0)))
            crowded = funding_apr >= 100

            rel = 0.0
            try:
                ka = self._gw("GET", "/fapi/v1/klines",
                              {"symbol": a, "interval": "1d", "limit": 21}, signed=False) or []
                kb = self._gw("GET", "/fapi/v1/klines",
                              {"symbol": b, "interval": "1d", "limit": 21}, signed=False) or []
                if len(ka) >= 21 and len(kb) >= 21:
                    rel = ((float(ka[-1][4]) / float(ka[0][1]))
                           - (float(kb[-1][4]) / float(kb[0][1]))) * 100
            except Exception:  # noqa: BLE001
                rel = 0.0

            try:
                km = self._gw("GET", "/fapi/v1/klines",
                              {"symbol": rich["symbol"], "interval": "15m", "limit": 3}, signed=False) or []
                move = (float(km[-1][4]) / float(km[-2][1]) - 1) * 100 if len(km) >= 2 else 0.0
            except Exception:  # noqa: BLE001
                move = 0.0

            same_direction = (rel > 0) == (d > 0)
            tag = None
            target = None
            reason = ""

            if crowded:
                # 拥挤 → 回归：只做「已经走平」的那一方
                if abs(d) < SECTOR_GAP_ABS_MIN:
                    continue
                if abs(move) >= 1.0:
                    continue
                target = "SHORT" if d > 0 else "LONG"
                tag, reason = "sector_reversion", (
                    f"回归腿：{rich['symbol']} 基差高出 {abs(d):.2f}pct、"
                    f"费率拥挤（{funding_apr:.0f}% 年化）、15m 已走平 {move:+.2f}%"
                )
                node = rich
            else:
                # 不拥挤 → 动量腿（强者恒强），要求方向与 20 日相对强度一致
                if abs(d) < SECTOR_GAP_MOMENTUM_MIN or not same_direction:
                    continue
                if abs(rel) < SECTOR_GAP_REL_MIN:
                    continue
                if move * (1 if d > 0 else -1) <= 0:
                    continue  # 领先者当下没在涨，动量不成立
                node = rich
                target = "LONG" if d > 0 else "SHORT"
                tag, reason = "sector_momentum", (
                    f"动量腿：{rich['symbol']} 基差高出 {abs(d):.2f}pct、20 日相对强 {rel:+.1f}%、"
                    f"费率不拥挤（{funding_apr:.0f}%）、15m {move:+.2f}%"
                )

            if not tag or not target or node is None:
                continue
            if node.get("signal_kind"):
                continue
            node["side"] = target
            node["triggered"] = True
            node["signal_kind"] = tag
            node["skip_reason"] = reason
            hits += 1
        return hits

    # -- 事件驱动：顺势腿（默认）/ 反转腿（例外）---------------------
    def _event_reversal_layer(self, rows: list[dict[str, Any]]) -> int:
        """重要新闻 + 短时异动。默认顺势抢先手，只有「砸过头」才反手抢回归。"""
        try:
            from .trading_extra import COMPANY_MAP as company_map  # 延迟导入避免循环依赖
        except Exception:  # noqa: BLE001
            company_map = {}
        try:
            news = self.news_recent(40)
        except Exception:  # noqa: BLE001
            return 0
        cutoff = time.time() - EVENT_WINDOW_MIN * 60
        hot: dict[str, dict] = {}
        for item in news:
            if float(item.get("ts") or 0) < cutoff:
                continue
            if int(item.get("importance") or 0) < 3:
                continue
            text = str(item.get("title") or "")
            for name, ticker in (company_map or {}).items():
                symbol = ticker + "USDT"
                if name.lower() in text.lower():
                    hot.setdefault(symbol, {
                        "title": text[:80],
                        "senti": int(item.get("sentiment") or 0),
                        "ts": float(item.get("ts") or 0),
                    })
        if not hot:
            return 0
        index = {str(r.get("symbol")): r for r in rows}
        hits = 0
        for symbol, info in hot.items():
            row = index.get(symbol)
            if not row or row.get("triggered"):
                continue
            try:
                ks = self._gw("GET", "/fapi/v1/klines",
                              {"symbol": symbol, "interval": "5m", "limit": 4}, signed=False) or []
                if len(ks) < 3:
                    continue
                move = (float(ks[-2][4]) / float(ks[-2][1]) - 1) * 100
            except Exception:  # noqa: BLE001
                continue

            senti = info["senti"]
            crowded = False
            try:
                premium = self._gw("GET", "/fapi/v1/premiumIndex", {"symbol": symbol}, signed=False) or {}
                crowded = abs(float(premium.get("lastFundingRate") or 0) * 3 * 365 * 100) >= 100
            except Exception:  # noqa: BLE001
                pass

            # 反转腿：已经砸过头（|move| ≥ 2%）且方向与新闻一致 → 抢回归
            if abs(move) >= EVENT_OVERREACT_MOVE and (move > 0) == (senti > 0):
                side = "SHORT" if move > 0 else "LONG"
                tag = "event_reversal"
                why = (f"反转腿：5 分钟 {move:+.2f}% 与新闻情绪 {senti:+d} 同向且过热，"
                       f"抢回归｜{info['title']}")
                row["tp_pct"] = EVENT_REVERSAL_TP
                row["sl_pct"] = EVENT_REVERSAL_SL
            else:
                # 顺势腿：还没跑完（|move| < 0.8%）时顺着新闻方向抢
                if abs(move) >= EVENT_MOMENTUM_MAX_MOVE or senti == 0:
                    continue
                side = "LONG" if senti > 0 else "SHORT"
                tag = "event_momentum"
                why = (f"顺势腿：新闻情绪 {senti:+d}，5 分钟仅 {move:+.2f}%（还没跑完），"
                       f"抢先手｜{info['title']}")
                row["tp_pct"] = float(row.get("tp_pct") or 2.0)
                row["sl_pct"] = float(row.get("sl_pct") or 1.5)
            if crowded and tag == "event_momentum":
                continue  # 费率极端拥挤时，不追情绪
            row["side"] = side
            row["triggered"] = True
            row["signal_kind"] = tag
            row["skip_reason"] = why
            hits += 1
        return hits

    # -- 按腿统计 --------------------------------------------------------
    def stats_legs(self, days: int = 30) -> dict[str, Any]:
        """按信号腿统计：笔数、胜率、平均盈亏、累计盈亏。"""
        since = time.time() - days * 86400
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT COALESCE(kind,'unknown') AS kind, COALESCE(pnl_net, pnl, 0) AS pnl,"
                " COALESCE(slippage_bps, 0) AS slip FROM trades "
                "WHERE exit_ts IS NOT NULL AND exit_ts > ? AND COALESCE(kind,'') <> 'bug'", (since,)
            ).fetchall()
        agg: dict[str, dict[str, Any]] = {}
        for r in rows:
            kind = str(r["kind"])
            pnl = float(r["pnl"] or 0)
            a = agg.setdefault(kind, {"kind": kind, "trades": 0, "wins": 0,
                                      "pnl": 0.0, "best": 0.0, "worst": 0.0})
            a["trades"] += 1
            a["pnl"] += pnl
            a["best"] = max(a["best"], pnl)
            a["worst"] = min(a["worst"], pnl)
            a["_slip_sum"] = a.get("_slip_sum", 0.0) + float(r["slip"] or 0)
            if pnl > 0:
                a["wins"] += 1
        out = []
        for a in agg.values():
            a["win_rate"] = round(a["wins"] / a["trades"] * 100, 1) if a["trades"] else 0.0
            a["avg_slippage_bps"] = round(float(a.get("_slip_sum", 0.0)) / a["trades"], 2) if a["trades"] else 0.0
            a["avg_pnl"] = round(a["pnl"] / a["trades"], 3) if a["trades"] else 0.0
            a["pnl"] = round(a["pnl"], 3)
            out.append(a)
        out.sort(key=lambda x: -x["pnl"])
        return {"days": days, "legs": out}

    def _extreme_mode_reason(self, symbol: str) -> str | None:
        """极端行情模式：BTC 24h 波动 ≥8% 时，暂停加密代理标的新开仓。"""
        if symbol not in CRYPTO_PROXY:
            return None
        pct = self._btc_24h_pct()
        if abs(pct) >= EXTREME_BTC_PCT:
            return (f"极端行情模式：BTC 24h {pct:+.1f}%（阈值 ±{EXTREME_BTC_PCT:.0f}%），"
                    f"{symbol} 属加密代理，暂停开新仓")
        return None

    def _sector_direction_clear(self, sector: str, side: str | None) -> bool:
        """同板块要开第二只时，要求该板块方向足够明确：4h 趋势与信号方向一致。"""
        side = str(side or "").upper()
        if side not in ("LONG", "SHORT"):
            return False
        try:
            with self._connect() as conn:
                syms = [r["symbol"] for r in conn.execute(
                    "SELECT symbol FROM symbols WHERE sector=? AND enabled=1", (sector,))]
        except Exception:  # noqa: BLE001
            return False
        aligned = 0
        checked = 0
        for sym in syms[:4]:
            try:
                info = self._structure(sym)
            except Exception:  # noqa: BLE001
                continue
            direction = int(((info or {}).get("htf") or {}).get("direction") or 0)
            if not direction:
                continue
            checked += 1
            if (direction > 0) == (side == "LONG"):
                aligned += 1
        return checked > 0 and aligned / checked >= 0.6

    def _pre_trade_checks(self, candidate: dict[str, Any], account: dict[str, Any],
                          record: bool = True) -> tuple[bool, list[str], dict]:
        """返回 (是否通过, 失败原因, 决策快照)。每一笔都必须独立过一遍。

        record=False 用于只读诊断（/api/trade/diag/check）：只算不写 decisions，
        否则会留下「pass 却没有成交」的假决策，污染复盘工单的账本一致性校验。
        """
        symbol = str(candidate.get("symbol"))
        side = str(candidate.get("side"))
        entry = float(candidate.get("entry") or 0)
        reasons: list[str] = []
        snapshot: dict[str, Any] = {"symbol": symbol, "side": side, "entry": entry,
                                    "ts": time.time(), "checks": {}}
        # 薄盘分级：点差要求更严、数量减半、同时只允许 1 只
        if symbol in THIN_SYMBOLS:
            try:
                book = self._gw("GET", "/fapi/v1/depth", {"symbol": symbol, "limit": 5}, signed=False)
                bid = float(book["bids"][0][0]); ask = float(book["asks"][0][0])
                sp = (ask - bid) / bid * 100
                snapshot["checks"]["thin_spread"] = round(sp, 3)
                if sp > THIN_SPREAD_MAX:
                    reasons.append(f"薄盘点差 {sp:.3f}% > {THIN_SPREAD_MAX}%")
            except Exception:  # noqa: BLE001
                pass
            held_thin = [str(q.get("symbol")) for q in self.positions()
                         if str(q.get("symbol")) in THIN_SYMBOLS]
            if held_thin and symbol not in held_thin:
                reasons.append(f"薄盘仓位已达上限 1 只（{','.join(held_thin)}）")

        equity = _num(account.get("totalMarginBalance"), 0.0) or 0.0
        # 摩擦控制（2026-12-04）：止盈后 15 分钟不追、同标的 24h 亏损 3 笔停手、总次数 8 笔硬上限、当日净亏达 2 倍预算就停手
        try:
            day_start = time.time() - 24 * 3600
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT exit_reason, exit_ts FROM trades WHERE symbol=? AND exit_ts > ?"
                    " ORDER BY exit_ts DESC LIMIT 1", (symbol, time.time() - 900)).fetchone()
            if row and str(row["exit_reason"]) == "止盈":
                mins = int((time.time() - float(row["exit_ts"])) / 60)
                snapshot["checks"]["tp_cooldown"] = f"{mins} 分钟前刚止盈"
                return False, [f"止盈冷却：{mins} 分钟前刚在该标的止盈，15 分钟内不追同一标的"], snapshot
            with self._connect() as conn:
                cnt = conn.execute(
                    "SELECT COUNT(*) c, COALESCE(SUM(pnl_net),0) p FROM trades"
                    " WHERE symbol=? AND (entry_ts > ? OR exit_ts > ?)",
                    (symbol, day_start, day_start)).fetchone()
                loss = conn.execute(
                    "SELECT COUNT(*) c FROM trades"
                    " WHERE symbol=? AND exit_ts IS NOT NULL AND exit_ts > ?"
                    " AND pnl_net < 0 AND COALESCE(kind,'') NOT IN ('bug','external')",
                    (symbol, day_start)).fetchone()
            loss_cnt = int(loss["c"]) if loss else 0
            if loss_cnt >= 3:
                snapshot["checks"]["daily_loss_count"] = f"24h 已亏损 {loss_cnt} 笔"
                return False, [f"当日该标的已亏损 {loss_cnt} 次（上限 3），不再开新仓"], snapshot
            if cnt and int(cnt["c"]) >= 8:
                snapshot["checks"]["daily_count"] = f"24h 已开 {cnt['c']} 次"
                return False, [f"当日该标的已开 {cnt['c']} 次（硬上限），不再开新仓"], snapshot
            if cnt and float(cnt["p"]) <= -2 * (equity * RISK_PER_TRADE_PCT / 100):
                snapshot["checks"]["daily_loss"] = round(float(cnt["p"]), 3)
                return False, [f"该标的 24h 净亏 {cnt['p']:+.2f} U，已达 2 倍风险预算，当日停手"], snapshot
        except Exception:  # noqa: BLE001
            pass

        # 止损冷却：半小时内刚被止损的标的，不立刻反手再进（避免来回被打）
        try:
            with self._connect() as conn:
                hot = conn.execute(
                    "SELECT exit_ts FROM trades WHERE symbol=? AND exit_ts IS NOT NULL"
                    " AND exit_reason='止损' AND exit_ts > ? ORDER BY exit_ts DESC LIMIT 1",
                    (symbol, time.time() - 1800)).fetchone()
            if hot:
                mins = int((time.time() - float(hot["exit_ts"])) / 60)
                snapshot["checks"]["stop_cooldown"] = f"{mins} 分钟前刚止损"
                return False, [f"止损冷却：{mins} 分钟前刚在该标的止损，30 分钟内不再开新仓"], snapshot
        except Exception:  # noqa: BLE001
            pass
        extreme = self._extreme_mode_reason(symbol)
        if extreme:
            snapshot["checks"]["extreme_mode"] = extreme
            return False, [extreme], snapshot

        available = _num(account.get("availableBalance"), 0.0) or 0.0
        # 与 _open 共用同一定仓口径（FIX-20261204-01）：快照里记的名义必须等于实际下单名义
        plan = _size_plan(equity, float(candidate.get("sl_pct") or SL_PCT))
        notional = plan["notional"]
        required = notional / LEVERAGE * 1.02
        snapshot["checks"]["sizing"] = {**plan, "required_margin": round(required, 2),
                                        "available": available}
        if available < required:
            reasons.append(f"可用 {available:.2f} < 需要 {required:.2f}")

        positions = self.positions()
        same = [p for p in positions if str(p.get("symbol")) == symbol]
        snapshot["checks"]["existing_position"] = len(same)
        if same:
            # 不是一刀切拒绝：只有在「顺势加强」时才允许同一标的分批加仓一次
            held_basis = 0.0
            for pos in same:
                with self._connect() as conn2:
                    r2 = conn2.execute(
                        "SELECT ABS(COALESCE(basis_pct,0)) v FROM signals WHERE symbol=?"
                        " ORDER BY id DESC LIMIT 1", (symbol,)).fetchone()
                held_basis = max(held_basis, float(r2["v"]) if r2 else 0.0)
            add_basis = abs(float(candidate.get("basis") or 0.0))
            in_profit = all((float(p.get("upnl") or 0) > 0) for p in same)
            allow_add = (len(same) == 1 and len(positions) < MAX_POSITIONS
                         and in_profit and add_basis >= held_basis + 0.8)
            snapshot["checks"]["add_on"] = {"held_basis": round(held_basis, 2),
                                            "new_basis": round(add_basis, 2),
                                            "in_profit": in_profit, "allowed": allow_add}
            if not allow_add:
                reasons.append(f"{symbol} 已有持仓且不满足顺势加仓条件")

        limit = MAX_POSITIONS
        snapshot["checks"]["positions"] = len(positions)
        if len(positions) >= limit:
            reasons.append(f"持仓数 {len(positions)} 已达上限 {limit}")

        # 基差/资金费性价比：基差必须显著大于持有期内要付的资金费，否则边际被吃光
        try:
            basis_now = float(candidate.get("basis") or 0.0)
            funding_8h = abs(float(candidate.get("funding") or 0.0)) / 3 / 365
            if basis_now and funding_8h:
                ratio = abs(basis_now) / funding_8h
                snapshot["checks"]["basis_funding_ratio"] = round(ratio, 2)
                if ratio < MIN_BASIS_FUNDING_RATIO:
                    reasons.append(f"基差/资金费比 {ratio:.1f} < {MIN_BASIS_FUNDING_RATIO}（价差被资金费磨掉）")
        except Exception:  # noqa: BLE001
            pass

        # 盘口深度与不平衡：用前 5 档合计名义判断，避免单笔挂单把 1 档比例扭曲
        try:
            depth = self._gw("GET", "/fapi/v1/depth", {"symbol": symbol, "limit": 5}, signed=False) or {}
            bids = depth.get("bids") or []
            asks = depth.get("asks") or []
            bid_notional = sum(float(px) * float(qty) for px, qty in bids[:5])
            ask_notional = sum(float(px) * float(qty) for px, qty in asks[:5])
            bid = float(bids[0][0]) if bids else 0.0
            ask = float(asks[0][0]) if asks else 0.0
            book_notional = bid_notional + ask_notional
            total = bid_notional + ask_notional
            imb = (bid_notional - ask_notional) / total if total else 0.0
            snapshot["checks"]["book"] = {"notional_5lvl": round(book_notional, 1),
                                          "imbalance_5lvl": round(imb, 3)}
            if book_notional and book_notional < MIN_BOOK_NOTIONAL:
                reasons.append(f"盘口太薄（一档合计 {book_notional:.0f} U）")
            if abs(imb) > MAX_BOOK_IMBALANCE:
                reasons.append(f"盘口单边挂单异常（不平衡 {imb:+.2f}）")
        except Exception:  # noqa: BLE001
            pass

        # 点差过滤：买卖价差过宽，一次进出的滑点就把 1.5% 止损吃掉一截
        try:
            book = self._gw("GET", "/fapi/v1/ticker/bookTicker", {"symbol": symbol}, signed=False) or {}
            bid = float(book.get("bidPrice") or 0)
            ask = float(book.get("askPrice") or 0)
            if bid > 0 and ask > 0:
                mid = (bid + ask) / 2
                spread_pct = (ask - bid) / mid * 100
                snapshot["checks"]["spread_pct"] = round(spread_pct, 4)
                if spread_pct > MAX_SPREAD_PCT:
                    reasons.append(f"点差 {spread_pct:.3f}% > {MAX_SPREAD_PCT}%")
        except Exception as exc:  # noqa: BLE001
            snapshot["checks"]["spread_pct"] = f"err:{str(exc)[:40]}"

        # 量价确认：最近 5 分钟成交额相对 24h 均值太冷，说明无人接力
        try:
            ratio = self._volume_confirm(symbol)
            snapshot["checks"]["volume_ratio_5m"] = ratio
            if ratio < 0.3:
                reasons.append(f"量能不配合（5m 量能仅 24h 均值的 {ratio:.2f} 倍）")
        except Exception:  # noqa: BLE001
            pass

        # 时段约束：盘外（暗盘）报价噪声大，只允许回归腿，不做动量追势
        session = self._us_session()
        snapshot["checks"]["session"] = session
        if session != "rth" and str(candidate.get("signal_kind") or "") == "sector_momentum":
            reasons.append(f"盘外（{session}）不做动量腿")

        # 多周期方向 + 关键位攻防（4h 定方向、1h 定时机、15m 定买点）
        try:
            st = self._structure(symbol)
            snapshot["checks"]["structure"] = st
            htf = st.get("htf") or {}
            mtf = st.get("mtf") or {}
            lv = st.get("levels") or {}
            direction = int(htf.get("direction") or 0)
            timing = int(mtf.get("timing") or 0)
            if side == "LONG":
                if direction < 0:
                    reasons.append("4h 方向向下，禁止逆势做多")
                if timing < 0:
                    reasons.append("1h 结构向下，入场时机不对")
                room = lv.get("room_up_pct")
                if room is not None and room < MIN_ROOM_PCT:
                    reasons.append(f"距上方压力仅 {room:.2f}%，空间不足")
                if room is not None and room < LEVEL_PROXIMITY_PCT * 4 and timing <= 0:
                    reasons.append("贴近压力且 1h 无上行动能，转折风险")
            else:
                if direction > 0:
                    pass  # 由空头闸负责（大盘/板块/利空确认），这里只做结构提示
                room = lv.get("room_down_pct")
                if room is not None and room < MIN_ROOM_PCT:
                    reasons.append(f"距下方支撑仅 {room:.2f}%，空间不足")
                if room is not None and room < LEVEL_PROXIMITY_PCT * 4 and timing >= 0:
                    reasons.append("贴近支撑且 1h 无下行动能，转折风险")

            # 用关键位修正止盈止损：止损放关键位外侧、止盈收在关键位内侧
            entry = float(candidate.get("entry") or 0) or float(lv.get("price") or 0)
            if entry:
                if side == "LONG":
                    sup = lv.get("support")
                    res = lv.get("resistance")
                    if sup:
                        sl_price = sup * (1 - SL_BUFFER_PCT / 100)
                        candidate["sl_pct"] = round(min(float(candidate.get("sl_pct") or SL_PCT),
                                                        max((entry - sl_price) / entry * 100, SL_MIN_PCT)), 2)
                    if res:
                        tp_price = res * (1 - TP_BUFFER_PCT / 100)
                        candidate["tp_pct"] = round(max(min(float(candidate.get("tp_pct") or TP_PCT),
                                                            (tp_price - entry) / entry * 100), TP_MIN_PCT), 2)
                else:
                    sup = lv.get("support")
                    res = lv.get("resistance")
                    if res:
                        sl_price = res * (1 + SL_BUFFER_PCT / 100)
                        candidate["sl_pct"] = round(min(float(candidate.get("sl_pct") or SL_PCT),
                                                        max((sl_price - entry) / entry * 100, SL_MIN_PCT)), 2)
                    if sup:
                        tp_price = sup * (1 + TP_BUFFER_PCT / 100)
                        candidate["tp_pct"] = round(max(min(float(candidate.get("tp_pct") or TP_PCT),
                                                            (entry - tp_price) / entry * 100), TP_MIN_PCT), 2)
                snapshot["checks"]["levels_adjusted"] = {"tp_pct": candidate.get("tp_pct"),
                                                        "sl_pct": candidate.get("sl_pct")}
        except Exception as exc:  # noqa: BLE001
            snapshot["checks"]["structure"] = {"error": str(exc)[:120]}

        # 极端行情闸：BTC 单日大幅波动时，加密代理标的的基差与 beta 都不可靠，只平不开
        if symbol in CRYPTO_BETA_SYMBOLS:
            vol = self._btc_volatility()
            snapshot["checks"]["btc_volatility"] = vol
            if vol.get("extreme"):
                reasons.append(f"加密极端行情（BTC 24h {vol['pct']:+.2f}%），加密代理标的暂停开仓")

        # 空头方向闸：做空必须有明确理由（套利/利空/板块弱/暴雷/大盘下行）
        if side == "SHORT":
            allowed, hits, gate_snap = self._short_gate(symbol, candidate)
            snapshot["checks"]["short_gate"] = {"allowed": allowed, "hits": hits,
                                                "detail": gate_snap}
            if not allowed:
                reasons.append("空头未获确认（无套利空间/无利空/板块不弱/大盘未跌）→ 只做多")

        # 卫星仓位限制：二线标的同一时间最多 1 个
        if symbol not in CORE_SYMBOLS:
            satellites = [p for p in positions if str(p.get("symbol")) not in CORE_SYMBOLS]
            snapshot["checks"]["satellites"] = len(satellites)
            if len(satellites) >= MAX_SATELLITE_POSITIONS:
                reasons.append(f"卫星仓位已达上限 {MAX_SATELLITE_POSITIONS} 个（{','.join(str(p.get('symbol')) for p in satellites)}）")

        # 板块分散：同板块已有持仓则不再开，避免同涨同跌
        try:
            with self._connect() as conn:
                rows = {r["symbol"]: r["sector"] for r in conn.execute("SELECT symbol, sector FROM symbols")}
            sector = rows.get(symbol, "未分类")
            held = [str(p.get("symbol")) for p in positions]
            held_sectors = [rows.get(sym, "未分类") for sym in held]
            same = [sym for sym in held if rows.get(sym, "未分类") == sector]
            snapshot["checks"]["sector"] = {"self": sector, "held": sorted(set(held_sectors)),
                                            "same_count": len(same)}
            # 同板块最多 2 只；要开第二只，必须该板块多空方向足够明确（趋势与 4h 同向）
            if len(same) >= 2:
                reasons.append(f"板块 {sector} 已有 {len(same)} 只持仓，达到同板块上限 2")
            elif len(same) == 1:
                try:
                    trend_ok = self._sector_direction_clear(sector, candidate.get("side"))
                except Exception:  # noqa: BLE001
                    trend_ok = False
                snapshot["checks"]["sector"]["second_leg"] = trend_ok
                if not trend_ok:
                    reasons.append(f"板块 {sector} 已有 1 只，第二只要求方向明确（趋势与 4h 同向）")
        except Exception:  # noqa: BLE001
            pass

        mark = entry or 0.0
        try:
            ticker = self._gw("GET", "/fapi/v1/ticker/24hr", {"symbol": symbol}, signed=False) or {}
            vol = _num(ticker.get("quoteVolume"), 0.0) or 0.0
            snapshot["checks"]["volume"] = vol
            vol_floor = 15_000_000.0 if symbol in THIN_SYMBOLS else VOLUME_MIN
            snapshot["checks"]["volume"] = {"vol": round(vol, 0), "floor": vol_floor}
            if vol < vol_floor:
                reasons.append(f"成交额 {vol:.0f} < {vol_floor:.0f}")
        except Exception as exc:  # noqa: BLE001
            reasons.append(f"行情获取失败 {exc}")

        card = self.context_cards()["cards"].get(symbol, {})
        snapshot["checks"]["context"] = card
        if card.get("veto"):
            ev = int(card.get("event") or 0)
            flags = ",".join(card.get("event_flags") or []) or "事件风险"
            # 方向感知：负向事件只拦逆事件方向（做多），顺事件方向（做空）放行
            aligned = (ev < 0 and side == "SHORT") or (ev > 0 and side == "LONG")
            if aligned:
                snapshot["checks"]["veto_pass"] = f"负向事件但方向一致（{flags}）"
            else:
                reasons.append(f"上下文否决（{flags}）")
        bias = int(card.get("bias") or 0)
        if bias and ((bias > 0) != (side == "LONG")):
            reasons.append("方向与上下文偏好冲突")

        try:
            events = self._upcoming_events(symbol, hours=72)
            if events:
                snapshot["checks"]["events"] = events
                reasons.append(f"72 小时内有事件（{events[0].get('kind')}）")
        except Exception:  # noqa: BLE001
            pass

        try:
            ks = self._gw("GET", "/fapi/v1/klines",
                          {"symbol": symbol, "interval": "15m", "limit": 20}, signed=False) or []
            if len(ks) >= 15:
                highs = [float(k[2]) for k in ks[-14:]]
                lows = [float(k[3]) for k in ks[-14:]]
                closes = [float(k[4]) for k in ks[-14:]]
                atr = sum(h - l for h, l in zip(highs, lows)) / len(highs)
                atr_pct = atr / closes[-1] * 100 if closes[-1] else 0.0
                snapshot["checks"]["atr_pct_15m"] = round(atr_pct, 2)
                # ATR 自适应：止损 1.2×ATR、止盈 1.8×ATR，带上下限
                new_sl = min(max(ATR_SL_MULT * atr_pct, SL_MIN_PCT), SL_MAX_PCT)
                new_tp = min(max(ATR_TP_MULT * atr_pct, TP_MIN_PCT), TP_MAX_PCT)
                candidate["sl_pct"] = round(new_sl, 2)
                candidate["tp_pct"] = round(new_tp, 2)
                snapshot["checks"]["adaptive_tp_sl"] = {"tp_pct": candidate["tp_pct"],
                                                       "sl_pct": candidate["sl_pct"]}
                if atr_pct > 3.0:
                    reasons.append(f"15m ATR {atr_pct:.2f}% 过大，止损易被扫")
        except Exception:  # noqa: BLE001
            pass

        ok = not reasons
        snapshot["result"] = "pass" if ok else "reject"
        snapshot["reasons"] = reasons
        if not record:
            return ok, reasons, snapshot
        try:
            with self._connect() as conn:
                conn.executescript(
                    "CREATE TABLE IF NOT EXISTS decisions ("
                    " id INTEGER PRIMARY KEY, ts REAL, symbol TEXT, side TEXT,"
                    " result TEXT, reasons TEXT, snapshot TEXT);"
                )
                conn.execute(
                    "INSERT INTO decisions(ts,symbol,side,result,reasons,snapshot) VALUES(?,?,?,?,?,?)",
                    (time.time(), symbol, side, snapshot["result"],
                     "；".join(reasons)[:400], json.dumps(snapshot, ensure_ascii=False)[:4000]),
                )
        except Exception:  # noqa: BLE001
            pass
        return ok, reasons, snapshot

    def _open(self, candidate: dict[str, Any], account: dict[str, Any]) -> bool:
        equity = _num(account.get("totalMarginBalance"), 0.0) or 0.0
        available = _num(account.get("availableBalance"), 0.0) or 0.0
        symbol = candidate["symbol"]
        side = candidate["side"]
        entry = float(candidate["entry"])
        # 风险预算定仓：单笔最大亏损 = 权益 × 2%，再由止损距离反推名义（FIX-20261204-01 统一口径）
        sl_pct = float(candidate.get("sl_pct") or SL_PCT)
        plan = _size_plan(equity, sl_pct)
        notional = plan["notional"]
        candidate["sizing"] = plan
        required = notional / LEVERAGE * 1.02
        filters = candidate.get("filters") or {}
        step = filters.get("step", MIN_QTY)
        qty = _round_qty(notional / entry, step) if entry else 0.0
        if symbol in THIN_SYMBOLS:      # 薄盘半仓
            qty = _round_qty(max(qty * 0.5, step), step)
        candidate["notional"] = round(qty * entry, 2)
        candidate["margin"] = round(qty * entry / LEVERAGE, 2)
        with self._connect() as conn:
            duplicate = conn.execute(
                "SELECT id FROM trades WHERE source_signal_id=? LIMIT 1", (candidate["signal_id"],)
            ).fetchone()
        if duplicate:
            self._record_skip(candidate["signal_id"], f"跳过 {symbol}：该 signal 已开过仓", symbol, result="open_failed")
            return False
        if available < required:
            self._record_skip(candidate["signal_id"], f"跳过 {symbol}：可用 {available:.2f} < 需要 {required:.2f}", symbol, result="open_failed")
            return False
        if qty < MIN_QTY or qty * entry < MIN_NOTIONAL:
            self._record_skip(candidate["signal_id"], f"跳过 {symbol}：数量 {qty} / 名义 {qty*entry:.2f} 低于最小", symbol, result="open_failed")
            return False
        if len(self.positions()) >= MAX_POSITIONS:
            self._record_skip(candidate["signal_id"], f"跳过 {symbol}：已有 {MAX_POSITIONS} 个持仓", symbol, result="open_failed")
            return False
        # set leverage first
        try:
            self._audit("leverage.write.before", {"symbol": symbol, "leverage": LEVERAGE})
            lev_resp = self._gw("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": LEVERAGE}, signed=True, confirm=True)
            self._audit("leverage.write.after", {"symbol": symbol, "leverage": LEVERAGE, "response": lev_resp})
        except Exception as exc:  # noqa: BLE001
            self._record_skip(candidate["signal_id"], f"杠杆设置失败 {symbol}: {exc}", symbol, result="open_failed")
            return False
        # 用最终确定的百分比重算价格，避免「记录价」与「实际条件单价」不一致
        final_sl_pct = float(candidate.get("sl_pct") or SL_PCT)
        final_tp_pct = float(candidate.get("tp_pct") or TP_PCT)
        # 二次复核（FIX-20261204-01）：定仓时用的是校验前的 sl_pct，
        # 这里按「真正要挂上去的止损距离」再算一次名义，超了就缩量。
        final_plan = _size_plan(equity, final_sl_pct)
        if entry > 0 and qty * entry > final_plan["notional"] + 1e-9:
            shrunk = _round_qty(final_plan["notional"] / entry, step)
            if symbol in THIN_SYMBOLS:
                shrunk = _round_qty(max(shrunk * 0.5, step), step)
            self._audit("sizing.recheck_shrink",
                        {"symbol": symbol, "from": round(qty * entry, 2),
                         "to": round(shrunk * entry, 2), "sl_pct": final_sl_pct,
                         "plan": final_plan})
            qty = shrunk
            candidate["sizing"] = {**final_plan, "rechecked": True}
            candidate["notional"] = round(qty * entry, 2)
            candidate["margin"] = round(qty * entry / LEVERAGE, 2)
            if qty < MIN_QTY or qty * entry < MIN_NOTIONAL:
                self._record_skip(candidate["signal_id"],
                                  f"跳过 {symbol}：按实际止损 {final_sl_pct:.2f}% 缩量后 "
                                  f"{qty} / 名义 {qty*entry:.2f} 低于最小", symbol, result="open_failed")
                return False
        candidate["sl"] = round(entry * (1 - final_sl_pct / 100 if side == "LONG" else 1 + final_sl_pct / 100), 6)
        candidate["tp"] = round(entry * (1 + final_tp_pct / 100 if side == "LONG" else 1 - final_tp_pct / 100), 6)
        params = {
            "symbol": symbol, "side": "BUY" if side == "LONG" else "SELL",
            "positionSide": side, "type": "MARKET", "quantity": f"{qty:.2f}",
            "newClientOrderId": f"gto{int(time.time()*1000)}"[:36],
        }
        try:
            response = self._order(**params)
        except Exception as exc:  # noqa: BLE001
            self._save_order(symbol=symbol, side=params["side"], position_side=side, type_="MARKET",
                             qty=qty, price=None, trigger=None, close_position=False,
                             request=params, response={}, algo_id="", status="ERROR",
                             error=str(exc), source_signal_id=candidate["signal_id"])
            self._consecutive_failures += 1
            self._record_skip(candidate["signal_id"], f"下单失败 {symbol}: {str(exc)[:120]}", symbol, result="open_failed")
            return False
        self._consecutive_failures = 0
        order_id = str(response.get("orderId") or "")
        self._save_order(symbol=symbol, side=params["side"], position_side=side, type_="MARKET",
                         qty=qty, price=None, trigger=None, close_position=False,
                         request=params, response=response, algo_id="", status=str(response.get("status") or "NEW"),
                         error=None, source_signal_id=candidate["signal_id"])
        entry_price = _num(response.get("avgPrice"), entry) or entry
        slip_bps = round((entry_price - entry) / entry * 10000 * (1 if side == "LONG" else -1), 2) if entry else 0.0
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO trades(symbol,side,qty,entry_ts,entry_price,tp_trigger,sl_trigger,margin,notional,note,source_signal_id,source,kind,slippage_bps)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (symbol, side, qty, time.time(), entry_price, candidate["tp"], candidate["sl"],
                 candidate["margin"], candidate["notional"], f"signal={candidate['signal_id']} order={order_id}",
                 candidate["signal_id"], "userTrades",
                 str(candidate.get("signal_kind") or candidate.get("reason") or "basis"), slip_bps),
            )
        # protection immediately; no new position may remain unprotected
        position = {
            "symbol": symbol, "positionSide": side,
            "positionAmt": qty if side == "LONG" else -qty,
            "markPrice": entry_price,
        }
        protected = self.ensure_protection(position)
        if not protected:
            # 先重试一次：用交易所最新标记价重算触发价，
            # 避免价格瞬间跳动导致「会立即触发」被拒后直接砍仓。
            try:
                time.sleep(1.2)
                fresh = [
                    p for p in self.positions()
                    if str(p.get("symbol")) == symbol and str(p.get("positionSide")) == side
                ]
                if fresh:
                    protected = self.ensure_protection(fresh[0])
                    if protected:
                        self._audit("position.protection_retry_ok", {"symbol": symbol, "side": side})
            except Exception as exc:  # noqa: BLE001
                self._audit("position.protection_retry_failed", {"symbol": symbol, "error": str(exc)[:150]})
        if not protected:
            # 仍失败：硬约束，立刻市价平仓，绝不留裸仓
            self._audit("position.unprotected", {"symbol": symbol, "side": side, "action": "force_close"})
            try:
                self._close_position(symbol, side, qty)
                with self._connect() as conn:
                    conn.execute(
                        "UPDATE trades SET exit_ts=?, exit_price=?, exit_reason=?, note=? "
                        "WHERE symbol=? AND side=? AND exit_ts IS NULL",
                        (time.time(), entry_price, "保护失败平仓", "protection_failed", symbol, side),
                    )
            except Exception as exc:  # noqa: BLE001
                self._audit("position.force_close_failed", {"symbol": symbol, "error": str(exc)[:200]})
            self._record_skip(candidate["signal_id"], f"保护单挂失败，已强平 {symbol}", symbol, result="open_failed")
            return False
        return True

    def _record_skip(self, signal_id: int | None, reason: str, symbol: str | None = None,
                     result: str = "reject") -> None:
        """留痕跳过原因。

        result 区分三种：reject=开仓前校验拦下；open_failed=通过校验但下单没成
        （FIX-20261204-02：以前这种情况只记 pass，事后看不到为什么没成交）；
        rotate_blocked=换仓路径被校验拦下。
        """
        self._last_skips.append({"signal_id": signal_id, "symbol": symbol, "reason": reason, "result": result})
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO decisions(ts,symbol,side,result,reasons,snapshot) VALUES(?,?,?,?,?,?)",
                    (time.time(), str(symbol or ""), "", result, reason[:400],
                     json.dumps({"signal_id": signal_id, "reason": reason, "stage": result},
                                ensure_ascii=False)[:2000]),
                )
        except Exception:  # noqa: BLE001
            pass
        if signal_id is None:
            return
        with self._connect() as conn:
            conn.execute("UPDATE signals SET skip_reason=? WHERE id=?", (reason, signal_id))

    def _mark_pass_without_fill(self, symbol: str | None, reason: str) -> None:
        """把通过校验但没成交的 pass 记录改写成 open_failed（FIX-20261204-02）。

        2026-12-03 22:52 AMDUSDT 那条孤立 pass 之所以无法定位，就是因为
        「快照说通过」和「实际没下单」之间没有任何记录。现在每条 pass 都有明确归宿：
        要么成交（trades 有行），要么 open_failed + 原因。
        """
        try:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT id FROM decisions WHERE symbol=? AND result='pass' ORDER BY id DESC LIMIT 1",
                    (str(symbol or ""),)).fetchone()
                if row:
                    conn.execute(
                        "UPDATE decisions SET result='open_failed', reasons=? WHERE id=?",
                        (f"通过校验但未成交：{reason[:350]}", row["id"]))
        except Exception:  # noqa: BLE001
            pass

    def _day_start_ts(self) -> float:
        now = datetime.now(timezone.utc)
        return datetime(now.year, now.month, now.day, tzinfo=timezone.utc).timestamp()

    # -- run --------------------------------------------------------------
    def run_once(self, *, execute: bool = True, mode: str = "auto") -> dict[str, Any]:
        with self._lock:
            started = time.time()
            error = None
            opened = 0
            self._last_skips = []
            try:
                scan = self.scan()
                account = self.account()
                positions = self.positions()
                # 跨 UTC 日自动解除「单日亏损」风控（手动 kill 不解除）
                today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                if self._kill and self._control_reason == RISK_REASON and not getattr(self, "_risk_day", None):
                    # 老版本控制文件没有 risk_day：按今天记录，避免重启就解除风控
                    self._risk_day = today
                    self._save_control()
                if (self._kill and self._control_reason == RISK_REASON
                        and getattr(self, "_risk_day", None) != today):
                    self._kill = False
                    self._control_reason = None
                    self._risk_off = False
                    self._save_control()
                # Daily loss circuit breaker: if margin falls >20% from today's
                # first recorded equity, only protective/close work is allowed.
                margin_now = _num(account.get("totalMarginBalance"), 0.0) or 0.0
                with self._connect() as conn:
                    first = conn.execute(
                        "SELECT margin FROM equity_curve WHERE ts>=? ORDER BY ts LIMIT 1",
                        (self._day_start_ts(),),
                    ).fetchone()
                if first and float(first["margin"] or 0) > 0:
                    self._risk_off = margin_now < float(first["margin"]) * 0.8
                    if self._risk_off and not self._kill:
                        self._kill = True
                        self._control_reason = RISK_REASON
                        self._risk_day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                        self._save_control()
                # 分批减仓：只在有浮盈且剩余空间变小时执行
                try:
                    if positions:
                        self._scale_out(positions)
                except Exception:  # noqa: BLE001
                    pass
                # Always repair protection for existing positions.
                stop_online = True
                for position in positions:
                    self._ensure_trade_for_position(position)
                    if not self.ensure_protection(position):
                        stop_online = False
                run_mode = session_mode() if mode in ("auto", "", None) else str(mode)
                if execute and (self._paused or self._kill):
                    error = self._control_reason or ("连续下单失败，已暂停开新仓" if self._paused else "kill: 只平不开")
                elif execute and not self._risk_off:
                    if True:  # 仓位是否已满交由清单判定，确保「为什么没开」能落库
                        cards = self.context_cards()["cards"]
                        if run_mode == "intraday":
                            raw = self.intraday_candidates(account)
                            candidates = []
                            for c in raw:
                                ok, why = self._ctx_allows(c["symbol"], c["side"], cards)
                                if ok:
                                    candidates.append(c)
                                else:
                                    self._record_skip(c["signal_id"], f"{why}（盘中）", c["symbol"])
                        else:
                            candidates = []
                            for c in self.plan(scan):
                                ok, why = self._ctx_allows(c["symbol"], c["side"], cards)
                                if ok:
                                    candidates.append(c)
                                else:
                                    self._record_skip(c["signal_id"], f"{why}（闭市）", c["symbol"])
                        candidates.sort(
                            key=lambda r: (
                                -abs(float(r.get("basis") or 0)) if run_mode != "intraday"
                                else -abs(float(r.get("funding") or 0)),
                                -float(r.get("vol") or 0))
                        )
                        rotated = None
                        for idx, row in enumerate(candidates):
                            live_positions = self.positions()
                            if len(live_positions) >= MAX_POSITIONS:
                                # 仓位已满：先看能否用更强信号替换最弱持仓（机会成本），否则留痕跳过
                                rotated = self._try_rotation(candidates[idx:], live_positions)
                                if rotated and rotated.get("success"):
                                    opened += 1
                                else:
                                    for rest in candidates[idx:]:
                                        self._record_skip(rest.get("signal_id"),
                                                          f"仓位已满（{MAX_POSITIONS} 个）且无更优替换，本轮未评估",
                                                          rest.get("symbol"))
                                break
                            ok, why, _snap = self._pre_trade_checks(row, account)
                            if not ok:
                                self._record_skip(row.get("signal_id"), "开仓前校验未通过：" + "；".join(why),
                                                  row.get("symbol"))
                                continue
                            try:
                                ok_open = self._open(row, account)
                            except Exception as exc:  # noqa: BLE001
                                ok_open = False
                                self._audit("open.exception",
                                            {"symbol": row.get("symbol"), "side": row.get("side"),
                                             "error": str(exc)[:200]})
                                self._record_skip(row.get("signal_id"),
                                                  f"开仓异常 {row.get('symbol')}: {str(exc)[:120]}",
                                                  row.get("symbol"), result="open_failed")
                            if ok_open:
                                opened += 1
                                self._consecutive_failures = 0
                            else:
                                last = self._last_skips[-1] if self._last_skips else {}
                                why = last.get("reason") if last.get("symbol") == row.get("symbol") else "未返回原因"
                                self._mark_pass_without_fill(row.get("symbol"), str(why or "未知"))
                                if self._consecutive_failures >= 3:
                                    self._paused = True
                                    error = "连续下单失败 3 次，已暂停开新仓"
                self._write_equity(account)
                closed = self._watch_trades(positions)
                self._write_run(started, scan, opened, error, account, self._last_skips, closed)
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
                self._write_run(started, {"scanned": 0, "triggered": 0}, 0, error, {}, self._last_skips, 0)
            summary = self.summary()
            summary["mode"] = locals().get("run_mode", mode)
            summary["actions"] = {"opened": opened}
            summary["error"] = error
            return summary

    def _ensure_trade_for_position(self, position: dict[str, Any]) -> None:
        symbol = str(position.get("symbol"))
        side = str(position.get("positionSide") or ("LONG" if float(position.get("positionAmt") or 0) > 0 else "SHORT"))
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM trades WHERE symbol=? AND side=? AND exit_ts IS NULL ORDER BY id DESC LIMIT 1",
                (symbol, side),
            ).fetchone()
            if existing:
                return
            signal = conn.execute(
                "SELECT id FROM signals WHERE symbol=? ORDER BY id DESC LIMIT 1", (symbol,)
            ).fetchone()
            signal_id = int(signal["id"]) if signal else None
            entry = _num(position.get("entryPrice"), 0.0) or 0.0
            qty = abs(_num(position.get("positionAmt"), 0.0) or 0.0)
            lev = int(_num(position.get("leverage"), LEVERAGE) or LEVERAGE)
            notional = abs(_num(position.get("notional"), qty * (_num(position.get("markPrice"), 0.0) or 0.0)) or 0.0)
            margin = notional / lev if lev else 0.0
            entry_ts = time.time()
            update = _num(position.get("updateTime"), 0.0)
            if update and update > 1e12:
                entry_ts = update / 1000
            # 接管已有仓位时，把交易所端已有的条件单触发价回填，避免 exit_reason 误判成「手动」
            tp_price = sl_price = None
            try:
                for algo in self.open_algo_orders():
                    if str(algo.get("symbol")) != symbol or str(algo.get("positionSide")) != side:
                        continue
                    kind = str(algo.get("type") or algo.get("orderType") or "")
                    price = _num(algo.get("triggerPrice"), None)
                    if kind == "TAKE_PROFIT_MARKET" and price:
                        tp_price = price
                    elif kind == "STOP_MARKET" and price:
                        sl_price = price
            except Exception:
                pass
            conn.execute(
                "INSERT OR IGNORE INTO trades(symbol,side,qty,entry_ts,entry_price,tp_trigger,sl_trigger,"
                "margin,notional,note,source_signal_id,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (symbol, side, qty, entry_ts, entry, tp_price, sl_price, margin, notional,
                 "adopted existing exchange position", signal_id, "derived"),
            )
            if tp_price or sl_price:
                conn.execute(
                    "UPDATE trades SET tp_trigger=?, sl_trigger=? "
                    "WHERE symbol=? AND side=? AND exit_ts IS NULL",
                    (tp_price, sl_price, symbol, side),
                )

    def _close_position(self, symbol: str, position_side: str, qty: float) -> dict[str, Any]:
        """Manual market close; cancel that position's algo orders first."""
        side = "SELL" if position_side == "LONG" else "BUY"
        for algo in self.open_algo_orders():
            if str(algo.get("symbol")) != symbol or str(algo.get("positionSide")) != position_side:
                continue
            try:
                self._algo("DELETE", {"symbol": symbol, "algoId": algo.get("algoId")})
            except Exception:
                pass
        params = {
            "symbol": symbol, "side": side, "positionSide": position_side,
            "type": "MARKET", "quantity": f"{abs(qty):.2f}",
            "newClientOrderId": f"gtc{int(time.time()*1000)}"[:36],
        }
        self._audit("order.close.before", {"request": params})
        response = self._gw("POST", "/fapi/v1/order", params, signed=True, confirm=True)
        self._audit("order.close.after", {"request": params, "response": response})
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO orders(ts,symbol,side,position_side,type,qty,price,trigger_price,close_position,"
                "request_json,response_json,exchange_order_id,algo_id,status,error,source_signal_id)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (time.time(), symbol, side, position_side, "MARKET", abs(qty), None, None, 0,
                 json.dumps(params), json.dumps(response), str(response.get("orderId") or ""), "",
                 str(response.get("status") or "NEW"), None, None),
            )
        return response

    def _watch_trades(self, positions: list[dict[str, Any]]) -> int:
        """Archive closes from real userTrades; fall back to mark only if needed."""
        live = {str(p.get("symbol")) for p in positions}
        closed = 0
        with self._connect() as conn:
            open_rows = [dict(r) for r in conn.execute(
                "SELECT * FROM trades WHERE exit_ts IS NULL ORDER BY id"
            )]
        for row in open_rows:
            symbol = str(row.get("symbol"))
            if symbol in live:
                continue
            # 关键校验：用交易所真实仓位决定能否归档。
            # 规则：同一 symbol+side 的全部未平记录合计数量 > 交易所持仓数量时，
            # 说明最早的几笔已经被平掉（含平掉后立刻重新开仓的情形），按先进先出归档。
            try:
                exch_qty = sum(
                    abs(_num(p.get("positionAmt"), 0.0) or 0.0)
                    for p in self.positions()
                    if str(p.get("symbol")) == symbol
                    and str(p.get("positionSide") or "") == str(row.get("side"))
                )
            except Exception:  # noqa: BLE001
                exch_qty = 0.0
            try:
                open_qty = sum(
                    abs(float(r.get("qty") or 0))
                    for r in open_rows
                    if str(r.get("symbol")) == symbol and str(r.get("side")) == str(row.get("side"))
                )
            except Exception:  # noqa: BLE001
                open_qty = float(row.get("qty") or 0)
            if exch_qty >= open_qty - 1e-9 and exch_qty > 0:
                continue  # 交易所仓位仍覆盖这些记录，不能归档

            entry_ts = float(row.get("entry_ts") or 0)
            entry_side = "BUY" if row.get("side") == "LONG" else "SELL"
            source = "derived"
            candidates: list[dict[str, Any]] = []
            try:
                fills = self._gw("GET", "/fapi/v1/userTrades", {"symbol": symbol, "limit": 100}, signed=True) or []
                candidates = [
                    f for f in fills
                    if _num(f.get("time"), 0.0) and float(f["time"]) / 1000 >= entry_ts
                    and str(f.get("side")) != entry_side
                ]
                if candidates:
                    source = "userTrades"
            except Exception:
                pass
            exit_price = None
            if candidates:
                qty = sum(abs(_num(f.get("qty"), 0.0) or 0.0) for f in candidates)
                quote = sum(abs(_num(f.get("quoteQty"), 0.0) or 0.0) for f in candidates)
                if qty > 0:
                    exit_price = quote / qty
            if exit_price is None:
                try:
                    tick = self._gw("GET", "/fapi/v1/premiumIndex", {"symbol": symbol}, signed=False)
                    exit_price = _num(tick.get("markPrice"), 0.0)
                except Exception:
                    exit_price = None
            if exit_price is None:
                continue
            pnl = (exit_price - float(row["entry_price"])) * float(row["qty"])
            if row.get("side") == "SHORT":
                pnl = -pnl
            margin = float(row.get("margin") or 0.0)
            tp = _num(row.get("tp_trigger"), None)
            sl = _num(row.get("sl_trigger"), None)
            note = str(row.get("note") or "")
            if note == "rotate":
                reason = "换仓平仓"
            elif note == "scale_out":
                reason = "分批减仓"
            elif row.get("side") == "LONG":
                reason = "止盈" if tp and exit_price >= tp else "止损" if sl and exit_price <= sl else "手动"
            else:
                reason = "止盈" if tp and exit_price <= tp else "止损" if sl and exit_price >= sl else "手动"
            # 成本：双边 taker 手续费 + 持有期资金费（按年化/8h 折算）
            notional = abs(float(row["qty"]) * float(row["entry_price"]))
            fees = notional * FEE_TAKER * 2
            hours = max(0.0, (time.time() - entry_ts) / 3600)
            funding_apr = abs(float(row.get("funding_apr") or 0.0))
            funding_cost = notional * (funding_apr / 100) / 365 / 24 * hours
            pnl_net = pnl - fees - funding_cost
            with self._connect() as conn:
                conn.execute(
                    "UPDATE trades SET exit_ts=?, exit_price=?, pnl=?, roi_pct=?, exit_reason=?,"
                    " holding_minutes=?, source=?, fees=?, funding_cost=?, pnl_net=? WHERE id=?",
                    (time.time(), exit_price, pnl, pnl / margin * 100 if margin else 0,
                     reason, (time.time() - entry_ts) / 60, source,
                     round(fees, 4), round(funding_cost, 4), round(pnl_net, 4), row["id"]),
                )
            # 清理残留条件单：仓位已平，closePosition 条件单必须撤掉，避免日后误触发
            try:
                for algo in self.open_algo_orders():
                    if str(algo.get("symbol")) == symbol:
                        algo_id = algo.get("algoId") or algo.get("algo_id")
                        if algo_id:
                            self._gw("DELETE", "/fapi/v1/algoOrder",
                                     {"algoId": algo_id}, signed=True, confirm=True)
            except Exception as exc:  # noqa: BLE001
                self._audit("algo.cleanup_failed", {"symbol": symbol, "error": str(exc)[:120]})
            closed += 1
        return closed

    def _write_equity(self, account: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO equity_curve(ts,wallet,margin,available,upnl) VALUES(?,?,?,?,?)",
                (time.time(), _num(account.get("totalWalletBalance"), 0.0),
                 _num(account.get("totalMarginBalance"), 0.0),
                 _num(account.get("availableBalance"), 0.0),
                 _num(account.get("totalUnrealizedProfit"), 0.0)),
            )

    def _write_run(self, started: float, scan: dict[str, Any], opened: int,
                   error: str | None, account: dict[str, Any],
                   skipped: list[dict[str, Any]] | None = None, closed: int = 0) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO runs(ts,duration_ms,scanned,triggered,opened,closed,equity,available,error,skipped_json)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (started, int((time.time() - started) * 1000), scan.get("scanned", 0),
                 scan.get("triggered", 0), opened, closed,
                 _num(account.get("totalMarginBalance"), 0.0),
                 _num(account.get("availableBalance"), 0.0), error,
                 json.dumps(skipped or [], ensure_ascii=False)),
            )

    # -- read models -----------------------------------------------------
    def overview(self, account: dict[str, Any] | None = None,
                 positions: list[dict[str, Any]] | None = None,
                 algos: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        account = self.account() if account is None else account
        positions = self.positions() if positions is None else positions
        algos = self.open_algo_orders() if algos is None else algos
        stop_online = True
        for position in positions:
            side = position.get("positionSide")
            if not any(str(a.get("symbol")) == str(position.get("symbol"))
                       and str(a.get("positionSide")) == str(side)
                       and str(a.get("type") or a.get("orderType")) == "STOP_MARKET"
                       for a in algos):
                stop_online = False
        wallet = _num(account.get("totalWalletBalance"), 0.0) or 0.0
        margin = _num(account.get("totalMarginBalance"), 0.0) or 0.0
        upnl = _num(account.get("totalUnrealizedProfit"), 0.0) or 0.0
        initial = _num(account.get("totalInitialMargin"), 0.0) or 0.0
        return {
            "wallet_balance": round(wallet, 2), "margin_balance": round(margin, 2),
            "available_balance": round(_num(account.get("availableBalance"), 0.0) or 0.0, 2),
            "unrealized_pnl": round(upnl, 2),
            "account_return_pct": round((margin / wallet - 1) * 100, 2) if wallet else 0.0,
            "position_return_pct": round(upnl / initial * 100, 2) if initial else 0.0,
            "stop_online": stop_online,
            "risk_off": bool(self._risk_off or (self._kill and self._control_reason == RISK_REASON)),
            "positions": len(positions), "open_orders": len(algos),
            "ts": time.time(),
        }

    def positions_view(self) -> list[dict[str, Any]]:
        rows = []
        algos = self.open_algo_orders()
        for p in self.positions():
            symbol = str(p.get("symbol"))
            side = str(p.get("positionSide") or ("LONG" if float(p.get("positionAmt") or 0) > 0 else "SHORT"))
            qty = abs(_num(p.get("positionAmt"), 0.0) or 0.0)
            entry = _num(p.get("entryPrice"), 0.0) or 0.0
            mark = _num(p.get("markPrice"), 0.0) or 0.0
            upnl = _num(p.get("unRealizedProfit"), 0.0) or 0.0
            lev = int(_num(p.get("leverage"), LEVERAGE) or LEVERAGE)
            notional = _num(p.get("notional"), qty * mark) or qty * mark
            margin = abs(notional) / lev if lev else 0.0
            roi = upnl / margin * 100 if margin else 0.0
            stop = next((a for a in algos if str(a.get("symbol")) == symbol
                         and str(a.get("positionSide")) == side
                         and str(a.get("type") or a.get("orderType")) == "STOP_MARKET"), None)
            tp = next((a for a in algos if str(a.get("symbol")) == symbol
                       and str(a.get("positionSide")) == side
                       and str(a.get("type") or a.get("orderType")) == "TAKE_PROFIT_MARKET"), None)
            rows.append({
                "symbol": symbol, "side": side, "side_cn": "多单" if side == "LONG" else "空单",
                "qty": round(qty, 2), "entry_price": round(entry, 2), "mark_price": round(mark, 2),
                "upnl": round(upnl, 2), "roe_pct": round(roi, 2), "leverage": lev,
                "notional": round(notional, 2), "liq_price": round(_num(p.get("liquidationPrice"), 0.0) or 0.0, 2),
                "stop_price": round(_num(stop.get("triggerPrice"), 0.0) or 0.0, 2) if stop else None,
                "tp_price": round(_num(tp.get("triggerPrice"), 0.0) or 0.0, 2) if tp else None,
                "stop_online": bool(stop),
            })
        return rows

    def algo_orders_view(self) -> list[dict[str, Any]]:
        marks = {p.get("symbol"): _num(p.get("markPrice"), 0.0) or 0.0 for p in self.positions()}
        out = []
        for a in self.open_algo_orders():
            typ = str(a.get("type") or a.get("orderType") or "")
            side = str(a.get("side"))
            pos = str(a.get("positionSide"))
            mark = marks.get(str(a.get("symbol")), 0.0) or 0.0
            trigger = _num(a.get("triggerPrice"), 0.0) or 0.0
            distance = (trigger / mark - 1) * 100 if mark else 0.0
            out.append({
                "symbol": a.get("symbol"),
                "action": "平多" if side == "SELL" else "平空",
                "kind": "止损" if typ == "STOP_MARKET" else "止盈" if typ == "TAKE_PROFIT_MARKET" else typ,
                "side": side, "position_side": pos, "trigger_price": round(trigger, 2),
                "distance_pct": round(distance, 2), "qty": a.get("closePosition") and "全部" or a.get("quantity"),
                "status": a.get("algoStatus") or a.get("status") or "NEW",
                "algo_id": a.get("algoId"), "client_algo_id": a.get("clientAlgoId"),
            })
        return out

    def trades_view(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM trades ORDER BY id DESC LIMIT ?", (limit,)
            )]

    def runs_view(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)
            )]

    def equity_view(self, hours: int = 72) -> list[dict[str, Any]]:
        cutoff = time.time() - hours * 3600
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM equity_curve WHERE ts>=? ORDER BY ts", (cutoff,)
            )]

    def plan_view(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            # Only the latest signal per symbol is a current candidate; history
            # stays in the signals table for audit but must not duplicate the plan.
            rows = [dict(r) for r in conn.execute(
                "SELECT s.* FROM signals s JOIN ("
                "  SELECT symbol, MAX(id) AS mid FROM signals GROUP BY symbol"
                ") latest ON latest.mid = s.id WHERE s.triggered=1 "
                "ORDER BY s.sector, s.symbol"
            )]
        account = self.account()
        equity = _num(account.get("totalMarginBalance"), 0.0) or 0.0
        out = []
        for signal in rows:
            if not signal.get("triggered"):
                continue
            entry = None
            with self._connect() as conn:
                snap = conn.execute(
                    "SELECT perp_last FROM snapshots WHERE symbol=? ORDER BY id DESC LIMIT 1",
                    (signal["symbol"],),
                ).fetchone()
                if snap:
                    entry = snap["perp_last"]
            if not entry:
                continue
            side = signal.get("side")
            with self._connect() as conn2:
                cfg = conn2.execute(
                    "SELECT tp_pct, sl_pct FROM symbols WHERE symbol=?", (signal["symbol"],)
                ).fetchone()
            tp_pct = float(cfg["tp_pct"]) if cfg and cfg["tp_pct"] is not None else TP_PCT
            sl_pct = float(cfg["sl_pct"]) if cfg and cfg["sl_pct"] is not None else SL_PCT
            tp = entry * (1 + tp_pct / 100 if side == "LONG" else 1 - tp_pct / 100)
            sl = entry * (1 - sl_pct / 100 if side == "LONG" else 1 + sl_pct / 100)
            # 风险预算定仓：单笔亏损上限 = 权益 × 1%，由止损距离反推名义
            risk_budget = equity * RISK_PER_TRADE_PCT / 100
            notional = min(risk_budget / (sl_pct / 100), equity * POSITION_MULT) if sl_pct else equity * POSITION_MULT
            qty = max(MIN_QTY, _round_qty(notional / entry))
            cards = self.context_cards()["cards"]
            card = cards.get(signal["symbol"]) or {}
            ok_ctx, ctx_reason = self._ctx_allows(signal["symbol"], side, cards)
            out.append({
                "sector": signal["sector"], "symbol": signal["symbol"],
                "side": side, "side_cn": "多单" if side == "LONG" else "空单",
                "entry": round(entry, 2), "tp": round(tp, 2), "sl": round(sl, 2),
                "tp_u": round(abs(tp - entry) * qty, 2), "sl_u": round(abs(sl - entry) * qty, 2),
                "margin": round(qty * entry / LEVERAGE, 2), "basis": round(signal["basis_pct"] or 0, 2),
                "vol": round(signal["quote_volume"] or 0, 2), "funding": round(signal["funding_apr"] or 0, 2),
                "signal_id": signal["id"],
                "ctx_bias": int(card.get("bias") or 0), "ctx_total": int(card.get("total") or 0),
                "ctx_veto": bool(card.get("veto")), "ctx_blocked": not ok_ctx,
                "ctx_reason": ctx_reason, "ctx_events": card.get("event_flags") or [],
            })
        return out

    def signals_view(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM signals ORDER BY id DESC LIMIT ?", (limit,)
            )]

    def report(self) -> dict[str, Any]:
        overview = self.overview()
        with self._connect() as conn:
            run = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        last_run: dict[str, Any] = {"opened": 0, "closed": 0, "skipped": [], "error": None}
        if run:
            last_run = {
                "opened": int(run["opened"] or 0), "closed": int(run["closed"] or 0),
                "skipped": json.loads(run["skipped_json"] or "[]"),
                "error": run["error"],
            }
        errors = [last_run["error"]] if last_run.get("error") else []
        return {
            "ts": time.time(),
            "equity": overview["margin_balance"], "available": overview["available_balance"],
            "upnl": overview["unrealized_pnl"],
            "positions": self.positions_view(),
            "algo_orders": self.algo_orders_view(),
            "plan": self.plan_view(),
            "last_run": last_run,
            "errors": errors,
            "control": {"kill": self._kill, "paused": self._paused, "reason": self._control_reason},
        }

    def kill(self, enable: bool) -> dict[str, Any]:
        return self.set_kill(enable)

    def rebalance_risk(self, symbol: str, target_pct: float | None = None) -> dict[str, Any]:
        """把已有持仓的名义调整到「按当前风险预算」应得的大小（可增可减）。

        用途：风险预算变更后，让存量仓位与新口径对齐，而不是等它自然了结。
        """
        symbol = symbol.upper()
        pct = float(target_pct if target_pct is not None else RISK_PER_TRADE_PCT)
        pos = next((q for q in self.positions() if str(q.get("symbol")) == symbol), None)
        if not pos:
            raise ValueError(f"{symbol} 无持仓")
        qty_now = abs(_num(pos.get("positionAmt"), 0.0) or 0.0)
        entry = _num(pos.get("entryPrice"), 0.0) or 0.0
        side = str(pos.get("positionSide") or ("LONG" if _num(pos.get("positionAmt"), 0.0) > 0 else "SHORT"))
        algos = self.open_algo_orders()
        sl = None
        for a in algos:
            if (str(a.get("symbol")) == symbol and str(a.get("positionSide")) == side
                    and str(a.get("orderType") or a.get("type") or "") == "STOP_MARKET"):
                sl = _num(a.get("triggerPrice") or a.get("stopPrice"), 0.0) or None
        if not sl:
            raise ValueError("找不到止损单，先修复保护再调整仓位")
        dist = abs(entry - sl)
        if dist <= 0:
            raise ValueError("止损距离异常")
        acct = self.account()
        equity = _num(acct.get("totalMarginBalance"), 0.0) or 0.0
        target_qty = _round_qty(equity * pct / 100 / dist, MIN_QTY)
        delta = round(target_qty - qty_now, 8)
        step = (self._contract_filters().get(symbol, {}) or {}).get("step", MIN_QTY)
        if abs(delta) < step:
            return {"symbol": symbol, "changed": False, "qty": qty_now,
                    "target_qty": target_qty, "target_pct": pct,
                    "risk_now": round(qty_now * dist, 3),
                    "risk_target": round(target_qty * dist, 3)}
        close_side = ("BUY" if side == "LONG" else "SELL") if delta > 0 else ("SELL" if side == "LONG" else "BUY")
        params = {
            "symbol": symbol, "side": close_side, "positionSide": side,
            "type": "MARKET", "quantity": f"{abs(delta):.4f}".rstrip("0").rstrip("."),
            "newClientOrderId": f"grb{int(time.time()*1000)}"[:36],
        }
        if delta < 0:
            params["reduceOnly"] = "true"
        self._audit("order.rebalance.before", {"request": params})
        resp = self._gw("POST", "/fapi/v1/order", params, signed=True, confirm=True)
        self._audit("order.rebalance.after", {"request": params, "response": resp})
        time.sleep(2)
        after = next((q for q in self.positions() if str(q.get("symbol")) == symbol), None)
        new_qty = abs(_num((after or {}).get("positionAmt"), 0.0) or 0.0)
        new_entry = _num((after or {}).get("entryPrice"), 0.0) or entry
        # 同步账本里的未平仓记录，避免统计口径和新仓位不一致
        with self._connect() as conn:
            conn.execute(
                "UPDATE trades SET qty=?, entry_price=?, note=COALESCE(note,'')||'|rebalance'"
                " WHERE symbol=? AND exit_ts IS NULL", (new_qty, new_entry, symbol))
            conn.execute(
                "INSERT INTO decisions(ts,symbol,side,result,reasons,snapshot)"
                " VALUES(?,?,?,?,?,?)",
                (time.time(), symbol, side, "rebalance",
                 f"风险预算调整为 {pct:.1f}%：数量 {qty_now} → {new_qty}",
                 json.dumps({"qty_before": qty_now, "qty_after": new_qty,
                             "target_pct": pct, "stop": sl}, ensure_ascii=False)))
        self.ensure_protection(next(q for q in self.positions() if str(q.get("symbol")) == symbol))
        return {"symbol": symbol, "changed": True, "delta": delta, "qty": new_qty,
                "target_qty": target_qty, "target_pct": pct,
                "risk_now": round(new_qty * abs(new_entry - sl), 3),
                "risk_pct": round(new_qty * abs(new_entry - sl) / equity * 100, 2)}

    def manual_close(self, symbol: str, position_side: str | None = None) -> dict[str, Any]:
        symbol = symbol.upper()
        target = None
        for p in self.positions():
            if str(p.get("symbol")) != symbol:
                continue
            side = str(p.get("positionSide") or ("LONG" if float(p.get("positionAmt") or 0) > 0 else "SHORT"))
            if position_side and side != position_side.upper():
                continue
            target = (side, abs(_num(p.get("positionAmt"), 0.0) or 0.0))
            break
        if target is None:
            raise ValueError(f"没有 {symbol} 持仓")
        response = self._close_position(symbol, target[0], target[1])
        time.sleep(1)
        self._watch_trades(self.positions())
        return {"symbol": symbol, "side": target[0], "response": response}

    def summary(self) -> dict[str, Any]:
        return {
            "overview": self.overview(),
            "positions": self.positions_view(),
            "algo_orders": self.algo_orders_view(),
            "plan": self.plan_view(),
            "trades": self.trades_view(20),
            "runs": self.runs_view(5),
            "control": {"kill": self._kill, "paused": self._paused, "reason": self._control_reason},
        }

    def update_symbol(self, symbol: str, *, bias: int | None = None, enabled: bool | None = None,
                      sector: str | None = None, note: str | None = None,
                      tp_pct: float | None = None, sl_pct: float | None = None,
                      fund_score: int | None = None, event_soon: bool | None = None,
                      earnings_date: str | None = None) -> dict[str, Any]:
        updates = []
        values: list[Any] = []
        if bias is not None:
            updates.append("bias=?"); values.append(int(bias))
        if enabled is not None:
            updates.append("enabled=?"); values.append(1 if enabled else 0)
        if sector is not None:
            updates.append("sector=?"); values.append(sector)
        if note is not None:
            updates.append("note=?"); values.append(note)
        if tp_pct is not None:
            if not (0 < float(tp_pct) <= 20):
                raise ValueError("tp_pct 超出范围 (0,20]")
            updates.append("tp_pct=?"); values.append(float(tp_pct))
        if sl_pct is not None:
            if not (0 < float(sl_pct) <= 20):
                raise ValueError("sl_pct 超出范围 (0,20]")
            updates.append("sl_pct=?"); values.append(float(sl_pct))
        if fund_score is not None:
            score = int(fund_score)
            if not -2 <= score <= 2:
                raise ValueError("fund_score 超出范围 [-2,2]")
            updates.append("fund_score=?"); values.append(score)
        if event_soon is not None:
            updates.append("event_soon=?"); values.append(1 if event_soon else 0)
        if earnings_date is not None:
            updates.append("earnings_date=?"); values.append(str(earnings_date)[:10])
        if not updates:
            raise ValueError("no fields to update")
        values.append(symbol.upper())
        with self._connect() as conn:
            conn.execute(f"UPDATE symbols SET {','.join(updates)} WHERE symbol=?", values)
            row = conn.execute("SELECT * FROM symbols WHERE symbol=?", (symbol.upper(),)).fetchone()
        if row is None:
            raise ValueError(f"unknown symbol {symbol}")
        return dict(row)

    def symbols(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM symbols ORDER BY sector,symbol")]

    # -- scheduler --------------------------------------------------------
    _in_run: bool = False

    def start(self, enabled: bool = True) -> None:
        if not enabled or self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="trading-hourly", daemon=True)
        self._thread.start()
        # 实时对账线程：5 秒一次，与 15 分钟调度解耦，成交结束即刻落库
        if getattr(self, "_reconcile_thread", None) is None:
            self._reconcile_thread = threading.Thread(
                target=self._reconcile_loop, name="reconcile-5s", daemon=True)
            self._reconcile_thread.start()

    def _loop(self) -> None:
        """服务内调度：每 15 分钟跑一次。

        取数 21 秒、再叠加重启/慢盘，靠「整分判断」容易漏轮；这里改成：
        每 10 秒醒一次，若距上次成功运行 ≥ SCHEDULE_INTERVAL 就补跑，异常必须留痕。
        """
        while not self._stop.wait(10):
            try:
                now = time.time()
                with self._connect() as conn:
                    row = conn.execute(
                        "SELECT MAX(ts) FROM runs WHERE error IS NULL").fetchone()
                last_ok = float(row[0] or 0) if row else 0.0
                # 按 15 分钟「时钟槽位」对齐（:00/:15/:30/:45），同一槽位只跑一次；
                # 上一槽没跑成（重启/异常）时，进入新槽位立即补跑，不会漂移。
                slot_now = int(now // 900)
                slot_last = int(last_ok // 900) if last_ok else -1
                if slot_now <= slot_last:
                    continue
                if self._in_run:
                    continue
                self._in_run = True
                try:
                    self.run_once(execute=True)
                finally:
                    self._in_run = False
            except Exception as exc:  # noqa: BLE001
                # 调度异常必须落库 + 告警，绝不能静默
                try:
                    with self._connect() as conn:
                        conn.execute(
                            "INSERT INTO runs(ts,scanned,triggered,opened,closed,error,duration_ms)"
                            " VALUES(?,?,?,?,?,?,?)",
                            (time.time(), 0, 0, 0, 0, f"scheduler:{str(exc)[:200]}", 0))
                except Exception:  # noqa: BLE001
                    pass
                try:
                    import json as _json
                    with open("/home/wmac/astrbot/data/trading/alerts.jsonl", "a", encoding="utf-8") as fh:
                        fh.write(_json.dumps({"ts": time.time(), "kind": "scheduler_error",
                                              "msg": f"调度线程异常：{str(exc)[:160]}"},
                                             ensure_ascii=False) + "\n")
                except Exception:  # noqa: BLE001
                    pass

    def stop(self) -> None:
        self._stop.set()


def _ema_calc(values: list[float], period: int) -> float:
    """模块级 EMA，避免与 ExtraMixin._ema 的签名冲突。"""
    k = 2 / (period + 1)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1 - k)
    return out
