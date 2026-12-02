import { useEffect, useState } from 'react'
import { AlertTriangle, RefreshCw, ShieldCheck, ShieldX, Zap } from 'lucide-react'
import { api } from '../api'
import { Badge, Button, Card, CardHead, ErrorNote, Stat } from '../components/ui'
import { fmtMoney } from '../format'

type Overview = { wallet_balance:number; margin_balance:number; available_balance:number; unrealized_pnl:number; account_return_pct:number; position_return_pct:number; stop_online:boolean; risk_off:boolean; positions:number; open_orders:number; ts:number }
type Position = { symbol:string; side:string; side_cn:string; qty:number; entry_price:number; mark_price:number; upnl:number; roe_pct:number; leverage:number; notional:number; liq_price:number; stop_price:number|null; tp_price:number|null; stop_online:boolean }
type Algo = { symbol:string; action:string; kind:string; trigger_price:number; distance_pct:number; qty:string|number; status:string; algo_id:number }
type Plan = { sector:string; symbol:string; side_cn:string; signal_id:number; entry:number; tp:number; sl:number; tp_u:number; sl_u:number; margin:number; basis:number; vol:number; funding:number }
type Trade = { id:number; symbol:string; side:string; qty:number; entry_ts:number; entry_price:number; exit_price:number|null; pnl:number|null; exit_reason:string|null; holding_minutes:number|null }
type Run = { id:number; ts:number; scanned:number; triggered:number; opened:number; error:string|null }

