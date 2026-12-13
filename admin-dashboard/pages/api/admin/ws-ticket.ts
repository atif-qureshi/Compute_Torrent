import type { NextApiRequest, NextApiResponse } from 'next'
import { clearAdminSessionCookie, orchestratorApiBase, readAdminSession } from '../../../lib/session'

export default async function wsTicketHandler(req: NextApiRequest, res: NextApiResponse) {
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET')
    return res.status(405).json({ detail: 'Method not allowed' })
  }

  const session = readAdminSession(req)
  if (!session.authenticated || !session.jwt) {
    return res.status(401).json({ detail: 'Administrator authentication required' })
  }

  try {
    const upstream = await fetch(`${orchestratorApiBase()}/admin/ws-ticket`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${session.jwt}` },
    })
    const payload = await upstream.json().catch(() => ({}))
    if (!upstream.ok) {
      if (upstream.status === 401 || upstream.status === 403) {
        clearAdminSessionCookie(res)
      }
      return res.status(upstream.status).json({ detail: payload.detail || 'Failed to obtain WebSocket ticket' })
    }

    const explicitWs = (
      process.env.COMPUTETORRENT_PUBLIC_WS_URL ||
      process.env.COMPUTETORRENT_ORCHESTRATOR_WS_URL ||
      ''
    ).trim()

    return res.status(200).json({
      ticket: payload.ticket,
      expires_at: payload.expires_at,
      ws_url: explicitWs || null,
      ws_port: process.env.COMPUTETORRENT_ORCHESTRATOR_PUBLIC_PORT || '8001',
    })
  } catch (err: any) {
    return res.status(502).json({ detail: `Coordinator unreachable: ${err?.message || 'network error'}` })
  }
}
