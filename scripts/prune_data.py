#!/usr/bin/env python3
"""数据保留：定期清理过期明细，控制数据库体积。

保留策略：
- snapshots / signals：14 天（每 15 分钟 22 条，是增长最快的表）
- signal_outcomes：30 天
- decisions：30 天
- runs：90 天
- news：90 天（业务本身也按 90 天 TTL）
- equity_curve：永久（每天仅 96 条）
"""

from __future__ import annotations

import sqlite3
import time

DB = "/home/ubuntu/binancetrade/var/trading.db"
PLAN = [
    ("snapshots", 14),
    ("signals", 14),
    ("signal_outcomes", 30),
    ("decisions", 30),
    ("runs", 90),
    ("news", 90),
]


def main() -> int:
    conn = sqlite3.connect(DB, timeout=20)
    conn.execute("PRAGMA journal_mode=WAL")
    total = 0
    for table, days in PLAN:
        cutoff = time.time() - days * 86400
        col = "ts"
        try:
            cur = conn.execute(f"DELETE FROM {table} WHERE {col} < ?", (cutoff,))
            removed = cur.rowcount
            total += removed
            print(f"{table:16s} 清理 {removed:>6d} 行（保留 {days} 天）")
        except Exception as exc:  # noqa: BLE001
            print(f"{table:16s} 跳过：{exc}")
    conn.commit()
    try:
        conn.execute("VACUUM")
    except Exception:  # noqa: BLE001
        pass
    conn.close()
    print("合计清理", total, "行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
