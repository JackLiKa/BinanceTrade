# 29 Binance TP/SL 迁移到 Algo Order

> 2026-12-02 · 修复 `-4120`

## 原因

Binance USDⓈ-M 自 2025-12-09 起，条件单迁移：

- `STOP_MARKET`
- `STOP`
- `TAKE_PROFIT_MARKET`
- `TAKE_PROFIT`
- `TRAILING_STOP_MARKET`

旧 `/fapi/v1/order` 会返回 `-4120`，要求使用 Algo Order。

## 新接口

```text
POST   /fapi/v1/algoOrder          下单
GET    /fapi/v1/openAlgoOrders     查询未触发
DELETE /fapi/v1/algoOrder          撤单（algoId）
```

关键字段：

```text
type=STOP_MARKET
algoType=CONDITIONAL
triggerPrice=...      # 不是 stopPrice
quantity=...
clientAlgoId=...      # 不是 clientOrderId
positionSide=...
workingType=CONTRACT_PRICE
```

响应 ID：`algoId`。

## gt 修复

- 节点网关写白名单加入 `/fapi/v1/algoOrder`
- `BinanceFuturesClient.place_algo_order()`
- `place_order()` 自动把条件单转到 Algo API
- `open_algo_orders()` / `cancel_algo_order()`
- 适配器 `/order` 支持 `triggerPrice`/`stopPrice`、`closePosition`
- `/open_orders` 同时返回普通单和 Algo 单
- `/open_algo_orders`、`/cancel`（algoId）支持
- `closePosition=true` 会换算成数量 + `reduceOnly`

## 验证

```text
GET /fapi/v1/openAlgoOrders -> 200, data=[]
pytest 175 项通过
```

尚未用真实 STOP_MARKET 下单验证；需要用小仓位/测试环境确认触发和撤单。

## 真实小单验证（2026-12-02）

- 标的：MUUSDT
- 类型：BUY STOP_MARKET（无持仓，远端不会触发）
- 数量：0.01（该合约 step/min）
- 触发价：1071.12（当时 mark 约 714.07）
- 结果：
  - `POST /fapi/v1/algoOrder` → 200，algoId=2000001791467915
  - `GET /fapi/v1/openAlgoOrders` → 可见该单
  - `DELETE /fapi/v1/algoOrder` → 200 success
  - 再次查询 → `[]`
- 第一次尝试 0.001 数量返回 `-1111 Precision`，被网关包装成 502；已改为透传 4xx 原始错误。
