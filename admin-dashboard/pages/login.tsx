import React, { useState } from 'react'
import Head from 'next/head'
import { useRouter } from 'next/router'
import Icon from '../components/Icon'

export default function AdminLogin() {
  const router = useRouter()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError('')
    setLoading(true)
    try {
      const response = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email.trim(), password }),
      })
      const body = await response.json().catch(() => ({}))
      if (!response.ok) {
        throw new Error(body.detail || 'Invalid administrator credentials')
      }
      const next =
        typeof router.query.next === 'string' &&
        router.query.next.startsWith('/') &&
        !router.query.next.startsWith('//') &&
        router.query.next !== '/'
          ? router.query.next
          : '/dashboard'
      window.location.href = next
    } catch (err: any) {
      setError(err?.message || 'Sign-in failed')
    } finally {
      setLoading(false)
    }
  }

  return (
    <>
      <Head>
        <title>Administrator Sign In · ComputeTorrent</title>
      </Head>
      <main className="login-layout">
        <section className="login-story">
          <div className="brand">
            <span className="brand-mark">
              <Icon name="shield" size={20} />
            </span>
            <span>
              ComputeTorrent<small>ADMIN CONSOLE</small>
            </span>
          </div>
          <div>
            <p className="eyebrow" style={{ color: '#c0baff' }}>
              CLUSTER OPERATIONS &amp; TELEMETRY
            </p>
            <h1>
              Monitor every node.
              <br />
              Control live execution.
            </h1>
            <p>
              Real-time administrative visibility into connected volunteer compute providers, Transformer layer assignments,
              verification verdicts, network health, and execution logs.
            </p>
          </div>
          <small style={{ color: '#b9c0d4' }}>
            Protected session · Backend-verified credentials · Dedicated Admin Console
          </small>
        </section>

        <section className="login-form">
          <div>
            <p className="eyebrow">ADMINISTRATOR ACCESS</p>
            <h1>Sign in to Admin</h1>
            <p>Authenticate with the administrator credentials configured on the coordinator host.</p>

            <form onSubmit={handleSubmit}>
              <label className="field" htmlFor="admin-email">
                Administrator email
                <input
                  id="admin-email"
                  type="email"
                  autoComplete="email"
                  placeholder="admin@computetorrent.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  required
                />
              </label>

              <label className="field" htmlFor="admin-password">
                Password
                <input
                  id="admin-password"
                  type="password"
                  autoComplete="current-password"
                  placeholder="Enter administrator password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  required
                />
              </label>

              {error && (
                <div className="notice danger" role="alert" style={{ marginBottom: 16 }}>
                  <Icon name="alert" size={16} />
                  <div>
                    <strong>Authentication rejected</strong>
                    <p>{error}</p>
                  </div>
                </div>
              )}

              <button type="submit" className="button" disabled={loading}>
                {loading ? 'Signing in…' : 'Sign in to Admin Console →'}
              </button>
            </form>
          </div>
        </section>
      </main>
    </>
  )
}
