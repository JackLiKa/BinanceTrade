---
title: "05 选票与候选池（候选发现 → 采纳）"
updated: 2026-12-03
tags: [candidates, discovery, adoption]
source: "BinanceTrade 代码与实盘记录（2026-12-03 快照）"
---

## 候选发现（每小时）
1. 读最近 60 条 importance ≥ 2 的新闻；
2. 用公司词典（50+ 中英文名 → 美股代码）匹配标题；
3. 排除已在池子里的标的；
4. 打分：`提及次数×2 + |情绪| + 是否有政策主题`；方向取「政策主题方向 > 情绪 > WATCH」；
5. 校验币安是否有该永续且 `status=TRADING`，否则丢弃；
6. 写入 `candidates` 表（status=proposed）。

## 自动采纳
- 条件：分数 ≥ 8 且方向明确，**或** 情绪极端（±3 及以上）。
- 每次扫描最多自动采纳 2 个；采纳后写入 `symbols`（sector 标「新闻驱动」、bias 按方向），
  并在选择理由后追加「｜自动采纳」。
- WATCH 一律不自动采纳。

## 手动采纳
页面 https://bt.jacklika.com/candidates.html —— 首次粘贴令牌（存 localStorage），逐条「采纳 / 拒绝」，
可「立即扫描」。接口：`GET /api/trade/candidates`、`POST /api/trade/candidates/adopt|reject`、`GET /api/trade/candidates/scan`。
采纳前会再次校验合约存在性，不存在直接报错。
