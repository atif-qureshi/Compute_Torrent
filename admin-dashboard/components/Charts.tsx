import React from 'react'
import { formatTimeOnly } from '../lib/api'

export type SeriesSpec = {
  key: string
  label: string
  color: string
}

export function TrendChart({
  data,
  series,
  height = 200,
  unit = '',
  formatValue,
}: {
  data: any[]
  series: SeriesSpec[]
  height?: number
  unit?: string
  formatValue?: (v: number) => string
}) {
  if (!data || !data.length) {
    return (
      <div className="chart-wrap">
        <p style={{ fontSize: 'var(--text-sm)' }}>Collecting live telemetry samples…</p>
      </div>
    )
  }

  const w = 640
  const padL = 60
  const padR = 16
  const padT = 14
  const padB = 28
  const plotW = w - padL - padR
  const plotH = height - padT - padB

  const allVals: number[] = []
  for (const row of data) {
    for (const s of series) {
      const v = row?.[s.key]
      if (typeof v === 'number' && Number.isFinite(v)) allVals.push(v)
    }
  }
  const maxRaw = allVals.length ? Math.max(...allVals) : 1
  const maxVal = maxRaw <= 0 ? 1 : maxRaw * 1.15

  const ptsFor = (key: string) => {
    const coords: { x: number; y: number; v: number }[] = []
    data.forEach((row, idx) => {
      const val = row?.[key]
      if (typeof val !== 'number' || !Number.isFinite(val)) return
      const x = data.length === 1 ? padL + plotW / 2 : padL + (idx / (data.length - 1)) * plotW
      const y = padT + plotH - (val / maxVal) * plotH
      coords.push({ x, y, v: val })
    })
    return coords
  }

  const fmt = (v: number) => (formatValue ? formatValue(v) : `${Math.round(v * 10) / 10}${unit}`)
  const firstTime = formatTimeOnly(data[0]?.timestamp)
  const lastTime = formatTimeOnly(data[data.length - 1]?.timestamp)

  return (
    <div className="chart-wrap">
      <div className="chart-legend">
        {series.map((s) => (
          <span key={s.key}>
            <i className="chart-dot" style={{ background: s.color }} />
            {s.label}
          </span>
        ))}
      </div>
      <svg viewBox={`0 0 ${w} ${height}`} style={{ width: '100%', height: 'auto', display: 'block' }} role="img" aria-label="Telemetry trend chart">
        {[0, 0.5, 1].map((frac) => {
          const y = padT + plotH * (1 - frac)
          const labelVal = maxVal * frac
          return (
            <g key={frac}>
              <line x1={padL} y1={y} x2={w - padR} y2={y} stroke="var(--border)" strokeDasharray="3 3" />
              <text x={padL - 6} y={y + 3} textAnchor="end" fontSize="12" fill="var(--muted)">
                {fmt(labelVal)}
              </text>
            </g>
          )
        })}

        {series.map((s) => {
          const coords = ptsFor(s.key)
          if (!coords.length) return null
          const d = coords.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ')
          const area =
            coords.length > 1
              ? `${d} L${coords[coords.length - 1].x.toFixed(1)},${(padT + plotH).toFixed(1)} L${coords[0].x.toFixed(1)},${(padT + plotH).toFixed(1)} Z`
              : ''
          return (
            <g key={s.key}>
              {area && <path d={area} fill={s.color} fillOpacity="0.09" />}
              {coords.length > 1 ? (
                <path d={d} fill="none" stroke={s.color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
              ) : (
                <circle cx={coords[0].x} cy={coords[0].y} r="3.5" fill={s.color} />
              )}
            </g>
          )
        })}

        <text x={padL} y={height - 6} fontSize="12" fill="var(--muted)">
          {firstTime}
        </text>
        <text x={w - padR} y={height - 6} textAnchor="end" fontSize="12" fill="var(--muted)">
          {lastTime}
        </text>
      </svg>
    </div>
  )
}

export function DistributionBars({
  items,
}: {
  items: { label: string; count: number; color: string }[]
}) {
  const total = items.reduce((sum, i) => sum + i.count, 0)
  return (
    <div className="panel-body">
      {items.map((item) => {
        const pct = total > 0 ? Math.round((item.count / total) * 100) : 0
        return (
          <div key={item.label} style={{ marginBottom: 14 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 'var(--text-sm)', marginBottom: 4 }}>
              <span>{item.label}</span>
              <strong>
                {item.count} <small>({pct}%)</small>
              </strong>
            </div>
            <div className="resource-bar">
              <span style={{ width: `${pct}%`, background: item.color }} />
            </div>
          </div>
        )
      })}
    </div>
  )
}
