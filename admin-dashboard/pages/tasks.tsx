import React, { useMemo, useState } from 'react'
import AdminLayout from '../components/AdminLayout'
import Modal from '../components/Modal'
import StatusBadge from '../components/StatusBadge'
import { ConfirmDialog, CopyButton, Empty, ErrorNotice, Pagination, Section, Skeleton, Toolbar } from '../components/UI'
import { useAdmin } from '../lib/adminContext'
import { apiRequest, formatDate, formatNumber } from '../lib/api'

export default function TasksPage() {
  const { tasksData, error, refreshAll } = useAdmin()
  const [query, setQuery] = useState('')
  const [stateFilter, setStateFilter] = useState('all')
  const [page, setPage] = useState(1)
  const [selected, setSelected] = useState<any>(null)
  const [retryTarget, setRetryTarget] = useState<any>(null)
  const [retrying, setRetrying] = useState(false)
  const [actionNotice, setActionNotice] = useState<{ tone: 'neutral' | 'danger'; title: string; detail: string } | null>(null)

  const items = Array.isArray(tasksData?.items) ? tasksData.items : []
  const summary = tasksData?.summary || {}
  const qh = tasksData?.queue_health || {}

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return items.filter((t: any) => {
      if (stateFilter !== 'all' && t.normalized_state !== stateFilter) return false
      if (!q) return true
      const hay = [
        t.task_id,
        t.model_name,
        t.task_type,
        t.status,
        ...(t.assigned_nodes || []),
      ]
        .filter(Boolean)
        .join(' ')
        .toLowerCase()
      return hay.includes(q)
    })
  }, [items, query, stateFilter])

  const pageSize = 10
  const currentPage = Math.min(page, Math.max(1, Math.ceil(filtered.length / pageSize)))
  const paged = filtered.slice((currentPage - 1) * pageSize, currentPage * pageSize)

  async function confirmRetry() {
    if (!retryTarget) return
    setRetrying(true)
    try {
      const res = await apiRequest(`/api/admin/tasks/${encodeURIComponent(retryTarget.task_id)}/retry`, {
        method: 'POST',
      })
      setActionNotice({
        tone: 'neutral',
        title: `Retry triggered for ${retryTarget.task_id}`,
        detail: JSON.stringify(res),
      })
      setRetryTarget(null)
      setSelected(null)
      await refreshAll()
    } catch (err: any) {
      setActionNotice({
        tone: 'danger',
        title: `Retry failed for ${retryTarget.task_id}`,
        detail: err?.message || 'Unable to retry task',
      })
      setRetryTarget(null)
    } finally {
      setRetrying(false)
    }
  }

  return (
    <AdminLayout
      title="Task & Execution Monitoring"
      subtitle="Track GGUF prompt chunks and distributed Petals Transformer layer jobs, verification verdicts, and queue health."
      actions={
        <button className="button secondary" onClick={() => void refreshAll()}>
          Refresh Tasks
        </button>
      }
    >
      <ErrorNotice error={error} onRetry={() => void refreshAll()} />

      {actionNotice && (
        <div className={`notice ${actionNotice.tone}`} role="status">
          <div>
            <strong>{actionNotice.title}</strong>
            <p className="mono">{actionNotice.detail}</p>
          </div>
          <button className="button small secondary" onClick={() => setActionNotice(null)}>
            Dismiss
          </button>
        </div>
      )}

      <div className="metrics">
        <div className="metric">
          <div className="metric-label"><span>Queued Tasks</span></div>
          <div className="metric-value">{formatNumber(summary.queued ?? 0)}</div>
          <small>Scheduler: {qh.scheduler_paused ? 'Paused' : 'Active'}</small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Processing &amp; Verifying</span></div>
          <div className="metric-value">{formatNumber((summary.processing ?? 0) + (summary.verifying ?? 0))}</div>
          <small>{formatNumber(summary.verifying ?? 0)} currently verifying · Petals slot {qh.distributed_slot_busy ? 'occupied' : 'free'}</small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Completed</span></div>
          <div className="metric-value">{formatNumber(summary.completed ?? 0)}</div>
          <small>Verified &amp; finished runs</small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Failed / Cancelled</span></div>
          <div className="metric-value">{formatNumber((summary.failed ?? 0) + (summary.cancelled ?? 0))}</div>
          <small>{formatNumber(summary.failed ?? 0)} failed · {formatNumber(summary.cancelled ?? 0)} cancelled</small>
        </div>
      </div>

      <Section title="Execution Queue &amp; History" note="Unified stream of GGUF inference tasks and distributed Transformer layer pipelines.">
        <Toolbar
          query={query}
          setQuery={(v) => {
            setQuery(v)
            setPage(1)
          }}
          filter={stateFilter}
          setFilter={(v) => {
            setStateFilter(v)
            setPage(1)
          }}
          placeholder="Search task ID, model, or worker node ID…"
          filters={[
            { value: 'all', label: 'All states' },
            { value: 'queued', label: 'Queued' },
            { value: 'processing', label: 'Processing' },
            { value: 'verifying', label: 'Verifying' },
            { value: 'completed', label: 'Completed' },
            { value: 'failed', label: 'Failed' },
            { value: 'cancelled', label: 'Cancelled' },
          ]}
        />

        {!tasksData ? (
          <Skeleton rows={5} />
        ) : !filtered.length ? (
          <Empty title="No matching tasks" icon="model">
            No tasks matched your filters.
          </Empty>
        ) : (
          <>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Task ID &amp; Model</th>
                    <th>Type</th>
                    <th>Assigned Nodes / Blocks</th>
                    <th>State</th>
                    <th>Progress</th>
                    <th>Duration</th>
                    <th>Created</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {paged.map((t: any) => (
                    <tr key={t.task_id}>
                      <td>
                        <strong>{t.model_name || 'Unnamed model'}</strong>
                        <small className="mono">{t.task_id}</small>
                      </td>
                      <td>{t.task_type === 'distributed_layers' ? 'Distributed Layers' : 'GGUF Chunk'}</td>
                      <td>
                        {t.plan?.length ? (
                          <span>
                            {t.plan.map((p: any) => `${String(p.node_id).slice(0, 12)} [L${p.start}–${p.end - 1}]`).join(', ')}
                          </span>
                        ) : t.assigned_nodes?.length ? (
                          <span className="mono">{t.assigned_nodes.join(', ')}</span>
                        ) : (
                          <span className="muted">Unassigned</span>
                        )}
                      </td>
                      <td>
                        <StatusBadge status={t.normalized_state} label={`${t.normalized_state.toUpperCase()} (${t.status})`} />
                        {t.error && <small style={{ color: 'var(--red)' }}>{String(t.error).slice(0, 65)}</small>}
                      </td>
                      <td style={{ minWidth: 110 }}>
                        <span>{t.progress_pct ?? 0}%</span>
                        <div className="resource-bar">
                          <span style={{ width: `${t.progress_pct ?? 0}%` }} />
                        </div>
                      </td>
                      <td>{t.duration_seconds != null ? `${t.duration_seconds}s` : 'N/A'}</td>
                      <td>{formatDate(t.created_at)}</td>
                      <td>
                        <div className="inline-actions">
                          <button className="button small secondary" onClick={() => setSelected(t)}>
                            Inspect
                          </button>
                          {t.can_retry && (
                            <button className="button small" onClick={() => setRetryTarget(t)}>
                              Retry
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pagination page={currentPage} setPage={setPage} total={filtered.length} size={pageSize} />
          </>
        )}
      </Section>

      <Modal
        isOpen={Boolean(selected)}
        onClose={() => setSelected(null)}
        title={selected?.model_name || 'Task Inspection'}
        subtitle={selected?.task_id}
        maxWidth="820px"
      >
        {selected && (
          <div>
            <div className="inline-actions" style={{ justifyContent: 'space-between', marginBottom: 18 }}>
              <div className="inline-actions">
                <StatusBadge status={selected.normalized_state} />
                <CopyButton value={selected.task_id} label="Copy Task ID" />
              </div>
              {selected.can_retry && (
                <button className="button small" onClick={() => setRetryTarget(selected)}>
                  Retry Failed Task
                </button>
              )}
            </div>

            <dl className="detail-grid" style={{ marginBottom: 20 }}>
              <div><dt>Task Type</dt><dd>{selected.task_type === 'distributed_layers' ? 'Distributed Transformer Layers' : 'GGUF Chunk Inference'}</dd></div>
              <div><dt>Raw Backend Status</dt><dd>{selected.status}</dd></div>
              <div><dt>Duration</dt><dd>{selected.duration_seconds != null ? `${selected.duration_seconds}s` : 'N/A'}</dd></div>
              <div><dt>Verification</dt><dd>{selected.verification || 'N/A'}</dd></div>
              <div><dt>Created At</dt><dd>{formatDate(selected.created_at)}</dd></div>
              <div><dt>Completed At</dt><dd>{formatDate(selected.completed_at)}</dd></div>
            </dl>

            {selected.error && (
              <div className="notice danger" style={{ marginBottom: 18 }}>
                <div>
                  <strong>Failure Reason</strong>
                  <pre className="log" style={{ marginTop: 8 }}>{selected.error}</pre>
                </div>
              </div>
            )}

            {Array.isArray(selected.plan) && selected.plan.length > 0 && (
              <div style={{ marginBottom: 18 }}>
                <h3 style={{ marginBottom: 8 }}>Assigned Transformer Blocks</h3>
                <div className="layer-bar">
                  {selected.plan.map((p: any) => (
                    <span key={p.node_id} style={{ flex: Math.max(1, p.end - p.start) }}>
                      {String(p.node_id).slice(0, 10)} · L{p.start}–{p.end - 1} ({p.device || 'cpu'})
                    </span>
                  ))}
                </div>
              </div>
            )}

            {Array.isArray(selected.chunks) && selected.chunks.length > 0 && (
              <div>
                <h3 style={{ marginBottom: 8 }}>Chunk Execution Breakdown</h3>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Chunk ID</th>
                        <th>Assigned Seeder</th>
                        <th>Status</th>
                        <th>Attempts</th>
                        <th>Failure Reason</th>
                      </tr>
                    </thead>
                    <tbody>
                      {selected.chunks.map((c: any) => (
                        <tr key={c.chunk_id}>
                          <td className="mono">{c.chunk_id}</td>
                          <td className="mono">{c.assigned_to || 'Unassigned'}</td>
                          <td><StatusBadge status={c.status} /></td>
                          <td>{c.attempts ?? 0}</td>
                          <td>{c.failure_reason || '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        )}
      </Modal>

      <ConfirmDialog
        isOpen={Boolean(retryTarget)}
        title="Retry Failed Task?"
        message={`Re-queue ${retryTarget?.task_id} (${retryTarget?.model_name || 'task'}) for worker assignment?`}
        confirmLabel="Retry Task"
        busy={retrying}
        onCancel={() => setRetryTarget(null)}
        onConfirm={() => void confirmRetry()}
      />
    </AdminLayout>
  )
}
