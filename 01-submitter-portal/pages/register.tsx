import React, { useState } from 'react'
import Head from 'next/head'
import Link from 'next/link'
import { useRouter } from 'next/router'
import Icon from '../components/Icon'

const ROLES = [
  {
    id: 'requester',
    title: 'Model Requester',
    description: 'Upload and manage your own private AI models, inspect active network nodes, and run isolated inference.',
  },
  {
    id: 'worker',
    title: 'Worker Node',
    description: 'Download the Desktop App or pre-configured Docker worker package to contribute CPU/GPU hardware to the network.',
  },
  {
    id: 'full_node',
    title: 'Full Node',
    description: 'Full access to both upload private models for inference and run a hardware worker node.',
  },
] as const

export default function Register() {
  const router = useRouter()
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [role, setRole] = useState<'requester' | 'worker' | 'full_node'>('requester')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    setError('')
    if (password !== confirmPassword) {
      setError('Passwords do not match.')
      return
    }
    if (password.length < 8) {
      setError('Password must be at least 8 characters long.')
      return
    }
    setLoading(true)
    try {
      const response = await fetch('/api/auth/register', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: name.trim(), email: email.trim(), password, role }),
      })
      const result = await response.json().catch(() => ({}))
      if (!response.ok) {
        throw new Error(typeof result.detail === 'string' ? result.detail : 'Registration failed')
      }
      router.replace('/hub')
    } catch (reason: any) {
      setError(reason.message || 'Could not create account')
    } finally {
      setLoading(false)
    }
  }

  return (
    <>
      <Head>
        <title>Register · ComputeTorrent</title>
      </Head>
      <main className="login-layout">
        <section className="login-story">
          <Link className="brand" href="/">
            <span className="brand-mark">
              <Icon name="model" size={20} />
            </span>
            <span>
              ComputeTorrent<small>PEER-TO-PEER AI NETWORK</small>
            </span>
          </Link>
          <div>
            <p className="eyebrow" style={{ color: '#c0baff' }}>
              ROLE-BASED ONBOARDING
            </p>
            <h1>
              Your workspace.
              <br />
              Strictly isolated.
            </h1>
            <p>
              Create an authenticated ComputeTorrent account to unlock software downloads, generate your personal Node API
              Token, and run private AI workloads across the shared node fabric.
            </p>
          </div>
          <small style={{ color: '#b9c0d4' }}>
            <Link href="/">← Back to public landing page</Link>
          </small>
        </section>

        <section className="login-form">
          <div style={{ width: 440 }}>
            <div className="auth-switch-tabs" role="navigation" aria-label="Authentication mode">
              <Link href="/login">Login</Link>
              <Link href="/register" className="active">Register</Link>
            </div>
            <p className="eyebrow">CREATE ACCOUNT</p>
            <h1>Register for ComputeTorrent</h1>
            <p>Choose your role to configure your Download Hub and workspace permissions.</p>

            <form onSubmit={submit}>
              <label className="field" htmlFor="reg-name">
                Full name
                <input
                  id="reg-name"
                  type="text"
                  required
                  minLength={2}
                  maxLength={80}
                  placeholder="Alex Rivera"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </label>

              <label className="field" htmlFor="reg-email">
                Email address
                <input
                  id="reg-email"
                  type="email"
                  autoComplete="email"
                  required
                  placeholder="alex@example.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </label>

              <div className="form-grid" style={{ gap: 12 }}>
                <label className="field" htmlFor="reg-password">
                  Password
                  <input
                    id="reg-password"
                    type="password"
                    autoComplete="new-password"
                    required
                    minLength={8}
                    placeholder="Min 8 characters"
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                  />
                </label>

                <label className="field" htmlFor="reg-confirm">
                  Confirm password
                  <input
                    id="reg-confirm"
                    type="password"
                    autoComplete="new-password"
                    required
                    minLength={8}
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                  />
                </label>
              </div>

              <fieldset style={{ border: 0, padding: 0, margin: '0 0 18px' }}>
                <legend style={{ fontSize: 12, fontWeight: 600, marginBottom: 8 }}>Select account role</legend>
                {ROLES.map((item) => (
                  <label className="model-option" key={item.id} style={{ padding: 12, marginBottom: 8 }}>
                    <input
                      type="radio"
                      name="role"
                      value={item.id}
                      checked={role === item.id}
                      onChange={() => setRole(item.id)}
                    />
                    <span>
                      <strong style={{ fontSize: 13 }}>{item.title}</strong>
                      <small>{item.description}</small>
                    </span>
                  </label>
                ))}
              </fieldset>

              {error && (
                <div className="notice danger" id="register-error" role="alert">
                  {error}
                </div>
              )}

              <button className="button" disabled={loading} type="submit">
                {loading ? 'Creating isolated workspace…' : 'Create account & continue →'}
              </button>
            </form>

            <p style={{ fontSize: 12, marginTop: 22 }}>
              Already have an account?{' '}
              <Link className="text-link" href="/login">
                Sign in →
              </Link>
            </p>
          </div>
        </section>
      </main>
    </>
  )
}
