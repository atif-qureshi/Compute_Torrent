import type { NextApiRequest, NextApiResponse } from 'next'
import { clearAdminSessionCookie, orchestratorApiBase, readAdminSession } from '../../../lib/session'

const ALLOWED_METHODS = new Set(['GET', 'POST', 'DELETE'])

export default async function adminProxy(req: NextApiRequest, res: NextApiResponse) {
  const session = readAdminSession(req)
  if (!session.authenticated || !session.jwt) {
    return res.status(401).json({ detail: 'Administrator authentication required' })
  }

  if (!req.method || !ALLOWED_METHODS.has(req.method)) {
    res.setHeader('Allow', Array.from(ALLOWED_METHODS).join(', '))
    return res.status(405).json({ detail: 'Method not allowed' })
  }

  const segments = Array.isArray(req.query.path) ? req.query.path : [req.query.path || '']
  const safePath = segments.map((s) => encodeURIComponent(String(s))).join('/')
  const target = new URL(`${orchestratorApiBase()}/admin/${safePath}`)
  for (const [key, value] of Object.entries(req.query)) {
    if (key === 'path') continue
    for (const item of Array.isArray(value) ? value : [value]) {
      if (typeof item === 'string') target.searchParams.append(key, item)
    }
  }

  try {
    const upstream = await fetch(target, {
      method: req.method,
      headers: {
        Authorization: `Bearer ${session.jwt}`,
        ...(req.method === 'POST' ? { 'Content-Type': 'application/json' } : {}),
      },
      ...(req.method === 'POST' ? { body: JSON.stringify(req.body ?? {}) } : {}),
    })
    const text = await upstream.text()
    if (upstream.status === 401) {
      clearAdminSessionCookie(res)
    }
    res.status(upstream.status)
    res.setHeader('Content-Type', upstream.headers.get('content-type') || 'application/json')
    return res.send(text)
  } catch (err: any) {
    return res.status(502).json({ detail: `Coordinator unreachable: ${err?.message || 'network error'}` })
  }
}
