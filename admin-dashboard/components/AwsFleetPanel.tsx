import React, { useCallback, useEffect, useMemo, useState } from 'react'
import Icon from './Icon'
import Modal from './Modal'
import StatusBadge from './StatusBadge'
import { ConfirmDialog, CopyButton, Empty, Section, Skeleton } from './UI'

export type FleetContainer = {
  name: string
  image: string
  status: string
}

export type FleetDevice = {
  id: string
  name: string
  ip: string
  user?: string
  reachable?: boolean
  error?: string
  action_ok?: boolean
  action_error?: string
  ssh_ms?: number
  private_ip?: string
  node_id?: string
  enrolled?: boolean
  running?: boolean
  pid?: string
  orchestrator_url?: string
  git_commit?: string
  petals_ready?: boolean
  ram_total_gb?: number
  ram_used_gb?: number
  ram_pct?: number
  disk_total_gb?: number
  disk_free_gb?: number
  disk_pct?: number
  cpu_cores?: number
  load_1m?: number | string
  containers?: FleetContainer[]
  log_tail?: string
}

const DEFAULT_AGENT_URL = 'http://127.0.0.1:8787'
const DEFAULT_COORDINATOR_URL = 'ws://3.107.53.87:8001/ws/seeder'

function deviceBadge(dev: FleetDevice): { status: string; label: string; stateClass: string } {
  if (!dev.reachable) return { status: 'offline', label: 'Unreachable', stateClass: 'state-err' }
  if (dev.running && dev.enrolled) return { status: 'online', label: 'Connected & Running', stateClass: 'state-ok' }
  if (dev.running && !dev.enrolled) return { status: 'paused', label: 'Running · Needs Enroll', stateClass: 'state-warn' }
  if (dev.enrolled) return { status: 'paused', label: 'Standby · Enrolled', stateClass: 'state-warn' }
  return { status: 'pending', label: 'Ready · Not Enrolled', stateClass: 'state-warn' }
}

function barTone(pct: number): 'ok' | 'warn' | 'err' {
  if (pct >= 85) return 'err'
  if (pct >= 68) return 'warn'
  return 'ok'
}

