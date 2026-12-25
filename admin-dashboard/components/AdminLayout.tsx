import React, { useEffect, useState } from 'react'
import Head from 'next/head'
import Link from 'next/link'
import { useRouter } from 'next/router'
import Icon from './Icon'
import Modal from './Modal'
import StatusBadge from './StatusBadge'
import { useAdmin } from '../lib/adminContext'

const NAV_GROUPS = [
  {
    label: 'Cluster Operations',
    items: [
      ['/dashboard', 'Overview', 'grid'],
      ['/devices', 'Devices', 'nodes'],
      ['/aws-fleet', 'AWS Fleet', 'cloud'],
      ['/tasks', 'Tasks & Execution', 'model'],
    ],
  },
  {
    label: 'Observability',
    items: [
      ['/logs', 'Live Output & Logs', 'terminal'],
      ['/analytics', 'Network & Geo', 'globe'],
    ],
  },
  {
    label: 'Administration',
    items: [['/system', 'Health & Controls', 'shield']],
  },
]

export default function AdminLayout({
  title,
  subtitle,
  actions,
  children,
}: {
  title: string
  subtitle?: string
  actions?: React.ReactNode
  children: React.ReactNode
}) {
  const router = useRouter()
  const { user, authLoading, overview, nodes, wsState, loading, lastSyncedAt, refreshAll, signOut } = useAdmin()
  const [drawer, setDrawer] = useState(false)
  const [theme, setTheme] = useState<'light' | 'dark'>('light')

  useEffect(() => {
    const saved = typeof window !== 'undefined' ? window.localStorage.getItem('ct_admin_theme') : null
    const next = saved === 'dark' ? 'dark' : 'light'
    setTheme(next)
    if (typeof document !== 'undefined') {
      document.documentElement.setAttribute('data-theme', next)
    }
  }, [])

  useEffect(() => {
    setDrawer(false)
  }, [router.asPath])

  const toggleTheme = () => {
    const next = theme === 'dark' ? 'light' : 'dark'
    setTheme(next)
    if (typeof window !== 'undefined') {
      window.localStorage.setItem('ct_admin_theme', next)
    }
    if (typeof document !== 'undefined') {
      document.documentElement.setAttribute('data-theme', next)
    }
  }

  if (authLoading || !user) {
    return (
      <div className="session-loading" role="status">
        Verifying administrator session…
      </div>
    )
  }

  const onlineCount = overview?.devices?.online ?? nodes.filter((n) => n.connected).length
  const initials = (user.name || user.email || 'AD').slice(0, 2).toUpperCase()
  const coordinatorStatus = overview?.system?.status || 'unavailable'

  const sidebarNav = (
    <>
      <Link href="/dashboard" className="brand" aria-label="ComputeTorrent Admin Dashboard">
        <span className="brand-mark">
          <Icon name="shield" size={20} />
        </span>
        <span>
          ComputeTorrent<small>ADMIN CONSOLE</small>
        </span>
      </Link>

      <div className="workspace-switch">
        <span className="workspace-avatar">{initials}</span>
        <div style={{ minWidth: 0 }}>
          <div style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{user.name}</div>
          <small>{user.role_label || 'Platform Administrator'}</small>
        </div>
        <span className="workspace-tag">ADMIN</span>
      </div>

      <nav aria-label="Admin navigation">
        {NAV_GROUPS.map((group) => (
          <div className="nav-group" key={group.label}>
            <p>{group.label}</p>
            {group.items.map(([path, label, icon]) => (
              <Link
                key={path}
                href={path}
                className={`nav-item ${router.pathname === path ? 'selected' : ''}`}
                aria-current={router.pathname === path ? 'page' : undefined}
              >
                <Icon name={icon} />
                <span>{label}</span>
                {path === '/devices' && <span className="nav-count">{onlineCount}</span>}
              </Link>
            ))}
          </div>
        ))}
      </nav>

      <div className="sidebar-bottom">
        {overview?.system?.scheduler_paused && (
          <div className="notice warning" style={{ padding: 10, marginBottom: 12, fontSize: 11 }}>
            <Icon name="pause" size={14} />
            <div>
              <strong>Scheduler paused</strong>
              <p>New assignments halted</p>
            </div>
          </div>
        )}
        <div className="sidebar-health">
          <StatusBadge
            status={coordinatorStatus}
            label={coordinatorStatus === 'healthy' ? 'Coordinator healthy' : 'Checking coordinator'}
          />
          <small>Stream: {wsState === 'connected' ? 'WebSocket live' : wsState === 'reconnecting' ? 'Reconnecting WS' : 'REST polling fallback'}</small>
        </div>
      </div>
    </>
  )

  return (
    <div className="app-shell">
      <Head>
        <title>{title} · ComputeTorrent Admin</title>
        <meta name="description" content="ComputeTorrent Real-Time Cluster Administration Console" />
      </Head>
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>

      <aside className="sidebar">{sidebarNav}</aside>
      <Modal isOpen={drawer} onClose={() => setDrawer(false)} title="Admin navigation" maxWidth="340px">
        {sidebarNav}
      </Modal>

      <div className="workspace-main">
        <header className="topbar">
          <div className="topbar-left">
            <button className="icon-button mobile-toggle" aria-label="Open navigation" onClick={() => setDrawer(true)}>
              <Icon name="menu" />
            </button>
            <span className="breadcrumb">
              Admin<span>/</span>
              <strong>{title}</strong>
            </span>
          </div>

          <div className="topbar-actions">
            <StatusBadge
              status={wsState === 'connected' ? 'connected' : wsState === 'reconnecting' ? 'reconnecting' : 'polling'}
              label={
                wsState === 'connected'
                  ? 'Live WS'
                  : wsState === 'reconnecting'
                  ? 'WS Reconnecting'
                  : wsState === 'connecting'
                  ? 'WS Connecting'
                  : 'REST Polling'
              }
            />
            <span className="sync-status" aria-live="polite">
              {loading
                ? 'Syncing…'
                : lastSyncedAt
                ? `Synced ${new Date(lastSyncedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })}`
                : 'Waiting'}
            </span>
            <button className="icon-button" aria-label="Toggle color theme" onClick={toggleTheme} title="Toggle dark/light theme">
              <Icon name={theme === 'dark' ? 'sun' : 'moon'} size={16} />
            </button>
            <button className="icon-button" aria-label="Refresh telemetry" onClick={() => void refreshAll()} disabled={loading} title="Refresh all data">
              <Icon name="refresh" size={16} />
            </button>
            <details className="account-menu">
              <summary aria-label="Admin profile menu">
                <span className="avatar">{initials}</span>
              </summary>
              <div className="account-popover">
                <strong style={{ display: 'block', marginBottom: 2 }}>{user.name}</strong>
                <p>{user.email}</p>
                <p className="muted" style={{ marginBottom: 12 }}>Role: {user.role_label || 'Platform Administrator'}</p>
                <button type="button" onClick={() => void signOut()}>
                  <Icon name="logout" size={16} />
                  Sign out
                </button>
              </div>
            </details>
          </div>
        </header>

        <main id="main-content" className="page-content">
          <div className="page-heading">
            <div>
              <p className="eyebrow">COMPUTETORRENT CLUSTER CONTROL</p>
              <h1>{title}</h1>
              {subtitle && <p>{subtitle}</p>}
            </div>
            {actions && <div className="page-actions">{actions}</div>}
          </div>
          {children}
        </main>
      </div>
    </div>
  )
}
