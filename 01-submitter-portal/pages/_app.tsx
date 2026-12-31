import React, { useEffect, useState } from 'react'
import type { AppProps } from 'next/app'
import { useRouter } from 'next/router'
import '../styles/globals.css'
import { WorkspaceProvider } from '../components/Workspace'
import type { SessionUser } from '../lib/session'

const PUBLIC_PATHS = new Set(['/', '/login', '/register', '/forgot-password', '/reset-password', '/verify-email'])

export default function App({ Component, pageProps }: AppProps) {
  const router = useRouter()
  const [ready, setReady] = useState(false)
  const [sessionUser, setSessionUser] = useState<SessionUser | null>(null)
  const isPublic = PUBLIC_PATHS.has(router.pathname)

  useEffect(() => {
    const theme = localStorage.getItem('ct-theme') || 'light'
    document.documentElement.dataset.theme = theme
  }, [])

  useEffect(() => {
    let active = true
    if (isPublic) {
      setReady(true)
      fetch('/api/session')
        .then((res) => res.json())
        .then((result) => {
          if (active) setSessionUser(result.authenticated ? result.user || null : null)
        })
        .catch(() => {})
      return () => {
        active = false
      }
    }

    setReady(false)
    fetch('/api/session')
      .then((res) => res.json())
      .then((result) => {
        if (!active) return
        if (result.authenticated) {
          setSessionUser(result.user || null)
          setReady(true)
        } else {
          setSessionUser(null)
          router.replace(`/login?next=${encodeURIComponent(router.asPath)}`)
        }
      })
      .catch(() => {
        if (active) router.replace('/login')
      })
    return () => {
      active = false
    }
  }, [router.pathname, router.asPath, isPublic])

  if (!ready && !isPublic) {
    return (
      <main className="session-loading" role="status">
        Opening your isolated workspace…
      </main>
    )
  }
  if (isPublic) {
    return <Component {...pageProps} sessionUser={sessionUser} />
  }
  return (
    <WorkspaceProvider initialUser={sessionUser}>
      <Component {...pageProps} />
    </WorkspaceProvider>
  )
}
