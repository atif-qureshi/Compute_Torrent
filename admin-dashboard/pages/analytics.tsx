import React from 'react'
import AdminLayout from '../components/AdminLayout'
import StatusBadge from '../components/StatusBadge'
import { DistributionBars, TrendChart } from '../components/Charts'
import { Empty, ErrorNotice, Section } from '../components/UI'
import { useAdmin } from '../lib/adminContext'
import { formatBps, formatNumber } from '../lib/api'

export default function AnalyticsPage() {
  const { analytics, overview, error, refreshAll } = useAdmin()

  const history = Array.isArray(analytics?.history) ? analytics.history : []
  const dist = analytics?.task_distribution || {}
  const geo = Array.isArray(analytics?.geo_distribution) ? analytics.geo_distribution : []
  const nodeBw = Array.isArray(analytics?.node_bandwidth) ? analytics.node_bandwidth : []

  const bwHistory = history.map((pt: any) => ({
    ...pt,
    dl_kbps: typeof pt.aggregate_download_bps === 'number' ? Number((pt.aggregate_download_bps / 1024).toFixed(2)) : 0,
    ul_kbps: typeof pt.aggregate_upload_bps === 'number' ? Number((pt.aggregate_upload_bps / 1024).toFixed(2)) : 0,
  }))

  return (
    <AdminLayout
      title="Network &amp; Geographic Analytics"
      subtitle="Real telemetry bandwidth rates, active cluster trends, task distribution, and node geography."
      actions={
        <button className="button secondary" onClick={() => void refreshAll()}>
          Refresh Telemetry
        </button>
      }
    >
      <ErrorNotice error={error} onRetry={() => void refreshAll()} />

      <div className="metrics">
        <div className="metric">
          <div className="metric-label"><span>Aggregate Download</span></div>
          <div className="metric-value compact">{formatBps(overview?.bandwidth?.aggregate_download_bps)}</div>
          <small>Active weight &amp; reported NIC download</small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Aggregate Upload</span></div>
          <div className="metric-value compact">{formatBps(overview?.bandwidth?.aggregate_upload_bps)}</div>
          <small>Reported provider upload rate</small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>LAN vs WAN Nodes</span></div>
          <div className="metric-value">{formatNumber(overview?.devices?.lan ?? 0)} / {formatNumber(overview?.devices?.wan ?? 0)}</div>
          <small>Connected providers by route class</small>
        </div>
        <div className="metric">
          <div className="metric-label"><span>Geographic Locations</span></div>
          <div className="metric-value">{geo.length}</div>
          <small>Distinct country / region / city groups</small>
        </div>
      </div>

      <div className="grid-equal">
        <Section title="Network Throughput Trend (KB/s)" note="Measured aggregate download and upload speeds over time.">
          <TrendChart
            data={bwHistory}
            unit=" KB/s"
            series={[
              { key: 'dl_kbps', label: 'Download (KB/s)', color: 'var(--chart-1)' },
              { key: 'ul_kbps', label: 'Upload (KB/s)', color: 'var(--chart-2)' },
            ]}
          />
        </Section>

        <Section title="Active Device &amp; Task Trends" note="Online providers vs queued and executing tasks.">
          <TrendChart
            data={history}
            series={[
              { key: 'online_devices', label: 'Online Devices', color: 'var(--chart-1)' },
              { key: 'active_tasks', label: 'Active Tasks', color: 'var(--chart-2)' },
              { key: 'queued_tasks', label: 'Queued Tasks', color: 'var(--chart-3)' },
              { key: 'failed_tasks', label: 'Failed Tasks', color: 'var(--chart-4)' },
            ]}
          />
        </Section>
      </div>

      <div className="grid-two">
        <Section title="Geographic Distribution" note="Connected and registered nodes grouped by country, region, and city.">
          {!geo.length ? (
            <Empty title="No geographic data yet" icon="globe">
              Connect providers to inspect Private LAN and WAN geographic distribution.
            </Empty>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Country</th>
                    <th>Region</th>
                    <th>City</th>
                    <th>Online</th>
                    <th>Offline</th>
                    <th>Total</th>
                  </tr>
                </thead>
                <tbody>
                  {geo.map((g: any, idx: number) => (
                    <tr key={`${g.country}-${g.region}-${g.city}-${idx}`}>
                      <td><strong>{g.country}</strong></td>
                      <td>{g.region}</td>
                      <td>{g.city}</td>
                      <td>{g.online}</td>
                      <td>{g.offline}</td>
                      <td>{g.total}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Section>

        <Section title="Task Status Distribution" note="Breakdown across all GGUF and distributed Transformer jobs.">
          <DistributionBars
            items={[
              { label: 'Queued', count: dist.queued ?? 0, color: 'var(--chart-3)' },
              { label: 'Processing', count: dist.processing ?? 0, color: 'var(--chart-1)' },
              { label: 'Verifying', count: dist.verifying ?? 0, color: 'var(--chart-5)' },
              { label: 'Completed', count: dist.completed ?? 0, color: 'var(--chart-2)' },
              { label: 'Failed / Cancelled', count: (dist.failed ?? 0) + (dist.cancelled ?? 0), color: 'var(--chart-4)' },
            ]}
          />
        </Section>
      </div>

      <Section title="Per-Node Bandwidth &amp; Latency" note="Live network metrics per registered provider (N/A where provider has not reported NIC rates).">
        {!nodeBw.length ? (
          <Empty title="No nodes registered" icon="nodes">
            No providers registered yet.
          </Empty>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Device</th>
                  <th>Status</th>
                  <th>Mode</th>
                  <th>Location</th>
                  <th>Latency</th>
                  <th>Download Speed</th>
                  <th>Upload Speed</th>
                </tr>
              </thead>
              <tbody>
                {nodeBw.map((n: any) => (
                  <tr key={n.node_id}>
                    <td>
                      <strong>{n.device_name}</strong>
                      <small className="mono">{n.node_id}</small>
                    </td>
                    <td><StatusBadge status={n.state} /></td>
                    <td>{n.network_mode || 'N/A'}</td>
                    <td>{n.geo_label}</td>
                    <td>{n.latency_ms != null ? `${n.latency_ms} ms` : 'N/A'}</td>
                    <td>{formatBps(n.download_bps)}</td>
                    <td>{formatBps(n.upload_bps)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>
    </AdminLayout>
  )
}
