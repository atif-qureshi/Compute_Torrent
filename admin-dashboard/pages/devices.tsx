import React, { useEffect, useMemo, useState } from 'react'
import AdminLayout from '../components/AdminLayout'
import Icon from '../components/Icon'
import Modal from '../components/Modal'
import StatusBadge from '../components/StatusBadge'
import { ConfirmDialog, CopyButton, Empty, ErrorNotice, Skeleton } from '../components/UI'
import { useAdmin } from '../lib/adminContext'
import { apiRequest, formatBps, formatDate, formatNumber, formatTimeOnly, formatUptime } from '../lib/api'

type FilterMode = 'online' | 'all' | 'working' | 'paused' | 'offline'

function cardTone(node: any): { status: string; label: string; stateClass: string } {
  if (!node.connected || node.state === 'offline' || node.state === 'revoked') {
    return {
      status: node.state === 'revoked' ? 'revoked' : 'offline',
      label: node.state === 'revoked' ? 'Revoked' : 'Offline',
      stateClass: 'state-err',
    }
  }
  if (node.state === 'paused') {
    return { status: 'paused', label: 'Paused', stateClass: 'state-warn' }
  }
  if (node.state === 'busy' || node.state === 'working') {
    return { status: 'online', label: 'Working · Active', stateClass: 'state-ok' }
  }
  return { status: 'online', label: 'Connected & Running', stateClass: 'state-ok' }
}

function barTone(pct: number): 'ok' | 'warn' | 'err' {
  if (pct >= 85) return 'err'
  if (pct >= 68) return 'warn'
  return 'ok'
}

