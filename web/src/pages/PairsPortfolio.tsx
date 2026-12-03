import { useState } from 'react'
import { Layers, Play, RefreshCw, Square } from 'lucide-react'
import { api } from '../api'
import { Badge, Button, Card, CardHead, ErrorNote, Stat } from '../components/ui'
import { CumulativeChart } from '../components/charts'
import { fmtBeijingTime, fmtMoney } from '../format'

type Pair = { a: string; b: string; sector: string; corr: number; coint_p: number; days: number; beta?: number; z?: number; capital?: number; equity?: number; position?: number }
type State = { status: string; capital: number; equity: number; return_pct: number; max_drawdown_pct: number; portfolio_z: number; pairs: Pair[]; points: Array<{ t: number; v: number }>; last_error: string | null; last_tick_at: string | null }

const initial = { capital: 1000, max_pairs: 6, per_sector: 2, min_days: 100, min_corr: 0.7, coint_p_max: 0.05, lookback: 20, entry_z: 2, exit_z: 0, stop_z: 4, max_hold_days: 30, fee_bps: 2, poll_seconds: 10 }

export function PairsPortfolioPage() {
  const [state, setState] = useState<State | null>(null)
  const [scan, setScan] = useState<Pair[]>([])
  const [form, setForm] = useState(initial)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const load = async () => {
    setBusy(true); setError('')
    try {
      const [s, p] = await Promise.all([api.portfolioStatus(), api.portfolioScan()])
      setState(s as unknown as State)
      setScan((p as { selected?: Pair[] }).selected ?? [])
    } catch (err) { setError(err instanceof Error ? err.message : String(err)) }
    finally { setBusy(false) }
  }
  const start = async () => {
    setBusy(true); setError('')
    try { setState(await api.portfolioStart(form) as unknown as State); await load() }
    catch (err) { setError(err instanceof Error ? err.message : String(err)) }
    finally { setBusy(false) }
  }
  const stop = async () => {
    setBusy(true)
    try { setState(await api.portfolioStop() as unknown as State) } catch (err) { setError(String(err)) }
    finally { setBusy(false) }
  }
  const field = (key: keyof typeof form, label: string) => (
    <label className="text-[11px] text-faint">{label}
      <input className="mt-1 w-full rounded border border-line bg-elevated px-2 py-1.5 font-mono text-[12px] text-ink" type="number" value={form[key]} onChange={(e) => setForm({ ...form, [key]: Number(e.target.value) })} />
    </label>
  )

  return <div className="space-y-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><h1 className="text-[15px] font-semibold text-ink">多配对组合 · 模拟盘</h1>
        <p className="mt-1 text-[11.5px] text-faint">同板块协整配对 · 每板块最多 1–2 对 · 等资金分配 · 组合净值/z/回撤</p></div>
      <Badge tone={state?.status === 'running' ? 'warn' : 'neutral'}>{state?.status ?? '未加载'}</Badge>
    </div>
    {error ? <ErrorNote>{error}</ErrorNote> : null}
    <Card>
      <CardHead title="参数" right={<Button onClick={load} loading={busy}><RefreshCw size={13} /> 扫描/刷新</Button>} />
      <div className="grid gap-3 sm:grid-cols-4">
        {field('capital', '总本金')}{field('max_pairs', '最多配对')}{field('per_sector', '每板块最多')}{field('min_days', '最少重叠天数')}
        {field('min_corr', '最低相关性')}{field('coint_p_max', '协整 p 上限')}{field('lookback', 'z 回看')}{field('entry_z', '开仓 |z|')}
        {field('exit_z', '平仓 z')}{field('stop_z', '止损 |z|')}{field('max_hold_days', '最长持仓天')}{field('fee_bps', '单边 bp')}
      </div>
      <div className="mt-4 flex gap-2">
        <Button variant="primary" onClick={start} loading={busy} disabled={state?.status === 'running'}><Play size={14} /> 启动组合模拟</Button>
        <Button variant="danger" onClick={stop} loading={busy} disabled={state?.status !== 'running'}><Square size={14} /> 停止</Button>
      </div>
    </Card>
    {state ? <Card>
      <CardHead title="组合状态" right={<Badge tone={state.return_pct >= 0 ? 'up' : 'down'}>{state.return_pct >= 0 ? '+' : ''}{state.return_pct.toFixed(2)}%</Badge>} />
      <div className="grid gap-3 sm:grid-cols-4">
        <Stat label="组合权益" value={`$${fmtMoney(state.equity)}`} sub={`本金 $${fmtMoney(state.capital)}`} />
        <Stat label="组合 z" value={state.portfolio_z.toFixed(3)} />
        <Stat label="最大回撤" value={`-${state.max_drawdown_pct.toFixed(2)}%`} tone={-1} />
        <Stat label="配对数量" value={String(state.pairs.length)} sub={state.last_tick_at ? `${fmtBeijingTime(state.last_tick_at)} 北京时间` : '—'} />
      </div>
      {state.points.length > 1 ? <div className="mt-3"><CumulativeChart points={state.points} height={220} /></div> : null}
      <div className="mt-4 overflow-auto">
        <table className="w-full min-w-[720px] text-[11.5px]"><thead className="text-faint"><tr>
          <th className="py-2 text-left">配对</th><th className="text-left">板块</th><th className="text-right">corr</th><th className="text-right">协整 p</th><th className="text-right">z</th><th className="text-right">仓位</th><th className="text-right">权益</th>
        </tr></thead><tbody>
          {state.pairs.map((p) => <tr key={`${p.a}-${p.b}`} className="border-t border-line-soft/60">
            <td className="py-2 font-mono text-ink">{p.a} / {p.b}</td><td className="text-muted">{p.sector}</td>
            <td className="text-right font-mono">{Number(p.corr).toFixed(3)}</td><td className="text-right font-mono">{Number(p.coint_p).toFixed(3)}</td>
            <td className="text-right font-mono">{Number(p.z).toFixed(3)}</td><td className="text-right font-mono">{p.position ?? 0}</td>
            <td className="text-right font-mono">{fmtMoney(Number(p.equity))}</td>
          </tr>)}
        </tbody></table>
      </div>
    </Card> : null}
    <Card>
      <CardHead title="扫描候选" hint={`${scan.length} 对（按板块/协整/天数过滤后）`} right={<Layers size={14} />} />
      <div className="grid gap-2 sm:grid-cols-2">
        {scan.map((p) => <div key={`${p.a}-${p.b}`} className="flex items-center justify-between rounded border border-line-soft px-3 py-2 text-[11.5px]">
          <span className="font-mono text-ink">{p.a} / {p.b}</span><span className="text-muted">{p.sector} · corr {p.corr.toFixed(3)} · p {p.coint_p.toFixed(3)}</span>
        </div>)}
        {scan.length === 0 ? <p className="text-[12px] text-faint">暂无候选，先点扫描/刷新。</p> : null}
      </div>
    </Card>
  </div>
}
