"""数据同步：美股财报日历（Nasdaq 公共 API）+ 新闻定时抓取。

参考旧项目 TradingWorkstation 的 news_sync_scheduler：
- 启动时补抓，之后周期性同步；
- 这里用轻量守护线程实现（服务是单进程 FastAPI，不引入 APScheduler 依赖）。

财报源：https://api.nasdaq.com/api/calendar/earnings?date=YYYY-MM-DD （无需 API Key）
落到 events 表（kind=财报，impact=high），并回写 symbols.earnings_date。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

NASDAQ_CAL = "https://api.nasdaq.com/api/calendar/earnings?date={date}"
EARNINGS_AHEAD_DAYS = 45
SYNC_INTERVAL = 6 * 3600  # 6 小时
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
    "Accept": "application/json",
}


def _symbols_of_interest() -> set[str]:
    return {
        "NVDA", "TSM", "AMD", "MU", "MRVL", "ALAB", "CRWV", "ETN", "VRT", "GEV",
        "ORCL", "PLTR", "COIN", "MSTR", "HOOD", "SPCX", "DELL", "SKHY",
    }


class SyncMixin:
    """供 TradingService 继承：财报同步与后台守护线程。"""

    def sync_earnings(self, days_ahead: int = EARNINGS_AHEAD_DAYS) -> dict[str, Any]:
        """抓取未来若干天的美股财报日历，写入 events 与 symbols.earnings_date。"""
        wanted = _symbols_of_interest()
        added, matched = 0, []
        today = datetime.now(timezone.utc).date()
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS events ("
                " id INTEGER PRIMARY KEY, symbol TEXT, kind TEXT, title TEXT,"
                " ts REAL NOT NULL, impact TEXT DEFAULT 'mid', created_at REAL DEFAULT 0);"
            )
        for offset in range(days_ahead + 1):
            day = today + timedelta(days=offset)
            try:
                req = urllib.request.Request(NASDAQ_CAL.format(date=day.isoformat()), headers=HEADERS)
                with urllib.request.urlopen(req, timeout=20) as resp:
                    payload = json.loads(resp.read().decode())
            except Exception:  # noqa: BLE001
                continue
            rows = ((payload.get("data") or {}).get("rows")) or []
            for row in rows:
                sym = str(row.get("symbol") or "").upper()
                if sym not in wanted:
                    continue
                usdt = f"{sym}USDT"
                ts = datetime(day.year, day.month, day.day, 20, 0, tzinfo=timezone.utc).timestamp()
                title = f"{row.get('name') or sym} 财报（{row.get('time') or '待定'}）"
                with self._connect() as conn:
                    exists = conn.execute(
                        "SELECT 1 FROM events WHERE symbol=? AND kind='财报' AND abs(ts-?)<86400 LIMIT 1",
                        (usdt, ts),
                    ).fetchone()
                    if not exists:
                        conn.execute(
                            "INSERT INTO events(symbol,kind,title,ts,impact,created_at) VALUES(?,?,?,?,?,?)",
                            (usdt, "财报", title[:200], ts, "high", time.time()),
                        )
                        added += 1
                    conn.execute(
                        "UPDATE symbols SET earnings_date=?, event_soon=1 WHERE symbol=?",
                        (day.isoformat(), usdt),
                    )
                matched.append({"symbol": usdt, "date": day.isoformat(), "time": row.get("time")})
        return {"added": added, "matched": matched, "days": days_ahead + 1}

    def sync_news_batch(self, limit: int = 80) -> dict[str, Any]:
        """抓一批新闻入库（复用上下文引擎的抓取与打标）。"""
        try:
            items = self._fetch_news_uncached(limit) if hasattr(self, "_fetch_news_uncached") else None
        except Exception:  # noqa: BLE001
            items = None
        if items is None:
            from .trading_extra import fetch_news

            items = fetch_news(limit=limit)
        inserted = self.save_news(items)
        return {"fetched": len(items), "inserted": inserted, "db": self.news_stats()}

    # -- 后台守护 -------------------------------------------------------
    def start_sync(self, *, first_delay: float = 15.0) -> None:
        if getattr(self, "_sync_thread", None) and self._sync_thread.is_alive():
            return

        def _loop() -> None:
            time.sleep(first_delay)
            while True:
                try:
                    self.sync_earnings()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    self.sync_news_batch()
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(SYNC_INTERVAL)

        self._sync_thread = threading.Thread(target=_loop, name="bt-sync", daemon=True)
        self._sync_thread.start()

    def sync_status(self) -> dict[str, Any]:
        alive = bool(getattr(self, "_sync_thread", None) and self._sync_thread.is_alive())
        return {"thread_alive": alive, "interval_hours": SYNC_INTERVAL / 3600,
                "earnings_ahead_days": EARNINGS_AHEAD_DAYS}
