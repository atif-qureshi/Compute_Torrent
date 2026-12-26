import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { useRouter } from 'next/router'
import { AdminUser, apiRequest, LogEvent, resolveAdminWsUrl } from './api'

type WsState = 'connecting' | 'connected' | 'reconnecting' | 'polling'

type AdminContextValue = {
  user: AdminUser | null
  authLoading: boolean
  overview: any
  nodes: any[]
  tasksData: any
  analytics: any
  logs: LogEvent[]
  wsState: WsState
  streamPaused: boolean
  setStreamPaused: React.Dispatch<React.SetStateAction<boolean>>
  clearLogsView: () => void
  loading: boolean
  lastSyncedAt: number | null
  error: string
  refreshAll: () => Promise<void>
  patchNodeLocal: (nodeId: string, patch: Record<string, any>) => void
  signOut: () => Promise<void>
}

const AdminContext = createContext<AdminContextValue | null>(null)

export function AdminProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter()
  const isLoginPage = router.pathname === '/login'

  const [user, setUser] = useState<AdminUser | null>(null)
  const [authLoading, setAuthLoading] = useState(true)
  const [overview, setOverview] = useState<any>(null)
  const [nodes, setNodes] = useState<any[]>([])
  const [tasksData, setTasksData] = useState<any>(null)
  const [analytics, setAnalytics] = useState<any>(null)
  const [logs, setLogs] = useState<LogEvent[]>([])
  const [wsState, setWsState] = useState<WsState>('connecting')
  const [streamPaused, setStreamPaused] = useState(false)
  const [loading, setLoading] = useState(false)
  const [lastSyncedAt, setLastSyncedAt] = useState<number | null>(null)
  const [error, setError] = useState('')

  const seenSeqRef = useRef<Set<number>>(new Set())
  const clearedSeqCutoffRef = useRef<number>(0)
  const streamPausedRef = useRef<boolean>(false)
  streamPausedRef.current = streamPaused

  const appendEvents = useCallback((incoming: LogEvent[], reset = false) => {
    if (!Array.isArray(incoming)) return
    setLogs((prev) => {
      const base = reset ? [] : [...prev]
      if (reset) seenSeqRef.current.clear()
      for (const item of incoming) {
        if (!item || typeof item.seq !== 'number') continue
        if (item.seq <= clearedSeqCutoffRef.current) continue
        if (seenSeqRef.current.has(item.seq)) continue
        seenSeqRef.current.add(item.seq)
        base.push(item)
      }
      if (base.length > 1000) {
        return base.slice(-1000)
      }
      return base
    })
  }, [])

  const clearLogsView = useCallback(() => {
    setLogs((prev) => {
      const maxSeq = prev.reduce((m, e) => Math.max(m, e.seq || 0), clearedSeqCutoffRef.current)
      clearedSeqCutoffRef.current = maxSeq
      seenSeqRef.current.clear()
      return []
    })
  }, [])

  const refreshAll = useCallback(async () => {
    if (isLoginPage) return
    setLoading(true)
    try {
      const [ov, nd, tk, an] = await Promise.all([
        apiRequest('/api/admin/overview'),
        apiRequest('/api/admin/nodes'),
        apiRequest('/api/admin/tasks'),
        apiRequest('/api/admin/analytics'),
      ])
      setOverview(ov)
      setNodes(Array.isArray(nd?.items) ? nd.items : [])
      setTasksData(tk)
      setAnalytics(an)
      setError('')
      setLastSyncedAt(Date.now())
    } catch (err: any) {
      setError(err?.message || 'Unable to synchronize telemetry with backend')
    } finally {
      setLoading(false)
    }
  }, [isLoginPage])

  // Initial session validation against backend
  useEffect(() => {
    if (isLoginPage) {
      setAuthLoading(false)
      return
    }
    let cancelled = false
    setAuthLoading(true)
    apiRequest<{ authenticated: boolean; user: AdminUser }>('/api/auth/me')
      .then((res) => {
        if (!cancelled && res.authenticated) {
          setUser(res.user)
        }
      })
      .catch(() => {
        // apiRequest handles 401 redirect cleanly
      })
      .finally(() => {
        if (!cancelled) setAuthLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [isLoginPage])

  // REST initial load + adaptive polling fallback (2s when WS isn't connected, 15s full sync for tasks/analytics when WS streams nodes live)
  useEffect(() => {
    if (isLoginPage || !user) return
    void refreshAll()
    const intervalMs = wsState === 'connected' ? 15000 : 2000
    const timer = setInterval(() => {
      void refreshAll()
    }, intervalMs)
    return () => clearInterval(timer)
  }, [isLoginPage, user, wsState, refreshAll])

  const patchNodeLocal = useCallback((nodeId: string, patch: Record<string, any>) => {
    setNodes((prev) => prev.map((n) => (n.node_id === nodeId ? { ...n, ...patch } : n)))
  }, [])

  // Fetch initial log history once when authenticated
  useEffect(() => {
    if (isLoginPage || !user) return
    apiRequest<{ items: LogEvent[] }>('/api/admin/logs?limit=250')
      .then((res) => {
        if (Array.isArray(res.items)) appendEvents(res.items)
      })
      .catch(() => {})
  }, [isLoginPage, user, appendEvents])

  // Real-time WebSocket stream with automatic exponential backoff reconnect
  useEffect(() => {
    if (isLoginPage || !user) return
    let stopped = false
    let ws: WebSocket | null = null
    let retryTimer: any = null
    let pingTimer: any = null
    let attempt = 0

    const connect = async () => {
      if (stopped) return
      setWsState(attempt === 0 ? 'connecting' : 'reconnecting')
      try {
        const ticketRes = await apiRequest<{ ticket: string; ws_url: string | null; ws_port: string }>('/api/admin/ws-ticket')
        if (stopped) return
        const url = resolveAdminWsUrl(ticketRes.ws_url, ticketRes.ws_port, ticketRes.ticket)
        ws = new WebSocket(url)

        ws.onopen = () => {
          attempt = 0
          setWsState('connected')
          pingTimer = setInterval(() => {
            if (ws && ws.readyState === WebSocket.OPEN) {
              ws.send(JSON.stringify({ type: 'ping' }))
            }
          }, 20000)
        }

        ws.onmessage = (event) => {
          try {
            const msg = JSON.parse(event.data)
            if (msg.type === 'init') {
              if (msg.overview) setOverview(msg.overview)
              if (Array.isArray(msg.nodes)) setNodes(msg.nodes)
              if (Array.isArray(msg.logs)) appendEvents(msg.logs)
              setLastSyncedAt(Date.now())
            } else if (msg.type === 'nodes_snapshot') {
              if (Array.isArray(msg.nodes)) setNodes(msg.nodes)
              setLastSyncedAt(Date.now())
            } else if (msg.type === 'log_event' && msg.event) {
              if (!streamPausedRef.current) {
                appendEvents([msg.event])
              }
            } else if (msg.type === 'telemetry_snapshot') {
              if (msg.overview) setOverview(msg.overview)
              if (Array.isArray(msg.nodes)) setNodes(msg.nodes)
              if (msg.analytics_point) {
                setAnalytics((prev: any) => {
                  if (!prev) return prev
                  const hist = Array.isArray(prev.history) ? [...prev.history] : []
                  const last = hist[hist.length - 1]
                  if (!last || last.timestamp !== msg.analytics_point.timestamp) {
                    hist.push(msg.analytics_point)
                    if (hist.length > 240) hist.shift()
                  }
                  return { ...prev, history: hist }
                })
              }
              setLastSyncedAt(Date.now())
            }
          } catch {
            // Ignore malformed frame
          }
        }

        ws.onclose = () => {
          if (pingTimer) clearInterval(pingTimer)
          if (stopped) return
          attempt += 1
          setWsState(attempt >= 3 ? 'polling' : 'reconnecting')
          const delay = Math.min(15000, 1500 * Math.pow(1.6, attempt - 1))
          retryTimer = setTimeout(connect, delay)
        }

        ws.onerror = () => {
          ws?.close()
        }
      } catch {
        if (stopped) return
        attempt += 1
        setWsState('polling')
        const delay = Math.min(15000, 2000 * attempt)
        retryTimer = setTimeout(connect, delay)
      }
    }

    void connect()
    return () => {
      stopped = true
      if (retryTimer) clearTimeout(retryTimer)
      if (pingTimer) clearInterval(pingTimer)
      if (ws) ws.close()
    }
  }, [isLoginPage, user, appendEvents])

  const signOut = useCallback(async () => {
    try {
      await fetch('/api/auth/logout', { method: 'POST' })
    } finally {
      setUser(null)
      router.replace('/login')
    }
  }, [router])

  return (
    <AdminContext.Provider
      value={{
        user,
        authLoading,
        overview,
        nodes,
        tasksData,
        analytics,
        logs,
        wsState,
        streamPaused,
        setStreamPaused,
        clearLogsView,
        loading,
        lastSyncedAt,
        error,
        refreshAll,
        patchNodeLocal,
        signOut,
      }}
    >
      {children}
    </AdminContext.Provider>
  )
}

export function useAdmin(): AdminContextValue {
  const ctx = useContext(AdminContext)
  if (!ctx) throw new Error('useAdmin must be used inside AdminProvider')
  return ctx
}
