import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Download, RefreshCw } from 'lucide-react'
import {
  api,
  type PnlCurvePoint,
  type PnlDailyPoint,
  type PnlGroupRow,
  type PnlHoldingRow,
  type PnlReport,
  type PnlTrade,
  type PnlWalletPoint,
} from '../api'
import { Badge, Button, Card, CardHead, Empty, ErrorNote, Skeleton, Stat } from '../components/ui'
import {
  cx,
  fmtBeijingTime,
  fmtDate,
  fmtDuration,
  fmtMoney,
  fmtPct,
  fmtPrice,
  fmtTime,
  signClass,
} from '../format'
import { useFetch } from '../hooks'

const UP = '#0ecb81'
const DOWN = '#f6465d'
const INFO = '#4a9eff'
const FAINT = '#5e6673'
const GRID = 'rgba(43, 49, 57, 0.6)'

const RANGES = [
  { days: 0, label: '全部' },
  { days: 1, label: '今天' },
  { days: 7, label: '7天' },
  { days: 30, label: '30天' },
]

function useMeasuredWidth() {
  const ref = useRef<HTMLDivElement | null>(null)
  const [width, setWidth] = useState(0)

  useEffect(() => {
    const element = ref.current
    if (!element) return
    const measure = () => setWidth(element.clientWidth)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [])

  return { ref, width }
}

interface ChartPoint {
  ts: number
  value: number
}

/** 同一个日期只保留一个 tick，避免多笔成交落在同一天时出现重复日期。 */
function dateTicks(points: ChartPoint[], maxTicks = 4): ChartPoint[] {
  const byDate = new Map<string, ChartPoint>()
  for (const point of points) byDate.set(fmtDate(point.ts), point)
  const unique = [...byDate.values()]
  if (unique.length <= maxTicks) return unique
  return Array.from({ length: maxTicks }, (_, index) => {
    const position = Math.round((index * (unique.length - 1)) / (maxTicks - 1))
    return unique[position]
  })
}

function LineChart({
  points,
  color = UP,
  format = fmtMoney,
  zero = true,
  height = 240,
  id,
}: {
  points: ChartPoint[]
  color?: string
  format?: (value: number) => string
  zero?: boolean
  height?: number
  id: string
}) {
  const { ref, width } = useMeasuredWidth()
  const data = useMemo(
    () =>
      points
        .filter((point) => Number.isFinite(point.ts) && Number.isFinite(point.value))
        .slice()
        .sort((a, b) => a.ts - b.ts),
    [points],
  )
  const w = Math.max(320, width || 640)
  const ticks = useMemo(() => dateTicks(data), [data])

  if (!data.length) {
    return (
      <div ref={ref} className="py-10 text-center text-[12px] text-muted">
        暂无数据
      </div>
    )
  }

  const padL = 64
  const padR = 12
  const padT = 14
  const padB = 28
  const plotW = Math.max(10, w - padL - padR)
  const plotH = Math.max(10, height - padT - padB)
  const values = data.map((point) => point.value)
  let y0 = Math.min(...values)
  let y1 = Math.max(...values)
  if (zero) {
    y0 = Math.min(y0, 0)
    y1 = Math.max(y1, 0)
  }
  if (y1 === y0) y1 = y0 + 1
  const firstTs = data[0].ts
  const lastTs = data[data.length - 1].ts
  const sx = (ts: number) =>
    lastTs === firstTs ? padL + plotW / 2 : padL + ((ts - firstTs) / (lastTs - firstTs)) * plotW
  const sy = (value: number) => padT + plotH - ((value - y0) / (y1 - y0)) * plotH
  const line = data
    .map((point, index) => `${index ? 'L' : 'M'} ${sx(point.ts).toFixed(1)} ${sy(point.value).toFixed(1)}`)
    .join(' ')
  const baseline = sy(zero ? 0 : y0)
  const area =
    `M ${sx(data[0].ts).toFixed(1)} ${baseline.toFixed(1)} ` +
    data.map((point) => `L ${sx(point.ts).toFixed(1)} ${sy(point.value).toFixed(1)}`).join(' ') +
    ` L ${sx(data[data.length - 1].ts).toFixed(1)} ${baseline.toFixed(1)} Z`
  const gradientId = `pnl-area-${id}`

  return (
    <div ref={ref} className="w-full min-w-0 overflow-hidden">
      <svg width={w} height={height} viewBox={`0 0 ${w} ${height}`} role="img">
        <defs>
          <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor={color} stopOpacity="0.26" />
            <stop offset="1" stopColor={color} stopOpacity="0" />
          </linearGradient>
        </defs>
        {Array.from({ length: 5 }, (_, index) => {
          const fraction = index / 4
          const y = padT + fraction * plotH
          const value = y1 - (y1 - y0) * fraction
          return (
            <g key={index}>
              <line x1={padL} y1={y} x2={w - padR} y2={y} stroke={GRID} strokeWidth={1} />
              <text x={padL - 8} y={y + 3.5} fill={FAINT} fontSize={10} textAnchor="end">
                {format(value)}
              </text>
            </g>
          )
        })}
        {zero ? (
          <line
            x1={padL}
            y1={sy(0)}
            x2={w - padR}
            y2={sy(0)}
            stroke="#3a475c"
            strokeDasharray="3 3"
          />
        ) : null}
        <path d={area} fill={`url(#${gradientId})`} />
        <path d={line} fill="none" stroke={color} strokeWidth={2} strokeLinejoin="round" />
        {ticks.map((tick, index) => {
          const anchor = index === 0 ? 'start' : index === ticks.length - 1 ? 'end' : 'middle'
          return (
            <text
              key={`${tick.ts}-${index}`}
              x={sx(tick.ts)}
              y={height - 8}
              fill={FAINT}
              fontSize={10}
              textAnchor={anchor}
            >
              {fmtDate(tick.ts).slice(5)}
            </text>
          )
        })}
      </svg>
    </div>
  )
}

function DailyBars({ rows, height = 240 }: { rows: PnlDailyPoint[]; height?: number }) {
  const { ref, width } = useMeasuredWidth()
  const data = useMemo(
    () =>
      rows
        .filter((row) => Number.isFinite(row.pnl))
        .slice()
        .sort((a, b) => a.date.localeCompare(b.date)),
    [rows],
  )
  const w = Math.max(320, width || 640)

  if (!data.length) {
    return (
      <div ref={ref} className="py-10 text-center text-[12px] text-muted">
        暂无数据
      </div>
    )
  }

  const padL = 64
  const padR = 12
  const padT = 14
  const padB = 28
  const plotW = Math.max(10, w - padL - padR)
  const plotH = Math.max(10, height - padT - padB)
  const values = data.map((row) => row.pnl)
  let y0 = Math.min(0, ...values)
  let y1 = Math.max(0, ...values)
  if (y1 === y0) y1 = y0 + 1
  const sy = (value: number) => padT + plotH - ((value - y0) / (y1 - y0)) * plotH
  // 按容器宽度计算槽位和柱宽，柱子永远不会越过左右内边距。
  const slot = plotW / Math.max(1, data.length)
  const barW = Math.max(2, Math.min(42, slot * 0.62))
  const labelStep = Math.max(1, Math.ceil(data.length / 6))
  const labelIndexes = new Set<number>()
  for (let index = 0; index < data.length; index += labelStep) labelIndexes.add(index)
  labelIndexes.add(data.length - 1)
  const clipId = `pnl-bars-clip`

  return (
    <div ref={ref} className="w-full min-w-0 overflow-hidden">
      <svg width={w} height={height} viewBox={`0 0 ${w} ${height}`} role="img">
        <defs>
          <clipPath id={clipId}>
            <rect x={padL} y={padT} width={plotW} height={plotH} />
          </clipPath>
        </defs>
        {Array.from({ length: 5 }, (_, index) => {
          const fraction = index / 4
          const y = padT + fraction * plotH
          const value = y1 - (y1 - y0) * fraction
          return (
            <g key={index}>
              <line x1={padL} y1={y} x2={w - padR} y2={y} stroke={GRID} strokeWidth={1} />
              <text x={padL - 8} y={y + 3.5} fill={FAINT} fontSize={10} textAnchor="end">
                {fmtMoney(value)}
              </text>
            </g>
          )
        })}
        <line x1={padL} y1={sy(0)} x2={w - padR} y2={sy(0)} stroke="#3a475c" />
        <g clipPath={`url(#${clipId})`}>
          {data.map((row, index) => {
            const center = padL + slot * (index + 0.5)
            const y = sy(row.pnl)
            const zeroY = sy(0)
            const top = Math.min(y, zeroY)
            const barHeight = Math.max(1, Math.abs(zeroY - y))
            return (
              <rect
                key={`${row.date}-${index}`}
                x={center - barW / 2}
                y={top}
                width={barW}
                height={barHeight}
                rx={1}
                fill={row.pnl >= 0 ? UP : DOWN}
                opacity={0.85}
              />
            )
          })}
        </g>
        {[...labelIndexes]
          .sort((a, b) => a - b)
          .map((index) => {
            const center = padL + slot * (index + 0.5)
            const anchor = index === 0 ? 'start' : index === data.length - 1 ? 'end' : 'middle'
            return (
              <text
                key={`label-${index}`}
                x={center}
                y={height - 8}
                fill={FAINT}
                fontSize={10}
                textAnchor={anchor}
              >
                {data[index].date.slice(5)}
              </text>
            )
          })}
      </svg>
    </div>
  )
}

function GroupTable({ rows, first }: { rows: PnlGroupRow[]; first: string }) {
  if (!rows.length) {
    return <p className="py-8 text-center text-[12px] text-muted">暂无数据</p>
  }
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[640px] text-[11.5px]">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wider text-faint">
            <th className="py-2 pr-3 font-medium">{first}</th>
            <th className="py-2 pr-3 text-right font-medium">笔数</th>
            <th className="py-2 pr-3 text-right font-medium">胜率</th>
            <th className="py-2 pr-3 text-right font-medium">净盈亏</th>
            <th className="py-2 pr-3 text-right font-medium">成本</th>
            <th className="py-2 pr-3 text-right font-medium">均笔</th>
            <th className="py-2 pr-3 text-right font-medium">均ROI</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row, index) => (
            <tr key={`${row.key}-${index}`} className="border-t border-line-soft">
              {/* 接口返回的是 key（不是 symbol），首列不能再读空。 */}
              <td className="py-2 pr-3 font-mono text-ink">{row.key || '未知'}</td>
              <td className="py-2 pr-3 text-right font-mono tabular-nums text-muted">{row.trades}</td>
              <td className="py-2 pr-3 text-right font-mono tabular-nums text-muted">
                {fmtPct(row.win_rate, 1, false)}
              </td>
              <td className={cx('py-2 pr-3 text-right font-mono tabular-nums', signClass(row.net))}>
                {fmtMoney(row.net)}
              </td>
              <td className="py-2 pr-3 text-right font-mono tabular-nums text-muted">
                {fmtMoney(row.cost)}
              </td>
              <td className={cx('py-2 pr-3 text-right font-mono tabular-nums', signClass(row.avg_net))}>
                {fmtMoney(row.avg_net)}
              </td>
              <td className={cx('py-2 pr-3 text-right font-mono tabular-nums', signClass(row.avg_roi_pct))}>
                {fmtPct(row.avg_roi_pct)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function HoldingTable({ rows }: { rows: PnlHoldingRow[] }) {
  if (!rows.length) {
    return <p className="py-8 text-center text-[12px] text-muted">暂无数据</p>
  }
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[420px] text-[11.5px]">
        <thead>
          <tr className="text-left text-[10px] uppercase tracking-wider text-faint">
            <th className="py-2 pr-3 font-medium">持仓时长</th>
            <th className="py-2 pr-3 text-right font-medium">笔数</th>
            <th className="py-2 pr-3 text-right font-medium">胜率</th>
            <th className="py-2 pr-3 text-right font-medium">净盈亏</th>
            <th className="py-2 pr-3 text-right font-medium">均笔</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.label} className="border-t border-line-soft">
              <td className="py-2 pr-3 text-ink">{row.label}</td>
              <td className="py-2 pr-3 text-right font-mono tabular-nums text-muted">{row.trades}</td>
              <td className="py-2 pr-3 text-right font-mono tabular-nums text-muted">
                {fmtPct(row.win_rate, 1, false)}
              </td>
              <td className={cx('py-2 pr-3 text-right font-mono tabular-nums', signClass(row.net))}>
                {fmtMoney(row.net)}
              </td>
              <td
                className={cx(
                  'py-2 pr-3 text-right font-mono tabular-nums',
                  row.trades ? signClass(row.avg_net ?? row.net) : 'text-muted',
                )}
              >
                {row.trades ? fmtMoney(row.avg_net ?? 0) : '—'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

type TradeSortKey =
  | 'exit_ts'
  | 'symbol'
  | 'side'
  | 'kind'
  | 'entry'
  | 'exit'
  | 'net'
  | 'gross'
  | 'fees'
  | 'roi_pct'
  | 'hold_min'
  | 'exit_reason'

interface TradeColumn {
  key: TradeSortKey
  label: string
  align?: 'right'
  render: (trade: PnlTrade) => ReactNode
}

const TRADE_COLUMNS: TradeColumn[] = [
  { key: 'exit_ts', label: '平仓时间', render: (trade) => fmtTime(trade.exit_ts) },
  { key: 'symbol', label: '标的', render: (trade) => trade.symbol },
  {
    key: 'side',
    label: '方向',
    render: (trade) => (
      <Badge tone={trade.side === 'LONG' ? 'up' : trade.side === 'SHORT' ? 'down' : 'neutral'}>
        {trade.side || '—'}
      </Badge>
    ),
  },
  { key: 'kind', label: '腿', render: (trade) => trade.kind },
  { key: 'entry', label: '开仓', align: 'right', render: (trade) => fmtPrice(trade.entry) },
  { key: 'exit', label: '平仓', align: 'right', render: (trade) => fmtPrice(trade.exit) },
  {
    key: 'net',
    label: '净盈亏',
    align: 'right',
    render: (trade) => <span className={signClass(trade.net)}>{fmtMoney(trade.net)}</span>,
  },
  {
    key: 'gross',
    label: '毛利',
    align: 'right',
    render: (trade) => <span className={signClass(trade.gross)}>{fmtMoney(trade.gross)}</span>,
  },
  {
    key: 'fees',
    label: '手续费',
    align: 'right',
    render: (trade) => fmtMoney(trade.fees),
  },
  {
    key: 'roi_pct',
    label: 'ROI',
    align: 'right',
    render: (trade) => <span className={signClass(trade.roi_pct)}>{fmtPct(trade.roi_pct)}</span>,
  },
  {
    key: 'hold_min',
    label: '持仓',
    align: 'right',
    render: (trade) => fmtDuration(trade.hold_min * 60),
  },
  { key: 'exit_reason', label: '原因', render: (trade) => trade.exit_reason || '—' },
]

function exportCsv(report: PnlReport | null) {
  if (!report) return
  const head = [
    '平仓时间',
    '标的',
    '方向',
    '腿',
    '开仓',
    '平仓',
    '净盈亏',
    '毛利',
    '手续费',
    '资金费',
    'ROI%',
    '持仓分钟',
    '平仓原因',
  ]
  const quote = (value: unknown) => `"${String(value ?? '').replace(/"/g, '""')}"`
  const lines = [head.join(',')].concat(
    report.trades.map((trade) =>
      [
        new Date(trade.exit_ts * 1000).toISOString(),
        trade.symbol,
        trade.side,
        trade.kind,
        trade.entry,
        trade.exit,
        trade.net,
        trade.gross,
        trade.fees,
        trade.funding,
        trade.roi_pct,
        Math.round(trade.hold_min),
        quote(trade.exit_reason),
      ].join(','),
    ),
  )
  const blob = new Blob(['\ufeff' + lines.join('\n')], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `binancetrade_pnl_${new Date().toISOString().slice(0, 10)}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  URL.revokeObjectURL(url)
}

function PnlSkeleton() {
  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {Array.from({ length: 8 }).map((_, index) => (
          <Card key={index}>
            <Skeleton className="h-3 w-20" />
            <Skeleton className="mt-3 h-6 w-28" />
            <Skeleton className="mt-2 h-2.5 w-32" />
          </Card>
        ))}
      </div>
      <Card>
        <Skeleton className="h-3 w-36" />
        <Skeleton className="mt-4 h-[240px] w-full" />
      </Card>
    </div>
  )
}

export function Pnl() {
  const [days, setDays] = useState(0)
  const [kind, setKind] = useState('')
  const [sort, setSort] = useState<{ key: TradeSortKey; dir: 1 | -1 }>({
    key: 'exit_ts',
    dir: -1,
  })
  const report = useFetch(
    () => api.pnl({ days, kind: kind || undefined }),
    [days, kind],
    { pollMs: 60_000 },
  )
  const data = report.data

  const sortedTrades = useMemo(() => {
    const rows = [...(data?.trades ?? [])]
    return rows.sort((a, b) => {
      const va = a[sort.key]
      const vb = b[sort.key]
      if (typeof va === 'string' || typeof vb === 'string') {
        return sort.dir * String(va ?? '').localeCompare(String(vb ?? ''), 'zh-CN')
      }
      return sort.dir * (Number(va ?? 0) - Number(vb ?? 0))
    })
  }, [data?.trades, sort])

  if (report.loading && !data) return <PnlSkeleton />
  if (report.error && !data) return <ErrorNote>{report.error}</ErrorNote>
  if (!data) return <Empty title="暂无盈亏数据" body="历史成交为空，或接口暂时不可用。" />

  const summary = data.summary
  const curvePoints: ChartPoint[] = data.curve.map((point: PnlCurvePoint) => ({
    ts: point.ts,
    value: point.cum,
  }))
  const walletPoints: ChartPoint[] = data.wallet.map((point: PnlWalletPoint) => ({
    ts: point.ts,
    value: point.equity,
  }))
  const kindRows: PnlGroupRow[] = [
    ...data.by_kind,
    ...data.by_side.map((row) => ({ ...row, key: `方向 ${row.key}` })),
  ]
  const lastEquity = data.wallet.length ? data.wallet[data.wallet.length - 1].equity : null

  return (
    <div className="space-y-4">
      {report.error ? <ErrorNote>{report.error}</ErrorNote> : null}

      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-[12px] text-muted">
            {data.total} 笔已平仓 · 生成于 {fmtBeijingTime(data.generated_at)} · 自动刷新 60s
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {RANGES.map((range) => (
            <Button
              key={range.days}
              size="sm"
              variant={days === range.days ? 'primary' : 'outline'}
              onClick={() => setDays(range.days)}
            >
              {range.label}
            </Button>
          ))}
          <select
            value={kind}
            onChange={(event) => setKind(event.target.value)}
            className="h-8 rounded-lg border border-line bg-elevated px-2 text-[12px] text-ink outline-none"
          >
            <option value="">全部信号腿</option>
            {data.kinds.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>
          <Button size="sm" variant="outline" onClick={() => report.reload()}>
            <RefreshCw size={12} /> 刷新
          </Button>
          <Button size="sm" variant="outline" onClick={() => exportCsv(data)}>
            <Download size={12} /> 导出 CSV
          </Button>
        </div>
      </div>

      {summary.trades === 0 ? (
        <Card>
          <Empty title="暂无成交" body="当前筛选条件下没有已平仓成交。" />
        </Card>
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <Card>
              <Stat
                label="净盈亏"
                value={fmtMoney(summary.net)}
                sub={`毛利 ${fmtMoney(summary.gross)} · 成本 ${fmtMoney(summary.fees + summary.funding)}`}
                tone={summary.net}
                large
              />
            </Card>
            <Card>
              <Stat
                label="胜率"
                value={fmtPct(summary.win_rate, 1, false)}
                sub={`${summary.wins}胜 / ${summary.losses}负 / ${summary.trades}笔`}
                large
              />
            </Card>
            <Card>
              <Stat
                label="盈亏比"
                value={fmtMoney(summary.profit_factor)}
                sub={`均盈 ${fmtMoney(summary.avg_win)} / 均亏 ${fmtMoney(summary.avg_loss)}`}
                large
              />
            </Card>
            <Card>
              <Stat
                label="期望值"
                value={fmtMoney(summary.expectancy)}
                sub="每笔平均净收益"
                tone={summary.expectancy}
                large
              />
            </Card>
            <Card>
              <Stat
                label="最大回撤"
                value={fmtMoney(summary.max_dd)}
                sub={`相对累计峰值 ${fmtPct(summary.max_dd_pct, 0, false)}`}
                tone={-1}
                large
              />
            </Card>
            <Card>
              <Stat
                label="成本占比"
                value={fmtPct(summary.cost_pct, 0, false)}
                sub="手续费 + 资金费 / 毛利"
                tone={summary.cost_pct > 30 ? -1 : undefined}
                large
              />
            </Card>
            <Card>
              <Stat
                label="平均 ROI"
                value={fmtPct(summary.avg_roi_pct)}
                sub={`平均持仓 ${fmtDuration(summary.avg_hold_min * 60)}`}
                tone={summary.avg_roi_pct}
                large
              />
            </Card>
            <Card>
              <Stat
                label="最好 / 最差"
                value={`${fmtMoney(summary.best)} / ${fmtMoney(summary.worst)}`}
                sub={`日均夏普 ${fmtMoney(summary.sharpe_daily)}`}
                large
              />
            </Card>
          </div>

          <Card>
            <CardHead
              title="累计净盈亏"
              hint="含手续费 / 资金费 / 滑点"
              right={
                <Badge tone={summary.net >= 0 ? 'up' : 'down'}>
                  {fmtMoney(summary.net)} U
                </Badge>
              }
            />
            <LineChart id="cum" points={curvePoints} color={summary.net >= 0 ? UP : DOWN} />
          </Card>

          <div className="grid gap-4 xl:grid-cols-2">
            <Card>
              <CardHead
                title="账户权益"
                hint="钱包 + 浮盈"
                right={
                  lastEquity === null ? null : (
                    <Badge tone="info">{fmtMoney(lastEquity)} U</Badge>
                  )
                }
              />
              <LineChart id="wallet" points={walletPoints} color={INFO} zero={false} />
            </Card>
            <Card>
              <CardHead
                title="每日净盈亏"
                hint="按平仓日期聚合"
                right={<Badge tone="neutral">{data.daily.length} 天</Badge>}
              />
              <DailyBars rows={data.daily} />
            </Card>
          </div>

          <div className="grid gap-4 xl:grid-cols-2">
            <Card>
              <CardHead
                title="按标的"
                hint="同一标的的成交聚合"
                right={<Badge tone="neutral">{data.by_symbol.length}</Badge>}
              />
              <GroupTable rows={data.by_symbol} first="标的" />
            </Card>
            <Card>
              <CardHead
                title="按信号腿 / 方向"
                hint="basis / intraday 与 LONG / SHORT"
                right={<Badge tone="neutral">{kindRows.length}</Badge>}
              />
              <GroupTable rows={kindRows} first="信号腿 / 方向" />
            </Card>
          </div>

          <div className="grid gap-4 xl:grid-cols-2">
            <Card>
              <CardHead
                title="按平仓原因"
                hint="止盈 / 止损 / 信号退出等"
                right={<Badge tone="neutral">{data.by_exit.length}</Badge>}
              />
              <GroupTable rows={data.by_exit} first="平仓原因" />
            </Card>
            <Card>
              <CardHead title="持仓时长分组" hint="观察是否越拿越亏" />
              <HoldingTable rows={data.holding} />
            </Card>
          </div>

          <Card pad={false}>
            <div className="px-5 pt-5">
              <CardHead
                title="成交明细"
                hint="点击表头排序"
                right={<Badge tone="neutral">共 {sortedTrades.length} 笔</Badge>}
              />
            </div>
            <div className="max-h-[560px] overflow-auto">
              <table className="w-full min-w-[1120px] text-[11.5px]">
                <thead className="sticky top-0 bg-panel">
                  <tr className="text-left text-[10px] uppercase tracking-wider text-faint">
                    {TRADE_COLUMNS.map((column) => (
                      <th
                        key={column.key}
                        className={cx(
                          'whitespace-nowrap px-3 py-2 font-medium first:pl-5 last:pr-5',
                          column.align === 'right' && 'text-right',
                        )}
                      >
                        <button
                          type="button"
                          onClick={() =>
                            setSort((current) =>
                              current.key === column.key
                                ? { key: column.key, dir: current.dir === 1 ? -1 : 1 }
                                : { key: column.key, dir: -1 },
                            )
                          }
                          className="inline-flex items-center gap-1 transition-colors hover:text-ink"
                        >
                          {column.label}
                          {sort.key === column.key ? (sort.dir < 0 ? ' ↓' : ' ↑') : ''}
                        </button>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {sortedTrades.length === 0 ? (
                    <tr>
                      <td
                        colSpan={TRADE_COLUMNS.length}
                        className="px-5 py-8 text-center text-[12px] text-muted"
                      >
                        暂无成交
                      </td>
                    </tr>
                  ) : (
                    sortedTrades.map((trade, index) => (
                      <tr key={`${trade.id ?? trade.exit_ts}-${index}`} className="border-t border-line-soft">
                        {TRADE_COLUMNS.map((column) => (
                          <td
                            key={column.key}
                            className={cx(
                              'whitespace-nowrap px-3 py-2 font-mono tabular-nums text-muted first:pl-5 last:pr-5',
                              column.align === 'right' && 'text-right',
                            )}
                          >
                            {column.render(trade)}
                          </td>
                        ))}
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </Card>
        </>
      )}
    </div>
  )
}
