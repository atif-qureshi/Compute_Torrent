import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase } from '../../../lib/session'

const SAFE_FILENAME = /^[A-Za-z0-9._-]{1,120}\.(png|jpg|jpeg|webp|gif)$/

export default async function serveAvatar(req: NextApiRequest, res: NextApiResponse) {
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET')
    return res.status(405).end()
  }
  const filename = typeof req.query.filename === 'string' ? req.query.filename : ''
  if (!SAFE_FILENAME.test(filename)) {
    return res.status(404).end()
  }
  try {
    const upstream = await fetch(`${orchestratorApiBase()}/avatars/${encodeURIComponent(filename)}`)
    if (!upstream.ok) {
      return res.status(upstream.status).end()
    }
    const ct = upstream.headers.get('content-type') || 'application/octet-stream'
    res.setHeader('Content-Type', ct)
    res.setHeader('Cache-Control', 'public, max-age=86400')
    res.setHeader('X-Content-Type-Options', 'nosniff')
    const buf = Buffer.from(await upstream.arrayBuffer())
    return res.status(200).send(buf)
  } catch {
    return res.status(502).end()
  }
}
