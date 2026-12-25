import React, { useEffect, useMemo, useState } from 'react'
import { useRouter } from 'next/router'
import AdminLayout from '../components/AdminLayout'
import AwsFleetPanel from '../components/AwsFleetPanel'
import Icon from '../components/Icon'
import Modal from '../components/Modal'
import StatusBadge from '../components/StatusBadge'
import { ConfirmDialog, CopyButton, Empty, ErrorNotice, Pagination, Section, Skeleton, Toolbar } from '../components/UI'
import { useAdmin } from '../lib/adminContext'
import { apiRequest, formatBps, formatDate, formatNumber, formatUptime } from '../lib/api'

type SortKey = 'name' | 'state' | 'ram' | 'cpu' | 'heartbeat'
type DevicesView = 'all' | 'aws' | 'providers'

export default function DevicesPage() {
  const router = useRouter()
  const { nodes, error, refreshAll } = useAdmin()
  const [view, setView] = useState<DevicesView>('all')
  const [awsSummary, setAwsSummary] = useState<{ total: number; running: number; reachable: number; enrolled: number }>({
    total: 0,
    running: 0,
    reachable: 0,
    enrolled: 0,
  })
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState('all')
  const [sortBy, setSortBy] = useState<SortKey>('state')
  const [sortAsc, setSortAsc] = useState(true)
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<any>(null)
  const [actionResult, setActionResult] = useState<{ tone: 'neutral' | 'danger'; title: string; detail: string } | null>(null)
  const [confirmAction, setConfirmAction] = useState<{ type: 'disconnect' | 'pause' | 'resume'; node: any } | null>(null)
  const [busyNode, setBusyNode] = useState<string>('')

  useEffect(() => {
    const tab = String(router.query.tab || '').toLowerCase()
    if (tab === 'aws') setView('aws')
    else if (tab === 'providers') setView('providers')
  }, [router.query.tab])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    const list = nodes.filter((n) => {
      if (statusFilter === 'online' && !n.connected) return false
      if (statusFilter !== 'all' && statusFilter !== 'online' && n.state !== statusFilter) return false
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

    const rankState = (n: any) => (n.connected ? (n.state === 'busy' ? 0 : n.state === 'idle' || n.state === 'online' ? 1 : 2) : 3)
    return list.slice().sort((a, b) => {
      let cmp = 0
      if (sortBy === 'state') cmp = rankState(a) - rankState(b)
      else if (sortBy === 'name') cmp = String(a.device_name || '').localeCompare(String(b.device_name || ''))
      else if (sortBy === 'ram') cmp = (b.hardware?.ram_total_gb || 0) - (a.hardware?.ram_total_gb || 0)
      else if (sortBy === 'cpu') cmp = (b.hardware?.cpu_load_pct || 0) - (a.hardware?.cpu_load_pct || 0)
      else if (sortBy === 'heartbeat') cmp = String(b.last_heartbeat || '').localeCompare(String(a.last_heartbeat || ''))
      return sortAsc ? cmp : -cmp
    })
  }, [nodes, query, statusFilter, sortBy, sortAsc])

  const pageSize = 10
  const currentPage = Math.min(page, Math.max(1, Math.ceil(filtered.length / pageSize)))
  const paged = filtered.slice((currentPage - 1) * pageSize, currentPage * pageSize)

  const toggleSort = (key: SortKey) => {
    if (sortBy === key) setSortAsc(!sortAsc)
    else {
      setSortBy(key)
      setSortAsc(true)
    }
  }

  async function executeControl(type: 'ping' | 'pause' | 'resume' | 'disconnect', node: any) {
    setBusyNode(node.node_id)
    try {
      const res = await apiRequest(`/api/admin/nodes/${encodeURIComponent(node.node_id)}/${type}`, {
        method: 'POST',
      })
      setActionResult({
        tone: 'neutral',
        title: `${type.toUpperCase()} executed on ${node.device_name || node.node_id}`,
        detail: JSON.stringify(res),
      })
      await refreshAll()
      if (selected?.node_id === node.node_id && type === 'disconnect') {
        setSelected(null)
      }
    } catch (err: any) {
      setActionResult({
        tone: 'danger',
        title: `Action failed for ${node.node_id}`,
        detail: err?.message || 'Backend error',
      })
    } finally {
      setBusyNode('')
      setConfirmAction(null)
    }
  }

  const onlineCount = nodes.filter((n) => n.connected).length
  const workingCount = nodes.filter((n) => n.connected && n.state === 'busy').length
  const pausedCount = nodes.filter((n) => n.connected && n.state === 'paused').length

  return (
    <AdminLayout
      title="Device Management"
      subtitle="Inspect registered provider hardware, network locations, live telemetry, and control node scheduling."
      actions={
        <button className="button secondary" onClick={() => void refreshAll()}>
          Refresh Fleet
        </button>
      }
    >
      <ErrorNotice error={error} onRetry={() => void refreshAll()} />

      <div className="view-tabs" role="tablist" aria-label="Device views">
        <button
          type="button"
          role="tab"
          aria-selected={view === 'all'}
          className={`view-tab ${view === 'all' ? 'active' : ''}`}
          onClick={() => setView('all')}
        >
          <Icon name="grid" size={14} />
          All Devices &amp; AWS Fleet
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={view === 'aws'}
          className={`view-tab ${view === 'aws' ? 'active' : ''}`}
          onClick={() => setView('aws')}
        >
          <Icon name="cloud" size={14} />
          AWS EC2 Fleet (SSH)
          {awsSummary.total > 0 && (
            <span className="view-tab-count">
              {awsSummary.running}/{awsSummary.total}
            </span>
          )}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={view === 'providers'}
          className={`view-tab ${view === 'providers' ? 'active' : ''}`}
          onClick={() => setView('providers')}
        >
          <Icon name="nodes" size={14} />
          Registered Providers
          <span className="view-tab-count">
            {onlineCount}/{nodes.length}
          </span>
        </button>
      </div>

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

      {(view === 'all' || view === 'aws') && <AwsFleetPanel onCountChange={setAwsSummary} />}

      {(view === 'all' || view === 'providers') && (
        <>
          <div className="metrics">
        <div className="metric">
          <div className="metric-label"><span>Total Registered</span></div>
          <div className="metric-value">{nodes.length}</div>
          <small>Known provider identities</small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Online Connected</span></div>
          <div className="metric-value">{onlineCount}</div>
          <small>{nodes.filter((n) => n.connected && n.network_mode === 'LAN').length} LAN · {nodes.filter((n) => n.connected && n.network_mode === 'WAN').length} WAN</small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Working</span></div>
          <div className="metric-value">{workingCount}</div>
          <small>Currently executing chunks or layers</small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Paused / Offline</span></div>
          <div className="metric-value">{pausedCount} / {nodes.length - onlineCount}</div>
          <small>Paused nodes excluded from new tasks</small>
        </div>
      </div>

      <Section title="Compute Providers" note="Click a column header to sort or inspect a device for full hardware and administrative controls.">
        <Toolbar
          query={query}
          setQuery={(v) => {
            setQuery(v)
            setPage(1)
          }}
          filter={statusFilter}
          setFilter={(v) => {
            setStatusFilter(v)
            setPage(1)
          }}
          placeholder="Search device name, node ID, IP, CPU, GPU, or location…"
          filters={[
            { value: 'all', label: 'All statuses' },
            { value: 'online', label: 'Online (connected)' },
            { value: 'idle', label: 'Idle' },
            { value: 'busy', label: 'Working' },
            { value: 'paused', label: 'Paused' },
            { value: 'offline', label: 'Offline' },
            { value: 'revoked', label: 'Revoked' },
          ]}
        />

        {!nodes.length && !error ? (
          <Skeleton rows={5} />
        ) : !filtered.length ? (
          <Empty title="No matching devices" icon="nodes">
            Adjust your search or status filter, or connect a compute provider node.
          </Empty>
        ) : (
          <>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>
                      <button className="sort-button" onClick={() => toggleSort('name')}>
                        Device &amp; Node ID {sortBy === 'name' ? (sortAsc ? '↑' : '↓') : ''}
                      </button>
                    </th>
                    <th>
                      <button className="sort-button" onClick={() => toggleSort('state')}>
                        Status {sortBy === 'state' ? (sortAsc ? '↑' : '↓') : ''}
                      </button>
                    </th>
                    <th>IP &amp; Location</th>
                    <th>
                      <button className="sort-button" onClick={() => toggleSort('ram')}>
                        CPU / RAM {sortBy === 'ram' ? (sortAsc ? '↑' : '↓') : ''}
                      </button>
                    </th>
                    <th>GPU / VRAM</th>
                    <th>Bandwidth (DL / UL)</th>
                    <th>
                      <button className="sort-button" onClick={() => toggleSort('heartbeat')}>
                        Last Heartbeat {sortBy === 'heartbeat' ? (sortAsc ? '↑' : '↓') : ''}
                      </button>
                    </th>
                    <th>Controls</th>
                  </tr>
                </thead>
                <tbody>
                  {paged.map((n) => {
                    const hw = n.hardware || {}
                    return (
                      <tr key={n.node_id}>
                        <td>
                          <strong>{n.device_name || 'Provider Node'}</strong>
                          <small className="mono">{n.node_id}</small>
                        </td>
                        <td>
                          <StatusBadge status={n.state} />
                          <small>
                            {n.network_mode || 'N/A'} {n.latency_ms != null ? `· ${n.latency_ms}ms` : ''}
                          </small>
                        </td>
                        <td>
                          <span className="mono">{n.ip_address || 'N/A'}</span>
                          <small>{n.geo?.label || 'Not Available'}</small>
                        </td>
                        <td>
                          <span>
                            {hw.cpu_cores != null ? `${hw.cpu_cores} cores` : 'N/A'} ·{' '}
                            {hw.cpu_load_pct != null ? `${formatNumber(hw.cpu_load_pct, 1)}%` : 'N/A'}
                          </span>
                          <small>
                            {hw.free_ram_gb != null && hw.ram_total_gb != null
                              ? `${formatNumber(hw.free_ram_gb, 1)} / ${formatNumber(hw.ram_total_gb, 1)} GB free`
                              : hw.ram_total_gb != null
                              ? `${formatNumber(hw.ram_total_gb, 1)} GB total`
                              : 'N/A'}
                          </small>
                        </td>
                        <td>
                          <span>{hw.gpu_model || 'None / CPU only'}</span>
                          <small>
                            {hw.vram_mib ? `${Math.round(hw.vram_mib / 1024)} GB VRAM (${hw.cuda_available ? 'CUDA' : 'No CUDA'})` : '0 GB VRAM'}
                          </small>
                        </td>
                        <td>
                          <span>↓ {formatBps(n.download_bps)}</span>
                          <small>↑ {formatBps(n.upload_bps)}</small>
                        </td>
                        <td>
                          <span>{n.control_age_seconds != null ? `${n.control_age_seconds}s ago` : 'Offline'}</span>
                          <small>{formatDate(n.last_heartbeat)}</small>
                        </td>
                        <td>
                          <div className="inline-actions">
                            <button className="button small secondary" onClick={() => setSelected(n)}>
                              Inspect
                            </button>
                            <button
                              className="button small secondary"
                              disabled={!n.connected || busyNode === n.node_id}
                              onClick={() => void executeControl('ping', n)}
                            >
                              Ping
                            </button>
                            {n.state === 'paused' ? (
                              <button
                                className="button small secondary"
                                disabled={!n.connected || busyNode === n.node_id}
                                onClick={() => setConfirmAction({ type: 'resume', node: n })}
                              >
                                Resume
                              </button>
                            ) : (
                              <button
                                className="button small secondary"
                                disabled={!n.connected || busyNode === n.node_id}
                                onClick={() => setConfirmAction({ type: 'pause', node: n })}
                              >
                                Pause
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
            <Pagination page={currentPage} setPage={setPage} total={filtered.length} size={pageSize} />
          </>
        )}
      </Section>
        </>
      )}

      <Modal
        isOpen={Boolean(selected)}
        onClose={() => setSelected(null)}
        title={selected?.device_name || 'Device Details'}
        subtitle={selected?.node_id}
        maxWidth="780px"
      >
        {selected && (
          <div>
            <div className="inline-actions" style={{ justifyContent: 'space-between', marginBottom: 20 }}>
              <div className="inline-actions">
                <StatusBadge status={selected.state} />
                <CopyButton value={selected.node_id} label="Copy Node ID" />
              </div>
              <div className="inline-actions">
                <button
                  className="button small secondary"
                  disabled={!selected.connected || busyNode === selected.node_id}
                  onClick={() => void executeControl('ping', selected)}
                >
                  Ping Node
                </button>
                <button
                  className="button small secondary"
                  disabled={!selected.connected || busyNode === selected.node_id}
                  onClick={() =>
                    setConfirmAction({
                      type: selected.state === 'paused' ? 'resume' : 'pause',
                      node: selected,
                    })
                  }
                >
                  {selected.state === 'paused' ? 'Resume Tasks' : 'Pause Tasks'}
                </button>
                <button
                  className="button small danger"
                  disabled={!selected.connected || busyNode === selected.node_id}
                  onClick={() => setConfirmAction({ type: 'disconnect', node: selected })}
                >
                  Disconnect
                </button>
              </div>
            </div>

            <dl className="detail-grid">
              <div><dt>IP Address</dt><dd className="mono">{selected.ip_address || 'N/A'}</dd></div>
              <div><dt>Geographic Location</dt><dd>{selected.geo?.label || 'Not Available'}</dd></div>
              <div><dt>Network Mode / Latency</dt><dd>{selected.network_mode || 'N/A'} · {selected.latency_ms != null ? `${selected.latency_ms}ms` : 'N/A'}</dd></div>
              <div><dt>Last Heartbeat</dt><dd>{formatDate(selected.last_heartbeat)} {selected.control_age_seconds != null ? `(${selected.control_age_seconds}s ago)` : ''}</dd></div>
              <div><dt>CPU Model &amp; Cores</dt><dd>{selected.hardware?.cpu_model || 'N/A'} ({selected.hardware?.cpu_cores ?? 'N/A'} logical / {selected.hardware?.physical_cores ?? 'N/A'} physical)</dd></div>
              <div><dt>CPU Load</dt><dd>{selected.hardware?.cpu_load_pct != null ? `${selected.hardware.cpu_load_pct}%` : 'N/A'}</dd></div>
              <div><dt>Memory (Free / Total / Limit)</dt><dd>{selected.hardware?.free_ram_gb ?? 'N/A'} GB / {selected.hardware?.ram_total_gb ?? 'N/A'} GB (limit {selected.hardware?.memory_limit_gb ?? 'N/A'} GB)</dd></div>
              <div><dt>Disk Free</dt><dd>{selected.hardware?.disk_free_gb != null ? `${selected.hardware.disk_free_gb} GB` : 'N/A'}</dd></div>
              <div><dt>GPU &amp; VRAM</dt><dd>{selected.hardware?.gpu_model || 'None'} · {selected.hardware?.vram_mib ?? 0} MiB total / {selected.hardware?.gpu_free_mib ?? 0} MiB free</dd></div>
              <div><dt>Docker &amp; Petals Runtime</dt><dd>Docker: {selected.hardware?.docker_ok ? 'Ready' : 'Unavailable'} · Petals Image: {selected.hardware?.petals_image_ready ? 'Installed' : 'Not installed'}</dd></div>
              <div><dt>Bandwidth (DL / UL)</dt><dd>↓ {formatBps(selected.download_bps)} · ↑ {formatBps(selected.upload_bps)}</dd></div>
              <div><dt>Host Uptime &amp; Work</dt><dd>{formatUptime(selected.hardware?.uptime_seconds)} · {selected.tasks_completed} tasks · {formatNumber(selected.credits_earned, 2)} credits</dd></div>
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
