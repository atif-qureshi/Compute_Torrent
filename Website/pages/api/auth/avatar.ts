import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase, readSession, setUserSession, upstreamAuthHeader } from '../../../lib/session'

export const config = { api: { bodyParser: false } }

export default async function avatarHandler(req: NextApiRequest, res: NextApiResponse) {
  res.setHeader('Cache-Control', 'no-store')
  if (req.method !== 'POST' && req.method !== 'DELETE') {
    res.setHeader('Allow', 'POST, DELETE')
    return res.status(405).json({ detail: 'Method not allowed' })
  }
  const session = readSession(req)
  const auth = upstreamAuthHeader(session)
  if (!session.authenticated || !auth) {
    return res.status(401).json({ detail: 'Sign in required' })
  }
  if (session.mode === 'operator') {
    return res.status(403).json({ detail: 'Operator avatar cannot be changed here' })
  }

  try {
    if (req.method === 'DELETE') {
      const upstream = await fetch(`${orchestratorApiBase()}/auth/avatar`, {
        method: 'DELETE',
        headers: { Authorization: auth },
      })
      const data = await upstream.json().catch(() => ({}))
      if (!upstream.ok) return res.status(upstream.status).json(data)
      if (data.access_token && data.user) {
        setUserSession(res, data.access_token, data.user)
      }
      return res.status(200).json({ user: data.user, avatar_url: null })
    }

    const chunks: Buffer[] = []
    let total = 0
    for await (const chunk of req) {
      const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)
      total += buf.length
      if (total > 3.5 * 1024 * 1024) {
        return res.status(413).json({ detail: 'Avatar upload exceeds 3 MB limit' })
      }
      chunks.push(buf)
    }

    const headers: Record<string, string> = { Authorization: auth }
    if (req.headers['content-type']) {
      headers['Content-Type'] = String(req.headers['content-type'])
    }
    const upstream = await fetch(`${orchestratorApiBase()}/auth/avatar`, {
      method: 'POST',
      headers,
      body: Buffer.concat(chunks),
    })
    const data = await upstream.json().catch(() => ({}))
    if (!upstream.ok) return res.status(upstream.status).json(data)
    if (data.access_token && data.user) {
      setUserSession(res, data.access_token, data.user)
    }
    return res.status(200).json({
      user: data.user,
      avatar_url: data.avatar_url || data.user?.avatar_url || null,
    })
  } catch {
    return res.status(502).json({ detail: 'Could not reach the ComputeTorrent coordinator' })
  }
}
