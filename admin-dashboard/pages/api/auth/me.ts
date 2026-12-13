import type { NextApiRequest, NextApiResponse } from 'next'
import { clearAdminSessionCookie, orchestratorApiBase, readAdminSession } from '../../../lib/session'

export default async function meHandler(req: NextApiRequest, res: NextApiResponse) {
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET')
    return res.status(405).json({ detail: 'Method not allowed' })
  }

  const session = readAdminSession(req)
  if (!session.authenticated || !session.jwt) {
    return res.status(401).json({ authenticated: false, detail: 'Administrator sign-in required' })
  }

  try {
    const upstream = await fetch(`${orchestratorApiBase()}/admin/me`, {
      headers: { Authorization: `Bearer ${session.jwt}` },
    })
    const payload = await upstream.json().catch(() => ({}))
    if (!upstream.ok) {
      if (upstream.status === 401 || upstream.status === 403) {
        clearAdminSessionCookie(res)
      }
      return res.status(upstream.status).json({ authenticated: false, detail: payload.detail || 'Session expired' })
    }
    return res.status(200).json({ authenticated: true, user: payload.user, exp: session.exp })
  } catch {
    return res.status(200).json({ authenticated: true, user: session.user, exp: session.exp, backend_unreachable: true })
  }
}
