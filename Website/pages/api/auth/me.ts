import type { NextApiRequest, NextApiResponse } from 'next'
import { clearSession, orchestratorApiBase, readSession, upstreamAuthHeader } from '../../../lib/session'

export default async function me(req: NextApiRequest, res: NextApiResponse) {
  res.setHeader('Cache-Control', 'no-store')
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET')
    return res.status(405).json({ detail: 'Method not allowed' })
  }
  const session = readSession(req)
  const auth = upstreamAuthHeader(session)
  if (!session.authenticated || !auth) {
    return res.status(401).json({ authenticated: false, detail: 'Not authenticated' })
  }
  if (session.mode === 'operator') {
    return res.status(200).json({
      authenticated: true,
      mode: 'operator',
      user: session.user,
      node_api_token: process.env.COMPUTETORRENT_SEEDER_ENROLLMENT_TOKEN || null,
    })
  }
  try {
    const upstream = await fetch(`${orchestratorApiBase()}/auth/me`, {
      headers: { Authorization: auth },
    })
    if (upstream.status === 401) {
      clearSession(res)
      return res.status(401).json({ authenticated: false, detail: 'Session expired' })
    }
    const data = await upstream.json().catch(() => ({}))
    if (!upstream.ok) {
      return res.status(upstream.status).json(data)
    }
    return res.status(200).json({
      authenticated: true,
      mode: 'user',
      user: data.user,
      node_api_token: data.node_api_token || null,
      smtp_configured: Boolean(data.smtp_configured),
    })
  } catch {
    return res.status(502).json({ detail: 'Could not reach the ComputeTorrent coordinator' })
  }
}
