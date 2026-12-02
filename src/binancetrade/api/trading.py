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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from .binance_node import BinanceNodeClient, BinanceNodeError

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
MAX_POSITIONS = 2
MIN_QTY = 0.01
MIN_NOTIONAL = 5.0
BASIS_THRESHOLD = 1.5
VOLUME_MIN = 60_000_000.0
TP_PCT = 2.0
SL_PCT = 1.5
US_QUOTE_URL = "https://qt.gtimg.cn/q=us{code}"
DDL = """
CREATE TABLE IF NOT EXISTS symbols (
  symbol TEXT PRIMARY KEY, sector TEXT NOT NULL, bias INTEGER NOT NULL DEFAULT 0,
  enabled INTEGER NOT NULL DEFAULT 1, note TEXT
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


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time(), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TradingService:
    def __init__(self, node: BinanceNodeClient, var_dir: Path) -> None:
        self.node = node
        self.var_dir = Path(var_dir)
        self.var_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.var_dir / "trading.db"
        self.audit_dir = self.var_dir / "audit"
        self.audit_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._stop = threading.Event()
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
                "ALTER TABLE runs ADD COLUMN skipped_json TEXT",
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
        except Exception:
            return

    def _save_control(self) -> None:
        self._control_path.write_text(json.dumps({
            "kill": self._kill, "paused": self._paused,
            "reason": self._control_reason, "ts": time.time(),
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

    def _gw(self, method: str, path: str, params: dict[str, Any] | None = None, *,
            signed: bool = False, confirm: bool = False) -> Any:
        payload = {
            "product": "usdm", "method": method, "path": path,
            "params": params or {}, "signed": signed, "confirm": confirm,
        }
        try:
            response = self.node.gateway(payload)
        except BinanceNodeError:
            raise
        if isinstance(response, dict) and response.get("ok") is True:
            return response.get("data")
        if isinstance(response, dict) and response.get("data") is not None:
            return response.get("data")
        return response

    def _read(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._gw("GET", path, params, signed=True)

    # -- market data -----------------------------------------------------
    def _us_quote(self, symbol: str) -> tuple[float | None, dict[str, Any]]:
        code = symbol.removesuffix("USDT")
        try:
            response = httpx.get(US_QUOTE_URL.format(code=code), timeout=10)
            response.raise_for_status()
            text = response.content.decode("gbk", errors="replace")
            raw = text.split('="', 1)[1].rsplit('"', 1)[0] if '="' in text else ""
            fields = raw.split("~")
            close = _num(fields[3]) if len(fields) > 3 else None
            prev = _num(fields[4]) if len(fields) > 4 else None
            return close, {"raw": raw, "prev_close": prev, "pe": _num(fields[39]) if len(fields) > 39 else None}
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

    def scan(self) -> dict[str, Any]:
        with self._lock:
            with self._connect() as conn:
                symbols = [dict(row) for row in conn.execute(
                    "SELECT symbol,sector,bias,enabled FROM symbols WHERE enabled=1 ORDER BY sector,symbol"
                )]
            filters = self._contract_filters()
            out: list[dict[str, Any]] = []
            now = time.time()
            for row in symbols:
                symbol = row["symbol"]
                try:
                    ticker = self._gw("GET", "/fapi/v1/ticker/24hr", {"symbol": symbol}, signed=False)
                    premium = self._gw("GET", "/fapi/v1/premiumIndex", {"symbol": symbol}, signed=False)
                except Exception as exc:  # noqa: BLE001
                    out.append({"symbol": symbol, "sector": row["sector"], "error": str(exc)[:300]})
                    continue
                us_close, us_raw = self._us_quote(symbol)
                perp = _num(ticker.get("lastPrice")) or _num(premium.get("markPrice"))
                volume = _num(ticker.get("quoteVolume"), 0.0) or 0.0
                funding = _num(premium.get("lastFundingRate"), 0.0) or 0.0
                basis = ((perp / us_close - 1) * 100) if perp and us_close else None
                funding_apr = funding * 3 * 365 * 100
                bias = int(row["bias"] or 0)
                side = "LONG" if bias > 0 else "SHORT" if bias < 0 else (
                    "LONG" if basis is not None and basis < 0 else "SHORT" if basis is not None else None
                )
                triggered = int(basis is not None and abs(basis) >= BASIS_THRESHOLD and volume >= VOLUME_MIN)
                reason = None
                if basis is None:
                    reason = "美股报价缺失"
                elif abs(basis) < BASIS_THRESHOLD:
                    reason = f"|basis|={abs(basis):.2f}% < {BASIS_THRESHOLD}%"
                elif volume < VOLUME_MIN:
                    reason = f"成交额 {volume:.0f} < {VOLUME_MIN:.0f}"
                raw_json = json.dumps({"ticker": ticker, "premium": premium, "us": us_raw}, ensure_ascii=False)
                with self._connect() as conn:
                    conn.execute(
                        "INSERT INTO snapshots(ts,symbol,perp_last,us_close,basis_pct,funding_apr,quote_volume,session,raw_json)"
                        " VALUES(?,?,?,?,?,?,?,?,?)",
                        (now, symbol, perp, us_close, basis, funding_apr, volume, "US", raw_json),
                    )
                    cur = conn.execute(
                        "INSERT INTO signals(ts,symbol,sector,basis_pct,funding_apr,quote_volume,bias,side,triggered,skip_reason)"
                        " VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (now, symbol, row["sector"], basis, funding_apr, volume, bias, side, triggered, reason),
                    )
                    signal_id = cur.lastrowid
                out.append({
                    "signal_id": signal_id, "symbol": symbol, "sector": row["sector"],
                    "perp_last": perp, "us_close": us_close, "basis_pct": basis,
                    "funding_apr": funding_apr, "quote_volume": volume, "bias": bias,
                    "side": side, "triggered": bool(triggered), "skip_reason": reason,
                    "filters": filters.get(symbol, {}), "raw_json": raw_json, "us": us_raw,
                })
            return {"ts": now, "scanned": len(out), "triggered": sum(1 for x in out if x.get("triggered")), "rows": out}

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
        notional = equity * POSITION_MULT
        rows = []
        for row in scan["rows"]:
            if not row.get("triggered") or not row.get("side"):
                continue
            entry = row["perp_last"]
            tp = entry * (1 + TP_PCT / 100 if row["side"] == "LONG" else 1 - TP_PCT / 100)
            sl = entry * (1 - SL_PCT / 100 if row["side"] == "LONG" else 1 + SL_PCT / 100)
            filters = row.get("filters") or {}
            qty = _round_qty(notional / entry, filters.get("step", MIN_QTY)) if entry else 0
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
                "signal_id": row["signal_id"],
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
                "SELECT signal_id FROM signals WHERE symbol=? ORDER BY id DESC LIMIT 1", (symbol,)
            ).fetchone()
            source = int(row["signal_id"]) if row else None
        for typ, pct in (("TAKE_PROFIT_MARKET", TP_PCT), ("STOP_MARKET", SL_PCT)):
            exists = has_tp if typ == "TAKE_PROFIT_MARKET" else has_stop
            if exists or not mark:
                continue
            trigger = mark * (1 + pct / 100 if side == "LONG" else 1 - pct / 100)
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

    def _open(self, candidate: dict[str, Any], account: dict[str, Any]) -> bool:
        equity = _num(account.get("totalMarginBalance"), 0.0) or 0.0
        available = _num(account.get("availableBalance"), 0.0) or 0.0
        notional = equity * POSITION_MULT
        required = notional / LEVERAGE * 1.02
        symbol = candidate["symbol"]
        side = candidate["side"]
        entry = float(candidate["entry"])
        qty = float(candidate["qty"])
        with self._connect() as conn:
            duplicate = conn.execute(
                "SELECT id FROM trades WHERE source_signal_id=? LIMIT 1", (candidate["signal_id"],)
            ).fetchone()
        if duplicate:
            self._record_skip(candidate["signal_id"], f"跳过 {symbol}：该 signal 已开过仓", symbol)
            return False
        if available < required:
            self._record_skip(candidate["signal_id"], f"跳过 {symbol}：可用 {available:.2f} < 需要 {required:.2f}", symbol)
            return False
        if qty < MIN_QTY or qty * entry < MIN_NOTIONAL:
            self._record_skip(candidate["signal_id"], f"跳过 {symbol}：数量 {qty} / 名义 {qty*entry:.2f} 低于最小", symbol)
            return False
        if len(self.positions()) >= MAX_POSITIONS:
            self._record_skip(candidate["signal_id"], f"跳过 {symbol}：已有 {MAX_POSITIONS} 个持仓", symbol)
            return False
        # set leverage first
        try:
            self._audit("leverage.write.before", {"symbol": symbol, "leverage": LEVERAGE})
            lev_resp = self._gw("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": LEVERAGE}, signed=True, confirm=True)
            self._audit("leverage.write.after", {"symbol": symbol, "leverage": LEVERAGE, "response": lev_resp})
        except Exception as exc:  # noqa: BLE001
            self._record_skip(candidate["signal_id"], f"杠杆设置失败 {symbol}: {exc}", symbol)
            return False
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
            return False
        self._consecutive_failures = 0
        order_id = str(response.get("orderId") or "")
        self._save_order(symbol=symbol, side=params["side"], position_side=side, type_="MARKET",
                         qty=qty, price=None, trigger=None, close_position=False,
                         request=params, response=response, algo_id="", status=str(response.get("status") or "NEW"),
                         error=None, source_signal_id=candidate["signal_id"])
        entry_price = _num(response.get("avgPrice"), entry) or entry
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO trades(symbol,side,qty,entry_ts,entry_price,tp_trigger,sl_trigger,margin,notional,note,source_signal_id,source)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (symbol, side, qty, time.time(), entry_price, candidate["tp"], candidate["sl"],
                 candidate["margin"], candidate["notional"], f"signal={candidate['signal_id']} order={order_id}",
                 candidate["signal_id"], "userTrades"),
            )
        # protection immediately; no new position may remain unprotected
        position = {
            "symbol": symbol, "positionSide": side,
            "positionAmt": qty if side == "LONG" else -qty,
            "markPrice": entry_price,
        }
        protected = self.ensure_protection(position)
        if not protected:
            self._audit("position.unprotected", {"symbol": symbol, "side": side})
        return True

    def _record_skip(self, signal_id: int | None, reason: str, symbol: str | None = None) -> None:
        self._last_skips.append({"signal_id": signal_id, "symbol": symbol, "reason": reason})
        if signal_id is None:
            return
        with self._connect() as conn:
            conn.execute("UPDATE signals SET skip_reason=? WHERE id=?", (reason, signal_id))

    def _day_start_ts(self) -> float:
        now = datetime.now(timezone.utc)
        return datetime(now.year, now.month, now.day, tzinfo=timezone.utc).timestamp()

    # -- run --------------------------------------------------------------
    def run_once(self, *, execute: bool = True) -> dict[str, Any]:
        with self._lock:
            started = time.time()
            error = None
            opened = 0
            self._last_skips = []
            try:
                scan = self.scan()
                account = self.account()
                positions = self.positions()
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
                        self._control_reason = "单日亏损超过权益20%：只平不开"
                        self._save_control()
                # Always repair protection for existing positions.
                stop_online = True
                for position in positions:
                    self._ensure_trade_for_position(position)
                    if not self.ensure_protection(position):
                        stop_online = False
                if execute and (self._paused or self._kill):
                    error = self._control_reason or ("连续下单失败，已暂停开新仓" if self._paused else "kill: 只平不开")
                elif execute and not self._risk_off:
                    if len(positions) < MAX_POSITIONS:
                        candidates = self.plan(scan)
                        for row in candidates:
                            if len(self.positions()) >= MAX_POSITIONS:
                                break
                            if self._open(row, account):
                                opened += 1
                                self._consecutive_failures = 0
                            elif self._consecutive_failures >= 3:
                                self._paused = True
                                error = "连续下单失败 3 次，已暂停开新仓"
                self._write_equity(account)
                closed = self._watch_trades(positions)
                self._write_run(started, scan, opened, error, account, self._last_skips, closed)
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
                self._write_run(started, {"scanned": 0, "triggered": 0}, 0, error, {}, self._last_skips, 0)
            summary = self.summary()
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
            conn.execute(
                "INSERT OR IGNORE INTO trades(symbol,side,qty,entry_ts,entry_price,tp_trigger,sl_trigger,"
                "margin,notional,note,source_signal_id,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (symbol, side, qty, entry_ts, entry, None, None, margin, notional,
                 "adopted existing exchange position", signal_id, "derived"),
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
            if row.get("side") == "LONG":
                reason = "止盈" if tp and exit_price >= tp else "止损" if sl and exit_price <= sl else "手动"
            else:
                reason = "止盈" if tp and exit_price <= tp else "止损" if sl and exit_price >= sl else "手动"
            with self._connect() as conn:
                conn.execute(
                    "UPDATE trades SET exit_ts=?, exit_price=?, pnl=?, roi_pct=?, exit_reason=?,"
                    " holding_minutes=?, source=? WHERE id=?",
                    (time.time(), exit_price, pnl, pnl / margin * 100 if margin else 0,
                     reason, (time.time() - entry_ts) / 60, source, row["id"]),
                )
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
    def overview(self) -> dict[str, Any]:
        account = self.account()
        positions = self.positions()
        algos = self.open_algo_orders()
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
            "stop_online": stop_online, "risk_off": self._risk_off,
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
            tp = entry * (1 + TP_PCT / 100 if side == "LONG" else 1 - TP_PCT / 100)
            sl = entry * (1 - SL_PCT / 100 if side == "LONG" else 1 + SL_PCT / 100)
            notional = equity * POSITION_MULT
            qty = max(MIN_QTY, _round_qty(notional / entry))
            out.append({
                "sector": signal["sector"], "symbol": signal["symbol"],
                "side": side, "side_cn": "多单" if side == "LONG" else "空单",
                "entry": round(entry, 2), "tp": round(tp, 2), "sl": round(sl, 2),
                "tp_u": round(abs(tp - entry) * qty, 2), "sl_u": round(abs(sl - entry) * qty, 2),
                "margin": round(qty * entry / LEVERAGE, 2), "basis": round(signal["basis_pct"] or 0, 2),
                "vol": round(signal["quote_volume"] or 0, 2), "funding": round(signal["funding_apr"] or 0, 2),
                "signal_id": signal["id"],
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
                      sector: str | None = None, note: str | None = None) -> dict[str, Any]:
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
    def start(self, enabled: bool = True) -> None:
        if not enabled or self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="trading-hourly", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.wait(60):
            now = datetime.now(timezone.utc)
            if now.minute == 0:
                try:
                    self.run_once(execute=True)
                except Exception:  # noqa: BLE001
                    pass

    def stop(self) -> None:
        self._stop.set()
