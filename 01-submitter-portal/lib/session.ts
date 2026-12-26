import { createHmac, createHash, timingSafeEqual } from 'node:crypto'
import type { NextApiRequest, NextApiResponse } from 'next'

const COOKIE_NAME = 'ct_session'
const SESSION_SECONDS = 60 * 60 * 24 * 7

export type UserRole = 'requester' | 'worker' | 'full_node' | 'operator'

export type SessionUser = {
  id: string
  email: string
  name: string
  role: UserRole
  role_label?: string
  avatar_url?: string | null
  auth_provider?: string
  email_verified?: boolean
  created_at?: string | null
}

export type SessionInfo = {
  authenticated: boolean
  mode: 'user' | 'operator' | 'none'
  user: SessionUser | null
  jwt?: string
}

function getSecret(): string {
  return (
    process.env.COMPUTETORRENT_SESSION_SECRET ||
    process.env.COMPUTETORRENT_JWT_SECRET ||
    ''
  )
}

function signature(payload: string): string {
  return createHmac('sha256', getSecret()).update(payload).digest('hex')
}

export function readSession(req: NextApiRequest): SessionInfo {
  const raw = req.cookies[COOKIE_NAME] || ''
  const secret = getSecret()
  if (!raw || !secret) return { authenticated: false, mode: 'none', user: null }

  if (raw.startsWith('v2.')) {
    const parts = raw.split('.')
    if (parts.length !== 3) return { authenticated: false, mode: 'none', user: null }
    const body = parts[1]
    const providedHex = parts[2]
    const expectedHex = signature(`v2.${body}`)
    try {
      const a = Buffer.from(providedHex, 'hex')
      const b = Buffer.from(expectedHex, 'hex')
      if (a.length !== b.length || !timingSafeEqual(a, b)) {
        return { authenticated: false, mode: 'none', user: null }
      }
      const decoded = JSON.parse(Buffer.from(body, 'base64url').toString('utf8'))
      if (!decoded || typeof decoded !== 'object' || Number(decoded.exp) < Date.now()) {
        return { authenticated: false, mode: 'none', user: null }
      }
      if (!decoded.jwt || !decoded.user?.id || !decoded.user?.role) {
        return { authenticated: false, mode: 'none', user: null }
      }
      return {
        authenticated: true,
        mode: 'user',
        user: decoded.user,
        jwt: decoded.jwt,
      }
    } catch {
      return { authenticated: false, mode: 'none', user: null }
    }
  }

  const [expires, provided] = raw.split('.')
  if (!expires || !provided || Number(expires) < Date.now()) {
    return { authenticated: false, mode: 'none', user: null }
  }
  const expected = signature(expires)
  try {
    const presented = Buffer.from(provided, 'hex')
    const expectedBytes = Buffer.from(expected, 'hex')
    if (presented.length !== expectedBytes.length || !timingSafeEqual(presented, expectedBytes)) {
      return { authenticated: false, mode: 'none', user: null }
    }
  } catch {
    return { authenticated: false, mode: 'none', user: null }
  }
  return {
    authenticated: true,
    mode: 'operator',
    user: {
      id: 'web-portal',
      email: 'operator@local',
      name: 'Workspace Operator',
      role: 'operator',
      role_label: 'Workspace Operator',
    },
  }
}

export function hasValidSession(req: NextApiRequest): boolean {
  return readSession(req).authenticated
}

export function setUserSession(res: NextApiResponse, jwt: string, user: SessionUser) {
  const exp = Date.now() + SESSION_SECONDS * 1000
  const payload = Buffer.from(JSON.stringify({ jwt, user, exp }), 'utf8').toString('base64url')
  const sig = signature(`v2.${payload}`)
  const secure = process.env.COMPUTETORRENT_COOKIE_SECURE === 'true' ? '; Secure' : ''
  res.setHeader(
    'Set-Cookie',
    `${COOKIE_NAME}=v2.${payload}.${sig}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${SESSION_SECONDS}${secure}`
  )
}

export function setSession(res: NextApiResponse) {
  const expires = String(Date.now() + SESSION_SECONDS * 1000)
  const value = `${expires}.${signature(expires)}`
  const secure = process.env.COMPUTETORRENT_COOKIE_SECURE === 'true' ? '; Secure' : ''
  res.setHeader(
    'Set-Cookie',
    `${COOKIE_NAME}=${value}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${SESSION_SECONDS}${secure}`
  )
}

export function clearSession(res: NextApiResponse) {
  const secure = process.env.COMPUTETORRENT_COOKIE_SECURE === 'true' ? '; Secure' : ''
  res.setHeader('Set-Cookie', `${COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0${secure}`)
}

export function passwordMatches(value: string) {
  const expected = process.env.COMPUTETORRENT_PORTAL_PASSWORD || ''
  if (!expected || !value) return false
  return timingSafeEqual(createHash('sha256').update(value).digest(), createHash('sha256').update(expected).digest())
}

export function orchestratorApiBase(): string {
  return (process.env.COMPUTETORRENT_ORCHESTRATOR_API_URL || 'http://orchestrator:8001/api').replace(/\/$/, '')
}

export function upstreamAuthHeader(session: SessionInfo): string | null {
  if (session.mode === 'user' && session.jwt) return `Bearer ${session.jwt}`
  if (session.mode === 'operator' && process.env.COMPUTETORRENT_API_TOKEN) {
    return `Bearer ${process.env.COMPUTETORRENT_API_TOKEN}`
  }
  return null
}

export function requestPublicOrigin(req: NextApiRequest): string {
  const protoHeader = String(req.headers['x-forwarded-proto'] || '').split(',')[0].trim()
  const hostHeader = String(req.headers['x-forwarded-host'] || req.headers.host || 'localhost:3001').split(',')[0].trim()
  const proto = protoHeader || 'http'
  return `${proto}://${hostHeader}`
}
