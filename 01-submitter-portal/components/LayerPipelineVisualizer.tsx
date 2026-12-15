import React from 'react'
import StatusBadge from './StatusBadge'

interface Stage {
  node_id: string
  start: number
  end: number
  device?: string
  capacity_layers?: number
  allocation_basis?: string
  allocation_weight?: number
  transport?: string
  sharded?: boolean
  expected_shards?: string[]
  expected_bytes?: number
}

function formatBytes(bytes?: number | null): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes < 0) return '—'
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GB`
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${bytes} B`
}

interface LayerPipelineVisualizerProps {
  totalLayers?: number
  plan?: Stage[]
  stageStatus?: Record<string, any>
  jobStatus?: string
}

const PEER_COLORS = [
  { bar: '#3b82f6', bg: 'rgba(59, 130, 246, 0.1)', border: 'rgba(59, 130, 246, 0.3)', text: '#93c5fd' },
  { bar: '#8b5cf6', bg: 'rgba(139, 92, 246, 0.1)', border: 'rgba(139, 92, 246, 0.3)', text: '#c4b5fd' },
  { bar: '#10b981', bg: 'rgba(16, 185, 129, 0.1)', border: 'rgba(16, 185, 129, 0.3)', text: '#6ee7b7' },
  { bar: '#f59e0b', bg: 'rgba(245, 158, 11, 0.1)', border: 'rgba(245, 158, 11, 0.3)', text: '#fcd34d' },
]

