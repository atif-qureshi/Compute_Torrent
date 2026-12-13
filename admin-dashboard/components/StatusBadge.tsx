import React from 'react'
import { statusLabel, statusTone } from '../lib/api'

export default function StatusBadge({
  status,
  label,
  showDot = true,
}: {
  status?: string | null
  label?: string
  showDot?: boolean
}) {
  const tone = statusTone(status)
  return (
    <span className={`badge ${tone}`}>
      {showDot && <span className="badge-dot" />}
      {label || statusLabel(status)}
    </span>
  )
}
