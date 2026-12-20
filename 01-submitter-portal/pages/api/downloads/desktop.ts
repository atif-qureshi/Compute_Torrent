import type { NextApiRequest, NextApiResponse } from 'next'
import { readSession } from '../../../lib/session'

const ALLOWED_ROLES = new Set(['worker', 'full_node', 'operator'])
const INSTALLER_URL = 'https://github.com/atif-qureshi/Compute_Torrent/releases/download/v1.0.0/ComputeTorrent-Provider-Installer.zip'

export default function downloadDesktop(req: NextApiRequest, res: NextApiResponse) {
  res.setHeader('Cache-Control', 'no-store')
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET')
    return res.status(405).json({ detail: 'Method not allowed' })
  }
  const session = readSession(req)
  if (!session.authenticated || !session.user) {
    return res.status(401).json({ detail: 'Sign in required before downloading the Desktop Application' })
  }
  if (!ALLOWED_ROLES.has(session.user.role)) {
    return res.status(403).json({ detail: 'Worker Node or Full Node role is required to download provider worker software' })
  }
  return res.redirect(302, INSTALLER_URL)
}
