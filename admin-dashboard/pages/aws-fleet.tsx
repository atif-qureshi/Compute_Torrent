import React, { useCallback, useEffect, useMemo, useState } from 'react'
import AdminLayout from '../components/AdminLayout'
import Icon from '../components/Icon'
import Modal from '../components/Modal'
import StatusBadge from '../components/StatusBadge'
import { ConfirmDialog, CopyButton, Empty, Section, Skeleton, Toolbar } from '../components/UI'

type FleetContainer = {
  name: string
  image: string
  status: string
}

type FleetDevice = {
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

function deviceBadge(dev: FleetDevice): { status: string; label: string } {
  if (!dev.reachable) return { status: 'offline', label: 'Unreachable' }
  if (dev.running && dev.enrolled) return { status: 'online', label: 'Connected & Running' }
  if (dev.running && !dev.enrolled) return { status: 'paused', label: 'Running · Needs Enroll' }
  if (dev.enrolled) return { status: 'paused', label: 'Standby · Enrolled' }
  return { status: 'pending', label: 'Ready · Not Enrolled' }
}

export default function AwsFleetPage() {
  const [agentUrl, setAgentUrl] = useState(DEFAULT_AGENT_URL)
  const [coordinatorUrl, setCoordinatorUrl] = useState(DEFAULT_COORDINATOR_URL)
  const [enrollmentCode, setEnrollmentCode] = useState('')
  const [showCode, setShowCode] = useState(false)
  const [autoRefresh, setAutoRefresh] = useState(true)

  const [devices, setDevices] = useState<FleetDevice[]>([])
  const [loading, setLoading] = useState(true)
  const [busyAction, setBusyAction] = useState('')
  const [agentError, setAgentError] = useState('')
  const [lastSynced, setLastSynced] = useState<string>('')
  const [notice, setNotice] = useState<{ tone: 'neutral' | 'warning' | 'danger'; title: string; detail: string } | null>(null)

  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')

  const [inspectDevice, setInspectDevice] = useState<FleetDevice | null>(null)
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

  const refreshFleet = useCallback(
    async (silent = false) => {
      if (!silent) setLoading(true)
      try {
        const data = await agentFetch('/api/status', 'GET')
        const list: FleetDevice[] = Array.isArray(data.devices) ? data.devices : []
        setDevices(list)
        setAgentError('')
        setLastSynced(new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }))
        setInspectDevice((prev) => (prev ? list.find((d) => d.id === prev.id) || prev : null))
      } catch (err: any) {
        setAgentError(
          err?.message ||
            `Cannot reach local AWS Fleet Agent at ${normalizedAgent}. Start tools\\aws_fleet_portal.py on your workstation.`
        )
      } finally {
        setLoading(false)
      }
    },
    [agentFetch, normalizedAgent]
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

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return devices.filter((d) => {
      if (statusFilter === 'running' && !(d.reachable && d.running)) return false
      if (statusFilter === 'standby' && !(d.reachable && !d.running)) return false
      if (statusFilter === 'unreachable' && d.reachable) return false
      if (!q) return true
      return [d.name, d.ip, d.private_ip, d.node_id, d.git_commit]
        .filter(Boolean)
        .join(' ')
        .toLowerCase()
        .includes(q)
    })
  }, [devices, query, statusFilter])

  const totalCount = devices.length
  const reachableCount = devices.filter((d) => d.reachable).length
  const runningCount = devices.filter((d) => d.reachable && d.running).length
  const enrolledCount = devices.filter((d) => d.enrolled).length
  const petalsReadyCount = devices.filter((d) => d.petals_ready).length
  const totalRamGb = devices.reduce((sum, d) => sum + (Number(d.ram_total_gb) || 0), 0)
  const usedRamGb = devices.reduce((sum, d) => sum + (Number(d.ram_used_gb) || 0), 0)
  const totalVcpus = devices.reduce((sum, d) => sum + (Number(d.cpu_cores) || 0), 0)
  const activeContainers = devices.reduce((sum, d) => sum + ((d.containers && d.containers.length) || 0), 0)

  async function runFleetBulkAction(action: 'connect-all' | 'stop-all' | 'update-all', label: string) {
    setBusyAction(action)
    persistSettings(normalizedAgent, coordinatorUrl.trim())
    setNotice({ tone: 'neutral', title: `${label} in progress…`, detail: 'Executing parallel SSH workflow across AWS devices.' })
    try {
      const payload =
        action === 'connect-all'
          ? { coordinator_url: coordinatorUrl.trim(), enrollment_code: enrollmentCode.trim() }
          : {}
      const data = await agentFetch(`/api/${action}`, 'POST', payload)
      const list: FleetDevice[] = Array.isArray(data.devices) ? data.devices : []
      setDevices(list)
      setAgentError('')
      setLastSynced(new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }))
      const okCount =
        action === 'connect-all'
          ? list.filter((d) => d.running && d.enrolled).length
          : action === 'update-all'
          ? list.filter((d) => d.action_ok).length
          : list.filter((d) => d.reachable && !d.running).length
      setNotice({
        tone: 'neutral',
        title: `${label} completed`,
        detail: `${okCount} / ${list.length} devices reported success.`,
      })
    } catch (err: any) {
      setNotice({ tone: 'danger', title: `${label} failed`, detail: err?.message || 'SSH fleet agent error' })
    } finally {
      setBusyAction('')
    }
  }

  async function runDeviceAction(dev: FleetDevice, action: 'start' | 'stop' | 'update' | 'reset-id') {
    setBusyAction(`${dev.id}:${action}`)
    persistSettings(normalizedAgent, coordinatorUrl.trim())
    try {
      const data = await agentFetch(`/api/device/${action}`, 'POST', {
        id: dev.id,
        coordinator_url: coordinatorUrl.trim(),
        enrollment_code: enrollmentCode.trim(),
      })
      const updated: FleetDevice = data.device
      setDevices((prev) => prev.map((d) => (d.id === dev.id ? updated : d)))
      setInspectDevice((prev) => (prev && prev.id === dev.id ? updated : prev))
      if (updated.action_error) {
        setNotice({ tone: 'danger', title: `${dev.name}: ${action} returned an error`, detail: updated.action_error })
      } else {
        setNotice({ tone: 'neutral', title: `${dev.name}: ${action} completed`, detail: `${dev.ip} updated successfully.` })
      }
    } catch (err: any) {
      setNotice({ tone: 'danger', title: `${dev.name}: ${action} failed`, detail: err?.message || 'Fleet agent error' })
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
      setNotice({ tone: 'neutral', title: 'AWS device saved', detail: `${formName.trim()} (${formIp.trim()}) updated.` })
      await refreshFleet(false)
    } catch (err: any) {
      setNotice({ tone: 'danger', title: 'Could not save device', detail: err?.message || 'Validation error' })
    } finally {
      setBusyAction('')
    }
  }

  async function deleteDevice(id: string, name: string) {
    setBusyAction('delete-device')
    try {
      await agentFetch('/api/devices/delete', 'POST', { id })
      setEditModalOpen(false)
      setInspectDevice((prev) => (prev?.id === id ? null : prev))
      setNotice({ tone: 'neutral', title: 'Device removed', detail: `${name} removed from local AWS inventory.` })
      await refreshFleet(false)
    } catch (err: any) {
      setNotice({ tone: 'danger', title: 'Delete failed', detail: err?.message || 'Error' })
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
      setNotice({ tone: 'neutral', title: 'Public IPs updated', detail: `Saved ${updates.length} AWS EC2 IPv4 addresses.` })
      await refreshFleet(false)
    } catch (err: any) {
      setNotice({ tone: 'danger', title: 'Bulk IP update failed', detail: err?.message || 'Validation error' })
    } finally {
      setBusyAction('')
    }
  }

  return (
    <AdminLayout
      title="AWS Fleet Control"
      subtitle="Manage AWS EC2 virtual provider devices over parallel SSH — enroll, start/stop providers, update Public IPs, and pull runtime updates."
      actions={
        <>
          <button className="button secondary" onClick={openBulkIpModal} disabled={!devices.length || Boolean(busyAction)}>
            Bulk Edit IPs
          </button>
          <button className="button secondary" onClick={openAddModal} disabled={Boolean(busyAction)}>
            + Add Device
          </button>
          <button className="button" onClick={() => void refreshFleet(false)} disabled={loading || Boolean(busyAction)}>
            <Icon name="refresh" size={14} />
            {loading ? 'Polling…' : 'Refresh Fleet'}
          </button>
        </>
      }
    >
      {agentError && (
        <div className="notice warning" role="alert">
          <Icon name="alert" />
          <div>
            <strong>Local AWS Fleet SSH Agent unreachable ({normalizedAgent})</strong>
            <p>
              {agentError} Run <code className="mono">tools\Start-AWS-Fleet-Portal.bat</code> (or{' '}
              <code className="mono">python tools/aws_fleet_portal.py</code>) on your workstation so SSH keys stay local, then retry.
            </p>
          </div>
          <button className="button small secondary" onClick={() => void refreshFleet(false)}>
            Retry
          </button>
        </div>
      )}

      {notice && (
        <div className={`notice ${notice.tone}`} role="status">
          <div>
            <strong>{notice.title}</strong>
            <p className="mono">{notice.detail}</p>
          </div>
          <button className="button small secondary" onClick={() => setNotice(null)}>
            Dismiss
          </button>
        </div>
      )}

      <div className="metrics">
        <div className="metric">
          <div className="metric-label">
            <span>Online &amp; Running</span>
          </div>
          <div className="metric-value">
            {runningCount} / {totalCount}
          </div>
          <small>
            {reachableCount} SSH reachable · {Math.max(0, reachableCount - runningCount)} standby
          </small>
        </div>
        <div className="metric">
          <div className="metric-label">
            <span>Enrolled Devices</span>
          </div>
          <div className="metric-value">
            {enrolledCount} / {totalCount}
          </div>
          <small>
            {petalsReadyCount} / {totalCount} Petals CPU runtime ready
          </small>
        </div>
        <div className="metric">
          <div className="metric-label">
            <span>Combined Cluster RAM</span>
          </div>
          <div className="metric-value">{totalRamGb.toFixed(1)} GB</div>
          <small>
            {totalRamGb > 0
              ? `${usedRamGb.toFixed(1)} GB used · ${(totalRamGb - usedRamGb).toFixed(1)} GB free`
              : 'Waiting for SSH telemetry'}
          </small>
        </div>
        <div className="metric">
          <div className="metric-label">
            <span>Active Docker Jobs</span>
          </div>
          <div className="metric-value">{activeContainers}</div>
          <small>
            {totalVcpus} total vCPUs · {lastSynced ? `Synced ${lastSynced}` : 'Polling'}
          </small>
        </div>
      </div>

      <Section
        title="Fleet Provisioning & SSH Bridge"
        note="Enrollment code is kept strictly in browser memory and never written to disk. Already-enrolled EC2 nodes reconnect automatically."
        action={
          <label className="inline-actions" style={{ fontSize: 11, color: 'var(--muted)', cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(e) => setAutoRefresh(e.target.checked)}
              style={{ width: 14, height: 14 }}
            />
            Auto-refresh (10s)
          </label>
        }
      >
        <div className="panel-body">
          <div className="grid-three">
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
            </label>

            <label className="field" style={{ marginBottom: 0 }}>
              <span>Enrollment Code (new / reset nodes only)</span>
              <div className="inline-actions" style={{ flexWrap: 'nowrap' }}>
                <input
                  type={showCode ? 'text' : 'password'}
                  value={enrollmentCode}
                  onChange={(e) => setEnrollmentCode(e.target.value)}
                  placeholder="Optional if already enrolled"
                  autoComplete="off"
                  spellCheck={false}
                  style={{ flex: 1 }}
                />
                <button type="button" className="button secondary small" onClick={() => setShowCode((s) => !s)}>
                  {showCode ? 'Hide' : 'Show'}
                </button>
              </div>
            </label>

            <label className="field" style={{ marginBottom: 0 }}>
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
          </div>

          <div
            className="inline-actions"
            style={{ marginTop: 18, paddingTop: 16, borderTop: '1px solid var(--border)', justifyContent: 'space-between' }}
          >
            <div className="inline-actions">
              <button
                type="button"
                className="button"
                disabled={Boolean(busyAction) || !devices.length}
                onClick={() => void runFleetBulkAction('connect-all', 'Connect / Enroll All')}
              >
                <Icon name="play" size={13} />
                {busyAction === 'connect-all' ? 'Connecting…' : 'Connect / Enroll All'}
              </button>
              <button
                type="button"
                className="button secondary"
                disabled={Boolean(busyAction) || !devices.length}
                onClick={() =>
                  setConfirmState({
                    title: 'Git Pull & Rebuild Runtime on All Devices',
                    message:
                      'This will pull origin/main (git reset --hard origin/main + git lfs pull) and rebuild the Petals CPU Docker runtime on all reachable AWS instances in parallel.',
                    confirmLabel: 'Pull & Rebuild All',
                    onConfirm: async () => {
                      setConfirmState(null)
                      await runFleetBulkAction('update-all', 'Git Pull & Rebuild All')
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
                onClick={() => void runFleetBulkAction('stop-all', 'Stop All Providers')}
              >
                <Icon name="power" size={13} />
                {busyAction === 'stop-all' ? 'Stopping…' : 'Stop All Providers'}
              </button>
            </div>
            <small>
              Tip: Stop EC2 instances in AWS Console when idle to preserve Free Plan credits; use Bulk Edit IPs after restart.
            </small>
          </div>
        </div>
      </Section>

      <Section
        title="AWS EC2 Provider Instances"
        note="Live SSH telemetry from each EC2 device. Click Inspect to view provider logs, copy credentials, or reset node identity."
      >
        <Toolbar
          query={query}
          setQuery={setQuery}
          filter={statusFilter}
          setFilter={setStatusFilter}
          placeholder="Search device name, Public IP, LAN IP, Node ID, or commit…"
          filters={[
            { value: 'all', label: `All instances (${totalCount})` },
            { value: 'running', label: `Running (${runningCount})` },
            { value: 'standby', label: `Standby (${Math.max(0, reachableCount - runningCount)})` },
            { value: 'unreachable', label: `Unreachable (${Math.max(0, totalCount - reachableCount)})` },
          ]}
        />

        {loading && !devices.length ? (
          <Skeleton rows={5} />
        ) : !filtered.length ? (
          <Empty title="No AWS devices found" icon="cloud">
            {agentError
              ? 'Start the local AWS Fleet SSH Agent on your workstation and click Refresh Fleet.'
              : 'Add your EC2 instance Public IPs using + Add Device or adjust the filter.'}
          </Empty>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Instance &amp; Node ID</th>
                  <th>Status</th>
                  <th>Public / LAN IP</th>
                  <th>CPU &amp; RAM</th>
                  <th>Disk &amp; Runtime</th>
                  <th>Docker Jobs</th>
                  <th>Controls</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((d) => {
                  const badge = deviceBadge(d)
                  const ramPct = Math.min(100, Math.max(0, Number(d.ram_pct) || 0))
                  const diskPct = Math.min(100, Math.max(0, Number(d.disk_pct) || 0))
                  const cCount = (d.containers || []).length
                  const rowBusy = busyAction.startsWith(`${d.id}:`)
                  return (
                    <tr key={d.id}>
                      <td>
                        <strong>{d.name}</strong>
                        <small className="mono">{d.node_id || (d.reachable ? 'Not enrolled yet' : 'SSH offline')}</small>
                      </td>
                      <td>
                        <StatusBadge status={badge.status} label={badge.label} />
                        <small>{d.ssh_ms != null ? `SSH ${d.ssh_ms}ms` : 'N/A'}</small>
                      </td>
                      <td>
                        <span className="mono">{d.ip}</span>
                        <small className="mono">{d.private_ip ? `LAN ${d.private_ip}` : d.user || 'ubuntu'}</small>
                      </td>
                      <td style={{ minWidth: 165 }}>
                        {d.reachable ? (
                          <>
                            <span>
                              {d.cpu_cores ?? '?'} vCPU · load {d.load_1m ?? '0'}
                            </span>
                            <div className="resource-bar">
                              <span style={{ width: `${ramPct}%` }} />
                            </div>
                            <small>
                              RAM {d.ram_used_gb} / {d.ram_total_gb} GB ({ramPct}%)
                            </small>
                          </>
                        ) : (
                          <small style={{ color: 'var(--red)' }}>{d.error || 'Connection timed out'}</small>
                        )}
                      </td>
                      <td style={{ minWidth: 165 }}>
                        {d.reachable ? (
                          <>
                            <span className="mono">
                              {d.git_commit || '?'} · {d.petals_ready ? 'Petals Ready' : 'Not Built'}
                            </span>
                            <div className="resource-bar">
                              <span style={{ width: `${diskPct}%` }} />
                            </div>
                            <small>
                              Disk {d.disk_free_gb} GB free / {d.disk_total_gb} GB ({diskPct}%)
                            </small>
                          </>
                        ) : (
                          <small>Unavailable</small>
                        )}
                      </td>
                      <td>
                        {d.reachable ? (
                          cCount > 0 ? (
                            <>
                              <strong>{cCount} active</strong>
                              <small className="mono">{d.containers?.[0]?.name}</small>
                            </>
                          ) : (
                            <small>Idle</small>
                          )
                        ) : (
                          <small>—</small>
                        )}
                      </td>
                      <td>
                        <div className="inline-actions">
                          <button
                            className="button small"
                            disabled={Boolean(busyAction)}
                            onClick={() => void runDeviceAction(d, 'start')}
                          >
                            {rowBusy && busyAction.endsWith(':start')
                              ? '…'
                              : d.running
                              ? 'Restart'
                              : d.enrolled
                              ? 'Start'
                              : 'Enroll'}
                          </button>
                          <button
                            className="button small secondary"
                            disabled={Boolean(busyAction) || !d.reachable}
                            onClick={() => void runDeviceAction(d, 'stop')}
                          >
                            Stop
                          </button>
                          <button className="button small secondary" onClick={() => setInspectDevice(d)}>
                            Inspect
                          </button>
                          <button className="button small secondary" onClick={() => openEditModal(d)}>
                            Edit IP
                          </button>
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      {/* Inspect / Logs Modal */}
      <Modal
        isOpen={Boolean(inspectDevice)}
        onClose={() => setInspectDevice(null)}
        title={inspectDevice ? `${inspectDevice.name} · Instance Telemetry & Logs` : 'Inspect Device'}
        subtitle={inspectDevice ? `${inspectDevice.ip}${inspectDevice.private_ip ? ` · LAN ${inspectDevice.private_ip}` : ''}` : undefined}
        maxWidth="780px"
      >
        {inspectDevice && (
          <>
            <dl className="detail-grid" style={{ marginBottom: 20 }}>
              <div>
                <dt>Status</dt>
                <dd>
                  <StatusBadge status={deviceBadge(inspectDevice).status} label={deviceBadge(inspectDevice).label} />
                </dd>
              </div>
              <div>
                <dt>Public IPv4</dt>
                <dd className="inline-actions">
                  <span className="mono">{inspectDevice.ip}</span>
                  <CopyButton value={inspectDevice.ip} label="Copy IP" />
                </dd>
              </div>
              <div>
                <dt>Node Identity</dt>
                <dd className="inline-actions">
                  <span className="mono">{inspectDevice.node_id || 'Not enrolled yet'}</span>
                  {inspectDevice.node_id && <CopyButton value={inspectDevice.node_id} label="Copy ID" />}
                </dd>
              </div>
              <div>
                <dt>Git Commit / Runtime</dt>
                <dd className="mono">
                  {inspectDevice.git_commit || 'N/A'} · {inspectDevice.petals_ready ? 'Petals CPU Image Ready' : 'Not Built'}
                </dd>
              </div>
              <div>
                <dt>Resources</dt>
                <dd>
                  {inspectDevice.reachable
                    ? `${inspectDevice.cpu_cores} vCPU · RAM ${inspectDevice.ram_used_gb}/${inspectDevice.ram_total_gb} GB · Disk ${inspectDevice.disk_free_gb} GB free`
                    : inspectDevice.error || 'Unreachable'}
                </dd>
              </div>
              <div>
                <dt>Docker Containers ({(inspectDevice.containers || []).length})</dt>
                <dd className="mono">
                  {inspectDevice.containers && inspectDevice.containers.length > 0
                    ? inspectDevice.containers.map((c) => `${c.name} (${c.status})`).join(', ')
                    : 'Idle — no active inference containers'}
                </dd>
              </div>
            </dl>

            <div className="inline-actions" style={{ justifyContent: 'space-between', marginBottom: 8 }}>
              <strong style={{ fontSize: 12 }}>Provider Log Tail (/tmp/provider.log)</strong>
              <CopyButton value={inspectDevice.log_tail || ''} label="Copy Logs" />
            </div>
            <pre className="log mono">{inspectDevice.log_tail || '(No provider log output recorded yet)'}</pre>

            <div
              className="inline-actions"
              style={{ marginTop: 20, paddingTop: 16, borderTop: '1px solid var(--border)', justifyContent: 'space-between' }}
            >
              <div className="inline-actions">
                <button
                  className="button small"
                  disabled={Boolean(busyAction)}
                  onClick={() => void runDeviceAction(inspectDevice, 'start')}
                >
                  {inspectDevice.running ? 'Restart Provider' : 'Start / Enroll'}
                </button>
                <button
                  className="button small secondary"
                  disabled={Boolean(busyAction) || !inspectDevice.reachable}
                  onClick={() => void runDeviceAction(inspectDevice, 'stop')}
                >
                  Stop Provider
                </button>
                <button
                  className="button small secondary"
                  disabled={Boolean(busyAction) || !inspectDevice.reachable}
                  onClick={() => void runDeviceAction(inspectDevice, 'update')}
                >
                  Git Pull &amp; Rebuild
                </button>
                <button className="button small secondary" onClick={() => openEditModal(inspectDevice)}>
                  Edit IP
                </button>
              </div>

              <button
                className="button small danger"
                disabled={Boolean(busyAction) || !inspectDevice.reachable}
                onClick={() =>
                  setConfirmState({
                    title: `Reset Node ID on ${inspectDevice.name}`,
                    message:
                      'This clears saved provider credentials on this EC2 instance. You will need the Enrollment Code to re-enroll it.',
                    confirmLabel: 'Reset Node ID',
                    danger: true,
                    onConfirm: async () => {
                      const target = inspectDevice
                      setConfirmState(null)
                      await runDeviceAction(target, 'reset-id')
                    },
                  })
                }
              >
                Reset Node ID
              </button>
            </div>
          </>
        )}
      </Modal>

      {/* Add / Edit Device Modal */}
      <Modal
        isOpen={editModalOpen}
        onClose={() => setEditModalOpen(false)}
        title={editingId ? `Edit ${formName || 'AWS Device'}` : 'Add AWS EC2 Device'}
        subtitle="Update Public IPv4 whenever AWS assigns a new address after Stop/Start."
        maxWidth="500px"
      >
        <form onSubmit={(e) => void saveDevice(e)}>
          <label className="field">
            <span>Device Name</span>
            <input value={formName} onChange={(e) => setFormName(e.target.value)} required placeholder="Testbed_Device_1" />
          </label>
          <label className="field">
            <span>Public IPv4 Address</span>
            <input
              value={formIp}
              onChange={(e) => setFormIp(e.target.value)}
              required
              placeholder="3.27.229.137"
              spellCheck={false}
            />
          </label>
          <label className="field">
            <span>SSH Username</span>
            <input value={formUser} onChange={(e) => setFormUser(e.target.value)} required placeholder="ubuntu" spellCheck={false} />
          </label>
          <div className="inline-actions" style={{ justifyContent: 'space-between', marginTop: 20 }}>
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
                      await deleteDevice(editingId, formName)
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
    </AdminLayout>
  )
}
