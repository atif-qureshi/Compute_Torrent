export type AdminUser = {
  id: string
  email: string
  name: string
  role: 'admin'
  role_label?: string
}

export type LogEvent = {
  id: string
  seq: number
  timestamp: string
  level: 'INFO' | 'WARNING' | 'ERROR' | 'DEBUG' | string
  category: string
  node_id?: string | null
  task_id?: string | null
  message: string
  details?: Record<string, any> | null
}

export async function apiRequest<T = any>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    ...options,
    headers: {
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...options.headers,
    },
  })
  const body = await response.json().catch(() => ({}))
  if (response.status === 401 && typeof window !== 'undefined' && !window.location.pathname.startsWith('/login')) {
    window.location.href = `/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`
    throw new Error('Administrator session expired')
  }
  if (!response.ok) {
    throw new Error(typeof body.detail === 'string' ? body.detail : `Request failed (${response.status})`)
  }
  return body as T
}

export function resolveAdminWsUrl(wsUrlFromServer: string | null, wsPort: string, ticket: string): string {
  const encodedTicket = encodeURIComponent(ticket)
  if (wsUrlFromServer) {
    const base = wsUrlFromServer.replace(/\/$/, '')
    return `${base}${base.includes('?') ? '&' : '?'}token=${encodedTicket}`
  }
  if (typeof window === 'undefined') {
    return `ws://127.0.0.1:${wsPort || '8001'}/ws/admin?token=${encodedTicket}`
  }
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  const host = window.location.hostname || '127.0.0.1'
  const port = wsPort || '8001'
  return `${proto}//${host}:${port}/ws/admin?token=${encodedTicket}`
}

export function statusLabel(status?: string | null): string {
  const map: Record<string, string> = {
    healthy: 'Healthy',
    ready: 'Ready',
    online: 'Online',
    idle: 'Idle',
    busy: 'Working',
    working: 'Working',
    paused: 'Paused',
    offline: 'Offline',
    revoked: 'Revoked',
    pending: 'Queued',
    queued: 'Queued',
    allocated: 'Processing',
    processing: 'Processing',
    resolving: 'Processing',
    profiling_capacity: 'Processing',
    loading: 'Preparing',
    downloading_model: 'Downloading',
    connecting_layers: 'Connecting',
    running: 'Processing',
    verifying: 'Verifying',
    benchmarking: 'Verifying',
    verified: 'Verified',
    completed: 'Completed',
    failed: 'Failed',
    cancelled: 'Cancelled',
    unavailable: 'Unavailable',
    connected: 'Connected',
    reconnecting: 'Reconnecting',
    polling: 'Polling Fallback',
  }
  if (!status) return 'Unknown'
  return map[status] || status.replace(/_/g, ' ')
}

export function statusTone(status?: string | null): 'positive' | 'negative' | 'attention' | 'neutral' {
  const s = (status || '').toLowerCase()
  if (['healthy', 'ready', 'online', 'idle', 'completed', 'verified', 'connected'].includes(s)) return 'positive'
  if (['failed', 'revoked', 'error', 'unavailable', 'offline'].includes(s)) return 'negative'
  if (['busy', 'working', 'paused', 'queued', 'pending', 'allocated', 'processing', 'verifying', 'benchmarking', 'running', 'loading', 'downloading_model', 'connecting_layers', 'resolving', 'profiling_capacity', 'reconnecting', 'polling'].includes(s)) {
    return 'attention'
  }
  return 'neutral'
}

export function formatNumber(value: any, digits = 0): string {
  return typeof value === 'number' && Number.isFinite(value)
    ? value.toLocaleString(undefined, { maximumFractionDigits: digits })
    : 'N/A'
}

export function formatBps(bps?: number | null): string {
  if (typeof bps !== 'number' || !Number.isFinite(bps) || bps < 0) return 'N/A'
  if (bps < 1024) return `${bps.toFixed(0)} B/s`
  if (bps < 1024 * 1024) return `${(bps / 1024).toFixed(1)} KB/s`
  if (bps < 1024 * 1024 * 1024) return `${(bps / (1024 * 1024)).toFixed(2)} MB/s`
  return `${(bps / (1024 * 1024 * 1024)).toFixed(2)} GB/s`
}

export function formatUptime(seconds?: number | null): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return 'N/A'
  const s = Math.floor(seconds)
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = s % 60
  if (d > 0) return `${d}d ${h}h ${m}m`
  if (h > 0) return `${h}h ${m}m ${sec}s`
  if (m > 0) return `${m}m ${sec}s`
  return `${sec}s`
}

export function formatDate(value: any): string {
  if (!value) return 'N/A'
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return 'N/A'
  return date.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

export function formatTimeOnly(value: any): string {
  if (!value) return '--:--:--'
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return '--:--:--'
  return date.toLocaleTimeString(undefined, { hour12: false })
}
