import { Readable } from 'node:stream'
import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase, readSession, upstreamAuthHeader } from '../../../lib/session'

export const config = { api: { bodyParser: false } }

const MAX_BYTES = 513 * 1024 * 1024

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

  // The coordinator needs the size before the body, and the body is passed on as it
  // arrives: a 512 MB model must not be collected in memory here.
  const size = Number(req.headers['content-length'])
  if (!Number.isInteger(size) || size <= 0) {
    return res.status(411).json({ detail: 'The upload must state its size' })
  }
  if (size > MAX_BYTES) {
    return res.status(413).json({ detail: 'Upload exceeds 512 MB limit' })
  }

  const aborted = new AbortController()
  req.on('aborted', () => aborted.abort())
  try {
    const upstream = await fetch(`${orchestratorApiBase()}/models`, {
      method: 'POST',
      headers: {
        Authorization: auth,
        'Content-Length': String(size),
        ...(req.headers['content-type'] ? { 'Content-Type': String(req.headers['content-type']) } : {}),
      },
      body: Readable.toWeb(req) as any,
      duplex: 'half',
      signal: aborted.signal,
    } as RequestInit)
    const contentType = upstream.headers.get('content-type')
    if (contentType) res.setHeader('Content-Type', contentType)
    return res.status(upstream.status).send(await upstream.text())
  } catch {
    return res.status(502).json({ detail: 'Could not reach the ComputeTorrent coordinator' })
  }
}
