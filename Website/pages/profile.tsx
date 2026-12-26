import React, { useEffect, useState } from 'react'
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
  const { user, nodeApiToken, refreshAuth, nodes, jobs, models, credit } = useData()

  const [name, setName] = useState('')
  const [avatarUrl, setAvatarUrl] = useState('')
  const [role, setRole] = useState<'requester' | 'worker' | 'full_node'>('full_node')
  const [profileSaving, setProfileSaving] = useState(false)
  const [profileNotice, setProfileNotice] = useState<{ tone: 'positive' | 'danger'; text: string } | null>(null)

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

  const isGoogle = user?.auth_provider === 'google'
  const isOperator = user?.role === 'operator'
  const canUseNodeToken = user?.role === 'worker' || user?.role === 'full_node' || isOperator
  const onlineNodes = nodes.filter(connected).length
  const completedRuns = jobs.filter((j: any) => j.status === 'completed').length
  const creditBalance = credit?.balance != null ? number(credit.balance) : '—'

  async function saveProfile(event: React.FormEvent) {
    event.preventDefault()
    setProfileNotice(null)
    const trimmedName = name.trim()
    const trimmedAvatar = avatarUrl.trim()
    if (trimmedName.length < 2 || trimmedName.length > 80) {
      setProfileNotice({ tone: 'danger', text: 'Display name must be between 2 and 80 characters.' })
      return
    }
    if (trimmedAvatar && !trimmedAvatar.startsWith('https://')) {
      setProfileNotice({ tone: 'danger', text: 'Profile photo URL must start with https://' })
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
    if (!isGoogle && !currentPassword) {
      setPwNotice({ tone: 'danger', text: 'Enter your current password to verify this change.' })
      return
    }
    setPwSaving(true)
    try {
      await request('/api/auth/profile', {
        method: 'POST',
        body: JSON.stringify({
          current_password: currentPassword || undefined,
          new_password: newPassword,
        }),
      })
      setCurrentPassword('')
      setNewPassword('')
      setConfirmPassword('')
      setPwNotice({
        tone: 'positive',
        text: isGoogle
          ? 'Backup password saved. You can now sign in with either Google or Email & Password.'
          : 'Password updated successfully.',
      })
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
      subtitle="Manage your public identity, Google-linked profile photo, workspace role, password, and node credentials."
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
              {isGoogle ? (
                <span className="provider-badge google">
                  <svg width="13" height="13" viewBox="0 0 24 24" aria-hidden="true">
                    <path fill="#4285F4" d="M23.49 12.27c0-.79-.07-1.54-.19-2.27H12v4.51h6.47a5.54 5.54 0 0 1-2.4 3.63v3h3.88c2.27-2.09 3.54-5.17 3.54-8.87Z" />
                    <path fill="#34A853" d="M12 24c3.24 0 5.95-1.07 7.94-2.91l-3.88-3c-1.08.72-2.46 1.15-4.06 1.15-3.12 0-5.77-2.11-6.72-4.95H1.28v3.09A12 12 0 0 0 12 24Z" />
                    <path fill="#FBBC05" d="M5.28 14.29A7.2 7.2 0 0 1 4.9 12c0-.79.14-1.56.38-2.29V6.62H1.28a12 12 0 0 0 0 10.76l4-3.09Z" />
                    <path fill="#EA4335" d="M12 4.76c1.76 0 3.34.61 4.58 1.8l3.44-3.44C17.95 1.19 15.24 0 12 0A12 12 0 0 0 1.28 6.62l4 3.09c.95-2.84 3.6-4.95 6.72-4.95Z" />
                  </svg>
                  Connected with Google
                </span>
              ) : (
                <span className="provider-badge">
                  <Icon name="shield" size={13} />
                  {isOperator ? 'Operator Session' : 'Email & Password'}
                </span>
              )}
              <StatusBadge status="ready" label="Active workspace" />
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
          note={
            isGoogle
              ? 'Your Google profile picture syncs automatically when you sign in, or you can customize it below.'
              : 'Update how your name, photo, and workspace role appear across ComputeTorrent.'
          }
        >
          <div className="panel-body">
            {isOperator ? (
              <div className="notice neutral" role="status">
                <Icon name="shield" />
                <div>
                  <strong>Operator session</strong>
                  <p>
                    You are signed in using the local operator password. Create a personal user account or sign in with Google to customize profile fields.
                  </p>
                </div>
              </div>
            ) : (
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

                <div className="profile-avatar-preview">
                  <UserAvatar
                    src={avatarUrl || null}
                    name={name || user?.name}
                    email={user?.email}
                    size={56}
                    shape="circle"
                  />
                  <div>
                    <strong>Avatar preview</strong>
                    <p style={{ fontSize: 11, marginTop: 2 }}>
                      {avatarUrl.trim()
                        ? 'Loaded from your HTTPS profile image URL (initials fallback if unreachable).'
                        : 'No photo URL set — crisp initials badge will be shown.'}
                    </p>
                  </div>
                </div>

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
                  Profile photo URL (HTTPS)
                  <div className="inline-actions" style={{ width: '100%' }}>
                    <input
                      type="url"
                      value={avatarUrl}
                      onChange={(e) => setAvatarUrl(e.target.value)}
                      placeholder="https://lh3.googleusercontent.com/..."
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
                  <small>
                    {isGoogle
                      ? 'Automatically populated from your Google account. Paste any HTTPS image URL to override, or clear to use initials.'
                      : 'Optional HTTPS image URL for your workspace avatar.'}
                  </small>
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
                  <span style={{ fontSize: 11, color: 'var(--muted)' }}>Changes apply immediately across all tabs.</span>
                  <button type="submit" className="button" disabled={profileSaving}>
                    {profileSaving ? 'Saving…' : 'Save profile changes'}
                  </button>
                </div>
              </form>
            )}
          </div>
        </Section>

        <div className="stack">
          <Section
            title="Sign-in & security"
            note={
              isGoogle
                ? 'Signed in via Google OAuth 2.0. You can also set an optional backup password below.'
                : 'Keep your workspace protected with a strong password (minimum 8 characters).'
            }
          >
            <div className="panel-body">
              <div className="fact" style={{ paddingTop: 0 }}>
                <dt>Primary sign-in method</dt>
                <dd style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 4 }}>
                  <strong>{isGoogle ? 'Google Account (OAuth 2.0)' : isOperator ? 'Operator Credentials' : 'Email & Password'}</strong>
                  <span className="badge positive">Verified</span>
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

                  {!isGoogle && (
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
                  )}

                  <label className="field">
                    {isGoogle ? 'Set backup password' : 'New password'}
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
                    <span style={{ fontSize: 11, color: 'var(--muted)' }}>
                      {isGoogle ? 'Optional for Google accounts.' : 'Takes effect on next login.'}
                    </span>
                    <button type="submit" className="button secondary" disabled={pwSaving}>
                      <Icon name="shield" size={14} />
                      {pwSaving ? 'Updating…' : isGoogle ? 'Save backup password' : 'Update password'}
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
                  <p style={{ fontSize: 12, marginBottom: 12 }}>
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
                    <p role="status" style={{ fontSize: 11, color: 'var(--green)', marginTop: 10 }}>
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
