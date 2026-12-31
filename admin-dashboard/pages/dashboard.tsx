import React from 'react'
import Link from 'next/link'
import AdminLayout from '../components/AdminLayout'
import StatusBadge from '../components/StatusBadge'
import { Empty, ErrorNotice, Section, Skeleton } from '../components/UI'
import { TrendChart } from '../components/Charts'
import { useAdmin } from '../lib/adminContext'
import { formatBps, formatDate, formatNumber, formatTimeOnly, formatUptime } from '../lib/api'

export default function DashboardOverview() {
  const { overview, nodes, tasksData, analytics, logs, wsState, error, refreshAll } = useAdmin()

  const devices = overview?.devices || {}
  const tasks = overview?.tasks || {}
  const bw = overview?.bandwidth || {}
  const sys = overview?.system || {}

  const history = Array.isArray(analytics?.history) ? analytics.history : []
  const recentTasks = Array.isArray(tasksData?.items) ? tasksData.items.slice(0, 6) : []
  const recentLogs = logs.slice(-8).reverse()

  return (
    <AdminLayout
      title="Overview"
      subtitle="Live coordinator health, fleet availability, active execution pipelines, and reported bandwidth."
      actions={
        <>
          <Link href="/devices" className="button secondary">
            Manage Devices
          </Link>
          <Link href="/system" className="button">
            System Controls
          </Link>
        </>
      }
    >
      <ErrorNotice error={error} onRetry={() => void refreshAll()} />

      {sys.scheduler_paused && (
        <div className="notice warning" role="status">
          <div>
            <strong>Global task assignment is paused</strong>
            <p>Pending tasks and distributed layer jobs will wait until resumed in System Health &amp; Controls.</p>
          </div>
          <Link href="/system" className="button small secondary">
            Resume Scheduler
          </Link>
        </div>
      )}

      <div className="metrics">
        <div className="metric">
          <div className="metric-label">
            <span>Registered Devices</span>
            <span>Fleet</span>
          </div>
          <div className="metric-value">{formatNumber(devices.total)}</div>
          <small>
            {formatNumber(devices.online)} online ({formatNumber(devices.idle)} idle · {formatNumber(devices.working)} working · {formatNumber(devices.offline)} offline)
          </small>
        </div>

        <div className="metric">
          <div className="metric-label">
            <span>Execution Tasks</span>
            <span>Queue &amp; Active</span>
          </div>
          <div className="metric-value">{formatNumber((tasks.active ?? 0) + (tasks.queued ?? 0))}</div>
          <small>
            {formatNumber(tasks.active)} active · {formatNumber(tasks.queued)} queued · {formatNumber(tasks.completed)} done · {formatNumber(tasks.failed)} failed
          </small>
        </div>

        <div className="metric">
          <div className="metric-label">
            <span>Aggregate Bandwidth</span>
            <span>Live Reported</span>
          </div>
          <div className="metric-value compact">
            {bw.aggregate_download_bps != null || bw.aggregate_upload_bps != null
              ? <><span>↓ {formatBps(bw.aggregate_download_bps)}</span> <span>↑ {formatBps(bw.aggregate_upload_bps)}</span></>
              : 'N/A'}
          </div>
          <small>
            {bw.reporting_download_nodes || bw.reporting_upload_nodes
              ? `Reported by ${bw.reporting_download_nodes || 0} DL / ${bw.reporting_upload_nodes || 0} UL node(s)`
              : 'Providers only report DL speed during weight transfers'}
          </small>
        </div>

        <div className="metric">
          <div className="metric-label">
            <span>Coordinator Uptime</span>
            <StatusBadge status={sys.status || 'unavailable'} />
          </div>
          <div className="metric-value compact">
            {formatUptime(sys.uptime_seconds)}
          </div>
          <small>
            DB: {sys.database?.connected ? `PostgreSQL (${sys.database?.latency_ms ?? 0}ms)` : sys.database?.mode || 'N/A'} · WS: {wsState}
          </small>
        </div>
      </div>

      <div className="grid-two">
        <Section
          title="Live Cluster Activity"
          note="Real-time online devices and active tasks sampled by coordinator."
          action={
            <Link href="/analytics" className="text-link">
              Full Analytics
            </Link>
          }
        >
          <TrendChart
            data={history}
            series={[
              { key: 'online_devices', label: 'Online Devices', color: 'var(--chart-1)' },
              { key: 'working_devices', label: 'Working Devices', color: 'var(--chart-2)' },
              { key: 'active_tasks', label: 'Active Tasks', color: 'var(--chart-3)' },
            ]}
          />
        </Section>

        <Section
          title="Backend Services"
          note="Live control plane and subsystem health."
          action={
            <Link href="/system" className="text-link">
              Health &amp; Controls
            </Link>
          }
        >
          <div className="list-row">
            <span>Orchestrator API</span>
            <StatusBadge status={sys.status || 'unavailable'} />
          </div>
          <div className="list-row">
            <span>PostgreSQL Database</span>
            <StatusBadge
              status={sys.database?.connected ? 'healthy' : 'unavailable'}
              label={sys.database?.connected ? `Connected (${sys.database?.latency_ms ?? 0}ms)` : 'Unavailable'}
            />
          </div>
          <div className="list-row">
            <span>Petals Model Gateway</span>
            <StatusBadge status={sys.petals_gateway?.status || 'unavailable'} />
          </div>
          <div className="list-row">
            <span>Swarm Overlay (libp2p)</span>
            <StatusBadge
              status={sys.swarm_overlay?.status || 'unavailable'}
              label={
                sys.swarm_overlay?.status && sys.swarm_overlay.status !== 'unavailable'
                  ? `${sys.swarm_overlay.status} (${sys.swarm_overlay.connected_peers ?? 0} peers)`
                  : 'Unavailable'
              }
            />
          </div>
          <div className="list-row">
            <span>Admin WebSocket Stream</span>
            <StatusBadge status={wsState} />
          </div>
        </Section>
      </div>

      <div className="grid-equal">
        <Section
          title="Recent Tasks &amp; Jobs"
          note="Latest GGUF chunk tasks and distributed layer runs."
          action={
            <Link href="/tasks" className="text-link">
              View all tasks
            </Link>
          }
        >
          {!tasksData ? (
            <Skeleton rows={4} />
          ) : !recentTasks.length ? (
            <Empty title="No tasks recorded">Tasks submitted through the portal will appear here in real time.</Empty>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Task</th>
                    <th>Type</th>
                    <th>State</th>
                    <th>Progress</th>
                  </tr>
                </thead>
                <tbody>
                  {recentTasks.map((t: any) => (
                    <tr key={t.task_id}>
                      <td>
                        <strong>{t.model_name || t.task_id}</strong>
                        <small className="mono">{String(t.task_id).slice(0, 12)}</small>
                      </td>
                      <td>{t.task_type === 'distributed_layers' ? 'Distributed Layers' : 'GGUF Chunks'}</td>
                      <td>
                        <StatusBadge status={t.status} />
                      </td>
                      <td>{t.progress_pct != null ? `${t.progress_pct}%` : 'N/A'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Section>

        <Section
          title="Live Event Feed"
          note="Latest events received over /ws/admin."
          action={
            <Link href="/logs" className="text-link">
              Open Console
            </Link>
          }
        >
          {!recentLogs.length ? (
            <Empty title="No events yet" icon="terminal">
              Provider connections, heartbeats, and execution events will stream here automatically.
            </Empty>
          ) : (
            <div>
              {recentLogs.map((evt) => (
                <div className="list-row" key={evt.id}>
                  <div style={{ minWidth: 0 }}>
                    <strong style={{ fontSize: 'var(--text-sm)', display: 'block' }}>{evt.message}</strong>
                    <small>
                      {formatTimeOnly(evt.timestamp)} · {evt.category}
                      {evt.node_id ? ` · ${evt.node_id}` : ''}
                    </small>
                  </div>
                  <StatusBadge
                    status={evt.level === 'ERROR' ? 'failed' : evt.level === 'WARNING' ? 'paused' : 'healthy'}
                    label={evt.level}
                    showDot={false}
                  />
                </div>
              ))}
            </div>
          )}
        </Section>
      </div>
    </AdminLayout>
  )
}
