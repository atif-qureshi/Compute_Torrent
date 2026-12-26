import React, { useEffect, useState } from 'react'

type UserAvatarProps = {
  src?: string | null
  name?: string | null
  email?: string | null
  size?: number
  shape?: 'circle' | 'rounded'
  className?: string
}

export function getUserInitials(name?: string | null, email?: string | null): string {
  const source = (name || '').trim()
  if (source) {
    const parts = source.split(/\s+/).filter(Boolean)
    if (parts.length >= 2) {
      return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase()
    }
    return source.slice(0, 2).toUpperCase()
  }
  const mail = (email || 'CT').trim()
  return mail.slice(0, 2).toUpperCase()
}

export function isAllowedAvatarSrc(src?: string | null): boolean {
  if (typeof src !== 'string') return false
  const trimmed = src.trim()
  if (!trimmed) return false
  return trimmed.startsWith('https://') || trimmed.startsWith('/api/avatars/')
}

export default function UserAvatar({
  src,
  name,
  email,
  size = 32,
  shape = 'circle',
  className = '',
}: UserAvatarProps) {
  const [failed, setFailed] = useState(false)
  const cleanSrc = isAllowedAvatarSrc(src) ? String(src).trim() : ''

  useEffect(() => {
    setFailed(false)
  }, [cleanSrc])

  const initials = getUserInitials(name, email)
  const radius = shape === 'circle' ? '50%' : `${Math.max(6, Math.round(size * 0.22))}px`
  const fontSize = Math.max(10, Math.round(size * 0.36))

  return (
    <span
      className={`user-avatar ${className}`.trim()}
      style={{
        width: size,
        height: size,
        borderRadius: radius,
        fontSize,
      }}
      aria-hidden={cleanSrc && !failed ? undefined : true}
    >
      {cleanSrc && !failed ? (
        <img
          src={cleanSrc}
          alt={name ? `${name} profile photo` : 'Profile photo'}
          referrerPolicy="no-referrer"
          loading="lazy"
          onError={() => setFailed(true)}
        />
      ) : (
        <span>{initials}</span>
      )}
    </span>
  )
}
