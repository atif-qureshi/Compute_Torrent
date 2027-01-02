import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase, requestPublicOrigin, setUserSession } from '../../../lib/session'

export default async function register(req: NextApiRequest, res: NextApiResponse) {
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST')
    return res.status(405).json({ detail: 'Method not allowed' })
  }
  try {
    const upstream = await fetch(`${orchestratorApiBase()}/auth/register`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Public-Origin': requestPublicOrigin(req),
        'X-CT-Client-Address': req.socket.remoteAddress || '',
      },
      body: JSON.stringify(req.body ?? {}),
    })
    const data = await upstream.json().catch(() => ({}))
    if (!upstream.ok) {
      return res.status(upstream.status).json(data)
    }
    setUserSession(res, data.access_token, data.user)
    return res.status(201).json({
      authenticated: true,
      user: data.user,
      node_api_token: data.node_api_token || null,
      verification_email_sent: Boolean(data.verification_email_sent),
      smtp_configured: Boolean(data.smtp_configured),
    })
  } catch {
    return res.status(502).json({ detail: 'Could not reach the ComputeTorrent coordinator' })
  }
}
