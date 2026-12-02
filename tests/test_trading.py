"""Trading module: real-interface shapes, persistence and ROI formulas."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from binancetrade.api.trading import SECTOR_DEFAULT, TradingService


class FakeNode:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def gateway(self, payload: dict):
        self.calls.append(payload)
        path = payload["path"]
        if path == "/fapi/v1/exchangeInfo":
            return {"ok": True, "data": {"symbols": [{
                "symbol": "NVDAUSDT",
                "filters": [
                    {"filterType": "LOT_SIZE", "stepSize": "0.01", "minQty": "0.01"},
                    {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                    {"filterType": "MIN_NOTIONAL", "notional": "5"},
                ],
            }]}}
        if path == "/fapi/v1/ticker/24hr":
            return {"ok": True, "data": {"lastPrice": "98", "quoteVolume": "70000000"}}
        if path == "/fapi/v1/premiumIndex":
            return {"ok": True, "data": {"lastFundingRate": "0.0001", "markPrice": "98"}}
        if path == "/fapi/v2/account":
            return {"ok": True, "data": {
                "totalWalletBalance": "1000", "totalMarginBalance": "1010",
                "availableBalance": "500", "totalUnrealizedProfit": "10",
                "totalInitialMargin": "300",
            }}
        if path == "/fapi/v2/positionRisk":
            return {"ok": True, "data": [{
                "symbol": "NVDAUSDT", "positionSide": "LONG", "positionAmt": "2",
                "entryPrice": "95", "markPrice": "100", "unRealizedProfit": "10",
                "leverage": "10", "notional": "200", "liquidationPrice": "90",
            }]}
        if path in ("/fapi/v1/openOrders", "/fapi/v1/userTrades"):
            return {"ok": True, "data": []}
        if path == "/fapi/v1/openAlgoOrders":
            return {"ok": True, "data": [{
                "symbol": "NVDAUSDT", "positionSide": "LONG", "side": "SELL",
                "type": "STOP_MARKET", "triggerPrice": "96", "closePosition": True,
                "algoId": 1, "algoStatus": "NEW",
            }, {
                "symbol": "NVDAUSDT", "positionSide": "LONG", "side": "SELL",
                "type": "TAKE_PROFIT_MARKET", "triggerPrice": "105", "closePosition": True,
                "algoId": 2, "algoStatus": "NEW",
            }]}
        return {"ok": True, "data": {}}


def test_scan_persists_signal_and_plan_from_interfaces(tmp_path: Path, monkeypatch) -> None:
    node = FakeNode()
    service = TradingService(node, tmp_path)
    monkeypatch.setattr(service, "_us_quote", lambda symbol: (100.0, {"raw": "test"}))
    scan = service.scan()
    assert scan["scanned"] > 0
    nvda = next(row for row in scan["rows"] if row["symbol"] == "NVDAUSDT")
    assert nvda["basis_pct"] == pytest.approx(-2.0)
    assert nvda["triggered"] is True
    assert nvda["side"] == "LONG"
    with sqlite3.connect(service.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] >= 1
        assert conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0] >= 1
    plan = service.plan(scan)
    assert plan and plan[0]["margin"] > 0


def test_overview_and_position_roe_use_exchange_fields(tmp_path: Path) -> None:
    service = TradingService(FakeNode(), tmp_path)
    overview = service.overview()
    assert overview["account_return_pct"] == pytest.approx(1.0)
    assert overview["position_return_pct"] == pytest.approx(10 / 300 * 100, abs=0.01)
    positions = service.positions_view()
    assert positions[0]["roe_pct"] == pytest.approx(50.0)  # 10 / (200/10) * 100
    assert positions[0]["stop_online"] is True


def test_symbol_bias_hot_update_and_six_tables(tmp_path: Path) -> None:
    service = TradingService(FakeNode(), tmp_path)
    updated = service.update_symbol("NVDAUSDT", bias=1)
    assert updated["bias"] == 1
    assert set(SECTOR_DEFAULT) == {row["sector"] for row in service.symbols()}
    with sqlite3.connect(service.db_path) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"symbols", "snapshots", "signals", "orders", "trades", "runs", "equity_curve"} <= tables
