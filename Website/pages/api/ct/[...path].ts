import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase, readSession, upstreamAuthHeader } from '../../../lib/session'

const allowedMethods = new Set(['GET', 'POST', 'PATCH', 'DELETE'])
export const config = { api: { bodyParser: { sizeLimit: '12mb' } } }

export default async function orchestratorProxy(req: NextApiRequest, res: NextApiResponse) {
  const session = readSession(req)
  if (!session.authenticated) {
    return res.status(401).json({ detail: 'Sign in to ComputeTorrent first' })
  }
  if (!req.method || !allowedMethods.has(req.method)) {
    res.setHeader('Allow', Array.from(allowedMethods).join(', '))
    return res.status(405).json({ detail: 'Method not allowed' })
  }

  const authHeader = upstreamAuthHeader(session)
  const apiBase = orchestratorApiBase()
  if (!authHeader) {
    return res.status(503).json({ detail: 'Portal API credentials are not configured' })
  }

  const segments = Array.isArray(req.query.path) ? req.query.path : [req.query.path || '']
  const target = new URL(`${apiBase}/${segments.map(encodeURIComponent).join('/')}`)
  for (const [key, value] of Object.entries(req.query)) {
    if (key === 'path') continue
    for (const item of Array.isArray(value) ? value : [value]) {
      if (typeof item === 'string') target.searchParams.append(key, item)
    }
  }

  const hasBody = req.method === 'POST' || req.method === 'PATCH'
  try {
    const upstream = await fetch(target, {
      method: req.method,
      headers: {
        Authorization: authHeader,
        ...(hasBody ? { 'Content-Type': 'application/json' } : {}),
      },
      ...(hasBody ? { body: JSON.stringify(req.body ?? {}) } : {}),
    })
    const contentType = upstream.headers.get('content-type')
    if (contentType) res.setHeader('Content-Type', contentType)
    res.status(upstream.status).send(await upstream.text())
  } catch {
    res.status(502).json({ detail: 'Could not reach the ComputeTorrent coordinator' })
  }
}
