import { Readable } from 'node:stream'
import { pipeline } from 'node:stream/promises'
import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase, readSession } from '../../../lib/session'

const ALLOWED_ROLES = new Set(['worker', 'full_node', 'operator'])

/** Sends the release that installed apps update to, so new and old providers run the same build. */
export default async function downloadDesktop(req: NextApiRequest, res: NextApiResponse) {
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
  const aborted = new AbortController()
  res.on('close', () => aborted.abort())
  try {
    const answer = await fetch(`${orchestratorApiBase()}/provider-update/manifest`, { signal: aborted.signal })
    const manifest = answer.ok ? await answer.json() : null
    // The coordinator checked the file against the manifest. Apps check the signature itself.
    if (!manifest?.signed_release?.signature) {
      return res.status(503).json({ detail: 'No signed provider release is published yet. Ask the operator for the installer.' })
    }
    const upstream = await fetch(`${orchestratorApiBase()}/provider-update/download`, { signal: aborted.signal })
    if (!upstream.ok || !upstream.body || upstream.headers.get('x-update-sha256') !== manifest.sha256) {
      return res.status(503).json({ detail: 'The provider release is being replaced. Try again in a minute.' })
    }
    res.setHeader('Content-Type', 'application/octet-stream')
    res.setHeader('Content-Length', String(manifest.size))
    res.setHeader('Content-Disposition', 'attachment; filename="ComputeTorrent_Seeder.exe"')
    res.setHeader('X-Update-Version', String(manifest.version).replace(/[^\w.-]/g, ''))
    res.setHeader('X-Update-SHA256', manifest.sha256)
    await pipeline(Readable.fromWeb(upstream.body as any), res)
  } catch {
    if (!res.headersSent) return res.status(502).json({ detail: 'Could not reach the ComputeTorrent coordinator' })
    res.destroy()
  }
}