export function TradePage() {
  const [overview, setOverview] = useState<Overview | null>(null)
  const [positions, setPositions] = useState<Position[]>([])
  const [algos, setAlgos] = useState<Algo[]>([])
  const [plan, setPlan] = useState<Plan[]>([])
  const [trades, setTrades] = useState<Trade[]>([])
  const [runs, setRuns] = useState<Run[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const load = async () => {
    try {
      const [o, p, a, pl, t, r] = await Promise.all([
        api.tradeOverview(), api.tradePositions(), api.tradeAlgoOrders(),
        api.tradePlan(), api.tradeTrades(), api.tradeRuns(),
      ])
      setOverview(o as unknown as Overview); setPositions(p as unknown as Position[])
      setAlgos(a as unknown as Algo[]); setPlan(pl as unknown as Plan[])
      setTrades(t as unknown as Trade[]); setRuns(r as unknown as Run[]); setError('')
    } catch (err) { setError(err instanceof Error ? err.message : String(err)) }
  }
  useEffect(() => { void load() }, [])
  const run = async () => {
    if (!window.confirm('立即扫描并执行真实交易？')) return
    setBusy(true); setError('')
    try {
      await api.tradeRun(); await load()
    } catch (err) { setError(err instanceof Error ? err.message : String(err)) }
    finally { setBusy(false) }
  }

  return <div className="space-y-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><h1 className="text-[15px] font-semibold text-ink">交易 · 美股代币板块轮动</h1>
        <p className="mt-1 text-[11.5px] text-faint">基础/资金费/成交额来自 Binance + qt.gtimg.cn · hedge 模式 · 真实接口</p></div>
      <div className="flex gap-2">
        <Button variant="primary" onClick={run} loading={busy}><Zap size={14} /> 立即运行</Button>
        <Button onClick={load}><RefreshCw size={14} /> 刷新</Button>
      </div>
    </div>
    {error ? <ErrorNote>{error}</ErrorNote> : null}
    {overview ? <>
      <div className="flex flex-wrap gap-3">
        <Badge tone={overview.stop_online ? 'up' : 'down'}>
          {overview.stop_online ? <ShieldCheck size={14} /> : <ShieldX size={14} />}
          {overview.stop_online ? '止损保护在线' : '止损保护缺失'}
        </Badge>
        {overview.risk_off ? <Badge tone="warn"><AlertTriangle size={14} /> 风控降级：只平不开</Badge> : null}
      </div>
      <div className="grid gap-3 sm:grid-cols-3 xl:grid-cols-6">
        <Stat label="钱包余额" value={`$${fmtMoney(overview.wallet_balance)}`} />
        <Stat label="保证金余额" value={`$${fmtMoney(overview.margin_balance)}`} />
        <Stat label="可用" value={`$${fmtMoney(overview.available_balance)}`} />
        <Stat label="未实现盈亏" value={`$${fmtMoney(overview.unrealized_pnl)}`} tone={overview.unrealized_pnl >= 0 ? 1 : -1} />
        <Stat label="账户收益率" value={`${overview.account_return_pct >= 0 ? '+' : ''}${overview.account_return_pct.toFixed(2)}%`} tone={overview.account_return_pct >= 0 ? 1 : -1} />
        <Stat label="总持仓收益率" value={`${overview.position_return_pct >= 0 ? '+' : ''}${overview.position_return_pct.toFixed(2)}%`} tone={overview.position_return_pct >= 0 ? 1 : -1} />
      </div>
    </> : null}

    <Card><CardHead title="持仓" hint={`${positions.length} 个持仓`} />
      <div className="overflow-auto"><table className="w-full min-w-[900px] text-[11.5px]"><thead className="text-faint"><tr>
        <th className="py-2 text-left">标的</th><th className="text-left">方向</th><th className="text-right">数量</th><th className="text-right">开仓价</th><th className="text-right">标记价</th><th className="text-right">浮盈亏</th><th className="text-right">收益率</th><th className="text-right">杠杆</th><th className="text-right">名义</th><th className="text-right">强平价</th><th className="text-right">止损</th><th className="text-right">止盈</th>
      </tr></thead><tbody>{positions.map((p) => <tr key={`${p.symbol}-${p.side}`} className="border-t border-line-soft/60">
        <td className="py-2 font-mono text-ink">{p.symbol}</td><td><Badge tone={p.side === 'LONG' ? 'up' : 'down'}>{p.side_cn}</Badge></td>
        <td className="text-right font-mono">{p.qty}</td><td className="text-right font-mono">{p.entry_price}</td><td className="text-right font-mono">{p.mark_price}</td>
        <td className={`text-right font-mono ${p.upnl >= 0 ? 'text-up' : 'text-down'}`}>{p.upnl}</td><td className={`text-right font-mono ${p.roe_pct >= 0 ? 'text-up' : 'text-down'}`}>{p.roe_pct.toFixed(2)}%</td>
        <td className="text-right font-mono">{p.leverage}x</td><td className="text-right font-mono">{p.notional}</td><td className="text-right font-mono">{p.liq_price}</td>
        <td className={`text-right font-mono ${p.stop_online ? 'text-up' : 'text-down'}`}>{p.stop_price ?? '缺失'}</td><td className="text-right font-mono">{p.tp_price ?? '—'}</td>
      </tr>)}</tbody></table>{positions.length === 0 ? <p className="py-4 text-center text-[11px] text-faint">当前无持仓</p> : null}</div>
    </Card>

    <Card><CardHead title="条件单" hint={`${algos.length} 张`} />
      <div className="overflow-auto"><table className="w-full min-w-[760px] text-[11.5px]"><thead className="text-faint"><tr><th className="py-2 text-left">标的</th><th>动作</th><th>类型</th><th className="text-right">触发价</th><th className="text-right">距标记价</th><th className="text-right">数量</th><th className="text-right">状态</th></tr></thead>
        <tbody>{algos.map((a) => <tr key={`${a.algo_id}`} className="border-t border-line-soft/60"><td className="py-2 font-mono text-ink">{a.symbol}</td><td>{a.action}</td><td>{a.kind}</td><td className="text-right font-mono">{a.trigger_price}</td><td className="text-right font-mono">{a.distance_pct.toFixed(2)}%</td><td className="text-right">{a.qty}</td><td className="text-right">{a.status}</td></tr>)}</tbody></table></div>
    </Card>

    <Card><CardHead title="交易计划" hint={`${plan.length} 个候选`} />
      <div className="overflow-auto"><table className="w-full min-w-[900px] text-[11.5px]"><thead className="text-faint"><tr><th className="py-2 text-left">板块</th><th>标的</th><th>方向</th><th className="text-right">入场</th><th className="text-right">止盈</th><th className="text-right">止损</th><th className="text-right">止盈金额</th><th className="text-right">止损金额</th><th className="text-right">保证金</th><th className="text-right">基差</th><th className="text-right">成交额</th><th className="text-right">资金费APR</th></tr></thead>
        <tbody>{plan.map((p) => <tr key={`${p.symbol}-${p.signal_id}`} className="border-t border-line-soft/60"><td className="py-2">{p.sector}</td><td className="font-mono text-ink">{p.symbol}</td><td>{p.side_cn}</td><td className="text-right font-mono">{p.entry}</td><td className="text-right font-mono">{p.tp}</td><td className="text-right font-mono">{p.sl}</td><td className="text-right font-mono text-up">{p.tp_u}</td><td className="text-right font-mono text-down">{p.sl_u}</td><td className="text-right font-mono">{p.margin}</td><td className="text-right font-mono">{p.basis}%</td><td className="text-right font-mono">{p.vol}</td><td className="text-right font-mono">{p.funding}%</td></tr>)}</tbody></table></div>
    </Card>

    <div className="grid gap-4 xl:grid-cols-2">
      <Card><CardHead title="成交记录" hint="历史只追加" /><div className="overflow-auto"><table className="w-full text-[11.5px]"><thead className="text-faint"><tr><th className="py-2 text-left">标的</th><th>方向</th><th className="text-right">入场</th><th className="text-right">出场</th><th className="text-right">盈亏</th><th>原因</th></tr></thead><tbody>{trades.map((t) => <tr key={t.id} className="border-t border-line-soft/60"><td className="py-2 font-mono">{t.symbol}</td><td>{t.side === 'LONG' ? '多单' : '空单'}</td><td className="text-right">{t.entry_price}</td><td className="text-right">{t.exit_price ?? '—'}</td><td className={`text-right ${(t.pnl ?? 0) >= 0 ? 'text-up' : 'text-down'}`}>{t.pnl ?? '—'}</td><td>{t.exit_reason ?? '持仓中'}</td></tr>)}</tbody></table></div></Card>
      <Card><CardHead title="运行记录" /><div className="overflow-auto"><table className="w-full text-[11.5px]"><thead className="text-faint"><tr><th className="py-2 text-left">时间</th><th className="text-right">扫描</th><th className="text-right">触发</th><th className="text-right">开仓</th><th>错误</th></tr></thead><tbody>{runs.map((r) => <tr key={r.id} className="border-t border-line-soft/60"><td className="py-2 text-faint">{new Date(r.ts * 1000).toLocaleString('zh-CN', { hour12: false })}</td><td className="text-right">{r.scanned}</td><td className="text-right">{r.triggered}</td><td className="text-right">{r.opened}</td><td className="max-w-[220px] truncate text-down">{r.error ?? '—'}</td></tr>)}</tbody></table></div></Card>
    </div>
  </div>
}