export default function AwsFleetPanel({
  onCountChange,
}: {
  onCountChange?: (summary: { total: number; running: number; reachable: number; enrolled: number }) => void
}) {
  const [agentUrl, setAgentUrl] = useState(DEFAULT_AGENT_URL)
  const [coordinatorUrl, setCoordinatorUrl] = useState(DEFAULT_COORDINATOR_URL)
  const [enrollmentCode, setEnrollmentCode] = useState('')
  const [showCode, setShowCode] = useState(false)
  const [autoRefresh, setAutoRefresh] = useState(true)
  const [showAgentConfig, setShowAgentConfig] = useState(false)

  const [devices, setDevices] = useState<FleetDevice[]>([])
  const [loading, setLoading] = useState(true)
  const [busyAction, setBusyAction] = useState('')
  const [agentError, setAgentError] = useState('')
  const [statusMessage, setStatusMessage] = useState('Polling AWS EC2 devices…')
  const [lastSynced, setLastSynced] = useState('')
  const [copiedNote, setCopiedNote] = useState('')
  const [filter, setFilter] = useState<'all' | 'running' | 'stopped' | 'unreachable'>('all')

  const [logsDevice, setLogsDevice] = useState<FleetDevice | null>(null)
  const [editModalOpen, setEditModalOpen] = useState(false)
  const [editingId, setEditingId] = useState('')
  const [formName, setFormName] = useState('')
  const [formIp, setFormIp] = useState('')
  const [formUser, setFormUser] = useState('ubuntu')

  const [bulkModalOpen, setBulkModalOpen] = useState(false)
  const [bulkIps, setBulkIps] = useState<Record<string, string>>({})

  const [confirmState, setConfirmState] = useState<{
    title: string
    message: string
    confirmLabel: string
    danger?: boolean
    onConfirm: () => Promise<void>
  } | null>(null)

  useEffect(() => {
    if (typeof window === 'undefined') return
    const savedAgent = window.localStorage.getItem('ct_admin_fleet_agent_url')
    const savedCoord = window.localStorage.getItem('ct_admin_fleet_coord_url')
    if (savedAgent) setAgentUrl(savedAgent)
    if (savedCoord) setCoordinatorUrl(savedCoord)
  }, [])

  const normalizedAgent = agentUrl.trim().replace(/\/+$/, '') || DEFAULT_AGENT_URL

  const persistSettings = (nextAgent: string, nextCoord: string) => {
    if (typeof window === 'undefined') return
    window.localStorage.setItem('ct_admin_fleet_agent_url', nextAgent)
    window.localStorage.setItem('ct_admin_fleet_coord_url', nextCoord)
  }

  const copyQuick = (value: string, label: string) => {
    if (!value || typeof navigator === 'undefined') return
    navigator.clipboard?.writeText(value).then(() => {
      setCopiedNote(`${label} copied: ${value}`)
      setTimeout(() => setCopiedNote(''), 2200)
    }).catch(() => {})
  }

  const agentFetch = useCallback(
    async (path: string, method: 'GET' | 'POST' = 'GET', payload?: Record<string, any>) => {
      const res = await fetch(`${normalizedAgent}${path}`, {
        method,
        headers: payload ? { 'Content-Type': 'application/json' } : undefined,
        body: payload ? JSON.stringify(payload) : undefined,
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) {
        throw new Error(data.error || `Fleet agent HTTP ${res.status}`)
      }
      return data
    },
    [normalizedAgent]
  )

  const publishCounts = useCallback(
    (list: FleetDevice[]) => {
      if (!onCountChange) return
      onCountChange({
        total: list.length,
        running: list.filter((d) => d.reachable && d.running).length,
        reachable: list.filter((d) => d.reachable).length,
        enrolled: list.filter((d) => d.enrolled).length,
      })
    },
    [onCountChange]
  )

  const refreshFleet = useCallback(
    async (silent = false) => {
      if (!silent) {
        setLoading(true)
        setStatusMessage('Polling all AWS EC2 devices over SSH…')
      }
      try {
        const data = await agentFetch('/api/status', 'GET')
        const list: FleetDevice[] = Array.isArray(data.devices) ? data.devices : []
        setDevices(list)
        publishCounts(list)
        setAgentError('')
        setLastSynced(new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }))
        if (!silent) setStatusMessage('All devices synced.')
        setLogsDevice((prev) => (prev ? list.find((d) => d.id === prev.id) || prev : null))
      } catch (err: any) {
        setAgentError(
          err?.message ||
            `Cannot reach local AWS Fleet SSH Agent at ${normalizedAgent}. Start tools\\aws_fleet_portal.py on your PC.`
        )
        setStatusMessage('Local SSH Agent unreachable.')
      } finally {
        setLoading(false)
      }
    },
    [agentFetch, normalizedAgent, publishCounts]
  )

  useEffect(() => {
    void refreshFleet(false)
  }, [refreshFleet])

  useEffect(() => {
    if (!autoRefresh || busyAction) return
    const id = setInterval(() => {
      void refreshFleet(true)
    }, 10000)
    return () => clearInterval(id)
  }, [autoRefresh, busyAction, refreshFleet])

  const counts = useMemo(() => {
    const total = devices.length
    const reachable = devices.filter((d) => d.reachable).length
    const running = devices.filter((d) => d.reachable && d.running).length
    const stopped = devices.filter((d) => d.reachable && !d.running).length
    const unreachable = total - reachable
    const enrolled = devices.filter((d) => d.enrolled).length
    const petalsReady = devices.filter((d) => d.petals_ready).length
    const totalRam = devices.reduce((s, d) => s + (Number(d.ram_total_gb) || 0), 0)
    const usedRam = devices.reduce((s, d) => s + (Number(d.ram_used_gb) || 0), 0)
    const totalCpus = devices.reduce((s, d) => s + (Number(d.cpu_cores) || 0), 0)
    const containers = devices.reduce((s, d) => s + ((d.containers && d.containers.length) || 0), 0)
    return { total, reachable, running, stopped, unreachable, enrolled, petalsReady, totalRam, usedRam, totalCpus, containers }
  }, [devices])

  const filteredDevices = useMemo(() => {
    return devices.filter((d) => {
      if (filter === 'running') return Boolean(d.reachable && d.running)
      if (filter === 'stopped') return Boolean(d.reachable && !d.running)
      if (filter === 'unreachable') return !d.reachable
      return true
    })
  }, [devices, filter])

  async function runBulkAction(action: 'connect-all' | 'stop-all' | 'update-all', label: string) {
    setBusyAction(action)
    persistSettings(normalizedAgent, coordinatorUrl.trim())
    setStatusMessage(`${label} running in parallel across AWS devices…`)
    try {
      const payload =
        action === 'connect-all'
          ? { coordinator_url: coordinatorUrl.trim(), enrollment_code: enrollmentCode.trim() }
          : {}
      const data = await agentFetch(`/api/${action}`, 'POST', payload)
      const list: FleetDevice[] = Array.isArray(data.devices) ? data.devices : []
      setDevices(list)
      publishCounts(list)
      setAgentError('')
      setLastSynced(new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }))
      const okCount =
        action === 'connect-all'
          ? list.filter((d) => d.running && d.enrolled).length
          : action === 'update-all'
          ? list.filter((d) => d.action_ok).length
          : list.filter((d) => d.reachable && !d.running).length
      setStatusMessage(`${label}: ${okCount} / ${list.length} devices succeeded.`)
    } catch (err: any) {
      setStatusMessage(`${label} failed: ${err?.message || 'Agent error'}`)
    } finally {
      setBusyAction('')
    }
  }

  async function runDeviceAction(dev: FleetDevice, action: 'start' | 'stop' | 'update' | 'reset-id') {
    setBusyAction(`${dev.id}:${action}`)
    persistSettings(normalizedAgent, coordinatorUrl.trim())
    setStatusMessage(`Running "${action}" on ${dev.name} (${dev.ip})…`)
    try {
      const data = await agentFetch(`/api/device/${action}`, 'POST', {
        id: dev.id,
        coordinator_url: coordinatorUrl.trim(),
        enrollment_code: enrollmentCode.trim(),
      })
      const updated: FleetDevice = data.device
      setDevices((prev) => {
        const next = prev.map((d) => (d.id === dev.id ? updated : d))
        publishCounts(next)
        return next
      })
      setLogsDevice((prev) => (prev && prev.id === dev.id ? updated : prev))
      setStatusMessage(updated.action_error ? `${dev.name}: ${updated.action_error}` : `${dev.name}: "${action}" completed.`)
    } catch (err: any) {
      setStatusMessage(`${dev.name}: ${action} failed (${err?.message || 'Error'})`)
    } finally {
      setBusyAction('')
    }
  }

  function openAddModal() {
    setEditingId('')
    setFormName(`Testbed_Device_${devices.length + 1}`)
    setFormIp('')
    setFormUser('ubuntu')
    setEditModalOpen(true)
  }

  function openEditModal(dev: FleetDevice) {
    setEditingId(dev.id)
    setFormName(dev.name)
    setFormIp(dev.ip)
    setFormUser(dev.user || 'ubuntu')
    setEditModalOpen(true)
  }

  async function saveDevice(e: React.FormEvent) {
    e.preventDefault()
    setBusyAction('save-device')
    try {
      await agentFetch('/api/devices/save', 'POST', {
        id: editingId,
        name: formName.trim(),
        ip: formIp.trim(),
        user: formUser.trim() || 'ubuntu',
      })
      setEditModalOpen(false)
      await refreshFleet(false)
    } catch (err: any) {
      setStatusMessage(`Save failed: ${err?.message || 'Invalid input'}`)
    } finally {
      setBusyAction('')
    }
  }

  async function deleteDevice(id: string) {
    setBusyAction('delete-device')
    try {
      await agentFetch('/api/devices/delete', 'POST', { id })
      setEditModalOpen(false)
      await refreshFleet(false)
    } catch (err: any) {
      setStatusMessage(`Remove failed: ${err?.message || 'Error'}`)
    } finally {
      setBusyAction('')
    }
  }

  function openBulkIpModal() {
    const map: Record<string, string> = {}
    for (const d of devices) map[d.id] = d.ip
    setBulkIps(map)
    setBulkModalOpen(true)
  }

  async function saveBulkIps(e: React.FormEvent) {
    e.preventDefault()
    setBusyAction('bulk-ips')
    try {
      const updates = devices.map((d) => ({ id: d.id, ip: (bulkIps[d.id] || d.ip).trim() }))
      await agentFetch('/api/devices/bulk-ips', 'POST', { updates })
      setBulkModalOpen(false)
      await refreshFleet(false)
    } catch (err: any) {
      setStatusMessage(`Bulk IP update failed: ${err?.message || 'Invalid IP'}`)
    } finally {
      setBusyAction('')
    }
  }

  return (
    <div>
      {agentError && (
        <div className="notice warning" role="alert">
          <Icon name="alert" />
          <div>
            <strong>Local AWS Fleet SSH Agent not connected ({normalizedAgent})</strong>
            <p>
              {agentError} Run <code className="mono">tools\Start-AWS-Fleet-Portal.bat</code> (or{' '}
              <code className="mono">python tools/aws_fleet_portal.py</code>) on your PC so your <code className="mono">.pem</code> SSH key stays local.
            </p>
          </div>
          <button className="button small secondary" onClick={() => void refreshFleet(false)}>
            Retry
          </button>
        </div>
      )}

      {copiedNote && (
        <div className="notice neutral" role="status">
          <Icon name="check" size={16} />
          <div>
            <strong>{copiedNote}</strong>
          </div>
        </div>
      )}

      <div className="metrics">
        <div className="metric">
          <div className="metric-label"><span>AWS Online &amp; Running</span></div>
          <div className="metric-value">{counts.running} / {counts.total}</div>
          <small>{counts.reachable} reachable · {counts.stopped} standby</small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Enrolled EC2 Nodes</span></div>
          <div className="metric-value">{counts.enrolled} / {counts.total}</div>
          <small>{counts.petalsReady} / {counts.total} Petals image ready</small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Combined AWS RAM</span></div>
          <div className="metric-value">{counts.totalRam.toFixed(1)} GB</div>
          <small>
            {counts.totalRam > 0
              ? `${counts.usedRam.toFixed(1)} GB used · ${(counts.totalRam - counts.usedRam).toFixed(1)} GB free`
              : 'Waiting for SSH telemetry'}
          </small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Active Docker Jobs</span></div>
          <div className="metric-value">{counts.containers}</div>
          <small>{counts.totalCpus} total vCPUs online</small>
        </div>
      </div>

      <Section
        title="AWS EC2 Fleet Control"
        note="Control, enroll, pull latest runtime updates, and monitor live RAM, Disk, Docker containers, and provider logs over parallel SSH."
        action={
          <div className="inline-actions">
            <button type="button" className="button small secondary" onClick={() => setShowAgentConfig((v) => !v)}>
              {showAgentConfig ? 'Hide Agent URL' : 'SSH Agent URL'}
            </button>
            <button type="button" className="button small secondary" onClick={openBulkIpModal} disabled={!devices.length || Boolean(busyAction)}>
              Bulk Edit IPs
            </button>
            <button type="button" className="button small secondary" onClick={openAddModal} disabled={Boolean(busyAction)}>
              + Add Device
            </button>
          </div>
        }
      >
        <div className="panel-body">
          <div className="grid-equal" style={{ gap: 16 }}>
            <label className="field" style={{ marginBottom: 0 }}>
              <span>Live Coordinator WebSocket URL</span>
              <input
                type="url"
                value={coordinatorUrl}
                onChange={(e) => setCoordinatorUrl(e.target.value)}
                onBlur={() => persistSettings(normalizedAgent, coordinatorUrl.trim())}
                placeholder="ws://3.107.53.87:8001/ws/seeder"
                spellCheck={false}
              />
              <small>Pre-filled with your live AWS coordinator endpoint.</small>
            </label>

            <label className="field" style={{ marginBottom: 0 }}>
              <span>Enrollment Code (optional for already-enrolled devices)</span>
              <div className="inline-actions" style={{ flexWrap: 'nowrap' }}>
                <input
                  type={showCode ? 'text' : 'password'}
                  value={enrollmentCode}
                  onChange={(e) => setEnrollmentCode(e.target.value)}
                  placeholder="Paste enrollment code only for new / reset devices"
                  autoComplete="off"
                  spellCheck={false}
                  style={{ flex: 1 }}
                />
                <button type="button" className="button secondary small" onClick={() => setShowCode((s) => !s)}>
                  {showCode ? 'Hide' : 'Show'}
                </button>
              </div>
              <small>Memory-only (never saved to disk). Already-enrolled nodes reconnect automatically.</small>
            </label>
          </div>

          {showAgentConfig && (
            <label className="field" style={{ marginTop: 14, marginBottom: 0, maxWidth: 420 }}>
              <span>Local SSH Fleet Agent URL</span>
              <input
                type="url"
                value={agentUrl}
                onChange={(e) => setAgentUrl(e.target.value)}
                onBlur={() => persistSettings(normalizedAgent, coordinatorUrl.trim())}
                placeholder="http://127.0.0.1:8787"
                spellCheck={false}
              />
            </label>
          )}

          <div
            className="inline-actions"
            style={{ marginTop: 16, paddingTop: 14, borderTop: '1px solid var(--border)', justifyContent: 'space-between' }}
          >
            <div className="inline-actions">
              <button
                type="button"
                className="button"
                disabled={Boolean(busyAction) || !devices.length}
                onClick={() => void runBulkAction('connect-all', 'Connect / Enroll All')}
              >
                <Icon name="play" size={13} />
                {busyAction === 'connect-all' ? 'Connecting…' : 'Connect / Enroll All'}
              </button>
              <button
                type="button"
                className="button secondary"
                disabled={loading || Boolean(busyAction)}
                onClick={() => void refreshFleet(false)}
              >
                <Icon name="refresh" size={13} />
                {loading ? 'Refreshing…' : 'Refresh'}
              </button>
              <button
                type="button"
                className="button secondary"
                disabled={Boolean(busyAction) || !devices.length}
                onClick={() =>
                  setConfirmState({
                    title: 'Git Pull & Rebuild Runtime on All Devices',
                    message:
                      'Pull origin/main (git reset --hard origin/main + git lfs pull) and rebuild the Petals CPU Docker runtime across all reachable AWS devices?',
                    confirmLabel: 'Git Pull All',
                    onConfirm: async () => {
                      setConfirmState(null)
                      await runBulkAction('update-all', 'Git Pull All')
                    },
                  })
                }
              >
                <Icon name="refresh" size={13} />
                {busyAction === 'update-all' ? 'Updating…' : 'Git Pull All'}
              </button>
              <button
                type="button"
                className="button danger"
                disabled={Boolean(busyAction) || !devices.length}
                onClick={() => void runBulkAction('stop-all', 'Stop All Providers')}
              >
                <Icon name="power" size={13} />
                {busyAction === 'stop-all' ? 'Stopping…' : 'Stop All'}
              </button>
            </div>

            <label className="inline-actions" style={{ fontSize: 11.5, color: 'var(--muted)', cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={autoRefresh}
                onChange={(e) => setAutoRefresh(e.target.checked)}
                style={{ width: 14, height: 14 }}
              />
              Auto-refresh (10s)
            </label>
          </div>
        </div>
      </Section>

      <div className="fleet-toolbar">
        <div className="fleet-filter-pills" role="tablist" aria-label="Filter AWS devices">
          <button type="button" className={`fleet-filter-pill ${filter === 'all' ? 'active' : ''}`} onClick={() => setFilter('all')}>
            All ( {counts.total} )
          </button>
          <button type="button" className={`fleet-filter-pill ${filter === 'running' ? 'active' : ''}`} onClick={() => setFilter('running')}>
            Running ( {counts.running} )
          </button>
          <button type="button" className={`fleet-filter-pill ${filter === 'stopped' ? 'active' : ''}`} onClick={() => setFilter('stopped')}>
            Stopped ( {counts.stopped} )
          </button>
          <button
            type="button"
            className={`fleet-filter-pill ${filter === 'unreachable' ? 'active' : ''}`}
            onClick={() => setFilter('unreachable')}
          >
            Unreachable ( {counts.unreachable} )
          </button>
        </div>

        <div className="fleet-sync-bar" role="status" aria-live="polite">
          <span>{statusMessage}</span>
          <small>{lastSynced ? `Updated ${lastSynced}` : ''}</small>
        </div>
      </div>

      {loading && !devices.length ? (
        <div className="panel">
          <Skeleton rows={4} />
        </div>
      ) : !filteredDevices.length ? (
        <div className="panel">
          <Empty title="No matching AWS devices" icon="cloud">
            {agentError
              ? 'Start the local AWS Fleet SSH Agent and click Refresh.'
              : 'No AWS EC2 devices match the active filter. Click + Add Device or switch filter to All.'}
          </Empty>
        </div>
      ) : (
        <div className="fleet-cards-grid">
          {filteredDevices.map((dev) => {
            const badge = deviceBadge(dev)
            const ramPct = Math.min(100, Math.max(0, Number(dev.ram_pct) || 0))
            const diskPct = Math.min(100, Math.max(0, Number(dev.disk_pct) || 0))
            const cCount = (dev.containers || []).length
            const rowBusy = busyAction.startsWith(`${dev.id}:`)

            return (
              <article key={dev.id} className={`fleet-card ${badge.stateClass}`}>
                <div className="fleet-card-head">
                  <div style={{ minWidth: 0 }}>
                    <h3 className="fleet-card-title">{dev.name}</h3>
                    <div className="fleet-card-sub">
                      <span
                        className="fleet-ip-chip"
                        title="Click to copy Public IP"
                        onClick={() => copyQuick(dev.ip, 'Public IP')}
                      >
                        {dev.ip}
                      </span>
                      {dev.private_ip && <span className="mono">LAN {dev.private_ip}</span>}
                      {dev.ssh_ms != null && <span className="mono">{dev.ssh_ms}ms</span>}
                    </div>
                  </div>
                  <StatusBadge status={badge.status} label={badge.label} />
                </div>

                {!dev.reachable ? (
                  <div className="fleet-containers-box err-box">
                    <div className="fleet-containers-head">
                      <span>SSH Connection Error</span>
                    </div>
                    <div className="mono">{dev.error || 'Instance unreachable (check if Stopped or Public IP changed in AWS)'}</div>
                  </div>
                ) : (
                  <>
                    <div className="fleet-meta-grid">
                      <div className="fleet-tile">
                        <div className="fleet-tile-key">Node Identity</div>
                        <div
                          className="fleet-tile-val"
                          style={dev.node_id ? { cursor: 'pointer' } : undefined}
                          title={dev.node_id ? `Click to copy: ${dev.node_id}` : 'Not enrolled yet'}
                          onClick={() => dev.node_id && copyQuick(dev.node_id, 'Node ID')}
                        >
                          {dev.node_id || 'Not enrolled yet'}
                        </div>
                      </div>
                      <div className="fleet-tile">
                        <div className="fleet-tile-key">Commit · Runtime</div>
                        <div
                          className="fleet-tile-val"
                          title={`${dev.git_commit || '?'} · ${dev.petals_ready ? 'Petals Ready' : 'Not Built'}`}
                        >
                          {dev.git_commit || '?'} · {dev.petals_ready ? 'Petals Ready' : 'Not Built'}
                        </div>
                      </div>
                    </div>

                    <div className="fleet-meter-group">
                      <div>
                        <div className="fleet-meter-label">
                          <span>
                            <strong>RAM</strong> {dev.ram_used_gb} / {dev.ram_total_gb} GB
                          </span>
                          <strong>{ramPct}%</strong>
                        </div>
                        <div className="fleet-bar-track">
                          <div className={`fleet-bar-fill ${barTone(ramPct)}`} style={{ width: `${ramPct}%` }} />
                        </div>
                      </div>

                      <div>
                        <div className="fleet-meter-label">
                          <span>
                            <strong>Disk</strong> {dev.disk_free_gb} GB free / {dev.disk_total_gb} GB
                          </span>
                          <strong>{diskPct}%</strong>
                        </div>
                        <div className="fleet-bar-track">
                          <div className={`fleet-bar-fill ${barTone(diskPct)}`} style={{ width: `${diskPct}%` }} />
                        </div>
                      </div>

                      <div className="fleet-meter-label" style={{ marginBottom: 0 }}>
                        <span>CPU: {dev.cpu_cores} vCPU</span>
                        <span>1m Load: {dev.load_1m}</span>
                      </div>
                    </div>

                    <div className="fleet-containers-box">
                      <div className="fleet-containers-head">
                        <span>Docker Containers</span>
                        <span>{cCount}</span>
                      </div>
                      {cCount > 0 ? (
                        dev.containers!.map((c, idx) => (
                          <div key={`${c.name}-${idx}`} className="mono">
                            ▸ {c.name} ({c.image}) — {c.status}
                          </div>
                        ))
                      ) : (
                        <div className="mono" style={{ color: 'var(--muted)' }}>
                          Idle — ready for Petals inference layers
                        </div>
                      )}
                    </div>

                    <div className="fleet-log-box">
                      <div className="fleet-log-head">
                        <span>/tmp/provider.log</span>
                        <button type="button" className="fleet-log-expand" onClick={() => setLogsDevice(dev)}>
                          Expand ⤢
                        </button>
                      </div>
                      <pre className="fleet-log-pre">{dev.log_tail || '(No provider log output yet)'}</pre>
                    </div>
                  </>
                )}

                <div className="fleet-card-actions">
                  <div className="fleet-action-row">
                    <button
                      type="button"
                      className="button small"
                      disabled={Boolean(busyAction)}
                      onClick={() => void runDeviceAction(dev, 'start')}
                    >
                      {rowBusy && busyAction.endsWith(':start')
                        ? 'Working…'
                        : dev.running
                        ? 'Restart'
                        : dev.enrolled
                        ? 'Start'
                        : 'Enroll'}
                    </button>
                    <button
                      type="button"
                      className="button small secondary"
                      disabled={Boolean(busyAction) || !dev.reachable}
                      onClick={() => void runDeviceAction(dev, 'stop')}
                    >
                      Stop
                    </button>
                    <button type="button" className="button small secondary" onClick={() => setLogsDevice(dev)}>
                      Logs
                    </button>
                  </div>

                  <div className="fleet-action-row">
                    <button type="button" className="button small secondary" onClick={() => openEditModal(dev)}>
                      Edit IP
                    </button>
                    <button
                      type="button"
                      className="button small secondary"
                      disabled={Boolean(busyAction) || !dev.reachable}
                      onClick={() => void runDeviceAction(dev, 'update')}
                    >
                      {rowBusy && busyAction.endsWith(':update') ? 'Pulling…' : 'Git Pull'}
                    </button>
                    <button
                      type="button"
                      className="button small danger"
                      disabled={Boolean(busyAction) || !dev.reachable}
                      onClick={() =>
                        setConfirmState({
                          title: `Reset Node ID on ${dev.name}`,
                          message:
                            'Clear saved provider credentials on this EC2 instance? You will need the Enrollment Code to re-enroll it.',
                          confirmLabel: 'Reset ID',
                          danger: true,
                          onConfirm: async () => {
                            setConfirmState(null)
                            await runDeviceAction(dev, 'reset-id')
                          },
                        })
                      }
                    >
                      Reset ID
                    </button>
                  </div>
                </div>
              </article>
            )
          })}
        </div>
      )}

      {/* Full Logs Modal */}
      <Modal
        isOpen={Boolean(logsDevice)}
        onClose={() => setLogsDevice(null)}
        title={logsDevice ? `${logsDevice.name} (${logsDevice.ip}) · /tmp/provider.log` : 'Device Logs'}
        subtitle={logsDevice?.node_id || undefined}
        maxWidth="780px"
      >
        {logsDevice && (
          <>
            <div className="inline-actions" style={{ justifyContent: 'space-between', marginBottom: 12 }}>
              <StatusBadge status={deviceBadge(logsDevice).status} label={deviceBadge(logsDevice).label} />
              <div className="inline-actions">
                <CopyButton value={logsDevice.ip} label="Copy IP" />
                {logsDevice.node_id && <CopyButton value={logsDevice.node_id} label="Copy Node ID" />}
                <CopyButton value={logsDevice.log_tail || ''} label="Copy Logs" />
              </div>
            </div>
            <pre className="console" style={{ height: 420 }}>
              {logsDevice.log_tail || '(Log is empty)'}
            </pre>
          </>
        )}
      </Modal>

      {/* Add / Edit Device Modal */}
      <Modal
        isOpen={editModalOpen}
        onClose={() => setEditModalOpen(false)}
        title={editingId ? `Edit ${formName || 'AWS Device'}` : 'Add AWS EC2 Device'}
        subtitle="Update Public IPv4 whenever AWS assigns a new IP after Stop/Start."
        maxWidth="500px"
      >
        <form onSubmit={(e) => void saveDevice(e)}>
          <label className="field">
            <span>Device Name</span>
            <input value={formName} onChange={(e) => setFormName(e.target.value)} required placeholder="Testbed_Device_1" />
          </label>
          <label className="field">
            <span>Public IPv4 Address</span>
            <input value={formIp} onChange={(e) => setFormIp(e.target.value)} required placeholder="3.27.229.137" spellCheck={false} />
          </label>
          <label className="field">
            <span>SSH Username</span>
            <input value={formUser} onChange={(e) => setFormUser(e.target.value)} required placeholder="ubuntu" spellCheck={false} />
          </label>
          <div className="inline-actions" style={{ justifyContent: 'space-between', marginTop: 18 }}>
            {editingId ? (
              <button
                type="button"
                className="button danger"
                disabled={Boolean(busyAction)}
                onClick={() =>
                  setConfirmState({
                    title: `Remove ${formName}`,
                    message: 'Remove this instance from your local AWS Fleet inventory? (Does not terminate the EC2 instance in AWS.)',
                    confirmLabel: 'Remove',
                    danger: true,
                    onConfirm: async () => {
                      setConfirmState(null)
                      await deleteDevice(editingId)
                    },
                  })
                }
              >
                Remove Device
              </button>
            ) : (
              <span />
            )}
            <div className="inline-actions">
              <button type="button" className="button secondary" onClick={() => setEditModalOpen(false)}>
                Cancel
              </button>
              <button type="submit" className="button" disabled={Boolean(busyAction)}>
                Save Device
              </button>
            </div>
          </div>
        </form>
      </Modal>

      {/* Bulk Edit IPs Modal */}
      <Modal
        isOpen={bulkModalOpen}
        onClose={() => setBulkModalOpen(false)}
        title="Bulk Update AWS Public IPv4 Addresses"
        subtitle="Paste the new EC2 Public IPs after restarting instances, then save all at once."
        maxWidth="560px"
      >
        <form onSubmit={(e) => void saveBulkIps(e)}>
          {devices.map((d) => (
            <label className="field" key={d.id}>
              <span>{d.name}</span>
              <input
                value={bulkIps[d.id] ?? d.ip}
                onChange={(e) => setBulkIps((prev) => ({ ...prev, [d.id]: e.target.value }))}
                required
                placeholder="Public IPv4"
                spellCheck={false}
              />
            </label>
          ))}
          <div className="inline-actions" style={{ justifyContent: 'flex-end', marginTop: 18 }}>
            <button type="button" className="button secondary" onClick={() => setBulkModalOpen(false)}>
              Cancel
            </button>
            <button type="submit" className="button" disabled={Boolean(busyAction)}>
              Save All IPs &amp; Refresh
            </button>
          </div>
        </form>
      </Modal>

      <ConfirmDialog
        isOpen={Boolean(confirmState)}
        title={confirmState?.title || ''}
        message={confirmState?.message || ''}
        confirmLabel={confirmState?.confirmLabel || 'Confirm'}
        danger={confirmState?.danger}
        busy={Boolean(busyAction)}
        onCancel={() => setConfirmState(null)}
        onConfirm={() => {
          if (confirmState) void confirmState.onConfirm()
        }}
      />
    </div>
  )
}
