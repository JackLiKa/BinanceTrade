---
title: "09 成本模型与净盈亏"
updated: 2026-12-03
tags: [cost, fees, funding, slippage]
source: "BinanceTrade 代码与实盘记录（2026-12-03 快照）"
---

## 成本构成
- 手续费：双边 taker 0.05% × 2（保守计），名义 15 U 时约 0.015 U。
- 资金费：按年化 ÷ 3 ÷ 365 得单期(8h)，持有期按小时折算。
- 滑点：下单预期价与成交均价之差，记入 `trades.slippage_bps`（多单为正表示买贵）。

## 记账字段
`trades`：`pnl`（毛）、`fees`、`funding_cost`、`pnl_net`（净）、`slippage_bps`、`kind`（信号腿）、`exit_reason`。
按腿统计与看板均用净额；毛额保留在 tooltip 里供核对。

## 资金费率的两层含义
1. 成本：持仓要付/收资金费；
2. 信号：费率是永续对现货的"租金"，费率高说明套利盘在压价 → 基差收敛概率上升；
   但若费率很高而基差已接近 0，说明价差已被吃完，属于晚到，不应再进。
