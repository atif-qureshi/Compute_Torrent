import React, { useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import AppLayout from '../components/AppLayout'
import { Metrics, useData } from '../components/Data'
import Icon from '../components/Icon'
import StatusBadge from '../components/StatusBadge'
import { CopyButton, Section } from '../components/UI'
import UserAvatar from '../components/UserAvatar'
import { connected, dateText, number, request } from '../lib/portal'

const ROLE_OPTIONS = [
  {
    value: 'full_node',
    label: 'Full Node',
    note: 'Run private AI models AND enroll compute devices to earn credits.',
  },
  {
    value: 'requester',
    label: 'Model Requester',
    note: 'Upload/register models and submit distributed inference runs.',
  },
  {
    value: 'worker',
    label: 'Worker Node',
    note: 'Contribute CPU/GPU compute nodes and manage your Node API Token.',
  },
] as const

export default function ProfilePage() {
  const { user, nodeApiToken, smtpConfigured, refreshAuth, nodes, jobs, models, credit } = useData()

  const [name, setName] = useState('')
  const [avatarUrl, setAvatarUrl] = useState('')
  const [role, setRole] = useState<'requester' | 'worker' | 'full_node'>('full_node')
  const [profileSaving, setProfileSaving] = useState(false)
  const [profileNotice, setProfileNotice] = useState<{ tone: 'positive' | 'danger'; text: string } | null>(null)

  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const [avatarUploading, setAvatarUploading] = useState(false)
  const [avatarNotice, setAvatarNotice] = useState<{ tone: 'positive' | 'danger'; text: string } | null>(null)

  const [verifySending, setVerifySending] = useState(false)
  const [verifyNotice, setVerifyNotice] = useState<{ tone: 'positive' | 'danger' | 'warning'; text: string } | null>(null)

  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [pwSaving, setPwSaving] = useState(false)
  const [pwNotice, setPwNotice] = useState<{ tone: 'positive' | 'danger'; text: string } | null>(null)

  const [revealed, setRevealed] = useState(false)
  const [rotating, setRotating] = useState(false)
  const [tokenNotice, setTokenNotice] = useState('')

  useEffect(() => {
    if (!user) return
    setName(user.name || '')
    setAvatarUrl(user.avatar_url || '')
    if (user.role === 'requester' || user.role === 'worker' || user.role === 'full_node') {
      setRole(user.role)
    }
  }, [user?.id, user?.name, user?.avatar_url, user?.role])

  const isOperator = user?.role === 'operator'
  const isVerified = Boolean(user?.email_verified || isOperator)
  const canUseNodeToken = user?.role === 'worker' || user?.role === 'full_node' || isOperator
  const onlineNodes = nodes.filter(connected).length
  const completedRuns = jobs.filter((j: any) => j.status === 'completed').length
  const creditBalance = credit?.balance != null ? number(credit.balance) : '—'

  async function handleAvatarFileChange(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    setAvatarNotice(null)
    if (!['image/png', 'image/jpeg', 'image/webp', 'image/gif'].includes(file.type)) {
      setAvatarNotice({ tone: 'danger', text: 'Please select a PNG, JPEG, WebP, or GIF image.' })
      return
    }
    if (file.size > 3 * 1024 * 1024) {
      setAvatarNotice({ tone: 'danger', text: 'Image must be 3 MB or smaller.' })
      return
    }
    setAvatarUploading(true)
    try {
      const formData = new FormData()
      formData.append('file', file)
      const response = await fetch('/api/auth/avatar', {
        method: 'POST',
        body: formData,
      })
      const data = await response.json().catch(() => ({}))
      if (!response.ok) {
        throw new Error(typeof data.detail === 'string' ? data.detail : 'Avatar upload failed')
      }
      if (data.avatar_url) setAvatarUrl(data.avatar_url)
      await refreshAuth()
      setAvatarNotice({ tone: 'positive', text: 'Profile photo uploaded and saved.' })
    } catch (err: any) {
      setAvatarNotice({ tone: 'danger', text: err?.message || 'Could not upload avatar image.' })
    } finally {
      setAvatarUploading(false)
    }
  }

  async function removeAvatar() {
    setAvatarNotice(null)
    setAvatarUploading(true)
    try {
      const response = await fetch('/api/auth/avatar', { method: 'DELETE' })
      const data = await response.json().catch(() => ({}))
      if (!response.ok) {
        throw new Error(typeof data.detail === 'string' ? data.detail : 'Could not remove photo')
      }
      setAvatarUrl('')
      await refreshAuth()
      setAvatarNotice({ tone: 'positive', text: 'Profile photo removed. Initials badge restored.' })
    } catch (err: any) {
      setAvatarNotice({ tone: 'danger', text: err?.message || 'Could not remove avatar.' })
    } finally {
      setAvatarUploading(false)
    }
  }

  async function sendVerificationEmail() {
    setVerifyNotice(null)
    setVerifySending(true)
    try {
      const res = await request('/api/auth/send-verification', { method: 'POST', body: JSON.stringify({}) })
      if (res?.sent) {
        setVerifyNotice({ tone: 'positive', text: res.message || 'Verification email sent.' })
      } else {
        setVerifyNotice({ tone: 'warning', text: res?.message || 'SMTP is not configured on this server yet.' })
      }
    } catch (err: any) {
      setVerifyNotice({ tone: 'danger', text: err?.message || 'Could not send verification email.' })
    } finally {
      setVerifySending(false)
    }
  }

  async function saveProfile(event: React.FormEvent) {
    event.preventDefault()
    setProfileNotice(null)
    const trimmedName = name.trim()
    const trimmedAvatar = avatarUrl.trim()
    if (trimmedName.length < 2 || trimmedName.length > 80) {
      setProfileNotice({ tone: 'danger', text: 'Display name must be between 2 and 80 characters.' })
      return
    }
    if (trimmedAvatar && !trimmedAvatar.startsWith('https://') && !trimmedAvatar.startsWith('/api/avatars/')) {
      setProfileNotice({ tone: 'danger', text: 'Profile photo URL must start with https:// or use the Upload button.' })
      return
    }
    setProfileSaving(true)
    try {
      await request('/api/auth/profile', {
        method: 'PATCH',
        body: JSON.stringify({
          name: trimmedName,
          avatar_url: trimmedAvatar,
          role,
        }),
      })
      await refreshAuth()
      setProfileNotice({ tone: 'positive', text: 'Profile updated and synced across your workspace.' })
    } catch (err: any) {
      setProfileNotice({ tone: 'danger', text: err?.message || 'Could not save profile changes.' })
    } finally {
      setProfileSaving(false)
    }
  }

  async function changePassword(event: React.FormEvent) {
    event.preventDefault()
    setPwNotice(null)
    if (newPassword.length < 8) {
      setPwNotice({ tone: 'danger', text: 'New password must be at least 8 characters long.' })
      return
    }
    if (newPassword !== confirmPassword) {
      setPwNotice({ tone: 'danger', text: 'New password and confirmation do not match.' })
      return
    }
    if (!currentPassword) {
      setPwNotice({ tone: 'danger', text: 'Enter your current password to verify this change.' })
      return
    }
    setPwSaving(true)
    try {
      await request('/api/auth/profile', {
        method: 'POST',
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      })
      setCurrentPassword('')
      setNewPassword('')
      setConfirmPassword('')
      setPwNotice({ tone: 'positive', text: 'Password updated successfully.' })
    } catch (err: any) {
      setPwNotice({ tone: 'danger', text: err?.message || 'Could not update password.' })
    } finally {
      setPwSaving(false)
    }
  }

  async function rotateToken() {
    setRotating(true)
    setTokenNotice('')
    try {
      await request('/api/auth/rotate-node-token', { method: 'POST' })
      await refreshAuth()
      setRevealed(true)
      setTokenNotice('Node API Token rotated. Update any newly enrolled provider devices with the new token.')
    } catch (err: any) {
      setTokenNotice(err?.message || 'Could not rotate Node API Token.')
    } finally {
      setRotating(false)
    }
  }

  return (
    <AppLayout
      title="Profile"
      subtitle="Manage your public identity, profile photo, email verification, workspace role, password, and node credentials."
      actions={
        <>
          <Link href="/hub" className="button secondary">
            <Icon name="download" size={15} />
            Download Hub
          </Link>
          <Link href="/settings" className="button secondary">
            <Icon name="settings" size={15} />
            Workspace Settings
          </Link>
        </>
      }
    >
      {!isVerified && user && (
        <div className="notice warning" role="status">
          <Icon name="mail" />
          <div>
            <strong>Verify your email address</strong>
            <p>
              Confirm <strong>{user.email}</strong> to secure password recovery and verify your workspace account.
              {!smtpConfigured && ' (Configure SMTP_* variables in .env to deliver emails.)'}
            </p>
          </div>
          <button
            type="button"
            className="button small secondary"
            onClick={sendVerificationEmail}
            disabled={verifySending}
          >
            {verifySending ? 'Sending…' : 'Send verification email'}
          </button>
        </div>
      )}

      {verifyNotice && (
        <div
          className={`notice ${
            verifyNotice.tone === 'positive'
              ? 'neutral'
              : verifyNotice.tone === 'warning'
              ? 'warning'
              : 'danger'
          }`}
          role="status"
        >
          <Icon name={verifyNotice.tone === 'positive' ? 'check' : 'mail'} />
          <div>
            <strong>
              {verifyNotice.tone === 'positive'
                ? 'Verification email sent'
                : verifyNotice.tone === 'warning'
                ? 'SMTP configuration needed'
                : 'Verification email failed'}
            </strong>
            <p>{verifyNotice.text}</p>
          </div>
        </div>
      )}

      <section className="panel profile-hero">
        <div className="profile-hero-main">
          <div className="profile-avatar-ring">
            <UserAvatar
              src={user?.avatar_url}
              name={user?.name}
              email={user?.email}
              size={84}
              shape="circle"
            />
          </div>
          <div className="profile-hero-info">
            <div className="profile-badges">
              <span className="role-pill">{user?.role_label || user?.role || 'Member'}</span>
              <span className="provider-badge">
                <Icon name="shield" size={13} />
                {isOperator ? 'Operator Session' : 'Email & Password'}
              </span>
              {isVerified ? (
                <StatusBadge status="ready" label="Email verified" />
              ) : (
                <span className="badge attention">
                  <span className="badge-dot" />
                  Email unverified
                </span>
              )}
            </div>
            <h2>{user?.name || 'Workspace Member'}</h2>
            <p className="profile-email">{user?.email || 'Signed in'}</p>
            <div className="profile-meta-strip">
              <span>
                <small>Account ID</small>
                <code className="mono">{user?.id || '—'}</code>
              </span>
              {user?.id && <CopyButton value={user.id} label="Copy ID" />}
              <span>
                <small>Member since</small>
                <strong>{user?.created_at ? dateText(user.created_at) : 'Current session'}</strong>
              </span>
            </div>
          </div>
        </div>
      </section>

      <Metrics
        items={[
          {
            label: 'Available Credits',
            value: creditBalance,
            note: 'Workspace balance for distributed runs',
            icon: 'wallet',
          },
          {
            label: 'Compute Nodes',
            value: `${onlineNodes} / ${nodes.length}`,
            note: 'Online vs total enrolled devices',
            icon: 'nodes',
          },
          {
            label: 'Private Models',
            value: models.length,
            note: 'Models registered under your account',
            icon: 'model',
          },
          {
            label: 'Inference Runs',
            value: `${completedRuns} / ${jobs.length}`,
            note: 'Completed distributed jobs',
            icon: 'activity',
          },
        ]}
      />

      <div className="grid-equal">
        <Section
          title="Profile details"
          note="Upload a profile photo directly or update how your name and role appear across ComputeTorrent."
        >
          <div className="panel-body">
            {isOperator ? (
              <div className="notice neutral" role="status">
                <Icon name="shield" />
                <div>
                  <strong>Operator session</strong>
                  <p>
                    You are signed in using the local operator password. Register a personal account to customize profile fields and upload an avatar.
                  </p>
                </div>
              </div>
            ) : (
              <>
                {avatarNotice && (
                  <div
                    className={`notice ${avatarNotice.tone === 'positive' ? 'neutral' : 'danger'}`}
                    role={avatarNotice.tone === 'positive' ? 'status' : 'alert'}
                  >
                    <Icon name={avatarNotice.tone === 'positive' ? 'check' : 'alert'} />
                    <div>
                      <strong>{avatarNotice.tone === 'positive' ? 'Avatar updated' : 'Upload failed'}</strong>
                      <p>{avatarNotice.text}</p>
                    </div>
                  </div>
                )}

                <div className="profile-avatar-preview">
                  <UserAvatar
                    src={avatarUrl || null}
                    name={name || user?.name}
                    email={user?.email}
                    size={62}
                    shape="circle"
                  />
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <strong>Profile photo</strong>
                    <p style={{ fontSize: 'var(--text-sm)', marginTop: 2 }}>
                      PNG, JPEG, WebP, or GIF up to 3 MB. Saved permanently on your workspace host.
                    </p>
                    <div className="inline-actions" style={{ marginTop: 10 }}>
                      <input
                        ref={fileInputRef}
                        type="file"
                        accept="image/png,image/jpeg,image/webp,image/gif"
                        style={{ display: 'none' }}
                        onChange={handleAvatarFileChange}
                      />
                      <button
                        type="button"
                        className="button small secondary"
                        disabled={avatarUploading}
                        onClick={() => fileInputRef.current?.click()}
                      >
                        <Icon name="upload" size={14} />
                        {avatarUploading ? 'Uploading…' : 'Upload photo'}
                      </button>
                      {avatarUrl && (
                        <button
                          type="button"
                          className="button small secondary"
                          disabled={avatarUploading}
                          onClick={removeAvatar}
                        >
                          Remove photo
                        </button>
                      )}
                    </div>
                  </div>
                </div>

                <form onSubmit={saveProfile}>
                  {profileNotice && (
                    <div
                      className={`notice ${profileNotice.tone === 'positive' ? 'neutral' : 'danger'}`}
                      role={profileNotice.tone === 'positive' ? 'status' : 'alert'}
                    >
                      <Icon name={profileNotice.tone === 'positive' ? 'check' : 'alert'} />
                      <div>
                        <strong>{profileNotice.tone === 'positive' ? 'Profile saved' : 'Could not update profile'}</strong>
                        <p>{profileNotice.text}</p>
                      </div>
                    </div>
                  )}

                  <label className="field">
                    Display name
                    <input
                      type="text"
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                      minLength={2}
                      maxLength={80}
                      required
                      placeholder="Your full name"
                    />
                  </label>

                  <label className="field">
                    Email address
                    <input type="email" value={user?.email || ''} disabled />
                    <small>Email is tied to your isolated tenant identity and cannot be changed directly.</small>
                  </label>

                  <label className="field">
                    Or use an external HTTPS photo URL
                    <div className="inline-actions" style={{ width: '100%' }}>
                      <input
                        type="text"
                        value={avatarUrl}
                        onChange={(e) => setAvatarUrl(e.target.value)}
                        placeholder="https://example.com/avatar.png"
                        style={{ flex: 1, minWidth: 0 }}
                      />
                      {avatarUrl && (
                        <button
                          type="button"
                          className="button small secondary"
                          onClick={() => setAvatarUrl('')}
                        >
                          Clear
                        </button>
                      )}
                    </div>
                    <small>Uploaded files are stored as /api/avatars/… automatically, or paste any https:// image link.</small>
                  </label>

                  <div className="field">
                    <span>Workspace role</span>
                    {ROLE_OPTIONS.map((opt) => (
                      <label className="model-option" key={opt.value} style={{ marginBottom: 8 }}>
                        <input
                          type="radio"
                          name="profile-role"
                          value={opt.value}
                          checked={role === opt.value}
                          onChange={() => setRole(opt.value)}
                        />
                        <div>
                          <strong>{opt.label}</strong>
                          <small>{opt.note}</small>
                        </div>
                      </label>
                    ))}
                  </div>

                  <div className="form-actions">
                    <span style={{ fontSize: 'var(--text-sm)', color: 'var(--muted)' }}>Changes apply immediately across all tabs.</span>
                    <button type="submit" className="button" disabled={profileSaving}>
                      {profileSaving ? 'Saving…' : 'Save profile changes'}
                    </button>
                  </div>
                </form>
              </>
            )}
          </div>
        </Section>

        <div className="stack">
          <Section
            title="Sign-in & security"
            note="Keep your workspace protected with verified email recovery and a strong password."
          >
            <div className="panel-body">
              <div className="fact" style={{ paddingTop: 0 }}>
                <dt>Email verification status</dt>
                <dd style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, marginTop: 4, flexWrap: 'wrap' }}>
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
                    <strong>{user?.email || 'Account email'}</strong>
                    {isVerified ? (
                      <span className="badge positive">Verified</span>
                    ) : (
                      <span className="badge attention">Unverified</span>
                    )}
                  </span>
                  {!isVerified && !isOperator && (
                    <button
                      type="button"
                      className="button small secondary"
                      onClick={sendVerificationEmail}
                      disabled={verifySending}
                    >
                      <Icon name="mail" size={13} />
                      {verifySending ? 'Sending…' : 'Resend link'}
                    </button>
                  )}
                </dd>
              </div>

              {!isOperator && (
                <form onSubmit={changePassword} style={{ marginTop: 18 }}>
                  {pwNotice && (
                    <div
                      className={`notice ${pwNotice.tone === 'positive' ? 'neutral' : 'danger'}`}
                      role={pwNotice.tone === 'positive' ? 'status' : 'alert'}
                    >
                      <Icon name={pwNotice.tone === 'positive' ? 'check' : 'alert'} />
                      <div>
                        <strong>{pwNotice.tone === 'positive' ? 'Security updated' : 'Password update failed'}</strong>
                        <p>{pwNotice.text}</p>
                      </div>
                    </div>
                  )}

                  <label className="field">
                    Current password
                    <input
                      type="password"
                      value={currentPassword}
                      onChange={(e) => setCurrentPassword(e.target.value)}
                      autoComplete="current-password"
                      required
                    />
                  </label>

                  <label className="field">
                    New password
                    <input
                      type="password"
                      value={newPassword}
                      onChange={(e) => setNewPassword(e.target.value)}
                      autoComplete="new-password"
                      minLength={8}
                      maxLength={128}
                      required
                      placeholder="Minimum 8 characters"
                    />
                  </label>

                  <label className="field">
                    Confirm new password
                    <input
                      type="password"
                      value={confirmPassword}
                      onChange={(e) => setConfirmPassword(e.target.value)}
                      autoComplete="new-password"
                      minLength={8}
                      maxLength={128}
                      required
                      placeholder="Re-enter new password"
                    />
                  </label>

                  <div className="form-actions">
                    <Link href="/forgot-password" className="text-link" style={{ fontSize: 'var(--text-sm)' }}>
                      Forgot current password?
                    </Link>
                    <button type="submit" className="button secondary" disabled={pwSaving}>
                      <Icon name="shield" size={14} />
                      {pwSaving ? 'Updating…' : 'Update password'}
                    </button>
                  </div>
                </form>
              )}
            </div>
          </Section>

          <Section
            title="Personal Node API Token"
            note="Used by ComputeTorrent Desktop & Docker worker nodes to link devices to your account."
          >
            <div className="panel-body">
              {canUseNodeToken ? (
                <>
                  <p style={{ fontSize: 'var(--text-sm)', marginBottom: 12 }}>
                    Keep this token private. Every provider enrolled with this token appears exclusively under your isolated workspace.
                  </p>
                  <div className="copy-line">
                    <code>
                      {nodeApiToken
                        ? revealed
                          ? nodeApiToken
                          : `${nodeApiToken.slice(0, 10)}••••••••••••••••••••`
                        : 'Loading token…'}
                    </code>
                    {nodeApiToken && (
                      <div className="inline-actions">
                        <button
                          type="button"
                          className="button small secondary"
                          onClick={() => setRevealed((v) => !v)}
                        >
                          {revealed ? 'Hide' : 'Reveal'}
                        </button>
                        <CopyButton value={nodeApiToken} />
                      </div>
                    )}
                  </div>
                  {!isOperator && (
                    <div className="inline-actions" style={{ marginTop: 14, justifyContent: 'space-between' }}>
                      <small>Rotating immediately invalidates the old enrollment token for new devices.</small>
                      <button
                        type="button"
                        className="button small secondary"
                        onClick={rotateToken}
                        disabled={rotating}
                      >
                        <Icon name="key" size={13} />
                        {rotating ? 'Rotating…' : 'Rotate token'}
                      </button>
                    </div>
                  )}
                  {tokenNotice && (
                    <p role="status" style={{ fontSize: 'var(--text-sm)', color: 'var(--green)', marginTop: 10 }}>
                      {tokenNotice}
                    </p>
                  )}
                </>
              ) : (
                <div className="notice neutral" role="status">
                  <Icon name="key" />
                  <div>
                    <strong>Requester role active</strong>
                    <p>
                      Switch your workspace role to <strong>Full Node</strong> or <strong>Worker Node</strong> on the left to unlock your personal Node API Token and connect provider computers.
                    </p>
                  </div>
                </div>
              )}
            </div>
          </Section>
        </div>
      </div>
    </AppLayout>
  )
}
