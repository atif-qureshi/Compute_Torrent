import { createHmac, timingSafeEqual } from 'node:crypto'
import type { NextApiRequest, NextApiResponse } from 'next'

export const ADMIN_COOKIE_NAME = 'ct_admin_session'
const SESSION_TTL_SECONDS = 60 * 60 * 12 // 12 hours, aligned with backend admin JWT TTL

export type AdminUser = {
  id: string
  email: string
  name: string
  role: 'admin'
  role_label?: string
}

export type AdminSession = {
  authenticated: boolean
  user: AdminUser | null
  jwt?: string
  exp?: number
}

function getSecret(): string {
  return (
    process.env.COMPUTETORRENT_ADMIN_SESSION_SECRET ||
    process.env.COMPUTETORRENT_SESSION_SECRET ||
    process.env.COMPUTETORRENT_JWT_SECRET ||
    ''
  )
}

function signPayload(payload: string): string {
  return createHmac('sha256', getSecret()).update(payload).digest('hex')
}

export function orchestratorApiBase(): string {
  return (process.env.COMPUTETORRENT_ORCHESTRATOR_API_URL || 'http://127.0.0.1:8001/api').replace(/\/$/, '')
}

export function readAdminSession(req: NextApiRequest): AdminSession {
  const raw = req.cookies[ADMIN_COOKIE_NAME] || ''
  const secret = getSecret()
  if (!raw || !secret || !raw.startsWith('adm1.')) {
    return { authenticated: false, user: null }
  }
  const parts = raw.split('.')
  if (parts.length !== 3) return { authenticated: false, user: null }
  const body = parts[1]
  const providedHex = parts[2]
  const expectedHex = signPayload(`adm1.${body}`)
  try {
    const a = Buffer.from(providedHex, 'hex')
    const b = Buffer.from(expectedHex, 'hex')
    if (a.length !== b.length || !timingSafeEqual(a, b)) {
      return { authenticated: false, user: null }
    }
    const decoded = JSON.parse(Buffer.from(body, 'base64url').toString('utf8'))
    if (!decoded || typeof decoded !== 'object' || Number(decoded.exp) <= Date.now()) {
      return { authenticated: false, user: null }
    }
    if (!decoded.jwt || decoded.user?.role !== 'admin') {
      return { authenticated: false, user: null }
    }
    return {
      authenticated: true,
      user: decoded.user as AdminUser,
      jwt: String(decoded.jwt),
      exp: Number(decoded.exp),
    }
  } catch {
    return { authenticated: false, user: null }
  }
}

export function setAdminSessionCookie(res: NextApiResponse, user: AdminUser, jwt: string, expiresAtUnix?: number) {
  const secret = getSecret()
  if (!secret) throw new Error('COMPUTETORRENT_ADMIN_SESSION_SECRET is not configured')
  const expMs = expiresAtUnix ? expiresAtUnix * 1000 : Date.now() + SESSION_TTL_SECONDS * 1000
  const maxAge = Math.max(60, Math.floor((expMs - Date.now()) / 1000))
  const body = Buffer.from(JSON.stringify({ user, jwt, exp: expMs })).toString('base64url')
  const token = `adm1.${body}.${signPayload(`adm1.${body}`)}`
  const secure = process.env.COMPUTETORRENT_COOKIE_SECURE === 'true' ? '; Secure' : ''
  res.setHeader(
    'Set-Cookie',
    `${ADMIN_COOKIE_NAME}=${token}; HttpOnly; Path=/; Max-Age=${maxAge}; SameSite=Lax${secure}`
  )
}

export function clearAdminSessionCookie(res: NextApiResponse) {
  const secure = process.env.COMPUTETORRENT_COOKIE_SECURE === 'true' ? '; Secure' : ''
  res.setHeader(
    'Set-Cookie',
    `${ADMIN_COOKIE_NAME}=; HttpOnly; Path=/; Max-Age=0; SameSite=Lax${secure}`
  )
}
