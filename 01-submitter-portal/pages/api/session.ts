import type { NextApiRequest, NextApiResponse } from 'next'
import { clearSession, orchestratorApiBase, passwordMatches, readSession, setSession } from '../../lib/session'

const WINDOW_MS = 15 * 60 * 1000
const MAX_FAILURES = 10
const MAX_TOTAL_FAILURES = 50
const failures = new Map<string, number[]>()

// Recent failures for one address. 'all' counts every address together.
function recentFailures(key: string): number[] {
  const recent = (failures.get(key) || []).filter((at) => at > Date.now() - WINDOW_MS)
  if (recent.length) failures.set(key, recent)
  else failures.delete(key)
  return recent
}

export default async function session(req: NextApiRequest, res: NextApiResponse) {
  if (req.method === 'GET') {
    const info = readSession(req)
    return res.status(200).json({
      authenticated: info.authenticated,
      mode: info.mode,
      user: info.user,
    })
  }
  if (req.method === 'DELETE') {
    const { jwt } = readSession(req)
    clearSession(res)
    if (jwt) {
      // Ends the session itself. A copy of the cookie would otherwise work for days.
      await fetch(`${orchestratorApiBase()}/auth/logout`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${jwt}` },
        signal: AbortSignal.timeout(5000),
      }).catch(() => undefined)
    }
    return res.status(200).json({ authenticated: false, mode: 'none', user: null })
  }
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'GET, POST, DELETE')
    return res.status(405).json({ detail: 'Method not allowed' })
  }
  if (!process.env.COMPUTETORRENT_SESSION_SECRET || !process.env.COMPUTETORRENT_PORTAL_PASSWORD) {
    return res.status(503).json({ detail: 'Portal operator login is not configured' })
  }
  const address = req.socket.remoteAddress || 'unknown'
  if (recentFailures(address).length >= MAX_FAILURES || recentFailures('all').length >= MAX_TOTAL_FAILURES) {
    res.setHeader('Retry-After', String(WINDOW_MS / 1000))
    return res.status(429).json({ detail: 'Too many failed attempts. Try again in 15 minutes.' })
  }
  if (!passwordMatches(String(req.body?.password || ''))) {
    for (const key of [address, 'all']) {
      failures.set(key, [...recentFailures(key), Date.now()])
    }
    return res.status(401).json({ detail: 'Incorrect access password' })
  }
  failures.delete(address)
  setSession(res)
  return res.status(200).json({
    authenticated: true,
    mode: 'operator',
    user: {
      id: 'web-portal',
      email: 'operator@local',
      name: 'Workspace Operator',
      role: 'operator',
      role_label: 'Workspace Operator',
    },
  })
}
