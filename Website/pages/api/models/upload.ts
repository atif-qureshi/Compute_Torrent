import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase, readSession, upstreamAuthHeader } from '../../../lib/session'

export const config = { api: { bodyParser: false } }

export default async function uploadModel(req: NextApiRequest, res: NextApiResponse) {
  if (req.method !== 'POST') {
    res.setHeader('Allow', 'POST')
    return res.status(405).json({ detail: 'Method not allowed' })
  }
  const session = readSession(req)
  const auth = upstreamAuthHeader(session)
  if (!session.authenticated || !auth) {
    return res.status(401).json({ detail: 'Sign in required' })
  }
  if (session.user?.role === 'worker') {
    return res.status(403).json({ detail: 'Model Requester or Full Node role required to upload models' })
  }

  const chunks: Buffer[] = []
  let total = 0
  for await (const chunk of req) {
    const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk)
    total += buf.length
    if (total > 515 * 1024 * 1024) {
      return res.status(413).json({ detail: 'Upload exceeds 512 MB limit' })
    }
    chunks.push(buf)
  }

  try {
    const headers: Record<string, string> = { Authorization: auth }
    if (req.headers['content-type']) {
      headers['Content-Type'] = String(req.headers['content-type'])
    }
    const upstream = await fetch(`${orchestratorApiBase()}/models`, {
      method: 'POST',
      headers,
      body: Buffer.concat(chunks),
    })
    const contentType = upstream.headers.get('content-type')
    if (contentType) res.setHeader('Content-Type', contentType)
    return res.status(upstream.status).send(await upstream.text())
  } catch {
    return res.status(502).json({ detail: 'Could not reach the ComputeTorrent coordinator' })
  }
}
