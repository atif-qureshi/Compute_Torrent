import React, { useEffect, useState } from 'react'
import Head from 'next/head'
import Link from 'next/link'
import { useRouter } from 'next/router'
import Icon from './Icon'
import Modal from './Modal'
import StatusBadge from './StatusBadge'
import UserAvatar from './UserAvatar'
import { useWorkspace } from './Workspace'
import { CopyButton } from './UI'
import { connected, dateText, modelName, request } from '../lib/portal'

const ROLE_LABELS: Record<string, string> = {
  requester: 'Model Requester',
  worker: 'Worker Node',
  full_node: 'Full Node',
  operator: 'Operator',
}

const navigation = [
  {
    label: 'Access & Workspace',
    items: [
      ['/hub', 'Download Hub', 'download'],
      ['/workspace', 'Overview', 'grid'],
      ['/models', 'Private Models', 'model'],
      ['/inference', 'Model Studio', 'activity'],
      ['/deployments', 'Deployments', 'model'],
    ],
  },
  {
    label: 'Infrastructure',
    items: [
      ['/nodes', 'Compute Nodes', 'nodes'],
      ['/monitoring', 'Monitoring', 'activity'],
    ],
  },
  {
    label: 'Activity',
    items: [
      ['/history', 'Task History', 'clock'],
      ['/credits', 'Credits', 'wallet'],
    ],
  },
  {
    label: 'Management',
    items: [
      ['/profile', 'Profile', 'user'],
      ['/settings', 'Settings', 'settings'],
      ['/help', 'Help & documentation', 'help'],
    ],
  },
]

