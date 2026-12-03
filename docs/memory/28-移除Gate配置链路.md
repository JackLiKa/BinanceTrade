# 28 移除 Gate 配置链路，固定 Binance-only

> 2026-12-02

## 删除

- `src/binancetrade/api/live_gate.py` 整个 Gate 实盘服务
- `GateFeed`（模拟盘 Gate 公开行情）
- `GATE_API_KEY` / `GATE_API_SECRET` 配置与 Admin 写入
- `/api/live/*`、`/api/admin/live`、旧 Live 页面
- `tests/test_live_gate.py`、Gate 外部接口白名单
- 服务器 `.env` 中旧 `BINANCETRADE_LIVE_*` 配置（备份保留）
- `web/src/pages/Live.tsx` 与相关前端 API 类型

## 保留

- Binance USDⓈ-M 东京节点
- `PaperConfig.source` 固定为 `binance`
- 模拟盘 `source=binance` 正常运行
- 自动实盘 `#/auto-live` 仍为 Binance-only

## 验证

- 测试：174 项通过
- `/api/paper`：source=binance，status=running，无错误
- `/api/live`：404（旧 Gate 接口已删除）
- 服务器 `.env`：无 `GATE_*`、无 `BINANCETRADE_LIVE_*`
- `.env` 备份：`/home/ubuntu/binancetrade/.env.bak.gate-removal.*`
