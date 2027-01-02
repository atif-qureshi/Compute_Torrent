import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase, readSession, setUserSession, upstreamAuthHeader } from '../../../lib/session'

export default async function profileHandler(req: NextApiRequest, res: NextApiResponse) {
  res.setHeader('Cache-Control', 'no-store')
  if (req.method !== 'PATCH' && req.method !== 'POST') {
    res.setHeader('Allow', 'PATCH, POST')
    return res.status(405).json({ detail: 'Method not allowed' })
  }

  const session = readSession(req)
  const auth = upstreamAuthHeader(session)
  if (!session.authenticated || !auth) {
    return res.status(401).json({ detail: 'Sign in required' })
  }
  if (session.mode === 'operator') {
    return res.status(403).json({ detail: 'Operator account profile is managed via environment configuration' })
  }

  try {
    if (req.method === 'PATCH') {
      const upstream = await fetch(`${orchestratorApiBase()}/auth/profile`, {
        method: 'PATCH',
        headers: {
          'Content-Type': 'application/json',
          Authorization: auth,
        },
        body: JSON.stringify(req.body || {}),
      })
      const data = await upstream.json().catch(() => ({}))
      if (!upstream.ok) {
        return res.status(upstream.status).json(data)
      }
      if (data.access_token && data.user) {
        setUserSession(res, data.access_token, data.user)
      }
      return res.status(200).json({
        user: data.user,
        node_api_token: data.node_api_token ?? null,
      })
    }

    const upstream = await fetch(`${orchestratorApiBase()}/auth/change-password`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: auth,
        'X-CT-Client-Address': req.socket.remoteAddress || '',
      },
      body: JSON.stringify(req.body || {}),
    })
    const { access_token, ...data } = await upstream.json().catch(() => ({} as any))
    // The old token stopped working with the old password.
    if (upstream.ok && access_token && data.user) {
      setUserSession(res, access_token, data.user)
    }
    return res.status(upstream.status).json(data)
  } catch {
    return res.status(502).json({ detail: 'Could not reach the ComputeTorrent coordinator' })
  }
}
