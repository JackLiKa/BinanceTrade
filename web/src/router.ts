import { useEffect, useState } from 'react'
import { defaultRoute } from './env'

export const ROUTES = [
  'overview',
  'market',
  'strategy',
  'backtest',
  'paper',
  'live',
  'binance',
  'binance-api',
  'auto-live',
  'pairs',
  'pairs-portfolio',
  'trade',
  'orders',
  'positions',
  'pnl',
  'risk',
  'quality',
  'settings',
] as const

export type RouteName = (typeof ROUTES)[number]

/** 允许直接访问的 history 路径（服务端 catch-all 返回 SPA index）。 */
function readPath(): RouteName | null {
  const path = window.location.pathname.replace(/\/+$/, '')
  return path === '/pnl' ? 'pnl' : null
}

function read(): RouteName {
  const raw = window.location.hash.replace(/^#\/?/, '').split('?')[0]
  if ((ROUTES as readonly string[]).includes(raw)) return raw as RouteName
  return readPath() ?? defaultRoute()
}

export function navigate(route: RouteName): void {
  if (read() === route) return
  window.location.hash = `#/${route}`
}

export function useRoute(): RouteName {
  const [route, setRoute] = useState<RouteName>(read)
  useEffect(() => {
    const onChange = () => {
      setRoute(read())
      window.scrollTo({ top: 0 })
    }
    window.addEventListener('hashchange', onChange)
    if (!window.location.hash || window.location.hash === '#/') {
      window.location.hash = `#/${readPath() ?? defaultRoute()}`
    }
    return () => window.removeEventListener('hashchange', onChange)
  }, [])
  return route
}
