import React, { useEffect, useState } from 'react'
import { useRouter } from 'next/router'
import Head from 'next/head'
import Link from 'next/link'
import Icon from '../components/Icon'

const GOOGLE_ERROR_MESSAGES: Record<string, string> = {
  google_not_configured:
    'Google sign-in is not configured yet on this server. Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env and rebuild.',
  google_cancelled: 'Google sign-in was cancelled.',
  google_state_invalid: 'Google sign-in verification failed. Please try again.',
  google_state_expired: 'Google sign-in session expired. Please try again.',
  google_token_exchange_failed: 'Could not verify authorization code with Google. Check your Authorized Redirect URI.',
  google_auth_rejected: 'Coordinator rejected the Google sign-in token. Verify GOOGLE_CLIENT_ID matches.',
  google_upstream_error: 'Could not reach the ComputeTorrent coordinator during Google sign-in.',
}

function GoogleLogo() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true">
      <path
        fill="#4285F4"
        d="M23.49 12.27c0-.79-.07-1.55-.2-2.27H12v4.3h6.45c-.28 1.48-1.12 2.74-2.38 3.58v2.98h3.85c2.25-2.07 3.57-5.13 3.57-8.59Z"
      />
      <path
        fill="#34A853"
        d="M12 24c3.24 0 5.95-1.07 7.93-2.91l-3.85-2.98c-1.07.72-2.44 1.14-4.08 1.14-3.14 0-5.8-2.12-6.75-4.97H1.27v3.08A12 12 0 0 0 12 24Z"
      />
      <path
        fill="#FBBC05"
        d="M5.25 14.28A7.2 7.2 0 0 1 4.87 12c0-.79.14-1.56.38-2.28V6.64H1.27A12 12 0 0 0 0 12c0 1.94.46 3.77 1.27 5.36l3.98-3.08Z"
      />
      <path
        fill="#EA4335"
        d="M12 4.75c1.76 0 3.34.61 4.58 1.8l3.44-3.44C17.95 1.19 15.24 0 12 0A12 12 0 0 0 1.27 6.64l3.98 3.08c.95-2.85 3.61-4.97 6.75-4.97Z"
      />
    </svg>
  )
}

export default function Login() {
  const router = useRouter()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [operatorMode, setOperatorMode] = useState(false)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    const code = typeof router.query.error === 'string' ? router.query.error : ''
    if (code) {
      setError(GOOGLE_ERROR_MESSAGES[code] || 'Google sign-in failed. Please try again.')
    }
  }, [router.query.error])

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
                : 'Sign in with Google or your registered email to open your Access Hub and Portal.'}
            </p>

            {!operatorMode && (
              <>
                <a
                  className="google-btn"
                  href={`/api/auth/google?next=${encodeURIComponent(safeNext)}`}
                >
                  <GoogleLogo />
                  Continue with Google
                </a>
                <div className="auth-divider">or sign in with email</div>
              </>
            )}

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
                {operatorMode ? 'Operator workspace password' : 'Password'}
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
