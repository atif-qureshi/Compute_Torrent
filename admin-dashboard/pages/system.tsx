import React, { useState } from 'react'
import AdminLayout from '../components/AdminLayout'
import StatusBadge from '../components/StatusBadge'
import { ConfirmDialog, Empty, ErrorNotice, Section } from '../components/UI'
import { useAdmin } from '../lib/adminContext'
import { apiRequest, formatUptime } from '../lib/api'

export default function SystemHealthPage() {
  const { overview, nodes, tasksData, wsState, error, refreshAll } = useAdmin()
  const [selectedNodeIds, setSelectedNodeIds] = useState<string[]>([])
  const [actionResult, setActionResult] = useState<any>(null)
  const [actionError, setActionError] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirmState, setConfirmState] = useState<{
    title: string
    message: string
    confirmLabel: string
    danger?: boolean
    run: () => Promise<void>
  } | null>(null)

  const sys = overview?.system || {}
  const qh = overview?.queue_health || tasksData?.queue_health || {}
  const schedulerPaused = Boolean(sys.scheduler_paused)
  const failedTasks = (Array.isArray(tasksData?.items) ? tasksData.items : []).filter((t: any) => t.can_retry)

  const toggleSelect = (id: string) => {
    setSelectedNodeIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  async function runAction(fn: () => Promise<any>) {
    setBusy(true)
    setActionError('')
    try {
      const res = await fn()
      setActionResult(res)
      await refreshAll()
    } catch (err: any) {
      setActionError(err?.message || 'Action failed')
    } finally {
      setBusy(false)
      setConfirmState(null)
    }
  }

  return (
    <AdminLayout
      title="System Health &amp; Admin Controls"
      subtitle="Inspect backend, WebSocket, database, and queue diagnostics, and execute confirmed cluster-wide operations."
      actions={
        <button className="button secondary" onClick={() => void refreshAll()}>
          Re-check Health
        </button>
      }
    >
      <ErrorNotice error={error || actionError} onRetry={() => void refreshAll()} />

      {actionResult && (
        <div className="notice neutral" role="status">
          <div style={{ width: '100%' }}>
            <strong>Backend action response</strong>
            <pre className="log" style={{ marginTop: 8 }}>{JSON.stringify(actionResult, null, 2)}</pre>
          </div>
          <button className="button small secondary" onClick={() => setActionResult(null)}>
            Clear
          </button>
        </div>
      )}

      <div className="grid-equal">
        <Section title="Infrastructure Health" note="Live coordinator checks without synthetic probes.">
          <div className="list-row">
            <span>Coordinator Process</span>
            <StatusBadge status={sys.status || 'unavailable'} />
          </div>
          <div className="list-row">
            <span>Coordinator Uptime</span>
            <strong>{formatUptime(sys.uptime_seconds)}</strong>
          </div>
          <div className="list-row">
            <span>PostgreSQL Database</span>
            <StatusBadge
              status={sys.database?.connected ? 'healthy' : 'unavailable'}
              label={sys.database?.connected ? `Healthy (${sys.database?.latency_ms ?? 0}ms)` : sys.database?.mode || 'Unavailable'}
            />
          </div>
          <div className="list-row">
            <span>Admin WebSocket Stream</span>
            <StatusBadge status={wsState} />
          </div>
          <div className="list-row">
            <span>Petals Model Gateway</span>
            <StatusBadge status={sys.petals_gateway?.status || 'unavailable'} />
          </div>
          <div className="list-row">
            <span>Swarm Overlay (WebTorrent / libp2p)</span>
            <StatusBadge
              status={sys.swarm_overlay?.status || 'unavailable'}
              label={
                sys.swarm_overlay?.status && sys.swarm_overlay.status !== 'unavailable'
                  ? `${sys.swarm_overlay.status} (${sys.swarm_overlay.connected_peers ?? 0} peers)`
                  : 'Unavailable'
              }
            />
          </div>
        </Section>

        <Section title="Global Controls &amp; Queue Health" note="Administrative actions require explicit confirmation and write directly to the coordinator.">
          <div className="list-row">
            <div>
              <strong>Task Assignment Scheduler</strong>
              <p>{schedulerPaused ? 'Global assignment is currently paused.' : 'Scheduler is actively dispatching work to idle nodes.'}</p>
            </div>
            <button
              className={`button small ${schedulerPaused ? '' : 'danger'}`}
              disabled={busy}
              onClick={() =>
                setConfirmState({
                  title: schedulerPaused ? 'Resume Global Task Assignment?' : 'Pause Global Task Assignment?',
                  message: schedulerPaused
                    ? 'Resume assigning queued GGUF chunks and distributed model jobs across idle providers?'
                    : 'Halt all new GGUF chunk dispatches and distributed model job submissions until resumed?',
                  confirmLabel: schedulerPaused ? 'Resume Scheduler' : 'Pause Scheduler',
                  danger: !schedulerPaused,
                  run: () => runAction(() => apiRequest(`/api/admin/scheduler/${schedulerPaused ? 'resume' : 'pause'}`, { method: 'POST' })),
                })
              }
            >
              {schedulerPaused ? 'Resume Global Assignment' : 'Pause Global Assignment'}
            </button>
          </div>

          <div className="list-row">
            <div>
              <strong>Broadcast Ping &amp; Sync</strong>
              <p>Send a live control ping frame across all {sys.active_seeder_ws ?? 0} connected provider WebSockets.</p>
            </div>
            <button
              className="button small secondary"
              disabled={busy}
              onClick={() => void runAction(() => apiRequest('/api/admin/ping-all', { method: 'POST' }))}
            >
              Broadcast Ping
            </button>
          </div>

          <div className="list-row">
            <div>
              <strong>Queue Diagnostics</strong>
              <p>
                Queued: {qh.queued_count ?? 0} · Active: {qh.active_count ?? 0} · Failed: {qh.failed_count ?? 0} · Petals slot:{' '}
                {qh.distributed_slot_busy ? 'Busy' : 'Idle'}
              </p>
            </div>
            <StatusBadge status={(qh.failed_count ?? 0) > 0 ? 'paused' : 'healthy'} label={`${qh.queued_count ?? 0} queued`} />
          </div>
        </Section>
      </div>

      <Section
        title="Batch Node Controls"
        note="Select connected nodes to pause, resume, or disconnect together."
        action={
          <div className="inline-actions">
            <button
              className="button small secondary"
              disabled={!selectedNodeIds.length || busy}
              onClick={() =>
                setConfirmState({
                  title: `Pause ${selectedNodeIds.length} Selected Node(s)?`,
                  message: `Pause task assignment for: ${selectedNodeIds.join(', ')}`,
                  confirmLabel: 'Pause Selected',
                  run: () =>
                    runAction(async () => {
                      const out = []
                      for (const id of selectedNodeIds) {
                        out.push(await apiRequest(`/api/admin/nodes/${encodeURIComponent(id)}/pause`, { method: 'POST' }))
                      }
                      return { action: 'batch_pause', results: out }
                    }),
                })
              }
            >
              Pause Selected ({selectedNodeIds.length})
            </button>
            <button
              className="button small secondary"
              disabled={!selectedNodeIds.length || busy}
              onClick={() =>
                setConfirmState({
                  title: `Resume ${selectedNodeIds.length} Selected Node(s)?`,
                  message: `Resume task assignment for: ${selectedNodeIds.join(', ')}`,
                  confirmLabel: 'Resume Selected',
                  run: () =>
                    runAction(async () => {
                      const out = []
                      for (const id of selectedNodeIds) {
                        out.push(await apiRequest(`/api/admin/nodes/${encodeURIComponent(id)}/resume`, { method: 'POST' }))
                      }
                      return { action: 'batch_resume', results: out }
                    }),
                })
              }
            >
              Resume Selected
            </button>
            <button
              className="button small danger"
              disabled={!selectedNodeIds.length || busy}
              onClick={() =>
                setConfirmState({
                  title: `Disconnect ${selectedNodeIds.length} Selected Node(s)?`,
                  message: `Close active WebSocket sessions for: ${selectedNodeIds.join(', ')}`,
                  confirmLabel: 'Disconnect Selected',
                  danger: true,
                  run: () =>
                    runAction(async () => {
                      const out = []
                      for (const id of selectedNodeIds) {
                        out.push(await apiRequest(`/api/admin/nodes/${encodeURIComponent(id)}/disconnect`, { method: 'POST' }))
                      }
                      setSelectedNodeIds([])
                      return { action: 'batch_disconnect', results: out }
                    }),
                })
              }
            >
              Disconnect Selected
            </button>
          </div>
        }
      >
        {!nodes.filter((n) => n.connected).length ? (
          <Empty title="No connected nodes" icon="nodes">
            Connect provider nodes to execute batch pause, resume, or disconnect actions.
          </Empty>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Select</th>
                  <th>Device</th>
                  <th>Node ID</th>
                  <th>Status</th>
                  <th>Network</th>
                </tr>
              </thead>
              <tbody>
                {nodes
                  .filter((n) => n.connected)
                  .map((n) => (
                    <tr key={n.node_id}>
                      <td>
                        <input
                          type="checkbox"
                          checked={selectedNodeIds.includes(n.node_id)}
                          onChange={() => toggleSelect(n.node_id)}
                          aria-label={`Select ${n.node_id}`}
                          style={{ width: 'auto' }}
                        />
                      </td>
                      <td><strong>{n.device_name}</strong></td>
                      <td className="mono">{n.node_id}</td>
                      <td><StatusBadge status={n.state} /></td>
                      <td>{n.network_mode || 'N/A'} · {n.ip_address || 'N/A'}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <Section title="Retry Failed Tasks" note="Failed or cancelled jobs eligible for backend retry.">
        {!failedTasks.length ? (
          <Empty title="No failed tasks to retry" icon="check">
            All recorded GGUF tasks and distributed jobs completed cleanly or remain active.
          </Empty>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Task ID</th>
                  <th>Model</th>
                  <th>Type</th>
                  <th>Error</th>
                  <th>Action</th>
                </tr>
              </thead>
              <tbody>
                {failedTasks.slice(0, 15).map((t: any) => (
                  <tr key={t.task_id}>
                    <td className="mono">{t.task_id}</td>
                    <td>{t.model_name || 'N/A'}</td>
                    <td>{t.task_type}</td>
                    <td>{t.error || t.status}</td>
                    <td>
                      <button
                        className="button small"
                        disabled={busy}
                        onClick={() =>
                          setConfirmState({
                            title: 'Retry Failed Task?',
                            message: `Re-submit task ${t.task_id} (${t.model_name || t.task_type}) on the backend?`,
                            confirmLabel: 'Retry Task',
                            run: () => runAction(() => apiRequest(`/api/admin/tasks/${encodeURIComponent(t.task_id)}/retry`, { method: 'POST' })),
                          })
                        }
                      >
                        Retry
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <ConfirmDialog
        isOpen={Boolean(confirmState)}
        title={confirmState?.title || ''}
        message={confirmState?.message || ''}
        confirmLabel={confirmState?.confirmLabel || 'Confirm'}
        danger={confirmState?.danger}
        busy={busy}
        onCancel={() => setConfirmState(null)}
        onConfirm={() => {
          if (confirmState) void confirmState.run()
        }}
      />
    </AdminLayout>
  )
}
