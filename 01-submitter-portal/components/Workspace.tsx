import React, { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { request } from '../lib/portal'
import type { SessionUser } from '../lib/session'

const endpoints: Record<string, string> = {
  health: '/api/ct/health',
  nodes: '/api/ct/seeders',
  capacity: '/api/ct/distributed/status',
  jobs: '/api/ct/distributed/jobs',
  catalog: '/api/ct/distributed/catalog',
  models: '/api/ct/models',
  history: '/api/ct/history?limit=100',
  credits: '/api/ct/credits?limit=100',
  network: '/api/ct/network',
}

type Resource = { data: any; error: string; updated: number | null }
const Context = createContext<any>(null)

export function WorkspaceProvider({
  children,
  initialUser = null,
}: {
  children: React.ReactNode
  initialUser?: SessionUser | null
}) {
  const [resources, setResources] = useState<Record<string, Resource>>({})
  const [user, setUser] = useState<SessionUser | null>(initialUser)
  const [nodeApiToken, setNodeApiToken] = useState<string | null>(null)
  const [smtpConfigured, setSmtpConfigured] = useState<boolean>(false)
  const [loading, setLoading] = useState(true)
  const running = useRef(false)
  const controller = useRef<AbortController | null>(null)
  const alive = useRef(true)

  useEffect(() => {
    if (initialUser) setUser(initialUser)
  }, [initialUser])

  const refreshAuth = useCallback(async () => {
    try {
      const me = await request('/api/auth/me')
      if (alive.current) {
        if (me?.user) setUser(me.user)
        setNodeApiToken(me?.node_api_token || null)
        setSmtpConfigured(Boolean(me?.smtp_configured))
      }
    } catch {
      // Handled by route guard if session expired
    }
  }, [])

  const refresh = useCallback(async () => {
    if (running.current) return
    running.current = true
    setLoading(true)
    const abort = new AbortController()
    controller.current = abort
    const timeout = setTimeout(() => abort.abort(), 20000)
    await Promise.all(
      Object.entries(endpoints).map(async ([key, url]) => {
        try {
          const data = await request(url, { signal: abort.signal })
          if (alive.current) setResources((old) => ({ ...old, [key]: { data, error: '', updated: Date.now() } }))
        } catch (e: any) {
          if (alive.current) {
            setResources((old) => ({
              ...old,
              [key]: {
                data: old[key]?.data ?? null,
                updated: old[key]?.updated ?? null,
                error: e.name === 'AbortError' ? 'The coordinator response timed out.' : e.message,
              },
            }))
          }
        }
      })
    )
    clearTimeout(timeout)
    running.current = false
    if (alive.current) setLoading(false)
  }, [])

  useEffect(() => {
    alive.current = true
    void refreshAuth()
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      await refresh()
      if (alive.current) timer = setTimeout(poll, document.hidden ? 30000 : 3000)
    }
    void poll()
    const focus = () => {
      if (!document.hidden) void refresh()
    }
    document.addEventListener('visibilitychange', focus)
    return () => {
      alive.current = false
      clearTimeout(timer)
      controller.current?.abort()
      document.removeEventListener('visibilitychange', focus)
    }
  }, [refresh, refreshAuth])

  return (
    <Context.Provider value={{ resources, loading, refresh, user, nodeApiToken, smtpConfigured, refreshAuth }}>
      {children}
    </Context.Provider>
  )
}

export function useWorkspace() {
  const context = useContext(Context)
  if (!context) throw new Error('Workspace provider missing')
  return context as {
    resources: Record<string, Resource>
    loading: boolean
    refresh: () => Promise<void>
    user: SessionUser | null
    nodeApiToken: string | null
    smtpConfigured: boolean
    refreshAuth: () => Promise<void>
  }
}