export default function DevicesPage() {
  const { nodes, logs, wsState, error, loading, lastSyncedAt, refreshAll, patchNodeLocal } = useAdmin()
  const [filter, setFilter] = useState<FilterMode>('online')
  const [query, setQuery] = useState('')
  const [selected, setSelected] = useState<any>(null)
  const [logsNode, setLogsNode] = useState<any>(null)
  const [actionResult, setActionResult] = useState<{ tone: 'neutral' | 'danger'; title: string; detail: string } | null>(null)
  const [confirmAction, setConfirmAction] = useState<{ type: 'disconnect' | 'pause' | 'resume'; node: any } | null>(null)
  const [busyNode, setBusyNode] = useState<string>('')
  const [copiedNote, setCopiedNote] = useState<string>('')
  const [nowMs, setNowMs] = useState<number>(() => Date.now())

  useEffect(() => {
    const id = setInterval(() => setNowMs(Date.now()), 1000)
    return () => clearInterval(id)
  }, [])

  // Keep open Inspect / Logs modals synced live with incoming WebSocket node updates
  const liveSelected = useMemo(
    () => (selected ? nodes.find((n) => n.node_id === selected.node_id) || selected : null),
    [selected, nodes]
  )
  const liveLogsNode = useMemo(
    () => (logsNode ? nodes.find((n) => n.node_id === logsNode.node_id) || logsNode : null),
    [logsNode, nodes]
  )

  const copyQuick = (value: string, label: string) => {
    if (!value || typeof navigator === 'undefined') return
    navigator.clipboard
      ?.writeText(value)
      .then(() => {
        setCopiedNote(`${label} copied: ${value}`)
        setTimeout(() => setCopiedNote(''), 2000)
      })
      .catch(() => {})
  }

  const logsByNode = useMemo(() => {
    const map: Record<string, string[]> = {}
    for (const ev of logs) {
      if (!ev.node_id) continue
      const line = `[${formatTimeOnly(ev.timestamp)}] ${ev.level} ${ev.category}: ${ev.message}`
      if (!map[ev.node_id]) map[ev.node_id] = []
      map[ev.node_id].push(line)
    }
    return map
  }, [logs])

  const counts = useMemo(() => {
    const total = nodes.length
    const onlineNodes = nodes.filter((n) => n.connected)
    const online = onlineNodes.length
    const working = onlineNodes.filter((n) => n.state === 'busy' || n.state === 'working').length
    const paused = onlineNodes.filter((n) => n.state === 'paused').length
    const idle = Math.max(0, online - working - paused)
    const offline = Math.max(0, total - online)
    const petalsReady = onlineNodes.filter((n) => n.hardware?.petals_image_ready).length
    const dockerReady = onlineNodes.filter((n) => n.hardware?.docker_ok).length
    const totalRamGb = onlineNodes.reduce((s, n) => s + (Number(n.hardware?.ram_total_gb) || 0), 0)
    const freeRamGb = onlineNodes.reduce((s, n) => s + (Number(n.hardware?.free_ram_gb) || 0), 0)
    const usedRamGb = Math.max(0, totalRamGb - freeRamGb)
    const totalVcpus = onlineNodes.reduce((s, n) => s + (Number(n.hardware?.cpu_cores) || 0), 0)
    const totalDlBps = onlineNodes.reduce((s, n) => s + (Number(n.download_bps) || 0), 0)
    const totalUlBps = onlineNodes.reduce((s, n) => s + (Number(n.upload_bps) || 0), 0)
    return {
      total,
      online,
      working,
      paused,
      idle,
      offline,
      petalsReady,
      dockerReady,
      totalRamGb,
      freeRamGb,
      usedRamGb,
      totalVcpus,
      totalDlBps,
      totalUlBps,
    }
  }, [nodes])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    const list = nodes.filter((n) => {
      if (filter === 'online' && !n.connected) return false
      if (filter === 'working' && !(n.connected && (n.state === 'busy' || n.state === 'working'))) return false
      if (filter === 'paused' && !(n.connected && n.state === 'paused')) return false
      if (filter === 'offline' && n.connected) return false
      if (!q) return true
      const hay = [
        n.device_name,
        n.node_id,
        n.ip_address,
        n.geo?.label,
        n.hardware?.cpu_model,
        n.hardware?.gpu_model,
      ]
        .filter(Boolean)
        .join(' ')
        .toLowerCase()
      return hay.includes(q)
    })

    const rank = (n: any) =>
      n.connected ? (n.state === 'busy' || n.state === 'working' ? 0 : n.state === 'paused' ? 2 : 1) : 3
    return list.slice().sort((a, b) => {
      const diff = rank(a) - rank(b)
      if (diff !== 0) return diff
      return String(a.device_name || a.node_id || '').localeCompare(String(b.device_name || b.node_id || ''))
    })
  }, [nodes, filter, query])

  async function executeControl(type: 'ping' | 'pause' | 'resume' | 'disconnect', node: any) {
    setBusyNode(`${node.node_id}:${type}`)
    // Optimistic instant UI feedback before round-trip completes
    if (type === 'pause') patchNodeLocal(node.node_id, { state: 'paused', admin_paused: true })
    else if (type === 'resume') patchNodeLocal(node.node_id, { state: 'idle', admin_paused: false })
    else if (type === 'disconnect') patchNodeLocal(node.node_id, { connected: false, state: 'offline' })
    try {
      const res = await apiRequest(`/api/admin/nodes/${encodeURIComponent(node.node_id)}/${type}`, {
        method: 'POST',
      })
      setActionResult({
        tone: 'neutral',
        title: `${type.toUpperCase()} executed on ${node.device_name || node.node_id}`,
        detail: typeof res === 'object' ? JSON.stringify(res) : String(res || 'OK'),
      })
      if (wsState !== 'connected') {
        await refreshAll()
      }
      if (selected?.node_id === node.node_id && type === 'disconnect') {
        setSelected(null)
      }
    } catch (err: any) {
      await refreshAll()
      setActionResult({
        tone: 'danger',
        title: `Action failed for ${node.device_name || node.node_id}`,
        detail: err?.message || 'Backend error',
      })
    } finally {
      setBusyNode('')
      setConfirmAction(null)
    }
  }

  return (
    <AdminLayout
      title="Device Management"
      subtitle="Live fleet overview of connected provider devices, hardware utilization, runtime readiness, logs, and scheduling controls."
      actions={
        <button className="button" onClick={() => void refreshAll()} disabled={loading}>
          <Icon name="refresh" size={14} />
          {loading ? 'Refreshing…' : 'Refresh Fleet'}
        </button>
      }
    >
      <ErrorNotice error={error} onRetry={() => void refreshAll()} />

      {copiedNote && (
        <div className="notice neutral" role="status">
          <Icon name="check" size={16} />
          <div>
            <strong>{copiedNote}</strong>
          </div>
        </div>
      )}

      {actionResult && (
        <div className={`notice ${actionResult.tone}`} role="status">
          <div>
            <strong>{actionResult.title}</strong>
            <p className="mono">{actionResult.detail}</p>
          </div>
          <button className="button small secondary" onClick={() => setActionResult(null)}>
            Dismiss
          </button>
        </div>
      )}

      <div className="metrics">
        <div className="metric">
          <div className="metric-label"><span>Online &amp; Running</span></div>
          <div className="metric-value">
            {counts.online} / {counts.total}
          </div>
          <small>
            {counts.working} working · {counts.idle} idle · {counts.paused} paused
          </small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Petals Runtime Ready</span></div>
          <div className="metric-value">
            {counts.petalsReady} / {counts.online}
          </div>
          <small>{counts.dockerReady} / {counts.online} Docker engine ready</small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Combined Online RAM</span></div>
          <div className="metric-value">{counts.totalRamGb.toFixed(1)} GB</div>
          <small>
            {counts.totalRamGb > 0
              ? `${counts.usedRamGb.toFixed(1)} GB used · ${counts.freeRamGb.toFixed(1)} GB free`
              : 'No online providers'}
          </small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Active Cluster Compute</span></div>
          <div className="metric-value">{counts.totalVcpus} vCPU</div>
          <small>
            ↓ {formatBps(counts.totalDlBps)} · ↑ {formatBps(counts.totalUlBps)}
          </small>
        </div>
      </div>

      <div className="fleet-toolbar">
        <div className="fleet-filter-pills" role="tablist" aria-label="Filter provider devices">
          <button
            type="button"
            className={`fleet-filter-pill ${filter === 'online' ? 'active' : ''}`}
            onClick={() => setFilter('online')}
          >
            Online ( {counts.online} )
          </button>
          <button
            type="button"
            className={`fleet-filter-pill ${filter === 'all' ? 'active' : ''}`}
            onClick={() => setFilter('all')}
          >
            All ( {counts.total} )
          </button>
          <button
            type="button"
            className={`fleet-filter-pill ${filter === 'working' ? 'active' : ''}`}
            onClick={() => setFilter('working')}
          >
            Working ( {counts.working} )
          </button>
          <button
            type="button"
            className={`fleet-filter-pill ${filter === 'paused' ? 'active' : ''}`}
            onClick={() => setFilter('paused')}
          >
            Paused ( {counts.paused} )
          </button>
          <button
            type="button"
            className={`fleet-filter-pill ${filter === 'offline' ? 'active' : ''}`}
            onClick={() => setFilter('offline')}
          >
            Offline ( {counts.offline} )
          </button>
        </div>

        <label className="search" style={{ maxWidth: 320 }}>
          <Icon name="search" size={15} />
          <input
            aria-label="Search devices"
            placeholder="Search name, node ID, IP, region…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>

        <div className="fleet-sync-bar" role="status" aria-live="polite" style={{ flex: '0 1 auto' }}>
          <span className="inline-actions" style={{ gap: 6 }}>
            <StatusBadge
              status={wsState === 'connected' ? 'connected' : wsState === 'reconnecting' ? 'reconnecting' : 'polling'}
              label={wsState === 'connected' ? 'Instant WS Live' : wsState === 'reconnecting' ? 'Reconnecting…' : 'Fast Poll (2s)'}
            />
          </span>
          <small>
            {lastSyncedAt
              ? `Synced ${Math.max(0, Math.round((nowMs - lastSyncedAt) / 1000))}s ago`
              : 'Connecting…'}
          </small>
        </div>
      </div>

      {!nodes.length && loading ? (
        <div className="panel">
          <Skeleton rows={5} />
        </div>
      ) : !filtered.length ? (
        <div className="panel">
          <Empty title="No matching devices" icon="nodes">
            {filter === 'online' && counts.total > 0
              ? `No providers are currently online. Switch to "All (${counts.total})" to view offline devices.`
              : 'Adjust your search or filter, or connect a compute provider node.'}
          </Empty>
        </div>
      ) : (
        <div className="fleet-cards-grid">
          {filtered.map((n) => {
            const hw = n.hardware || {}
            const tone = cardTone(n)
            const ramTotal = Number(hw.ram_total_gb) || 0
            const ramFree = hw.free_ram_gb != null ? Number(hw.free_ram_gb) : null
            const ramUsed = ramTotal > 0 && ramFree != null ? Math.max(0, ramTotal - ramFree) : 0
            const ramPct = ramTotal > 0 && ramFree != null ? Math.min(100, Math.round((ramUsed / ramTotal) * 100)) : 0
            const cpuPct = hw.cpu_load_pct != null ? Math.min(100, Math.max(0, Math.round(Number(hw.cpu_load_pct)))) : 0
            const nodeLogs = logsByNode[n.node_id] || []
            const logPreviewText =
              nodeLogs.length > 0
                ? nodeLogs.slice(-8).join('\n')
                : n.connected
                ? `Heartbeat OK · ${n.control_age_seconds != null ? `${n.control_age_seconds}s ago` : 'live'}\nNetwork: ${n.network_mode || 'WAN'}${n.latency_ms != null ? ` (${n.latency_ms}ms)` : ''}\nTasks completed: ${n.tasks_completed ?? 0}`
                : `Provider offline · Last heartbeat: ${formatDate(n.last_heartbeat)}`
            const rowBusy = busyNode.startsWith(`${n.node_id}:`)

            return (
              <article key={n.node_id} className={`fleet-card ${tone.stateClass}`}>
                <div className="fleet-card-head">
                  <div style={{ minWidth: 0 }}>
                    <h3 className="fleet-card-title">{n.device_name || 'Provider Node'}</h3>
                    <div className="fleet-card-sub">
                      {n.ip_address && (
                        <span
                          className="fleet-ip-chip"
                          title="Click to copy IP address"
                          onClick={() => copyQuick(n.ip_address, 'IP')}
                        >
                          {n.ip_address}
                        </span>
                      )}
                      {n.network_mode && <span className="mono">{n.network_mode}</span>}
                      {n.latency_ms != null && <span className="mono">{n.latency_ms}ms</span>}
                      {n.geo?.label && <span>{n.geo.label}</span>}
                    </div>
                  </div>
                  <StatusBadge status={tone.status} label={tone.label} />
                </div>

                <div className="fleet-meta-grid">
                  <div className="fleet-tile">
                    <div className="fleet-tile-key">Node Identity</div>
                    <div
                      className="fleet-tile-val"
                      style={{ cursor: 'pointer' }}
                      title={`Click to copy: ${n.node_id}`}
                      onClick={() => copyQuick(n.node_id, 'Node ID')}
                    >
                      {n.node_id}
                    </div>
                  </div>
                  <div className="fleet-tile">
                    <div className="fleet-tile-key">Docker · Runtime</div>
                    <div
                      className="fleet-tile-val"
                      title={`Docker: ${hw.docker_ok ? 'OK' : 'Off'} · Petals: ${hw.petals_image_ready ? 'Ready' : 'Not built'}`}
                    >
                      {hw.docker_ok ? 'Docker OK' : 'No Docker'} · {hw.petals_image_ready ? 'Petals Ready' : 'Not Built'}
                    </div>
                  </div>
                </div>

                <div className="fleet-meter-group">
                  <div>
                    <div className="fleet-meter-label">
                      <span>
                        <strong>RAM</strong>{' '}
                        {ramTotal > 0 && ramFree != null
                          ? `${ramUsed.toFixed(2)} / ${ramTotal.toFixed(2)} GB`
                          : ramTotal > 0
                          ? `${ramTotal.toFixed(2)} GB total`
                          : 'N/A'}
                      </span>
                      <strong>{ramTotal > 0 && ramFree != null ? `${ramPct}%` : '—'}</strong>
                    </div>
                    <div className="fleet-bar-track">
                      <div className={`fleet-bar-fill ${barTone(ramPct)}`} style={{ width: `${ramPct}%` }} />
                    </div>
                  </div>

                  <div>
                    <div className="fleet-meter-label">
                      <span>
                        <strong>CPU</strong> {hw.cpu_cores != null ? `${hw.cpu_cores} vCPU` : 'N/A'}
                      </span>
                      <strong>{hw.cpu_load_pct != null ? `${formatNumber(hw.cpu_load_pct, 1)}%` : '—'}</strong>
                    </div>
                    <div className="fleet-bar-track">
                      <div className={`fleet-bar-fill ${barTone(cpuPct)}`} style={{ width: `${cpuPct}%` }} />
                    </div>
                  </div>

                  <div className="fleet-meter-label" style={{ marginBottom: 0 }}>
                    <span>Disk free: {hw.disk_free_gb != null ? `${formatNumber(hw.disk_free_gb, 1)} GB` : 'N/A'}</span>
                    <span>
                      ↓ {formatBps(n.download_bps)} · ↑ {formatBps(n.upload_bps)}
                    </span>
                  </div>
                </div>

                <div className="fleet-containers-box">
                  <div className="fleet-containers-head">
                    <span>Compute &amp; Active Stage</span>
                    <span>{n.tasks_completed ?? 0} tasks</span>
                  </div>
                  <div className="mono">
                    {hw.gpu_model
                      ? `${hw.gpu_model} (${hw.vram_mib ? `${Math.round(hw.vram_mib / 1024)} GB VRAM` : 'GPU'})`
                      : hw.cpu_model || 'CPU Compute Node'}
                  </div>
                  {n.petals && n.petals.status && !['idle', 'stopped'].includes(String(n.petals.status)) ? (
                    <>
                      <div className="mono" style={{ color: 'var(--accent)', marginTop: 3, fontWeight: 600 }}>
                        {n.petals.start != null && n.petals.end != null
                          ? `Layers ${n.petals.start}–${Number(n.petals.end) - 1} · `
                          : ''}
                        {String(n.petals.status).replace(/_/g, ' ')}
                        {n.petals.transport ? ` (${n.petals.transport})` : ''}
                        {n.layer_progress?.percent != null ? ` · ${n.layer_progress.percent}%` : ''}
                        {n.layer_progress?.speed_bps ? ` · ${formatBps(n.layer_progress.speed_bps)}` : ''}
                      </div>
                      {n.layer_progress?.percent != null && (
                        <div className="fleet-bar-track" style={{ marginTop: 4 }}>
                          <div
                            className="fleet-bar-fill ok"
                            style={{ width: `${Math.min(100, Math.max(0, Number(n.layer_progress.percent) || 0))}%` }}
                          />
                        </div>
                      )}
                    </>
                  ) : (
                    <div className="mono" style={{ color: 'var(--muted)', marginTop: 2 }}>
                      {!n.connected
                        ? `Offline · last seen ${formatDate(n.last_heartbeat)}`
                        : n.state === 'busy' || n.state === 'working'
                        ? 'Active — executing distributed layers / tasks'
                        : n.state === 'paused'
                        ? 'Paused — excluded from new assignments'
                        : `Idle — ready for Petals layers · HB ${
                            n.control_age_seconds != null
                              ? `${(Number(n.control_age_seconds) + (lastSyncedAt ? Math.max(0, (nowMs - lastSyncedAt) / 1000) : 0)).toFixed(0)}s`
                              : 'live'
                          } ago`}
                    </div>
                  )}
                </div>

                <div className="fleet-log-box">
                  <div className="fleet-log-head">
                    <span>node telemetry &amp; events ({nodeLogs.length})</span>
                    <button type="button" className="fleet-log-expand" onClick={() => setLogsNode(n)}>
                      Expand ⤢
                    </button>
                  </div>
                  <pre className="fleet-log-pre">{logPreviewText}</pre>
                </div>

                <div className="fleet-card-actions">
                  <div className="fleet-action-row">
                    <button
                      type="button"
                      className="button small"
                      disabled={!n.connected || rowBusy}
                      onClick={() => void executeControl('ping', n)}
                    >
                      {busyNode === `${n.node_id}:ping` ? 'Pinging…' : 'Ping'}
                    </button>
                    {n.state === 'paused' ? (
                      <button
                        type="button"
                        className="button small secondary"
                        disabled={!n.connected || rowBusy}
                        onClick={() => setConfirmAction({ type: 'resume', node: n })}
                      >
                        Resume
                      </button>
                    ) : (
                      <button
                        type="button"
                        className="button small secondary"
                        disabled={!n.connected || rowBusy}
                        onClick={() => setConfirmAction({ type: 'pause', node: n })}
                      >
                        Pause
                      </button>
                    )}
                    <button type="button" className="button small secondary" onClick={() => setLogsNode(n)}>
                      Logs
                    </button>
                  </div>

                  <div className="fleet-action-row">
                    <button type="button" className="button small secondary" onClick={() => setSelected(n)}>
                      Inspect
                    </button>
                    <button
                      type="button"
                      className="button small secondary"
                      onClick={() => copyQuick(n.node_id, 'Node ID')}
                    >
                      Copy ID
                    </button>
                    <button
                      type="button"
                      className="button small danger"
                      disabled={!n.connected || rowBusy}
                      onClick={() => setConfirmAction({ type: 'disconnect', node: n })}
                    >
                      Disconnect
                    </button>
                  </div>
                </div>
              </article>
            )
          })}
        </div>
      )}

      {/* Full Node Logs Modal */}
      <Modal
        isOpen={Boolean(liveLogsNode)}
        onClose={() => setLogsNode(null)}
        title={liveLogsNode ? `${liveLogsNode.device_name || 'Provider Node'} · Live Events & Logs` : 'Node Logs'}
        subtitle={liveLogsNode?.node_id}
        maxWidth="780px"
      >
        {liveLogsNode && (
          <>
            <div className="inline-actions" style={{ justifyContent: 'space-between', marginBottom: 12 }}>
              <StatusBadge status={cardTone(liveLogsNode).status} label={cardTone(liveLogsNode).label} />
              <div className="inline-actions">
                {liveLogsNode.ip_address && <CopyButton value={liveLogsNode.ip_address} label="Copy IP" />}
                <CopyButton value={liveLogsNode.node_id} label="Copy Node ID" />
                <CopyButton value={(logsByNode[liveLogsNode.node_id] || []).join('\n')} label="Copy Logs" />
              </div>
            </div>
            <pre className="console" style={{ height: 420 }}>
              {(logsByNode[liveLogsNode.node_id] || []).length > 0
                ? (logsByNode[liveLogsNode.node_id] || []).join('\n')
                : `No recent event stream entries recorded for ${liveLogsNode.node_id}.\nLast heartbeat: ${formatDate(liveLogsNode.last_heartbeat)}\nStatus: ${liveLogsNode.state}`}
            </pre>
          </>
        )}
      </Modal>

      {/* Full Inspect Hardware Modal */}
      <Modal
        isOpen={Boolean(liveSelected)}
        onClose={() => setSelected(null)}
        title={liveSelected?.device_name || 'Device Details'}
        subtitle={liveSelected?.node_id}
        maxWidth="780px"
      >
        {liveSelected && (
          <div>
            <div className="inline-actions" style={{ justifyContent: 'space-between', marginBottom: 20 }}>
              <div className="inline-actions">
                <StatusBadge status={cardTone(liveSelected).status} label={cardTone(liveSelected).label} />
                <CopyButton value={liveSelected.node_id} label="Copy Node ID" />
              </div>
              <div className="inline-actions">
                <button
                  className="button small secondary"
                  disabled={!liveSelected.connected || Boolean(busyNode)}
                  onClick={() => void executeControl('ping', liveSelected)}
                >
                  Ping Node
                </button>
                <button
                  className="button small secondary"
                  disabled={!liveSelected.connected || Boolean(busyNode)}
                  onClick={() =>
                    setConfirmAction({
                      type: liveSelected.state === 'paused' ? 'resume' : 'pause',
                      node: liveSelected,
                    })
                  }
                >
                  {liveSelected.state === 'paused' ? 'Resume Tasks' : 'Pause Tasks'}
                </button>
                <button
                  className="button small danger"
                  disabled={!liveSelected.connected || Boolean(busyNode)}
                  onClick={() => setConfirmAction({ type: 'disconnect', node: liveSelected })}
                >
                  Disconnect
                </button>
              </div>
            </div>

            <dl className="detail-grid">
              <div><dt>IP Address</dt><dd className="mono">{liveSelected.ip_address || 'N/A'}</dd></div>
              <div><dt>Geographic Location</dt><dd>{liveSelected.geo?.label || 'Not Available'}</dd></div>
              <div><dt>Network Mode / Latency</dt><dd>{liveSelected.network_mode || 'N/A'} · {liveSelected.latency_ms != null ? `${liveSelected.latency_ms}ms` : 'N/A'}</dd></div>
              <div><dt>Last Heartbeat</dt><dd>{formatDate(liveSelected.last_heartbeat)} {liveSelected.control_age_seconds != null ? `(${liveSelected.control_age_seconds}s ago)` : ''}</dd></div>
              <div><dt>CPU Model &amp; Cores</dt><dd>{liveSelected.hardware?.cpu_model || 'N/A'} ({liveSelected.hardware?.cpu_cores ?? 'N/A'} logical / {liveSelected.hardware?.physical_cores ?? 'N/A'} physical)</dd></div>
              <div><dt>CPU Load</dt><dd>{liveSelected.hardware?.cpu_load_pct != null ? `${liveSelected.hardware.cpu_load_pct}%` : 'N/A'}</dd></div>
              <div><dt>Memory (Free / Total / Limit)</dt><dd>{liveSelected.hardware?.free_ram_gb ?? 'N/A'} GB / {liveSelected.hardware?.ram_total_gb ?? 'N/A'} GB (limit {liveSelected.hardware?.memory_limit_gb ?? 'N/A'} GB)</dd></div>
              <div><dt>Disk Free</dt><dd>{liveSelected.hardware?.disk_free_gb != null ? `${liveSelected.hardware.disk_free_gb} GB` : 'N/A'}</dd></div>
              <div><dt>GPU &amp; VRAM</dt><dd>{liveSelected.hardware?.gpu_model || 'None'} · {liveSelected.hardware?.vram_mib ?? 0} MiB total / {liveSelected.hardware?.gpu_free_mib ?? 0} MiB free</dd></div>
              <div><dt>Docker &amp; Petals Runtime</dt><dd>Docker: {liveSelected.hardware?.docker_ok ? 'Ready' : 'Unavailable'} · Petals Image: {liveSelected.hardware?.petals_image_ready ? 'Installed' : 'Not installed'}</dd></div>
              <div><dt>Bandwidth (DL / UL)</dt><dd>↓ {formatBps(liveSelected.download_bps)} · ↑ {formatBps(liveSelected.upload_bps)}</dd></div>
              <div><dt>Host Uptime &amp; Work</dt><dd>{formatUptime(liveSelected.hardware?.uptime_seconds)} · {liveSelected.tasks_completed} tasks · {formatNumber(liveSelected.credits_earned, 2)} credits</dd></div>
            </dl>
          </div>
        )}
      </Modal>

      <ConfirmDialog
        isOpen={Boolean(confirmAction)}
        title={
          confirmAction?.type === 'disconnect'
            ? 'Disconnect Provider Node?'
            : confirmAction?.type === 'pause'
            ? 'Pause Node Task Assignment?'
            : 'Resume Node Task Assignment?'
        }
        message={
          confirmAction?.type === 'disconnect'
            ? `Force-close the active WebSocket connection for ${confirmAction.node.device_name} (${confirmAction.node.node_id})? In-flight tasks on this node may be reassigned.`
            : confirmAction?.type === 'pause'
            ? `Prevent ${confirmAction?.node.device_name} from receiving new tasks or layer assignments until resumed.`
            : `Allow ${confirmAction?.node.device_name} to accept queued tasks and layer allocations again.`
        }
        confirmLabel={
          confirmAction?.type === 'disconnect' ? 'Disconnect Node' : confirmAction?.type === 'pause' ? 'Pause Node' : 'Resume Node'
        }
        danger={confirmAction?.type === 'disconnect'}
        busy={Boolean(busyNode)}
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          if (confirmAction) void executeControl(confirmAction.type, confirmAction.node)
        }}
      />
    </AdminLayout>
  )
}
