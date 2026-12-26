import { createHmac, randomBytes } from 'node:crypto'
import type { NextApiRequest, NextApiResponse } from 'next'

const STATE_COOKIE = 'ct_google_oauth_state'
const VALID_ROLES = new Set(['requester', 'worker', 'full_node'])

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
  const proto = protoHeader || (hostHeader.startsWith('localhost') || hostHeader.startsWith('127.0.0.1') ? 'http' : 'http')
  return `${proto}://${hostHeader}/api/auth/google/callback`
}

export default function googleAuthStart(req: NextApiRequest, res: NextApiResponse) {
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET')
    return res.status(405).json({ detail: 'Method not allowed' })
  }

  const clientId = (process.env.GOOGLE_CLIENT_ID || '').trim()
  const clientSecret = (process.env.GOOGLE_CLIENT_SECRET || '').trim()
  const signingKey = getStateSigningKey()
  if (!clientId || !clientSecret || !signingKey) {
    return res.redirect(302, '/login?error=google_not_configured')
  }

  const rawNext = typeof req.query.next === 'string' ? req.query.next : '/hub'
  const nextPath =
    rawNext.startsWith('/') && !rawNext.startsWith('//') && rawNext !== '/' ? rawNext : '/hub'
  const rawRole = typeof req.query.role === 'string' ? req.query.role.trim() : 'full_node'
  const role = VALID_ROLES.has(rawRole) ? rawRole : 'full_node'

  const nonce = randomBytes(16).toString('hex')
  const statePayload = Buffer.from(
    JSON.stringify({ nonce, next: nextPath, role, exp: Date.now() + 10 * 60 * 1000 }),
    'utf8'
  ).toString('base64url')
  const sig = createHmac('sha256', signingKey).update(statePayload).digest('hex')
  const signedState = `${statePayload}.${sig}`

  const secure = process.env.COMPUTETORRENT_COOKIE_SECURE === 'true' ? '; Secure' : ''
  res.setHeader(
    'Set-Cookie',
    `${STATE_COOKIE}=${signedState}; Path=/; HttpOnly; SameSite=Lax; Max-Age=600${secure}`
  )

  const redirectUri = resolveRedirectUri(req)
  const params = new URLSearchParams({
    client_id: clientId,
    redirect_uri: redirectUri,
    response_type: 'code',
    scope: 'openid email profile',
    state: nonce,
    prompt: 'select_account',
  })

  return res.redirect(302, `https://accounts.google.com/o/oauth2/v2/auth?${params.toString()}`)
}
