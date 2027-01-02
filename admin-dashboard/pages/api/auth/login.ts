import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase, setAdminSessionCookie } from '../../../lib/session'

export default async function loginHandler(req: NextApiRequest, res: NextApiResponse) {
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST')
    return res.status(405).json({ detail: 'Method not allowed' })
  }

  const email = String(req.body?.email || '').trim().toLowerCase()
  const password = String(req.body?.password || '')
  if (!email || !password) {
    return res.status(422).json({ detail: 'Administrator email and password are required' })
  }

  try {
    const upstream = await fetch(`${orchestratorApiBase()}/admin/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CT-Client-Address': req.socket.remoteAddress || '' },
      body: JSON.stringify({ email, password }),
    })
    const payload = await upstream.json().catch(() => ({}))
    if (!upstream.ok) {
      return res.status(upstream.status).json({ detail: payload.detail || 'Authentication failed' })
    }
    if (!payload.access_token || payload.user?.role !== 'admin') {
      return res.status(502).json({ detail: 'Invalid administrator login response from backend' })
    }
    setAdminSessionCookie(res, payload.user, payload.access_token, payload.expires_at)
    return res.status(200).json({
      authenticated: true,
      user: payload.user,
      expires_at: payload.expires_at,
    })
  } catch (err: any) {
    return res.status(502).json({ detail: `Coordinator unreachable: ${err?.message || 'network error'}` })
  }
}
