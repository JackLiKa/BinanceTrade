# 32 AstrBot 执行服务补齐（BINANCETRADE_SPEC）

> 2026-12-02 · v0.3.5 · 仅新增，不改已有字段

## 新增

- `GET /api/trade/signals?limit=50`
- `GET /api/trade/report`（一次返回 overview 状态 + positions/algo/plan/last_run）
- `POST /api/trade/kill {enable:false}`：只平不开；`{enable:true}` 恢复
- `POST /api/trade/close {symbol,position_side?}`：手动平仓
- `trades.source_signal_id` / `source`，`trades` 归档 userTrades，失败用实时 mark 标记 `derived`
- `runs.skipped_json`、closed 计数
- 唯一索引 `ux_trades_source_signal`，并发 run 由进程锁串行
- 单日亏损 >20% 持久化 kill；连续 3 次下单失败暂停
- 每次写操作前后 JSONL 审计

## 已实测

```text
/api/trade/report 200
/api/trade/signals 200
/api/trade/trades 200
/api/trade/equity 200
当前 CRWV 持仓 adopted trade 已落库，source_signal_id=49
当前 algo 2 张，stop_online=true
```

## 说明

- `trades` 历史只追加，平仓只回填 exit 字段，不删除。
- 开仓仍要求 STOP_MARKET 保护；保护缺失会记录 audit。
