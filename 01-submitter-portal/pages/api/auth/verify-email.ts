import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase } from '../../../lib/session'

export default async function verifyEmail(req: NextApiRequest, res: NextApiResponse) {
  res.setHeader('Cache-Control', 'no-store')
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST')
    return res.status(405).json({ detail: 'Method not allowed' })
  }
  try {
    const upstream = await fetch(`${orchestratorApiBase()}/auth/verify-email`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(req.body ?? {}),
    })
    const data = await upstream.json().catch(() => ({}))
    return res.status(upstream.status).json(data)
  } catch {
    return res.status(502).json({ detail: 'Could not reach the ComputeTorrent coordinator' })
  }
}
