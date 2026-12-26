import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase, readSession, requestPublicOrigin, upstreamAuthHeader } from '../../../lib/session'

export default async function sendVerification(req: NextApiRequest, res: NextApiResponse) {
  res.setHeader('Cache-Control', 'no-store')
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST')
    return res.status(405).json({ detail: 'Method not allowed' })
  }
  const session = readSession(req)
  const auth = upstreamAuthHeader(session)
  if (!session.authenticated || !auth) {
    return res.status(401).json({ detail: 'Sign in required' })
  }
  try {
    const origin = requestPublicOrigin(req)
    const upstream = await fetch(`${orchestratorApiBase()}/auth/send-verification`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: auth,
        'X-Public-Origin': origin,
      },
      body: JSON.stringify({ origin }),
    })
    const data = await upstream.json().catch(() => ({}))
    return res.status(upstream.status).json(data)
  } catch {
    return res.status(502).json({ detail: 'Could not reach the ComputeTorrent coordinator' })
  }
}
