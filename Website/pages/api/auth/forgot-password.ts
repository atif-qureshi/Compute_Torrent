import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase, requestPublicOrigin } from '../../../lib/session'

export default async function forgotPassword(req: NextApiRequest, res: NextApiResponse) {
  res.setHeader('Cache-Control', 'no-store')
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST')
    return res.status(405).json({ detail: 'Method not allowed' })
  }
  try {
    const origin = requestPublicOrigin(req)
    const upstream = await fetch(`${orchestratorApiBase()}/auth/forgot-password`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Public-Origin': origin,
      },
      body: JSON.stringify({ ...(req.body ?? {}), origin }),
    })
    const data = await upstream.json().catch(() => ({}))
    return res.status(upstream.status).json(data)
  } catch {
    return res.status(502).json({ detail: 'Could not reach the ComputeTorrent coordinator' })
  }
}
