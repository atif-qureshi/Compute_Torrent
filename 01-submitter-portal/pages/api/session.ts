import type { NextApiRequest, NextApiResponse } from 'next'
import { clearSession, passwordMatches, readSession, setSession } from '../../lib/session'

export default function session(req: NextApiRequest, res: NextApiResponse) {
  if (req.method === 'GET') {
    const info = readSession(req)
    return res.status(200).json({
      authenticated: info.authenticated,
      mode: info.mode,
      user: info.user,
    })
  }
  if (req.method === 'DELETE') {
    clearSession(res)
    return res.status(200).json({ authenticated: false, mode: 'none', user: null })
  }
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'GET, POST, DELETE')
    return res.status(405).json({ detail: 'Method not allowed' })
  }
  if (!process.env.COMPUTETORRENT_SESSION_SECRET || !process.env.COMPUTETORRENT_PORTAL_PASSWORD) {
    return res.status(503).json({ detail: 'Portal operator login is not configured' })
  }
  if (!passwordMatches(String(req.body?.password || ''))) {
    return res.status(401).json({ detail: 'Incorrect access password' })
  }
  setSession(res)
  return res.status(200).json({
    authenticated: true,
    mode: 'operator',
    user: {
      id: 'web-portal',
      email: 'operator@local',
      name: 'Workspace Operator',
      role: 'operator',
      role_label: 'Workspace Operator',
    },
  })
}
