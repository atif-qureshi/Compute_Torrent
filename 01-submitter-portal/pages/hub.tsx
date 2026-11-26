import React, { useEffect, useState } from 'react'
import Link from 'next/link'
import AppLayout from '../components/AppLayout'
import Icon from '../components/Icon'
import { CopyButton, ErrorNotice, Section } from '../components/UI'
import { useData } from '../components/Data'
import { connected, request } from '../lib/portal'

export default function AccessHub() {
  const { user, nodeApiToken, refreshAuth, nodes } = useData()
  const [revealToken, setRevealToken] = useState(false)
  const [dockerData, setDockerData] = useState<any>(null)
  const [rotating, setRotating] = useState(false)
  const [error, setError] = useState('')

  const role = user?.role || 'requester'
  const canDownloadWorker = role === 'worker' || role === 'full_node' || role === 'operator'
  const canUseInference = role === 'requester' || role === 'full_node' || role === 'operator'
  const onlineCount = nodes.filter(connected).length

  useEffect(() => {
    if (!canDownloadWorker) return
    request('/api/downloads/docker-compose?format=json')
      .then(setDockerData)
      .catch(() => {})
  }, [canDownloadWorker, nodeApiToken])

  const rotateToken = async () => {
    setRotating(true)
    setError('')
    try {
      await request('/api/auth/rotate-node-token', { method: 'POST' })
      await refreshAuth()
    } catch (e: any) {
      setError(e.message || 'Could not rotate token')
    } finally {
      setRotating(false)
    }
  }

  return (
    <AppLayout
      title="Access & Download Hub"
      subtitle="Role-tailored software downloads, pre-configured Docker worker setup, and direct portal entry."
      actions={
        <Link className="button" href={canUseInference ? '/inference' : '/nodes'}>
          {canUseInference ? 'Open Model Studio →' : 'View Network Nodes →'}
        </Link>
      }
    >
      <div className="hero-strip">
        <div>
          <p className="eyebrow">AUTHENTICATED ACCOUNT · {(user?.role_label || role).toUpperCase()}</p>
          <h2>Welcome, {user?.name || 'ComputeTorrent Member'}.</h2>
          <p>
            Signed in as <strong>{user?.email}</strong>.{' '}
            {role === 'full_node'
              ? 'Your Full Node account can both upload private AI models and contribute worker hardware.'
              : role === 'worker'
              ? 'Your Worker Node account is authorized to download the Desktop App and Docker worker configuration.'
              : 'Your Model Requester account runs inside a strictly isolated model & job workspace.'}
          </p>
        </div>
        <div className="inline-actions">
          <span className="role-pill">{user?.role_label || role}</span>
          <span className="badge positive">
            <span className="badge-dot" />
            {onlineCount} nodes live
          </span>
        </div>
      </div>

      <ErrorNotice error={error} />

      {canDownloadWorker && (
        <Section
          title="Personal Node API Token"
          note="Your private credential for enrolling Desktop Provider apps and Docker worker containers under your account."
          action={
            role !== 'operator' && (
              <button type="button" className="button small secondary" disabled={rotating} onClick={rotateToken}>
                {rotating ? 'Rotating…' : 'Rotate token'}
              </button>
            )
          }
        >
          <div className="panel-body">
            <div className="copy-line" style={{ margin: 0 }}>
              <code>{nodeApiToken ? (revealToken ? nodeApiToken : '••••••••••••••••••••••••••••••••') : 'Loading token…'}</code>
              {nodeApiToken && (
                <div className="inline-actions">
                  <button type="button" className="button small secondary" onClick={() => setRevealToken(!revealToken)}>
                    {revealToken ? 'Hide' : 'Reveal'}
                  </button>
                  <CopyButton value={nodeApiToken} label="Copy token" />
                </div>
              )}
            </div>
            <p style={{ fontSize: 11, marginTop: 10 }}>
              Coordinator WebSocket endpoint: <code className="mono">{dockerData?.coordinator_url || 'ws://127.0.0.1:8001/ws/seeder'}</code>
            </p>
          </div>
        </Section>
      )}

      <div className="hub-grid">
        <article className="hub-card">
          <div className="hub-card-top">
            <div className="inline-actions" style={{ justifyContent: 'space-between' }}>
              <span className="feature-icon">
                <Icon name="download" size={20} />
              </span>
              <span className={`badge ${canDownloadWorker ? 'positive' : 'neutral'}`}>
                {canDownloadWorker ? 'Authorized' : 'Worker / Full Node only'}
              </span>
            </div>
            <h3>Desktop Application</h3>
            <p>
              Download the existing Windows ComputeTorrent Provider installer package (<code className="mono">ComputeTorrent-Provider-Installer.zip</code>).
              Includes hardware profiler, Docker sandbox, and WebTorrent/Petals runtime shell.
            </p>
          </div>

          <div className="hub-card-actions">
            {canDownloadWorker ? (
              <>
                <a href="/api/downloads/desktop" className="button">
                  <Icon name="download" size={16} />
                  Download Desktop App (.zip)
                </a>
                <small>Extract and run Run-Provider.bat, then paste your Node API Token above.</small>
              </>
            ) : (
              <div className="selection-note" style={{ marginBottom: 0 }}>
                Register a <strong>Worker Node</strong> or <strong>Full Node</strong> account to download worker software.
              </div>
            )}
          </div>
        </article>

        <article className="hub-card">
          <div className="hub-card-top">
            <div className="inline-actions" style={{ justifyContent: 'space-between' }}>
              <span className="feature-icon">
                <Icon name="nodes" size={20} />
              </span>
              <span className={`badge ${canDownloadWorker ? 'positive' : 'neutral'}`}>
                {canDownloadWorker ? 'Pre-configured' : 'Worker / Full Node only'}
              </span>
            </div>
            <h3>Docker Worker Setup</h3>
            <p>
              Download a dynamically generated <code className="mono">docker-compose.yml</code> or run the single-command container
              pre-configured with your personal Node API Token.
            </p>
            {canDownloadWorker && dockerData?.docker_run && (
              <pre className="code-block">{dockerData.docker_run}</pre>
            )}
          </div>

          <div className="hub-card-actions">
            {canDownloadWorker ? (
              <>
                <a href="/api/downloads/docker-compose" className="button secondary">
                  <Icon name="download" size={16} />
                  Download docker-compose.yml
                </a>
                {dockerData?.docker_run && <CopyButton value={dockerData.docker_run} label="Copy docker run command" />}
              </>
            ) : (
              <div className="selection-note" style={{ marginBottom: 0 }}>
                Docker worker configs are provisioned for Worker Node and Full Node accounts.
              </div>
            )}
          </div>
        </article>

        <article className="hub-card">
          <div className="hub-card-top">
            <div className="inline-actions" style={{ justifyContent: 'space-between' }}>
              <span className="feature-icon">
                <Icon name="grid" size={20} />
              </span>
              <span className="badge positive">Isolated Workspace</span>
            </div>
            <h3>Launch Web Portal</h3>
            <p>
              Enter the ComputeTorrent Web Portal to inspect shared network nodes, manage your private models, submit inference
              prompts, and audit your isolated run history.
            </p>
            <ul className="check-list">
              <li><Icon name="check" size={14} /> Account-isolated models, jobs &amp; credits</li>
              <li><Icon name="check" size={14} /> Live cluster node GPU/VRAM/latency view</li>
              <li><Icon name="check" size={14} /> Real-time layer pipeline &amp; token streaming</li>
            </ul>
          </div>

          <div className="hub-card-actions">
            <Link href="/workspace" className="button">
              Launch Web Portal →
            </Link>
            {canUseInference && (
              <Link href="/models" className="text-link">
                Upload &amp; configure private models →
              </Link>
            )}
          </div>
        </article>
      </div>
    </AppLayout>
  )
}
