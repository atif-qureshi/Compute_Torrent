import { createHmac, timingSafeEqual } from 'node:crypto'
import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase, setUserSession } from '../../../../lib/session'

const STATE_COOKIE = 'ct_google_oauth_state'

function getStateSigningKey(): string {
  return (
    process.env.COMPUTETORRENT_SESSION_SECRET ||
    process.env.COMPUTETORRENT_JWT_SECRET ||
    ''
  ).trim()
}

function resolveRedirectUri(req: NextApiRequest): string {
  const configured = (process.env.GOOGLE_REDIRECT_URI || '').trim()
  if (configured) return configured
  const protoHeader = String(req.headers['x-forwarded-proto'] || '').split(',')[0].trim()
  const hostHeader = String(req.headers['x-forwarded-host'] || req.headers.host || 'localhost:3001').split(',')[0].trim()
  const proto = protoHeader || 'http'
  return `${proto}://${hostHeader}/api/auth/google/callback`
}

function clearStateCookie(res: NextApiResponse): string {
  const secure = process.env.COMPUTETORRENT_COOKIE_SECURE === 'true' ? '; Secure' : ''
  return `${STATE_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0${secure}`
}

function failRedirect(res: NextApiResponse, code: string) {
  res.setHeader('Set-Cookie', clearStateCookie(res))
  return res.redirect(302, `/login?error=${encodeURIComponent(code)}`)
}

export default async function googleAuthCallback(req: NextApiRequest, res: NextApiResponse) {
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET')
    return res.status(405).json({ detail: 'Method not allowed' })
  }

  if (req.query.error) {
    return failRedirect(res, 'google_cancelled')
  }

  const clientId = (process.env.GOOGLE_CLIENT_ID || '').trim()
  const clientSecret = (process.env.GOOGLE_CLIENT_SECRET || '').trim()
  const signingKey = getStateSigningKey()
  if (!clientId || !clientSecret || !signingKey) {
    return failRedirect(res, 'google_not_configured')
  }

  const code = typeof req.query.code === 'string' ? req.query.code.trim() : ''
  const returnedState = typeof req.query.state === 'string' ? req.query.state.trim() : ''
  const rawCookie = req.cookies[STATE_COOKIE] || ''
  if (!code || !returnedState || !rawCookie) {
    return failRedirect(res, 'google_state_invalid')
  }

  const parts = rawCookie.split('.')
  if (parts.length !== 2) {
    return failRedirect(res, 'google_state_invalid')
  }
  const [payloadB64, providedSig] = parts
  const expectedSig = createHmac('sha256', signingKey).update(payloadB64).digest('hex')
  try {
    const a = Buffer.from(providedSig, 'hex')
    const b = Buffer.from(expectedSig, 'hex')
    if (a.length !== b.length || !timingSafeEqual(a, b)) {
      return failRedirect(res, 'google_state_invalid')
    }
  } catch {
    return failRedirect(res, 'google_state_invalid')
  }

  let parsedState: { nonce?: string; next?: string; role?: string; exp?: number } = {}
  try {
    parsedState = JSON.parse(Buffer.from(payloadB64, 'base64url').toString('utf8'))
  } catch {
    return failRedirect(res, 'google_state_invalid')
  }

  if (!parsedState.nonce || parsedState.nonce !== returnedState || Number(parsedState.exp || 0) < Date.now()) {
    return failRedirect(res, 'google_state_expired')
  }

  try {
    const redirectUri = resolveRedirectUri(req)
    const tokenRes = await fetch('https://oauth2.googleapis.com/token', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({
        code,
        client_id: clientId,
        client_secret: clientSecret,
        redirect_uri: redirectUri,
        grant_type: 'authorization_code',
      }).toString(),
    })
    const tokenData = await tokenRes.json().catch(() => ({}))
    if (!tokenRes.ok || !tokenData.id_token) {
      return failRedirect(res, 'google_token_exchange_failed')
    }

    const upstream = await fetch(`${orchestratorApiBase()}/auth/google`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        id_token: tokenData.id_token,
        role: parsedState.role || 'full_node',
      }),
    })
    const data = await upstream.json().catch(() => ({}))
    if (!upstream.ok || !data.access_token || !data.user) {
      return failRedirect(res, 'google_auth_rejected')
    }

    setUserSession(res, data.access_token, data.user)
    const existingSetCookie = res.getHeader('Set-Cookie')
    const cookies = Array.isArray(existingSetCookie)
      ? [...existingSetCookie, clearStateCookie(res)]
      : existingSetCookie
      ? [String(existingSetCookie), clearStateCookie(res)]
      : [clearStateCookie(res)]
    res.setHeader('Set-Cookie', cookies)

    const nextPath =
      typeof parsedState.next === 'string' &&
      parsedState.next.startsWith('/') &&
      !parsedState.next.startsWith('//') &&
      parsedState.next !== '/'
        ? parsedState.next
        : '/hub'
    return res.redirect(302, nextPath)
  } catch {
    return failRedirect(res, 'google_upstream_error')
  }
}
