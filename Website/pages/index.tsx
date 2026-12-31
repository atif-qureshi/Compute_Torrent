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
  const [theme, setTheme] = useState<'dark' | 'light'>('light')

  useEffect(() => {
    const current = (document.documentElement.dataset.theme || localStorage.getItem('ct-theme') || 'light') as 'dark' | 'light'
    setTheme(current === 'dark' ? 'dark' : 'light')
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
            ComputeTorrent<small>Peer-to-peer AI network</small>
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
                Launch Portal
              </Link>
            </>
          ) : (
            <>
              <Link href="/login" className="button secondary">
                Login
              </Link>
              <Link href="/register" className="button">
                Register
              </Link>
            </>
          )}
        </div>
      </header>

      <main className="public-main">
        <section className="landing-hero">
          <div className="landing-hero-copy">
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
                    Open Access &amp; Download Hub
                  </Link>
                  <Link href="/workspace" className="button secondary">
                    Enter Web Portal
                  </Link>
                </>
              ) : (
                <>
                  <Link href="/register" className="button">
                    Register Account &amp; Choose Role
                  </Link>
                  <Link href="/login" className="button secondary">
                    Login to Workspace
                  </Link>
                </>
              )}
            </div>
            <p className="landing-note">
              Users must register and log in before downloading the Desktop Application, generating Docker worker configs, or entering the Web Portal.
            </p>
          </div>

          <div className="network-now">
            <h2>The network right now</h2>
            <dl>
              <div>
                <dt>Nodes online</dt>
                <dd>{stats ? stats.online_nodes : '—'}</dd>
              </div>
              <div>
                <dt>Nodes registered</dt>
                <dd>{stats ? stats.total_nodes : '—'}</dd>
              </div>
              <div>
                <dt>Shared RAM</dt>
                <dd>{stats ? `${stats.total_ram_gb} GB` : '—'}</dd>
              </div>
              <div>
                <dt>Shared GPU memory</dt>
                <dd>{stats ? `${stats.total_vram_gb} GB` : '—'}</dd>
              </div>
            </dl>
            <p>How one model is split across two nodes</p>
            <div className="layer-bar" aria-label="Example: a 24-layer model split across two nodes">
              <span style={{ flex: 1 }}>Embed</span>
              <span style={{ flex: 2.4 }}>Node A, 0–11</span>
              <span style={{ flex: 2.4 }}>Node B, 12–23</span>
              <span style={{ flex: 1 }}>Output</span>
            </div>
            <p>Only hardware and online status are public. Models and prompts never appear here.</p>
          </div>
        </section>

        <section id="features" className="landing-section">
          <div className="landing-section-head">
            <div>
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
              <h2>Choose your role during registration</h2>
            </div>
          </div>

          <div className="role-grid">
            <article className="role-card">
              <h3>Model Requester</h3>
              <p>Designed for AI builders and researchers running private models across the shared compute pool.</p>
              <ul className="check-list">
                <li><Icon name="check" size={14} /> Upload &amp; configure private models</li>
                <li><Icon name="check" size={14} /> View active network hardware &amp; latency</li>
                <li><Icon name="check" size={14} /> Run isolated inference &amp; inspect metrics</li>
              </ul>
            </article>

            <article className="role-card">
              <h3>Worker Node</h3>
              <p>Designed for contributors dedicating desktop or server GPU/CPU capacity to the peer network.</p>
              <ul className="check-list">
                <li><Icon name="check" size={14} /> Download Windows Desktop Provider App</li>
                <li><Icon name="check" size={14} /> Download pre-configured Docker Compose</li>
                <li><Icon name="check" size={14} /> Personal Node API Token &amp; node status</li>
              </ul>
            </article>

            <article className="role-card">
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

        <section id="workflow" className="landing-section">
          <div className="landing-section-head">
            <div>
              <h2>How access works</h2>
              <p>The portal and downloads stay locked until you register and sign in.</p>
            </div>
            <Link href={sessionUser ? '/hub' : '/register'} className="button">
              {sessionUser ? 'Open Download Hub' : 'Create an account'}
            </Link>
          </div>
          <ol className="steps">
            <li>
              <span>1</span>
              Register and choose a role
            </li>
            <li>
              <span>2</span>
              Get your downloads and node token
            </li>
            <li>
              <span>3</span>
              Open your private workspace
            </li>
          </ol>
        </section>
      </main>

      <footer className="page-footer">
        <span>ComputeTorrent · Peer-to-peer AI inference network</span>
        <span>{sessionUser ? `Signed in as ${sessionUser.email}` : 'Authentication required for portal & downloads'}</span>
      </footer>
    </div>
  )
}
