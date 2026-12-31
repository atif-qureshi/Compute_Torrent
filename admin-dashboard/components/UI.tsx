import React, { useState } from 'react'
import Icon from './Icon'
import Modal from './Modal'

export function Section({
  title,
  note,
  action,
  children,
  className = '',
}: {
  title: string
  note?: string
  action?: React.ReactNode
  children: React.ReactNode
  className?: string
}) {
  return (
    <section className={`panel ${className}`}>
      <header className="section-head">
        <div>
          <h2>{title}</h2>
          {note && <p>{note}</p>}
        </div>
        {action}
      </header>
      {children}
    </section>
  )
}

export function Empty({
  title,
  children,
  icon = 'model',
}: {
  title: string
  children: React.ReactNode
  icon?: string
}) {
  return (
    <div className="empty">
      <div className="empty-symbol">
        <Icon name={icon} size={24} />
      </div>
      <h3>{title}</h3>
      <p>{children}</p>
    </div>
  )
}

export function Skeleton({ rows = 4 }: { rows?: number }) {
  return (
    <div className="skeleton-list" role="status" aria-label="Loading admin telemetry">
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="skeleton" />
      ))}
    </div>
  )
}

export function ErrorNotice({ error, onRetry }: { error: string; onRetry?: () => void }) {
  if (!error) return null
  return (
    <div className="notice danger" role="alert">
      <Icon name="alert" />
      <div>
        <strong>Backend synchronization warning</strong>
        <p>{error}</p>
      </div>
      {onRetry && (
        <button className="button small secondary" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  )
}

export function Toolbar({
  query,
  setQuery,
  filter,
  setFilter,
  filters,
  placeholder = 'Search',
  children,
}: {
  query: string
  setQuery: (v: string) => void
  filter?: string
  setFilter?: (v: string) => void
  filters?: { value: string; label: string }[]
  placeholder?: string
  children?: React.ReactNode
}) {
  return (
    <div className="toolbar">
      <label className="search">
        <Icon name="search" size={16} />
        <input
          aria-label={placeholder}
          placeholder={placeholder}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </label>
      {filters && setFilter && (
        <label>
          <span className="sr-only">Filter</span>
          <select value={filter} onChange={(e) => setFilter(e.target.value)}>
            {filters.map((f) => (
              <option key={f.value} value={f.value}>
                {f.label}
              </option>
            ))}
          </select>
        </label>
      )}
      {children}
    </div>
  )
}

export function Pagination({
  page,
  setPage,
  total,
  size = 10,
}: {
  page: number
  setPage: (p: number) => void
  total: number
  size?: number
}) {
  const last = Math.max(1, Math.ceil(total / size))
  const current = Math.min(Math.max(1, page), last)
  return (
    <nav className="pagination" aria-label="Table pagination">
      <span>{total ? `${(current - 1) * size + 1}–${Math.min(current * size, total)} of ${total}` : '0 results'}</span>
      <div>
        <button className="button small secondary" disabled={current <= 1} onClick={() => setPage(current - 1)}>
          Previous
        </button>
        <span>
          Page {current} of {last}
        </span>
        <button className="button small secondary" disabled={current >= last} onClick={() => setPage(current + 1)}>
          Next
        </button>
      </div>
    </nav>
  )
}

export function CopyButton({ value, label = 'Copy' }: { value: string; label?: string }) {
  const [copied, setCopied] = useState(false)
  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setCopied(true)
      setTimeout(() => setCopied(false), 1800)
    } catch {
      setCopied(false)
    }
  }
  return (
    <button type="button" className="button small secondary" disabled={!value} onClick={copy}>
      <Icon name={copied ? 'check' : 'copy'} size={13} />
      {copied ? 'Copied' : label}
    </button>
  )
}

export function ConfirmDialog({
  isOpen,
  title,
  message,
  confirmLabel = 'Confirm',
  danger = false,
  busy = false,
  onConfirm,
  onCancel,
}: {
  isOpen: boolean
  title: string
  message: string
  confirmLabel?: string
  danger?: boolean
  busy?: boolean
  onConfirm: () => void
  onCancel: () => void
}) {
  return (
    <Modal isOpen={isOpen} onClose={onCancel} title={title} maxWidth="480px">
      <p style={{ marginBottom: 22, fontSize: 'var(--text-base)' }}>{message}</p>
      <div className="inline-actions" style={{ justifyContent: 'flex-end' }}>
        <button type="button" className="button secondary" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
        <button
          type="button"
          className={`button ${danger ? 'danger' : ''}`}
          disabled={busy}
          onClick={onConfirm}
        >
          {busy ? 'Executing…' : confirmLabel}
        </button>
      </div>
    </Modal>
  )
}
