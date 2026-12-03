/** Runtime shell detection: the Android WebView app appends BinancetradeShell to its UA. */
export function isShellApp(): boolean {
  return typeof navigator !== 'undefined' && navigator.userAgent.includes('BinancetradeShell')
}

export function defaultRoute(): 'market' | 'overview' {
  return isShellApp() ? 'market' : 'overview'
}
