import { useEffect, useState } from 'react'
import { FlaskConical, Play, Square, RefreshCw } from 'lucide-react'
import { api } from '../api'
import { Badge, Button, Card, CardHead, ErrorNote, Stat } from '../components/ui'
import { CumulativeChart } from '../components/charts'
import { fmtBeijingTime, fmtMoney } from '../format'

type PairRow = { a: string; b: string; corr: number; coint_p?: number; eligible?: boolean; days?: number }
type PairState = {
  status: string; symbol_a: string; symbol_b: string; beta: number; corr: number; coint_p: number; z: number
  position: number; equity: number; capital: number; return_pct: number
  trades: Array<Record<string, unknown>>; points: Array<{ t: number; v: number }>
  last_error: string | null; last_tick_at: string | null
}

const initial = {
  symbol_a: 'JPMUSDT', symbol_b: 'GSUSDT', capital: 1000, interval: '1d',
  lookback: 20, entry_z: 2, exit_z: 0, stop_z: 4, max_hold: 30,
  min_corr: 0.7, coint_p_max: 0.05, allow_weak_pair: false, fee_bps: 2, poll_seconds: 5,
}

export function PairsPage() {
  const [state, setState] = useState<PairState | null>(null)
  const [pairs, setPairs] = useState<PairRow[]>([])
  const [form, setForm] = useState(initial)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const load = async () => {
    setBusy(true)
    try {
      const [status, scan] = await Promise.all([api.pairsStatus(), api.pairsScan()])
      setState(status as unknown as PairState)
      setPairs((scan as { pairs?: PairRow[] }).pairs ?? [])
      setError('')
    } catch (err) { setError(err instanceof Error ? err.message : String(err)) }
    finally { setBusy(false) }
  }
  useEffect(() => { void load() }, [])

  const start = async () => {
    setBusy(true); setError('')
    try { setState(await api.pairsStart(form) as unknown as PairState) }
    catch (err) { setError(err instanceof Error ? err.message : String(err)) }
    finally { setBusy(false) }
  }
  const stop = async () => {
    setBusy(true)
    try { setState(await api.pairsStop() as unknown as PairState) } catch (err) { setError(String(err)) }
    finally { setBusy(false) }
  }
  const field = (key: keyof typeof form, label: string) => (
    <label className="text-[11px] text-faint">{label}
      <input className="mt-1 w-full rounded border border-line bg-elevated px-2 py-1.5 font-mono text-[12px] text-ink"
        type={typeof form[key] === 'number' ? 'number' : 'text'} value={String(form[key])}
        onChange={(event) => setForm({ ...form, [key]: typeof form[key] === 'number' ? Number(event.target.value) : event.target.value })} />
    </label>
  )
  const eligible = pairs.filter((row) => row.eligible)

  return <div className="space-y-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><h1 className="text-[15px] font-semibold text-ink">配对交易 · 模拟盘</h1>
        <p className="mt-1 text-[11.5px] text-faint">文章策略移植：对数价差 z-score，|z|&gt;2 开仓，回归 0 平仓，|z|&gt;4 或超时止损。</p></div>
      <Badge tone={state?.status === 'running' ? 'warn' : 'neutral'}>{state?.status ?? '未加载'}</Badge>
    </div>
    {error ? <ErrorNote>{error}</ErrorNote> : null}
    <Card>
      <CardHead title="配对扫描" hint={`约 100 个 Binance 股票代币 · 日线扫描 ${pairs.length} 对 · 相关性阈值 ${form.min_corr}`} right={<Button onClick={load} loading={busy}><RefreshCw size={13} /> 刷新</Button>} />
      {pairs.length === 0 ? <p className="py-3 text-[12px] text-faint">暂无扫描结果</p> : <div className="grid gap-2 sm:grid-cols-2">
        {pairs.slice(0, 6).map((row) => <button key={`${row.a}-${row.b}`} type="button"
          onClick={() => setForm({ ...form, symbol_a: row.a, symbol_b: row.b })}
          className="flex items-center justify-between rounded border border-line-soft px-3 py-2 text-left text-[11.5px] hover:bg-elevated">
          <span className="font-mono text-ink">{row.a} / {row.b}</span>
          <span className={row.corr >= form.min_corr ? 'text-up' : 'text-down'}>corr {row.corr.toFixed(3)} · p {row.coint_p?.toFixed(3) ?? '—'}</span>
        </button>)}
      </div>}
      {eligible.length === 0 ? <p className="mt-2 text-[11px] text-down">当前没有 pair 达到 {form.min_corr} 的相关性，默认不能启动；文章前提不成立。</p> : null}
    </Card>
    <Card>
      <CardHead title="参数" />
      <div className="grid gap-3 sm:grid-cols-4">
        {field('symbol_a', 'A 腿')}{field('symbol_b', 'B 腿')}{field('capital', '模拟本金')}{field('interval', 'K线周期')}
        {field('lookback', 'z-score 回看')}{field('entry_z', '开仓 |z|')}{field('exit_z', '平仓 z')}{field('stop_z', '止损 |z|')}
        {field('max_hold', '最长持仓 bars')}{field('min_corr', '最低相关性')}{field('coint_p_max', '协整 p 上限')}{field('fee_bps', '单边费率 bp')}{field('poll_seconds', '轮询秒')}
      </div>
      <label className="mt-3 flex items-center gap-2 text-[11.5px] text-muted">
        <input type="checkbox" checked={form.allow_weak_pair} onChange={(e) => setForm({ ...form, allow_weak_pair: e.target.checked })} />
        仅研究：允许低相关 pair 启动（不建议）
      </label>
      <div className="mt-4 flex gap-2">
        <Button variant="primary" onClick={start} loading={busy} disabled={state?.status === 'running'}><Play size={14} /> 启动模拟</Button>
        <Button variant="danger" onClick={stop} loading={busy} disabled={state?.status !== 'running'}><Square size={14} /> 停止</Button>
      </div>
    </Card>
    {state ? <Card>
      <CardHead title="运行状态" right={<Badge tone={state.position === 0 ? 'neutral' : state.position > 0 ? 'up' : 'down'}>{state.position === 0 ? '空仓' : state.position > 0 ? '多 A / 空 B' : '空 A / 多 B'}</Badge>} />
      <div className="grid gap-3 sm:grid-cols-4">
        <Stat label="权益" value={`$${fmtMoney(state.equity)}`} sub={`本金 $${fmtMoney(state.capital)}`} />
        <Stat label="模拟收益" value={`${state.return_pct >= 0 ? '+' : '−'}${Math.abs(state.return_pct).toFixed(2)}%`} tone={state.return_pct >= 0 ? 1 : -1} />
        <Stat label="当前 z" value={state.z.toFixed(3)} sub={`corr ${state.corr.toFixed(3)} · p ${state.coint_p.toFixed(3)} · beta ${state.beta.toFixed(3)}`} />
        <Stat label="持仓 bars" value={String(state.trades.length)} sub={state.last_tick_at ? `${fmtBeijingTime(state.last_tick_at)} 北京时间` : '—'} />
      </div>
      {state.points.length > 1 ? <div className="mt-3"><CumulativeChart points={state.points} height={200} /></div> : null}
      <div className="mt-4 overflow-auto">
        <table className="w-full min-w-[560px] text-[11.5px]"><thead className="text-faint"><tr><th className="py-2 text-left">时间</th><th className="text-right">仓位</th><th className="text-right">z</th><th className="text-right">A</th><th className="text-right">B</th><th className="text-right">权益</th></tr></thead>
          <tbody>{[...state.trades].reverse().map((row, i) => <tr key={i} className="border-t border-line-soft/60">
            <td className="py-1.5 text-faint">{String(row.ts ?? '')}</td><td className="text-right font-mono">{String(row.position)}</td>
            <td className="text-right font-mono">{String(row.z)}</td><td className="text-right font-mono">{String(row.price_a)}</td>
            <td className="text-right font-mono">{String(row.price_b)}</td><td className="text-right font-mono">{fmtMoney(Number(row.equity))}</td>
          </tr>)}</tbody></table>
        {state.trades.length === 0 ? <p className="py-3 text-center text-[11px] text-faint">暂无模拟成交</p> : null}
      </div>
    </Card> : null}
  </div>
}
