---
title: "10 验证体系：影子统计与按腿统计"
updated: 2026-12-03
tags: [validation, statistics, shadow]
source: "BinanceTrade 代码与实盘记录（2026-12-03 快照）"
---

## 影子统计（signal_outcomes）
- 每个信号（含未成交）在 5/15/30/60 分钟后记录收益，价格取"目标时点的 1 分钟 K 线收盘价"
  （早期版本误用当前价，产生前视偏差，已修）。
- 去重：同标的同方向 60 分钟内只算一条（否则同一波行情被重复计数，样本虚高）。
- 接口：`GET /api/trade/stats/edge?days=14`；手动补录：`POST /api/trade/stats/shadow/run`。
- 首次去重后样本 n=9/14，结论与未去重时相反 → 说明十几条样本不足以定论，需积累到 100+。

## 按腿统计（stats_legs）
- 维度：basis / intraday / sector_momentum / sector_reversion / event_momentum / event_reversal。
- 指标：笔数、胜率、累计净盈亏、单笔均值、平均滑点。
- 接口：`GET /api/trade/stats/legs?days=30`；看板「按信号腿统计」区块展示。

## 原则
阈值调整必须以影子/按腿数据为依据；单日盈亏不构成证据。
