import React, { useState } from 'react'
import Head from 'next/head'
import Link from 'next/link'
import { useRouter } from 'next/router'
import Icon from '../components/Icon'

export default function ResetPasswordPage() {
  const router = useRouter()
  const token = typeof router.query.token === 'string' ? router.query.token.trim() : ''
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [done, setDone] = useState(false)

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    setError('')
    if (!token) {
      setError('Reset token is missing from this link. Please request a new password reset email.')
      return
    }
    if (newPassword.length < 8) {
      setError('Password must be at least 8 characters long.')
      return
    }
    if (newPassword !== confirmPassword) {
      setError('Passwords do not match.')
      return
    }
    setLoading(true)
    try {
      const response = await fetch('/api/auth/reset-password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token, new_password: newPassword }),
      })
      const result = await response.json().catch(() => ({}))
      if (!response.ok) {
        throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not reset password')
      }
      setDone(true)
    } catch (reason: any) {
      setError(reason?.message || 'Could not reset password')
    } finally {
      setLoading(false)
    }
  }

  return (
    <>
      <Head>
        <title>Reset password · ComputeTorrent</title>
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
              CHOOSE NEW PASSWORD
            </p>
            <h1>
              Fresh credentials.
              <br />
              Instant access.
            </h1>
            <p>
              Set a strong new password (at least 8 characters) to regain full access to your private models, compute
              nodes, and workspace history.
            </p>
          </div>
          <small style={{ color: '#b9c0d4' }}>
            <Link href="/login">← Back to sign in</Link>
          </small>
        </section>

        <section className="login-form">
          <div style={{ width: 390 }}>
            <p className="eyebrow">RESET PASSWORD</p>
            <h1>Set a new password</h1>
            <p>Enter your new workspace password below.</p>

            {done ? (
              <>
                <div className="notice neutral" role="status">
                  <Icon name="check" />
                  <div>
                    <strong>Password updated</strong>
                    <p>Your password has been reset and your email is verified. You can now sign in.</p>
                  </div>
                </div>
                <Link href="/login" className="button">
                  Sign in with new password →
                </Link>
              </>
            ) : (
              <>
                {!token && router.isReady && (
                  <div className="notice warning" role="alert">
                    <Icon name="alert" />
                    <div>
                      <strong>Missing reset token</strong>
                      <p>Open the complete link from your email, or request a new password reset link.</p>
                    </div>
                  </div>
                )}

                {error && (
                  <div className="notice danger" role="alert">
                    <Icon name="alert" />
                    <div>
                      <strong>Could not reset password</strong>
                      <p>{error}</p>
                    </div>
                  </div>
                )}

                <form onSubmit={submit}>
                  <label className="field" htmlFor="reset-new-password">
                    New password
                    <input
                      id="reset-new-password"
                      type="password"
                      autoComplete="new-password"
                      required
                      minLength={8}
                      maxLength={128}
                      placeholder="Minimum 8 characters"
                      value={newPassword}
                      onChange={(e) => setNewPassword(e.target.value)}
                    />
                  </label>

                  <label className="field" htmlFor="reset-confirm-password">
                    Confirm new password
                    <input
                      id="reset-confirm-password"
                      type="password"
                      autoComplete="new-password"
                      required
                      minLength={8}
                      maxLength={128}
                      placeholder="Re-enter new password"
                      value={confirmPassword}
                      onChange={(e) => setConfirmPassword(e.target.value)}
                    />
                  </label>

                  <button className="button" disabled={loading || !token} type="submit">
                    {loading ? 'Updating password…' : 'Reset password →'}
                  </button>
                </form>

                <div className="inline-actions" style={{ justifyContent: 'space-between', marginTop: 22 }}>
                  <Link className="text-link" href="/forgot-password">
                    Request new link
                  </Link>
                  <Link className="text-link" href="/login">
                    Back to login →
                  </Link>
                </div>
              </>
            )}
          </div>
        </section>
      </main>
    </>
  )
}
