import fs from 'node:fs'
import path from 'node:path'
import type { NextApiRequest, NextApiResponse } from 'next'
import { readSession } from '../../../lib/session'

const ALLOWED_ROLES = new Set(['worker', 'full_node', 'operator'])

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
    return res.status(403).json({
      detail: 'Worker Node or Full Node role is required to download provider worker software',
    })
  }

  const candidates = [
    path.join(process.cwd(), 'ComputeTorrent-Provider-Installer.zip'),
    path.resolve(process.cwd(), '..', 'ComputeTorrent-Provider-Installer.zip'),
    '/app/ComputeTorrent-Provider-Installer.zip',
    path.join(process.cwd(), 'ComputeTorrent-Provider-Node.zip'),
    path.resolve(process.cwd(), '..', 'ComputeTorrent-Provider-Node.zip'),
  ]

  const found = candidates.find((p) => {
    try {
      return fs.existsSync(p) && fs.statSync(p).isFile()
    } catch {
      return false
    }
  })

  if (!found) {
    return res.status(404).json({
      detail: 'Desktop installer package not found on server. Ensure ComputeTorrent-Provider-Installer.zip is present.',
    })
  }

  const filename = path.basename(found)
  const stat = fs.statSync(found)
  res.setHeader('Content-Type', 'application/zip')
  res.setHeader('Content-Length', String(stat.size))
  res.setHeader('Content-Disposition', `attachment; filename="${filename}"`)
  fs.createReadStream(found).pipe(res)
}
