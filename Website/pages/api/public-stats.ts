import type { NextApiRequest, NextApiResponse } from 'next'
import { orchestratorApiBase } from '../../lib/session'

export default async function publicStats(_req: NextApiRequest, res: NextApiResponse) {
  res.setHeader('Cache-Control', 'no-store')
  try {
    const upstream = await fetch(`${orchestratorApiBase()}/public/stats`, {
      signal: AbortSignal.timeout(2000),
    })
    if (upstream.ok) {
      return res.status(200).json(await upstream.json())
    }
  } catch {
    // Coordinator might be offline during static preview or cold start
  }
  return res.status(200).json({
    online_nodes: 0,
    total_nodes: 0,
    total_vram_gb: 0,
    total_ram_gb: 0,
    supported_pilot_models: 3,
    coordinator_reachable: false,
  })
}
