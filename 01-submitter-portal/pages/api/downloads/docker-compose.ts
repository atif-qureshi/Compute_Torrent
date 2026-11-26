import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase, readSession, upstreamAuthHeader } from '../../../lib/session'

const ALLOWED_ROLES = new Set(['worker', 'full_node', 'operator'])

export default async function downloadDockerCompose(req: NextApiRequest, res: NextApiResponse) {
  res.setHeader('Cache-Control', 'no-store')
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET')
    return res.status(405).json({ detail: 'Method not allowed' })
  }
  const session = readSession(req)
  const auth = upstreamAuthHeader(session)
  if (!session.authenticated || !session.user || !auth) {
    return res.status(401).json({ detail: 'Sign in required before downloading Docker Worker configuration' })
  }
  if (!ALLOWED_ROLES.has(session.user.role)) {
    return res.status(403).json({
      detail: 'Worker Node or Full Node role is required to download worker Docker configurations',
    })
  }

  let nodeToken = process.env.COMPUTETORRENT_SEEDER_ENROLLMENT_TOKEN || 'replace-with-node-token'
  if (session.mode === 'user') {
    try {
      const meRes = await fetch(`${orchestratorApiBase()}/auth/me`, {
        headers: { Authorization: auth },
        signal: AbortSignal.timeout(3000),
      })
      if (meRes.ok) {
        const me = await meRes.json()
        if (me.node_api_token) nodeToken = me.node_api_token
      }
    } catch {
      return res.status(502).json({ detail: 'Could not retrieve your personal node API token from the coordinator' })
    }
  }

  const reqHost = (req.headers.host || '127.0.0.1:3000').split(':')[0]?.trim() || '127.0.0.1'
  const lanHost = (process.env.COMPUTETORRENT_PROVIDER_LAN_HOST || '').trim() || reqHost
  const wsUrl = `ws://${lanHost}:8001/ws/seeder`
  const safeEmail = session.user.email.replace(/["\r\n]/g, '')

  const yaml = `# ComputeTorrent Docker Worker Configuration
# Account: ${safeEmail} (${session.user.role})
# Pre-configured with your personal Node API Token. Keep this file private.

services:
  computetorrent-worker:
    image: ghcr.io/computetorrent/provider-worker:latest
    container_name: computetorrent-worker-${session.user.id.slice(-8)}
    restart: unless-stopped
    environment:
      COMPUTETORRENT_COORDINATOR_URL: "${wsUrl}"
      COMPUTETORRENT_NODE_API_TOKEN: "${nodeToken}"
      COMPUTETORRENT_ACCOUNT_ID: "${session.user.id}"
      COMPUTETORRENT_SHARE_LAYERS: "true"
      COMPUTETORRENT_MAX_RAM_GB: "8"
      COMPUTETORRENT_MAX_CPU_CORES: "4"
      PETALS_CACHE: "/cache/petals"
      HF_HOME: "/cache/huggingface"
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - computetorrent_worker_cache:/cache
    ports:
      - "31330:31330"

volumes:
  computetorrent_worker_cache:
    driver: local
`

  if (req.query.format === 'json') {
    return res.status(200).json({
      coordinator_url: wsUrl,
      node_api_token: nodeToken,
      docker_compose: yaml,
      docker_run: `docker run -d --name computetorrent-worker --restart unless-stopped -e COMPUTETORRENT_COORDINATOR_URL="${wsUrl}" -e COMPUTETORRENT_NODE_API_TOKEN="${nodeToken}" -e COMPUTETORRENT_SHARE_LAYERS="true" -v /var/run/docker.sock:/var/run/docker.sock -v computetorrent_worker_cache:/cache -p 31330:31330 ghcr.io/computetorrent/provider-worker:latest`,
    })
  }

  res.setHeader('Content-Type', 'application/x-yaml; charset=utf-8')
  res.setHeader('Content-Disposition', 'attachment; filename="docker-compose.yml"')
  return res.status(200).send(yaml)
}
