---
title: "06 事件与新闻判断逻辑"
updated: 2026-12-03
tags: [news, events, earnings, veto]
source: "BinanceTrade 代码与实盘记录（2026-12-03 快照）"
---

## 新闻管线
- 频道：`us-stock-channel`、`global-channel`（华尔街见闻），6 分钟同步。
- 过滤：黑名单一票否决；关键词权重（高 3 / 中 2 / 低 1）；来源阈值（live ≥ 2、article ≥ 1）。
- 情绪：正词表（超预期/上调/中标/回购/涨价/订单…）与负词表（下调/调查/诉讼/亏损/减持/制裁…）计数取符号。
- 入库：`news(ts, title, kind, importance, sentiment, tags, source)`，90 天 TTL。

## 财报与事件
- Nasdaq 日历 21 天滚动（备源 Alpha Vantage），写 `events(symbol, kind, title, ts, impact)`。
- 72 小时内 `impact=high` 的事件 → 上下文 veto，禁止开仓。
- 空头闸额外检查 24 小时内是否有财报事件（视为"公司暴雷"候选理由）。

## 上下文打分与 veto
`context_cards()` 为每个标的给出 F（基本面分）、E（事件分）、N（新闻分）→ bias 与 veto，
缓存 5 分钟。veto 或方向与 bias 冲突 → 跳过开仓，理由落 decisions。