export function JoinProvider() {
  const [data, setData] = useState<any>(null)
  const [error, setError] = useState('')
  const [revealed, reveal] = useState(false)
  const load = () => {
    setError('')
    request('/api/provider-address').then(setData).catch((e) => setError(e.message))
  }
  useEffect(load, [])
  return (
    <div className="join-flow">
      <p className="muted">
        Connect a trusted computer to this workspace. Registration confirms identity; model readiness is checked separately.
      </p>
      <ol className="instructions">
        <li>
          <strong>Install the provider</strong>
          <p>Docker Desktop must be running on the contributing computer.</p>
          <a href="/api/downloads/desktop" className="button secondary">
            <Icon name="download" />
            Windows Desktop Installer
          </a>
        </li>
        <li>
          <strong>Choose a coordinator address</strong>
          <p>
            Automatically tracks this host&apos;s active Wi-Fi or LAN IPv4 address. Use LAN for computers on the same trusted network.
          </p>
          {!data && !error && <p>Loading coordinator configuration…</p>}
          {error && (
            <p role="alert">
              {error}{' '}
              <button className="text-button" onClick={load}>
                Try again
              </button>
            </p>
          )}
          {data?.lan_address && (
            <>
              <div className="copy-line">
                <code>{data.lan_address}</code>
                <CopyButton value={data.lan_address} />
              </div>
              <p className="muted" style={{ marginTop: 6, fontSize: 12, display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                <span>
                  Detected LAN IP: <strong>{data.lan_ip || 'configured'}</strong>
                  {data.lan_interface ? ` (${data.lan_interface})` : ''}
                  {data.lan_ip_source ? ` via ${data.lan_ip_source}` : ''}
                </span>
                <button type="button" className="button small secondary" onClick={load}>
                  Refresh IP
                </button>
              </p>
            </>
          )}
          {data?.public_address && (
            <div className="copy-line">
              <code>{data.public_address}</code>
              <CopyButton value={data.public_address} />
            </div>
          )}
          {data && !data.lan_address && !data.public_address && (
            <p>No coordinator address is configured. Ask the operator to configure networking.</p>
          )}
        </li>
        <li>
          <strong>Enter your personal Node API Token</strong>
          <p>Only share this token with your own worker devices. Enrolled nodes are linked to your account.</p>
          <div className="copy-line">
            <code>{data?.enrollment_token ? (revealed ? data.enrollment_token : '••••••••••••••••••••••••') : 'No node token available'}</code>
            {data?.enrollment_token && (
              <>
                <button type="button" className="button small secondary" onClick={() => reveal(!revealed)}>
                  {revealed ? 'Hide' : 'Reveal'}
                </button>
                <CopyButton value={data.enrollment_token} />
              </>
            )}
          </div>
        </li>
        <li>
          <strong>Confirm registration</strong>
          <p>The app must report coordinator-confirmed registration. Find the node under Compute Nodes, then review runtime eligibility.</p>
          <Link className="text-link" href="/nodes">
            Open Compute Nodes <Icon name="arrow" size={14} />
          </Link>
        </li>
      </ol>
    </div>
  )
}

export default function AppLayout({
  children,
  title = 'Workspace',
  subtitle,
  actions,
}: {
  children: React.ReactNode
  title?: string
  subtitle?: string
  actions?: React.ReactNode
}) {
  const router = useRouter()
  const { resources, loading, refresh, user } = useWorkspace()
  const [drawer, setDrawer] = useState(false)
  const [join, setJoin] = useState(false)
  const [alerts, setAlerts] = useState(false)
  const [signout, setSignout] = useState('')
  const nodes = Array.isArray(resources.nodes?.data) ? resources.nodes.data : []
  const failures = (Array.isArray(resources.jobs?.data) ? resources.jobs.data : []).filter((j: any) => j.status === 'failed').slice(0, 8)
  const errors = Object.entries(resources).filter(([, value]) => value.error)
  const updated = Math.max(0, ...Object.values(resources).map((r) => r.updated || 0))

  useEffect(() => {
    setDrawer(false)
  }, [router.asPath])

  const role = user?.role || 'requester'
  const roleLabel = user?.role_label || ROLE_LABELS[role] || role
  const canJoinNode = role === 'worker' || role === 'full_node' || role === 'operator'
  const isGoogleAccount = user?.auth_provider === 'google'

  const nav = (
    <>
      <Link href="/" className="brand" aria-label="ComputeTorrent home">
        <span className="brand-mark">
          <Icon name="model" size={22} />
        </span>
        <span>
          ComputeTorrent<small>COMPUTE WORKSPACE</small>
        </span>
      </Link>
      <Link href="/profile" className="workspace-switch" title="Open your profile">
        <UserAvatar src={user?.avatar_url} name={user?.name} email={user?.email} size={32} shape="rounded" />
        <div style={{ minWidth: 0 }}>
          <div style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{user?.name || 'Private workspace'}</div>
          <small>{roleLabel}</small>
        </div>
        <span className="workspace-tag">{role === 'full_node' ? 'FULL' : role === 'worker' ? 'NODE' : 'USER'}</span>
      </Link>
      <nav aria-label="Main navigation">
        {navigation.map((group) => (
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
                {path === '/nodes' && resources.nodes?.data != null && (
                  <span className="nav-count">{nodes.filter(connected).length}</span>
                )}
              </Link>
            ))}
          </div>
        ))}
      </nav>
      <div className="sidebar-bottom">
        {canJoinNode ? (
          <button
            className="button secondary"
            onClick={() => {
              setDrawer(false)
              setJoin(true)
            }}
          >
            <Icon name="plus" size={16} />
            Connect a provider
          </button>
        ) : (
          <Link className="button secondary" href="/hub">
            <Icon name="download" size={16} />
            Access Hub
          </Link>
        )}
        <div className="sidebar-health">
          <StatusBadge
            status={resources.health?.error ? 'unavailable' : resources.health?.data?.status}
            label={
              resources.health?.error
                ? 'Coordinator unavailable'
                : resources.health?.data?.status === 'healthy'
                ? 'Coordinator healthy'
                : 'Checking coordinator'
            }
          />
          <small>Isolated tenant session</small>
        </div>
      </div>
    </>
  )

  return (
    <div className="app-shell">
      <Head>
        <title>{title} · ComputeTorrent</title>
        <meta name="description" content="Manage private AI models, distributed model runs, and compute nodes." />
      </Head>
      <a className="skip-link" href="#main-content">
        Skip to main content
      </a>
      <aside className="sidebar">{nav}</aside>
      <Modal isOpen={drawer} onClose={() => setDrawer(false)} title="Workspace navigation" maxWidth="360px">
        <div className="mobile-nav">{nav}</div>
      </Modal>
      <div className="workspace-main">
        <header className="topbar">
          <div className="topbar-left">
            <button className="icon-button mobile-toggle" aria-label="Open navigation" onClick={() => setDrawer(true)}>
              <Icon name="menu" />
            </button>
            <span className="breadcrumb">
              Workspace<span>/</span>
              <strong>{title}</strong>
            </span>
          </div>
          <div className="topbar-actions">
            <span className="role-pill">{roleLabel}</span>
            <span className="sync-status" aria-live="polite">
              {errors.length
                ? 'Some data is stale'
                : loading
                ? 'Updating'
                : updated
                ? `Updated ${new Date(updated).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`
                : 'Waiting for data'}
            </span>
            <button className="icon-button" aria-label="Refresh workspace data" onClick={refresh} disabled={loading}>
              <Icon name="refresh" />
            </button>
            <button
              className="icon-button notification-button"
              aria-label={`Open alerts, ${failures.length + errors.length} current items`}
              onClick={() => setAlerts(true)}
            >
              <Icon name="bell" />
              {failures.length + errors.length > 0 && <i />}
            </button>
            <details className="account-menu">
              <summary aria-label="Account menu" className="account-trigger">
                <UserAvatar src={user?.avatar_url} name={user?.name} email={user?.email} size={32} shape="circle" />
              </summary>
              <div className="account-popover">
                <div className="account-popover-head">
                  <UserAvatar src={user?.avatar_url} name={user?.name} email={user?.email} size={40} shape="circle" />
                  <div style={{ minWidth: 0 }}>
                    <strong style={{ display: 'block', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {user?.name || 'Workspace account'}
                    </strong>
                    <p style={{ margin: '2px 0 0', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {user?.email || 'Signed in'}
                    </p>
                  </div>
                </div>
                <div className="account-popover-meta">
                  <span className="badge">{roleLabel}</span>
                  {isGoogleAccount && <span className="badge positive">Google</span>}
                </div>
                <Link href="/profile">
                  <Icon name="user" size={15} />
                  My Profile
                </Link>
                <Link href="/hub">
                  <Icon name="download" size={15} />
                  Download &amp; Access Hub
                </Link>
                <Link href="/settings">
                  <Icon name="settings" size={15} />
                  Workspace settings
                </Link>
                <button
                  onClick={async () => {
                    try {
                      await request('/api/session', { method: 'DELETE' })
                      router.replace('/')
                    } catch (e: any) {
                      setSignout(e.message)
                    }
                  }}
                >
                  <Icon name="logout" size={15} />
                  Sign out
                </button>
                {signout && <p role="alert">{signout}</p>}
              </div>
            </details>
          </div>
        </header>
        <main id="main-content" tabIndex={-1} className="page-content">
          <div className="page-heading">
            <div>
              <p className="eyebrow">COMPUTETORRENT / ISOLATED WORKSPACE</p>
              <h1>{title}</h1>
              {subtitle && <p>{subtitle}</p>}
            </div>
            <div className="page-actions">{actions}</div>
          </div>
          {children}
          <footer className="page-footer">
            <span>
              ComputeTorrent <span className="separator">/</span> Isolated multi-tenant AI compute.
            </span>
            <Link href="/help">
              Documentation <Icon name="arrow" size={12} />
            </Link>
          </footer>
        </main>
      </div>
      <Modal isOpen={join} onClose={() => setJoin(false)} title="Connect a provider" subtitle="Add a trusted computer to the compute network.">
        {join && <JoinProvider />}
      </Modal>
      <Modal
        isOpen={alerts}
        onClose={() => setAlerts(false)}
        title="Workspace alerts"
        subtitle="Current failures and data connection issues in your account snapshot."
      >
        <div className="alert-list">
          {!failures.length && !errors.length && <p className="muted">No failed runs or data connection errors in the current snapshot.</p>}
          {errors.map(([key, value]) => (
            <div className="alert-item" key={key}>
              <Icon name="alert" />
              <div>
                <strong>{key} is unavailable</strong>
                <p>{value.error}</p>
              </div>
            </div>
          ))}
          {failures.map((j: any) => (
            <Link className="alert-item" href={`/deployments?id=${j.id}`} key={j.id} onClick={() => setAlerts(false)}>
              <StatusBadge status="failed" />
              <div>
                <strong>{modelName(j.spec?.model_id)}</strong>
                <p>{dateText(j.updated_at || j.created_at)} · Open run details</p>
              </div>
              <Icon name="arrow" />
            </Link>
          ))}
        </div>
      </Modal>
    </div>
  )
}
