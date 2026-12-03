---
title: "02 标的池与分组"
updated: 2026-12-03
tags: [universe, sector, core-satellite]
source: "BinanceTrade 代码与实盘记录（2026-12-03 快照）"
---

## 池子现状（22 个启用标的）
半导体：NVDA、AMD、MU、TSM、MRVL、ALAB、SNDK、WDC
电力设备：ETN、VRT、GEV
算力租赁：CRWV
加密相关：MSTR、COIN、HOOD
软件云：ORCL、PLTR
硬件：DELL
叙事：SPCX
新闻驱动：TSLA、META
自选：GOOGL

## 分组
- **核心**（`CORE_SYMBOLS`）：NVDA、MU、AMD、TSM、ETN、VRT —— 流动性最好、基差最干净，门槛 2.0%。
- **卫星**：其余全部 —— 偏离大但点差宽、易插针，门槛 2.5%，且同时最多 1 个。
- **加密代理**（`CRYPTO_BETA_SYMBOLS`）：MSTR、COIN、HOOD —— 休市时基差需做币价调整。

## 标的自检
`validate_symbols()` 逐标的比对「永续价 vs 美股现价」，偏离 >25% 判映射错误并自动停用。
教训：币安 `STXUSDT` 是 Stacks 代币（0.25 U），不是希捷（577 U），已被自动停用；
该机制每 6 小时跑一次，写入 `symbol_checks` 表，诊断接口 `GET /api/trade/diag/symbol-map?run=true`。
