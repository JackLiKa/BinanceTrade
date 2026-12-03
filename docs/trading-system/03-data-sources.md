---
title: "03 数据来源与引用规则"
updated: 2026-12-03
tags: [data, sources, reference]
source: "BinanceTrade 代码与实盘记录（2026-12-03 快照）"
---

## 外部数据源与用途
| 数据 | 来源 | 说明 |
| --- | --- | --- |
| 永续行情 | 币安 `/fapi/v1/ticker/24hr`、`/premiumIndex`、`/klines` | 经服务内网关，签名写操作需 `confirm=true` |
| 美股现价 | `https://qt.gtimg.cn/q=us{CODE}`（GBK） | 字段 [3] 现价 [4] 昨收 [29] 报价时间；美股休市时是上一收盘价 |
| 大盘方向 | `qt.gtimg.cn` 的 QQQ | 当日涨跌幅 ≤ −0.3% 视为大盘下行 |
| 新闻 | `api-one-wscn.awtmt.com` 两个频道 | 6 分钟同步，90 天 TTL |
| 财报 | Nasdaq `api.nasdaq.com/api/calendar/earnings` | 免 Key；失败降级 Alpha Vantage `EARNINGS_CALENDAR` |
| BTC 参照 | 币安 BTCUSDT K 线 | 用于加密代理标的的 beta 调整 |

## 引用规则（关键）
1. **休市时美股价是冻结值**：此时的"基差"只是开盘跳空预期，不是可交易价差 → 休市禁止基差交易。
2. **报价时效**：盘中若报价时间超过 15 分钟 → 判"报价过期"，该标的本轮不产生信号。
3. **加密代理需剥离币价**：`basis_adj = (1+basis)/(1+beta×BTC自上次收盘涨跌) − 1`，
   beta 用 4h 收益率回归（40 根）现算，限幅 [0.5,2.5]，R²<0.3 不调整，调整后 |基差| 不得变大。
4. **映射异常兜底**：|基差| > 25% 一律跳过，防标的代码撞车（如 STX）。
