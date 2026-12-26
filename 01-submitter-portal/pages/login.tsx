import React, { useState } from 'react'
import { useRouter } from 'next/router'
import Head from 'next/head'
import Link from 'next/link'
import Icon from '../components/Icon'

export default function Login() {
  const router = useRouter()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [operatorMode, setOperatorMode] = useState(false)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  const safeNext =
    typeof router.query.next === 'string' &&
    router.query.next.startsWith('/') &&
    !router.query.next.startsWith('//') &&
    router.query.next !== '/'
      ? router.query.next
      : '/hub'

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    setLoading(true)
    setError('')
    try {
      const endpoint = operatorMode ? '/api/session' : '/api/auth/login'
      const body = operatorMode ? { password } : { email: email.trim(), password }
      const response = await fetch(endpoint, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      const result = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(result.detail || 'Authentication failed')
      router.replace(safeNext)
    } catch (reason: any) {
      setError(reason.message || 'Invalid credentials')
    } finally {
      setLoading(false)
    }
  }

  return (
    <>
      <Head>
        <title>Sign in · ComputeTorrent</title>
      </Head>
      <main className="login-layout">
        <section className="login-story">
          <Link className="brand" href="/">
            <span className="brand-mark">
              <Icon name="model" size={20} />
            </span>
            <span>
              ComputeTorrent<small>VOLUNTEER COMPUTE NETWORK</small>
            </span>
          </Link>
          <div>
            <p className="eyebrow" style={{ color: '#c0baff' }}>
              COMPUTE, TOGETHER.
            </p>
            <h1>
              More possibility.
              <br />
              Shared by your network.
            </h1>
            <p>
              Sign in to access your isolated model workspace, download the Desktop Provider or Docker Worker setup, and route
              inference across verified compute nodes.
            </p>
          </div>
          <small style={{ color: '#b9c0d4' }}>
            <Link href="/">← Back to public landing page</Link>
          </small>
        </section>

        <section className="login-form">
          <div style={{ width: 390 }}>
            <div className="auth-switch-tabs" role="navigation" aria-label="Authentication mode">
              <Link href="/login" className="active">Login</Link>
              <Link href="/register">Register</Link>
            </div>
            <p className="eyebrow">{operatorMode ? 'OPERATOR ACCESS' : 'ACCOUNT SIGN IN'}</p>
            <h1>Welcome back.</h1>
            <p>
              {operatorMode
                ? 'Sign in with the private operator workspace password configured on this host.'
                : 'Sign in with your registered email and password to open your Access Hub and Portal.'}
            </p>

            <form onSubmit={submit}>
              {!operatorMode && (
                <label className="field" htmlFor="login-email">
                  Email address
                  <input
                    id="login-email"
                    type="email"
                    autoComplete="email"
                    required
                    placeholder="you@example.com"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                  />
                </label>
              )}

              <label className="field" htmlFor="workspace-password">
                <span style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10 }}>
                  <span>{operatorMode ? 'Operator workspace password' : 'Password'}</span>
                  {!operatorMode && (
                    <Link className="text-link" href="/forgot-password" style={{ fontSize: 11 }}>
                      Forgot password?
                    </Link>
                  )}
                </span>
                <input
                  id="workspace-password"
                  type="password"
                  autoComplete="current-password"
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  aria-describedby={error ? 'login-error' : undefined}
                />
              </label>

              {error && (
                <div className="notice danger" id="login-error" role="alert">
                  {error}
                </div>
              )}

              <button className="button" disabled={loading} type="submit">
                {loading ? 'Signing in…' : 'Sign in to ComputeTorrent →'}
              </button>
            </form>

            <div className="inline-actions" style={{ justifyContent: 'space-between', marginTop: 22 }}>
              <Link className="text-link" href="/register">
                Create an account →
              </Link>
              <button
                type="button"
                className="button small secondary"
                onClick={() => {
                  setOperatorMode(!operatorMode)
                  setError('')
                }}
              >
                {operatorMode ? 'User email login' : 'Operator key'}
              </button>
            </div>
          </div>
        </section>
      </main>
    </>
  )
}
