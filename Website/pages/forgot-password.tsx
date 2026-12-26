import React, { useState } from 'react'
import Head from 'next/head'
import Link from 'next/link'
import Icon from '../components/Icon'

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [sentMessage, setSentMessage] = useState('')

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    setLoading(true)
    setError('')
    setSentMessage('')
    try {
      const response = await fetch('/api/auth/forgot-password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email.trim() }),
      })
      const result = await response.json().catch(() => ({}))
      if (!response.ok) {
        throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not send reset email')
      }
      setSentMessage(
        result.message ||
          'If an account exists for that email, a password reset link has been sent. Please check your inbox.'
      )
    } catch (reason: any) {
      setError(reason?.message || 'Could not process password reset request')
    } finally {
      setLoading(false)
    }
  }

  return (
    <>
      <Head>
        <title>Forgot password · ComputeTorrent</title>
      </Head>
      <main className="login-layout">
        <section className="login-story">
          <Link className="brand" href="/">
            <span className="brand-mark">
              <Icon name="model" size={20} />
            </span>
            <span>
              ComputeTorrent<small>ACCOUNT RECOVERY</small>
            </span>
          </Link>
          <div>
            <p className="eyebrow" style={{ color: '#c0baff' }}>
              SECURE RECOVERY
            </p>
            <h1>
              Reset access.
              <br />
              Stay protected.
            </h1>
            <p>
              Enter the email linked to your ComputeTorrent workspace and we&apos;ll send you a single-use password reset
              link valid for 30 minutes.
            </p>
          </div>
          <small style={{ color: '#b9c0d4' }}>
            <Link href="/login">← Back to sign in</Link>
          </small>
        </section>

        <section className="login-form">
          <div style={{ width: 390 }}>
            <p className="eyebrow">PASSWORD RECOVERY</p>
            <h1>Forgot your password?</h1>
            <p>We&apos;ll email you a secure link to choose a new password for your account.</p>

            {sentMessage && (
              <div className="notice neutral" role="status">
                <Icon name="mail" />
                <div>
                  <strong>Check your email</strong>
                  <p>{sentMessage}</p>
                </div>
              </div>
            )}

            {error && (
              <div className="notice danger" role="alert">
                <Icon name="alert" />
                <div>
                  <strong>Reset request failed</strong>
                  <p>{error}</p>
                </div>
              </div>
            )}

            <form onSubmit={submit}>
              <label className="field" htmlFor="forgot-email">
                Account email address
                <input
                  id="forgot-email"
                  type="email"
                  autoComplete="email"
                  required
                  placeholder="you@example.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                />
              </label>

              <button className="button" disabled={loading} type="submit">
                {loading ? 'Sending reset link…' : 'Send password reset link →'}
              </button>
            </form>

            <div className="inline-actions" style={{ justifyContent: 'space-between', marginTop: 22 }}>
              <Link className="text-link" href="/login">
                ← Back to login
              </Link>
              <Link className="text-link" href="/register">
                Create account →
              </Link>
            </div>
          </div>
        </section>
      </main>
    </>
  )
}
