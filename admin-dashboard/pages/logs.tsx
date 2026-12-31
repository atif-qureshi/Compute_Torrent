import React, { useEffect, useMemo, useRef, useState } from 'react'
import AdminLayout from '../components/AdminLayout'
import StatusBadge from '../components/StatusBadge'
import { Empty, ErrorNotice, Section, Toolbar } from '../components/UI'
import { useAdmin } from '../lib/adminContext'
import { formatTimeOnly } from '../lib/api'

export default function LiveLogsPage() {
  const { logs, wsState, streamPaused, setStreamPaused, clearLogsView, error, refreshAll } = useAdmin()
  const [query, setQuery] = useState('')
  const [levelFilter, setLevelFilter] = useState('ALL')
  const [categoryFilter, setCategoryFilter] = useState('ALL')
  const [autoScroll, setAutoScroll] = useState(true)
  const consoleRef = useRef<HTMLDivElement>(null)

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return logs.filter((evt) => {
      if (levelFilter !== 'ALL' && evt.level !== levelFilter) return false
      if (categoryFilter !== 'ALL' && evt.category !== categoryFilter) return false
      if (!q) return true
      const hay = [evt.message, evt.node_id, evt.task_id, evt.category, evt.level, evt.details ? JSON.stringify(evt.details) : '']
        .filter(Boolean)
        .join(' ')
        .toLowerCase()
      return hay.includes(q)
    })
  }, [logs, query, levelFilter, categoryFilter])

  useEffect(() => {
    if (autoScroll && consoleRef.current) {
      consoleRef.current.scrollTop = consoleRef.current.scrollHeight
    }
  }, [filtered, autoScroll])

  return (
    <AdminLayout
      title="Live Output &amp; Logs"
      subtitle="Real-time execution console streaming connections, heartbeats, task assignments, block completions, verification verdicts, and warnings."
      actions={
        <>
          <button className="button secondary" onClick={() => setStreamPaused((p) => !p)}>
            {streamPaused ? 'Resume Stream' : 'Pause Stream'}
          </button>
          <button
            className="button secondary"
            onClick={() => clearLogsView()}
            title="Clears only this browser console view; backend event buffer remains untouched"
          >
            Clear View
          </button>
        </>
      }
    >
      <ErrorNotice error={error} onRetry={() => void refreshAll()} />

      <Section
        title="Coordinator Event Console"
        note={`Showing ${filtered.length} buffered events in view (Clear View only resets this display; backend buffer stays intact).`}
        action={
          <div className="inline-actions">
            <StatusBadge
              status={streamPaused ? 'paused' : wsState}
              label={streamPaused ? 'Stream Paused' : wsState === 'connected' ? 'Streaming Live' : 'Polling Fallback'}
            />
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: 'var(--text-sm)' }}>
              <input
                type="checkbox"
                checked={autoScroll}
                onChange={(e) => setAutoScroll(e.target.checked)}
                style={{ width: 'auto', padding: 0 }}
              />
              Auto-scroll
            </label>
          </div>
        }
      >
        <Toolbar
          query={query}
          setQuery={setQuery}
          filter={levelFilter}
          setFilter={setLevelFilter}
          placeholder="Search message, node ID, task ID, or event metadata…"
          filters={[
            { value: 'ALL', label: 'All levels' },
            { value: 'INFO', label: 'INFO' },
            { value: 'WARNING', label: 'WARNING' },
            { value: 'ERROR', label: 'ERROR' },
            { value: 'DEBUG', label: 'DEBUG (Heartbeats)' },
          ]}
        >
          <select value={categoryFilter} onChange={(e) => setCategoryFilter(e.target.value)} aria-label="Filter by category">
            <option value="ALL">All categories</option>
            <option value="connection">Connections</option>
            <option value="heartbeat">Heartbeats</option>
            <option value="task">Tasks</option>
            <option value="block">Transformer Blocks</option>
            <option value="verification">Verification</option>
            <option value="network">Network</option>
            <option value="admin">Admin Actions</option>
            <option value="system">System</option>
          </select>
        </Toolbar>

        <div className="panel-body">
          {!filtered.length ? (
            <Empty title="No console output in current view" icon="terminal">
              Events appear here in real time as providers connect, send heartbeats, and execute tasks.
            </Empty>
          ) : (
            <div className="console" ref={consoleRef} role="log" aria-live="polite">
              {filtered.map((evt) => (
                <div className="console-line" key={evt.id}>
                  <span className="console-time">{formatTimeOnly(evt.timestamp)}</span>
                  <span className={`console-lvl ${evt.level}`}>{evt.level}</span>
                  <span className="console-cat">{evt.category}</span>
                  <span className="console-msg">
                    {evt.message}
                    {(evt.node_id || evt.task_id) && (
                      <span className="console-meta">
                        {evt.node_id ? `[node:${evt.node_id}]` : ''} {evt.task_id ? `[task:${String(evt.task_id).slice(0, 12)}]` : ''}
                      </span>
                    )}
                  </span>
                </div>
              ))}
            </div>
          )}
        </div>
      </Section>
    </AdminLayout>
  )
}
