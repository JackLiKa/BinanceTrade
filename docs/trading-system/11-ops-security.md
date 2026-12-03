---
title: "11 运维、安全边界与权限"
updated: 2026-12-03
tags: [ops, security, permissions, health]
source: "BinanceTrade 代码与实盘记录（2026-12-03 快照）"
---

## 部署结构
- 服务：`binancetrade.service`（systemd，用户 ubuntu），监听 127.0.0.1:8000。
- 入口：cloudflared 隧道 → `https://bt.jacklika.com`（根路径即看板，8099 备用网关）。
- 定时：服务内每 15 分钟决策（:00/15/30/45）；新闻 6 分钟；财报 6 小时；候选 1 小时；
  标的自检 6 小时；每日清理；系统 cron 负责看板生成（2 分钟）、自愈（1 分钟）、健康检查（5 分钟）、
  数据库备份（03:30）、数据清理已移入服务（避免跨用户写库）。

## 权限与密钥
- `.gridtrade_token`：600；`data/.openrouter_key`：600；`var/av_key.txt`：600 + ACL 给 ubuntu 只读。
- 服务只对项目目录有 rwx（ACL），`.env` 只读不可写；sudoers 仅映射 4 条 systemctl（btctl 包装）。
- `/api/trade/*` 全部需要 Bearer 令牌；`/api/public/snapshot` 为只读公开快照（无敏感字段），CORS `*`。

## 健康检查（12 节点，每 5 分钟）
service_health / trade_overview / binance_node / positions_sync（真实比对 positionRisk）/
stop_orders / tunnel_bt / dashboard_fresh / news_sync / earnings_data / disk / mem。
异常写 `data/trading/alerts.jsonl`（保留 500 行），由 15 分钟汇报任务转告。

## 备份与保留
- 每日 03:30 用 `mode=ro&immutable=1` 热备 trading.db/health.db 到 `/home/wmac/backups/db`，保留 7 天。
- 数据保留：snapshots/signals 14 天、decisions 30 天、runs/news 90 天（服务内 `prune_data()`）。

## 铁律
任何触碰 `var/*.db` 的写操作必须由服务进程执行；外部脚本一律只读且用 immutable，
否则会在库目录留下他人属主的 -wal/-shm，导致服务「attempt to write a readonly database」。
