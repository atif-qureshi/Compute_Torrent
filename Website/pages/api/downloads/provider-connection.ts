import type { NextApiRequest, NextApiResponse } from 'next'
import { readSession } from '../../../lib/session'

// The address that the desktop provider app connects to.
export default function providerConnection(req: NextApiRequest, res: NextApiResponse) {
  res.setHeader('Cache-Control', 'no-store')
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET')
    return res.status(405).json({ detail: 'Method not allowed' })
  }
  if (!readSession(req).authenticated) {
    return res.status(401).json({ detail: 'Sign in to see the coordinator address' })
  }
  const configured = (process.env.COMPUTETORRENT_COORDINATOR_WS_URL || '').trim()
  const lanHost = (process.env.COMPUTETORRENT_PROVIDER_LAN_HOST || '').trim()
  const reqHost = (req.headers.host || '127.0.0.1').split(':')[0]
  return res.status(200).json({ coordinator_url: configured || `ws://${lanHost || reqHost}:8001/ws/seeder` })
}
