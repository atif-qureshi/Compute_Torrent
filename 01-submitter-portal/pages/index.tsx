import React, { useEffect, useState } from 'react'
import Head from 'next/head'
import Link from 'next/link'
import Icon from '../components/Icon'
import UserAvatar from '../components/UserAvatar'
import type { SessionUser } from '../lib/session'

type PublicStats = {
  online_nodes: number
  total_nodes: number
  total_vram_gb: number
  total_ram_gb: number
  supported_pilot_models: number
}

export default function LandingPage({ sessionUser }: { sessionUser?: SessionUser | null }) {
  const [stats, setStats] = useState<PublicStats | null>(null)
  const [theme, setTheme] = useState<'dark' | 'light'>('dark')

  useEffect(() => {
    const current = (document.documentElement.dataset.theme || localStorage.getItem('ct-theme') || 'dark') as 'dark' | 'light'
    setTheme(current === 'light' ? 'light' : 'dark')
    fetch('/api/public-stats')
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => d && setStats(d))
      .catch(() => {})
  }, [])

  const toggleTheme = () => {
    const next = theme === 'dark' ? 'light' : 'dark'
    setTheme(next)
    document.documentElement.dataset.theme = next
    try {
      localStorage.setItem('ct-theme', next)
    } catch {}
  }

  return (
    <div className="public-shell">
      <Head>
        <title>ComputeTorrent · Decentralized P2P AI Inference</title>
        <meta
          name="description"
          content="Decentralized peer-to-peer AI model inference across shared compute nodes with strict multi-tenant workspace isolation."
        />
      </Head>

      <header className="public-header">
        <Link href="/" className="brand" aria-label="ComputeTorrent home">
          <span className="brand-mark">
            <Icon name="model" size={20} />
          </span>
          <span>
            ComputeTorrent<small>PEER-TO-PEER AI NETWORK</small>
          </span>
        </Link>

        <nav className="public-nav" aria-label="Landing navigation">
          <a href="#features">Features</a>
          <a href="#roles">Access Roles</a>
          <a href="#workflow">Access Flow</a>
        </nav>

        <div className="public-auth-actions">
          <button
            type="button"
            className="button small secondary"
            onClick={toggleTheme}
            aria-label="Toggle color theme"
          >
            {theme === 'dark' ? 'Light theme' : 'Dark theme'}
          </button>
          {sessionUser ? (
            <>
              <Link href="/profile" className="public-user-chip" title="Open profile">
                <UserAvatar src={sessionUser.avatar_url} name={sessionUser.name} email={sessionUser.email} size={26} shape="circle" />
                <span>{sessionUser.name}</span>
              </Link>
              <Link href="/hub" className="button secondary">
                Download Hub
              </Link>
              <Link href="/workspace" className="button">
                Launch Portal →
              </Link>
            </>
          ) : (
            <>
              <Link href="/login" className="button secondary">
                Login
              </Link>
              <Link href="/register" className="button">
                Register →
              </Link>
            </>
          )}
        </div>
      </header>

      <main className="public-main">
        <section className="landing-hero">
          <div className="landing-hero-copy">
            <div className="inline-actions" style={{ marginBottom: 12 }}>
              <span className="badge attention">
                <span className="badge-dot" />
                {sessionUser ? 'Authenticated Session Active' : 'Portal & Downloads Locked · Registration Required'}
              </span>
            </div>
            <p className="eyebrow">DECENTRALIZED PEER-TO-PEER AI INFERENCE</p>
            <h1>Distributed model inference across shared compute nodes.</h1>
            <p>
              ComputeTorrent connects volunteer desktops and Docker worker nodes into a unified peer-to-peer inference fabric.
              Split transformer layers across heterogeneous GPUs and CPUs, verify execution integrity, and run your private AI
              models inside a strictly isolated account workspace.
            </p>
            <div className="landing-cta">
              {sessionUser ? (
                <>
                  <Link href="/hub" className="button">
                    Open Access &amp; Download Hub →
                  </Link>
                  <Link href="/workspace" className="button secondary">
                    Enter Web Portal
                  </Link>
                </>
              ) : (
                <>
                  <Link href="/register" className="button">
                    Register Account &amp; Choose Role →
                  </Link>
                  <Link href="/login" className="button secondary">
                    Login to Workspace
                  </Link>
                </>
              )}
            </div>
            <p style={{ fontSize: 12, marginTop: 14, color: 'var(--muted)' }}>
              Users must register and log in before downloading the Desktop Application, generating Docker worker configs, or entering the Web Portal.
            </p>
          </div>

          <div className="panel" style={{ marginBottom: 0 }}>
            <div className="section-head">
              <div>
                <h2>Live Network Telemetry</h2>
                <p>Aggregate hardware capacity across online compute nodes</p>
              </div>
              <span className={`badge ${stats && stats.online_nodes > 0 ? 'positive' : 'neutral'}`}>
                <span className="badge-dot" />
                {stats ? `${stats.online_nodes} online` : 'Network ready'}
              </span>
            </div>
            <div className="panel-body">
              <div className="grid-equal" style={{ gap: 12, marginBottom: 18 }}>
                <div className="metric" style={{ padding: 14 }}>
                  <div className="metric-label">Active Nodes</div>
                  <div className="metric-value" style={{ fontSize: 24 }}>
                    {stats ? stats.online_nodes : '—'}
                  </div>
                  <small>{stats ? `${stats.total_nodes} registered peers` : 'Checking coordinator'}</small>
                </div>
                <div className="metric" style={{ padding: 14 }}>
                  <div className="metric-label">Shared Pool</div>
                  <div className="metric-value" style={{ fontSize: 24 }}>
                    {stats ? `${stats.total_ram_gb} GB` : '—'}
                  </div>
                  <small>{stats ? `${stats.total_vram_gb} GB GPU VRAM online` : 'RAM & VRAM pool'}</small>
                </div>
              </div>

              <div className="layer-bar" aria-label="Pipeline topology">
                <span style={{ flex: 1 }}>Embed</span>
                <span style={{ flex: 2 }}>Node A · L0–11</span>
                <span style={{ flex: 2 }}>Node B · L12–23</span>
                <span style={{ flex: 1 }}>LM Head</span>
              </div>

              <div className="selection-note" style={{ marginBottom: 0 }}>
                Shared telemetry exposes only hardware capacity, latency, and online state. Private models, weights, and prompts never appear in network views.
              </div>
            </div>
          </div>
        </section>

        <section id="features" className="landing-section">
          <div className="landing-section-head">
            <div>
              <p className="eyebrow">CORE CAPABILITIES</p>
              <h2>Unified desktop, Docker, and portal architecture</h2>
            </div>
            <span className="badge neutral">Petals + WebTorrent + FastAPI</span>
          </div>

          <div className="feature-grid">
            <article className="feature-card">
              <div className="feature-icon">
                <Icon name="model" size={20} />
              </div>
              <h3>Peer-to-Peer Model Layer Sharing</h3>
              <p>
                Contiguous transformer layer ranges are dynamically balanced across connected nodes based on measured capacity,
                supported by WebTorrent SHA-256 verified weight distribution and libp2p overlay routing.
              </p>
            </article>

            <article className="feature-card">
              <div className="feature-icon">
                <Icon name="activity" size={20} />
              </div>
              <h3>Real-Time Hardware Telemetry</h3>
              <p>
                Inspect live CPU cores, GPU model, available VRAM, system RAM, Docker readiness, control heartbeat age, and
                per-node network latency across the active cluster before launching inference.
              </p>
            </article>

            <article className="feature-card">
              <div className="feature-icon">
                <Icon name="nodes" size={20} />
              </div>
              <h3>Docker &amp; Desktop Worker Support</h3>
              <p>
                Contribute compute using the native Windows Desktop Provider application or deploy headless Linux/macOS/Windows
                containers using a dynamically pre-configured <code className="mono">docker-compose.yml</code> tied to your personal Node API Token.
              </p>
            </article>

            <article className="feature-card">
              <div className="feature-icon">
                <Icon name="settings" size={20} />
              </div>
              <h3>Strict Account-Level Tenant Isolation</h3>
              <p>
                Every uploaded model, configuration, prompt, inference job, and credit ledger entry is strictly bound to your
                authenticated user ID—guaranteeing zero cross-account visibility or enumeration.
              </p>
            </article>
          </div>
        </section>

        <section id="roles" className="landing-section">
          <div className="landing-section-head">
            <div>
              <p className="eyebrow">ROLE-BASED ACCESS CONTROL</p>
              <h2>Choose your role during registration</h2>
            </div>
          </div>

          <div className="role-grid">
            <article className="role-card">
              <span className="badge positive">Role 01</span>
              <h3>Model Requester</h3>
              <p>Designed for AI builders and researchers running private models across the shared compute pool.</p>
              <ul className="check-list">
                <li><Icon name="check" size={14} /> Upload &amp; configure private models</li>
                <li><Icon name="check" size={14} /> View active network hardware &amp; latency</li>
                <li><Icon name="check" size={14} /> Run isolated inference &amp; inspect metrics</li>
              </ul>
            </article>

            <article className="role-card">
              <span className="badge attention">Role 02</span>
              <h3>Worker Node</h3>
              <p>Designed for contributors dedicating desktop or server GPU/CPU capacity to the peer network.</p>
              <ul className="check-list">
                <li><Icon name="check" size={14} /> Download Windows Desktop Provider App</li>
                <li><Icon name="check" size={14} /> Download pre-configured Docker Compose</li>
                <li><Icon name="check" size={14} /> Personal Node API Token &amp; node status</li>
              </ul>
            </article>

            <article className="role-card">
              <span className="badge neutral">Role 03</span>
              <h3>Full Node</h3>
              <p>Complete platform access combining private model inference with worker node contribution.</p>
              <ul className="check-list">
                <li><Icon name="check" size={14} /> Upload &amp; run private AI models</li>
                <li><Icon name="check" size={14} /> Download Desktop &amp; Docker workers</li>
                <li><Icon name="check" size={14} /> Full Web Portal &amp; Download Hub access</li>
              </ul>
            </article>
          </div>
        </section>

        <section id="workflow" className="panel">
          <div className="section-head">
            <div>
              <h2>Authenticated Access Flow</h2>
              <p>Portal &amp; downloads remain locked until you register and sign in</p>
            </div>
            <div className="inline-actions">
              {sessionUser ? (
                <Link href="/hub" className="button">
                  Open Hub →
                </Link>
              ) : (
                <Link href="/register" className="button">
                  Register to Unlock →
                </Link>
              )}
            </div>
          </div>
          <div className="panel-body">
            <ol className="steps" style={{ borderBottom: 0, padding: 0 }}>
              <li className="current">
                <span>1</span>
                Register &amp; choose a role
              </li>
              <li>
                <span>2</span>
                Access Download Hub &amp; Node Token
              </li>
              <li>
                <span>3</span>
                Launch Isolated Web Portal
              </li>
            </ol>
          </div>
        </section>
      </main>

      <footer className="page-footer" style={{ maxWidth: 1280, width: '100%', margin: '0 auto', padding: '22px 36px 36px' }}>
        <span>ComputeTorrent · Peer-to-peer AI inference network</span>
        <span>{sessionUser ? `Signed in as ${sessionUser.email}` : 'Authentication required for portal & downloads'}</span>
      </footer>
    </div>
  )
}
