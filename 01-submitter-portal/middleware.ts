import { NextResponse } from 'next/server'
import type { NextRequest } from 'next/server'

const COOKIE_NAME = 'ct_session'
const PUBLIC_PAGES = new Set(['/', '/login', '/register', '/forgot-password', '/reset-password', '/verify-email'])

function hexToBytes(hex: string): Uint8Array | null {
  if (!hex || hex.length % 2 !== 0 || !/^[0-9a-fA-F]+$/.test(hex)) return null
  const out = new Uint8Array(hex.length / 2)
  for (let i = 0; i < out.length; i++) {
    out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16)
  }
  return out
}

function timingSafeEqualBytes(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false
  let diff = 0
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i]
  return diff === 0
}

function decodeBase64Url(str: string): string {
  const b64 = str.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (str.length % 4)) % 4)
  return atob(b64)
}

async function hmacSha256(secret: string, message: string): Promise<Uint8Array> {
  const enc = new TextEncoder()
  const key = await crypto.subtle.importKey(
    'raw',
    enc.encode(secret),
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign']
  )
  const sig = await crypto.subtle.sign('HMAC', key, enc.encode(message))
  return new Uint8Array(sig)
}

async function hasValidCookie(req: NextRequest): Promise<boolean> {
  const raw = req.cookies.get(COOKIE_NAME)?.value || ''
  const secret = process.env.COMPUTETORRENT_SESSION_SECRET || process.env.COMPUTETORRENT_JWT_SECRET || ''
  if (!raw || !secret) return false

  if (raw.startsWith('v2.')) {
    const parts = raw.split('.')
    if (parts.length !== 3) return false
    const provided = hexToBytes(parts[2])
    if (!provided) return false
    const expected = await hmacSha256(secret, `v2.${parts[1]}`)
    if (!timingSafeEqualBytes(provided, expected)) return false
    try {
      const payload = JSON.parse(decodeBase64Url(parts[1]))
      return Boolean(payload && Number(payload.exp) > Date.now() && payload.jwt && payload.user?.id)
    } catch {
      return false
    }
  }

  const [expires, sigHex] = raw.split('.')
  if (!expires || !sigHex || Number(expires) < Date.now()) return false
  const provided = hexToBytes(sigHex)
  if (!provided) return false
  const expected = await hmacSha256(secret, expires)
  return timingSafeEqualBytes(provided, expected)
}

export async function middleware(req: NextRequest) {
  const { pathname, search } = req.nextUrl

  if (
    pathname.startsWith('/_next') ||
    pathname.startsWith('/api') ||
    pathname === '/favicon.ico' ||
    PUBLIC_PAGES.has(pathname)
  ) {
    return NextResponse.next()
  }

  const valid = await hasValidCookie(req)
  if (!valid) {
    const loginUrl = new URL('/login', req.url)
    loginUrl.searchParams.set('next', pathname + search)
    return NextResponse.redirect(loginUrl)
  }

  return NextResponse.next()
}

export const config = {
  // Without api/: those routes check the session themselves, and Next.js keeps a copy
  // of every request body that passes through here, even of a 512 MB model upload.
  matcher: ['/((?!api/|_next/static|_next/image|favicon.ico).*)'],
}
