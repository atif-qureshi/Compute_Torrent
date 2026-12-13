import type { NextApiRequest, NextApiResponse } from 'next'
import { clearAdminSessionCookie, orchestratorApiBase, readAdminSession } from '../../../lib/session'

export default async function logoutHandler(req: NextApiRequest, res: NextApiResponse) {
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST')
    return res.status(405).json({ detail: 'Method not allowed' })
  }

  const session = readAdminSession(req)
  if (session.authenticated && session.jwt) {
    try {
      await fetch(`${orchestratorApiBase()}/admin/logout`, {
        method: 'POST',
        headers: { Authorization: `Bearer ${session.jwt}` },
      })
    } catch {
      // Clear local cookie even if backend is temporarily unreachable
    }
  }
  clearAdminSessionCookie(res)
  return res.status(200).json({ authenticated: false, user: null })
}
