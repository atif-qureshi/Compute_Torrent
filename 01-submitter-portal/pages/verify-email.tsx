import React, { useEffect, useRef, useState } from 'react'
import Head from 'next/head'
import Link from 'next/link'
import { useRouter } from 'next/router'
import Icon from '../components/Icon'

export default function VerifyEmailPage() {
  const router = useRouter()
  const token = typeof router.query.token === 'string' ? router.query.token.trim() : ''
  const [status, setStatus] = useState<'loading' | 'verified' | 'error'>('loading')
  const [message, setMessage] = useState('Verifying your email address…')
  const attempted = useRef(false)

  useEffect(() => {
    if (!router.isReady || attempted.current) return
    if (!token) {
      setStatus('error')
      setMessage('Verification token is missing from this URL. Request a new verification email from your Profile page.')
      return
    }
    attempted.current = true
    fetch('/api/auth/verify-email', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
    })
      .then(async (res) => {
        const data = await res.json().catch(() => ({}))
        if (!res.ok) {
          throw new Error(typeof data.detail === 'string' ? data.detail : 'Verification failed')
        }
        setStatus('verified')
        setMessage(data.message || 'Your email address has been verified.')
      })
      .catch((err: any) => {
        setStatus('error')
        setMessage(err?.message || 'Verification link is invalid or has expired.')
      })
  }, [router.isReady, token])

  return (
    <>
      <Head>
        <title>Verify email · ComputeTorrent</title>
      </Head>
      <main className="login-layout">
        <section className="login-story">
          <Link className="brand" href="/">
            <span className="brand-mark">
              <Icon name="model" size={20} />
            </span>
            <span>
              ComputeTorrent<small>EMAIL VERIFICATION</small>
            </span>
          </Link>
          <div>
            <p className="eyebrow" style={{ color: '#c0baff' }}>
              ACCOUNT TRUST
            </p>
            <h1>
              Verified identity.
              <br />
              Ready to compute.
            </h1>
            <p>
              Confirming your email secures password recovery and confirms ownership of your ComputeTorrent workspace.
            </p>
          </div>
          <small style={{ color: '#b9c0d4' }}>
            <Link href="/">← Back to public landing page</Link>
          </small>
        </section>

        <section className="login-form">
          <div style={{ width: 390 }}>
            <p className="eyebrow">EMAIL VERIFICATION</p>
            <h1>
              {status === 'loading'
                ? 'Verifying your email…'
                : status === 'verified'
                ? 'Email verified!'
                : 'Verification failed'}
            </h1>
            <p>{message}</p>

            {status === 'verified' && (
              <div className="notice neutral" role="status">
                <Icon name="check" />
                <div>
                  <strong>All set</strong>
                  <p>Your account now displays a verified email badge across your workspace.</p>
                </div>
              </div>
            )}

            {status === 'error' && (
              <div className="notice danger" role="alert">
                <Icon name="alert" />
                <div>
                  <strong>Link expired or invalid</strong>
                  <p>Sign in and open your Profile page to request a fresh verification email.</p>
                </div>
              </div>
            )}

            <div className="stack" style={{ marginTop: 18 }}>
              <Link href="/profile" className="button">
                Open My Profile →
              </Link>
              <Link href="/login" className="button secondary">
                Go to Sign In
              </Link>
            </div>
          </div>
        </section>
      </main>
    </>
  )
}