export default function LayerPipelineVisualizer({
  totalLayers = 22,
  plan = [],
  stageStatus = {},
  jobStatus,
}: LayerPipelineVisualizerProps) {
  if (!plan || plan.length === 0) {
    return (
      <div
        style={{
          padding: '24px',
          backgroundColor: '#090d16',
          border: '1px dashed rgba(255, 255, 255, 0.1)',
          borderRadius: '8px',
          textAlign: 'center',
          color: '#64748b',
          fontSize: '13px',
        }}
      >
        Waiting for layer allocation plan from coordinator…
      </div>
    )
  }

  const computedTotal = totalLayers || plan.reduce((acc, s) => Math.max(acc, s.end), 0) || 22

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
      {/* Horizontal Contiguous Pipeline Bar */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px', color: '#64748b' }}>
          <span>Layer 0 (Input Embedding)</span>
          <span>Layer {computedTotal - 1} (LM Head)</span>
        </div>

        <div
          style={{
            display: 'flex',
            height: '24px',
            borderRadius: '6px',
            overflow: 'hidden',
            backgroundColor: '#090d16',
            border: '1px solid rgba(255, 255, 255, 0.1)',
            position: 'relative',
          }}
        >
          {plan.map((stage, idx) => {
            const count = stage.end - stage.start
            const pct = Math.max(5, (count / computedTotal) * 100)
            const color = PEER_COLORS[idx % PEER_COLORS.length]
            const status = stageStatus[stage.node_id]?.status || (jobStatus === 'completed' ? 'serving' : 'assigned')
            const isFailed = status === 'failed' || (jobStatus === 'failed' && idx === 0)

            return (
              <div
                key={stage.node_id || idx}
                style={{
                  width: `${pct}%`,
                  height: '100%',
                  backgroundColor: isFailed ? '#f43f5e' : color.bar,
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  color: '#ffffff',
                  fontSize: '11px',
                  fontWeight: 600,
                  borderRight: idx < plan.length - 1 ? '2px solid #090d16' : 'none',
                  transition: 'width 0.3s ease',
                  overflow: 'hidden',
                  whiteSpace: 'nowrap',
                  padding: '0 4px',
                }}
                title={`Peer ${idx + 1}: Layers ${stage.start}–${stage.end - 1} (${count} layers)`}
              >
                L{stage.start}–{stage.end - 1}
              </div>
            )
          })}
        </div>
      </div>

      {/* Peer Cards Grid */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: `repeat(auto-fit, minmax(240px, 1fr))`,
          gap: '12px',
        }}
      >
        {plan.map((stage, idx) => {
          const color = PEER_COLORS[idx % PEER_COLORS.length]
          const statusInfo: any = stageStatus[stage.node_id] || {}
          const currentStageStatus = statusInfo.status || (jobStatus === 'completed' ? 'serving' : jobStatus || 'pending')
          const transport = statusInfo.transport || stage.transport || 'Direct LAN'
          const count = stage.end - stage.start
          const prog = statusInfo.progress || {}
          const isSharded = Boolean(prog.sharded ?? stage.sharded)
          const shardList: string[] = Array.isArray(prog.expected_shards)
            ? prog.expected_shards
            : Array.isArray(stage.expected_shards)
              ? stage.expected_shards
              : []
          const totalBytes = prog.total_bytes ?? stage.expected_bytes ?? null
          const dlBytes = prog.downloaded_bytes ?? null
          const cachedBytes = prog.cached_bytes ?? 0
          const fromCache = Boolean(prog.from_cache)
          const pct = typeof prog.percent === 'number'
            ? Math.max(0, Math.min(100, prog.percent))
            : currentStageStatus === 'serving' || jobStatus === 'completed'
              ? 100
              : null

          return (
            <div
              key={stage.node_id || idx}
              style={{
                backgroundColor: color.bg,
                border: `1px solid ${color.border}`,
                borderRadius: '8px',
                padding: '12px 14px',
                display: 'flex',
                flexDirection: 'column',
                gap: '8px',
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <span style={{ fontSize: '11px', fontWeight: 700, color: color.text, textTransform: 'uppercase', letterSpacing: '0.04em' }}>
                  PEER {idx + 1} · {stage.device?.toUpperCase() || 'CPU'}
                </span>
                <StatusBadge status={currentStageStatus} size="sm" />
              </div>

              <div>
                <div style={{ fontSize: '18px', fontWeight: 700, color: '#f8fafc' }}>
                  Layers {stage.start}–{stage.end - 1}
                </div>
                <div style={{ fontSize: '12px', color: '#94a3b8', fontFamily: 'var(--font-mono)' }}>
                  {stage.node_id.length > 16 ? stage.node_id.slice(-12) : stage.node_id}
                </div>
              </div>

              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '11px', color: '#cbd5e1', paddingTop: '6px', borderTop: '1px solid rgba(255, 255, 255, 0.08)' }}>
                <span>{count} Layers Assigned</span>
                <span style={{ color: '#94a3b8' }}>
                  {transport === 'wss' ? '🌐 WSS Relay' : '🏠 Direct LAN'}
                </span>
              </div>

              {(totalBytes != null || dlBytes != null || shardList.length > 0) && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', fontSize: '11px' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', color: '#cbd5e1' }}>
                    <span>
                      {dlBytes != null ? formatBytes(dlBytes) : '0 B'}
                      {totalBytes != null ? ` / ${formatBytes(totalBytes)}` : ''}
                      {pct != null ? ` (${pct}%)` : ''}
                    </span>
                    <span style={{ color: fromCache ? '#6ee7b7' : '#94a3b8' }}>
                      {fromCache
                        ? 'Cached'
                        : cachedBytes > 0
                          ? `Cached ${formatBytes(cachedBytes)}`
                          : isSharded && shardList.length > 0
                            ? `${shardList.length} shard${shardList.length === 1 ? '' : 's'}`
                            : shardList.length === 1
                              ? 'Unsharded'
                              : ''}
                    </span>
                  </div>
                  {pct != null && (
                    <div
                      style={{
                        height: '5px',
                        width: '100%',
                        borderRadius: '999px',
                        backgroundColor: 'rgba(255, 255, 255, 0.08)',
                        overflow: 'hidden',
                      }}
                    >
                      <div
                        style={{
                          height: '100%',
                          width: `${pct}%`,
                          backgroundColor: fromCache || pct === 100 ? '#10b981' : color.bar,
                          transition: 'width 0.3s ease',
                        }}
                      />
                    </div>
                  )}
                </div>
              )}

              {stage.capacity_layers != null && (
                <div style={{ fontSize: '11px', color: '#64748b' }}>
                  Headroom: {stage.capacity_layers} max layers
                  {stage.allocation_basis === 'native_inference_rps' && stage.allocation_weight ? ` (${stage.allocation_weight} blk/s)` : ''}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
