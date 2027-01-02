import React, { useState } from 'react'
import Link from 'next/link'
import AppLayout from '../components/AppLayout'
import Icon from '../components/Icon'
import Modal from '../components/Modal'
import { Empty, ErrorNotice, ResourceError, Section } from '../components/UI'
import { useData } from '../components/Data'
import { dateText, request } from '../lib/portal'

export default function PrivateModels() {
  const { models, user, refresh } = useData()
  const [name, setName] = useState('')
  const [modelType, setModelType] = useState<'petals_hf' | 'custom'>('petals_hf')
  const [sourceId, setSourceId] = useState('')
  const [layers, setLayers] = useState(24)
  const [hiddenSize, setHiddenSize] = useState(1024)
  const [quantization, setQuantization] = useState('float32')
  const [description, setDescription] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [configFile, setConfigFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [editing, setEditing] = useState<any>(null)
  const [editName, setEditName] = useState('')
  const [editLayers, setEditLayers] = useState(24)
  const [editHidden, setEditHidden] = useState(1024)
  const [editDesc, setEditDesc] = useState('')
  const [fileInfo, setFileInfo] = useState('')

  async function handleFile(file: File | null) {
    if (file && /\.json$/i.test(file.name)) {
      setConfigFile(file)
      setFileInfo('')
      try {
        const parsed = JSON.parse(await file.text())
        const values = parsed && typeof parsed === 'object' ? (parsed.config && typeof parsed.config === 'object' ? { ...parsed, ...parsed.config } : parsed) : null
        if (!values || Array.isArray(values)) throw new Error('Expected JSON object')
        const pick = (...keys: string[]) => keys.map((key) => values[key]).find((value) => value !== undefined && value !== null)
        const displayName = pick('name', 'display_name', 'model_name')
        const identifier = pick('source_identifier', 'model_id', 'repo_id', 'repository', 'model_identifier')
        const type = pick('model_type', 'format', 'runtime')
        const layerCount = pick('layers', 'num_hidden_layers', 'n_layer', 'num_layers', 'block_count')
        const width = pick('hidden_size', 'n_embd', 'd_model', 'embedding_length')
        const quant = pick('quantization', 'dtype', 'torch_dtype')
        const notes = pick('description', 'notes')
        if (typeof displayName === 'string') setName(displayName)
        if (typeof identifier === 'string') setSourceId(identifier)
        if (typeof type === 'string' && ['petals_hf', 'custom'].includes(type.toLowerCase())) setModelType(type.toLowerCase() as any)
        if (layerCount !== undefined && Number.isFinite(Number(layerCount))) setLayers(Number(layerCount))
        if (width !== undefined && Number.isFinite(Number(width))) setHiddenSize(Number(width))
        if (typeof quant === 'string') setQuantization(quant)
        if (typeof notes === 'string') setDescription(notes)
        setFileInfo('JSON fields loaded into the form. Review any fields not included in the file before saving.')
      } catch { setFileInfo('Could not parse this JSON file. Upload a valid model JSON object.') }
      return
    }
    setFile(file)
    setFileInfo('')
    if (!file) return
    const base = file.name.replace(/\.[^.]+$/, '')
    if (!name.trim()) setName(base.replace(/[_-]+/g, ' '))
    if (!sourceId.trim()) setSourceId(file.name)
    if (/\.(bin|safetensors)$/i.test(file.name)) {
      setModelType('petals_hf')
      setFileInfo('Weights selected. Choose the matching config.json below to fill the model fields automatically.')
    }
  }

  const canManage = user?.role === 'requester' || user?.role === 'full_node' || user?.role === 'operator'

  async function submitModel(e: React.FormEvent) {
    e.preventDefault()
    setError('')
    if (!canManage) {
      setError('Model Requester or Full Node role is required to upload private models.')
      return
    }
    setBusy(true)
    try {
      if (file) {
        const form = new FormData()
        form.append('name', name.trim())
        form.append('model_type', modelType)
        if (sourceId.trim()) form.append('source_identifier', sourceId.trim())
        form.append('layers', String(layers))
        form.append('hidden_size', String(hiddenSize))
        form.append('quantization', quantization)
        form.append('description', description.trim())
        form.append('file', file)
        if (configFile) form.append('config_file', configFile)
        const res = await fetch('/api/models/upload', { method: 'POST', body: form })
        const body = await res.json().catch(() => ({}))
        if (!res.ok) throw new Error(body.detail || 'Upload failed')
      } else {
        await request('/api/ct/models', {
          method: 'POST',
          body: JSON.stringify({
            name: name.trim(),
            model_type: modelType,
            source_identifier: sourceId.trim(),
            layers,
            hidden_size: hiddenSize,
            quantization,
            description: description.trim(),
          }),
        })
      }
      setName('')
      setSourceId('')
      setDescription('')
      setFile(null)
      setConfigFile(null)
      await refresh()
    } catch (err: any) {
      setError(err.message || 'Could not save private model')
    } finally {
      setBusy(false)
    }
  }

  async function saveEdit(e: React.FormEvent) {
    e.preventDefault()
    if (!editing) return
    setBusy(true)
    setError('')
    try {
      await request(`/api/ct/models/${encodeURIComponent(editing.id)}`, {
        method: 'PATCH',
        body: JSON.stringify({
          name: editName.trim(),
          config: { layers: editLayers, hidden_size: editHidden, description: editDesc.trim() },
        }),
      })
      setEditing(null)
      await refresh()
    } catch (err: any) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function removeModel(id: string) {
    setBusy(true)
    setError('')
    try {
      await request(`/api/ct/models/${encodeURIComponent(id)}`, { method: 'DELETE' })
      await refresh()
    } catch (err: any) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <AppLayout
      title="Private Models"
      subtitle="Upload model artifacts or register custom configurations strictly isolated to your account."
      actions={
        canManage && (
          <Link className="button" href="/inference">
            Open Model Studio
          </Link>
        )
      }
    >
      <ResourceError names={['models']} />
      <ErrorNotice error={error} />

      {!canManage && (
        <div className="notice warning">
          <Icon name="alert" />
          <div>
            <strong>Worker Node Role Active</strong>
            <p>Private model uploads and inference submissions are restricted to Model Requester and Full Node accounts.</p>
          </div>
        </div>
      )}

      <div className="grid-two">
        <Section
          title="Your private model registry"
          note="Only your authenticated user ID can view, configure, delete, or run inference on these models."
        >
          {!models.length ? (
            <Empty title="No private models uploaded yet">
              Register a Hugging Face or custom Transformer model configuration on the right.
            </Empty>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Model</th>
                    <th>Type</th>
                    <th>Architecture</th>
                    <th>Created</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {models.map((m: any) => (
                    <tr key={m.id}>
                      <td>
                        <strong>{m.name}</strong>
                        <small className="mono">{m.source_identifier || m.file_name || m.id}</small>
                      </td>
                      <td>
                        <span className="badge neutral">{m.model_type}</span>
                      </td>
                      <td>
                        {m.config?.layers ?? 24} layers · d={m.config?.hidden_size ?? 1024}
                        <small>{m.sha256 ? `SHA256 ${m.sha256.slice(0, 12)}…` : m.config?.quantization || 'Config'}</small>
                      </td>
                      <td>{dateText(m.created_at)}</td>
                      <td>
                        <div className="inline-actions">
                          <Link className="button small" href={`/inference?model=${encodeURIComponent(m.id)}`}>
                            Run
                          </Link>
                          <button
                            type="button"
                            className="button small secondary"
                            onClick={() => {
                              setEditing(m)
                              setEditName(m.name || '')
                              setEditLayers(Number(m.config?.layers || 24))
                              setEditHidden(Number(m.config?.hidden_size || 1024))
                              setEditDesc(m.config?.description || '')
                            }}
                          >
                            Configure
                          </button>
                          <button
                            type="button"
                            className="button small danger"
                            disabled={busy}
                            onClick={() => removeModel(m.id)}
                          >
                            Delete
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Section>

        <Section title="Upload or register private model" note="Isolated to your tenant storage">
          <div className="panel-body">
            <form onSubmit={submitModel}>
              <label className="field">
                Model display name
                <input
                  required
                  disabled={!canManage || busy}
                  placeholder="My Private Fine-Tuned Llama"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                />
              </label>

              <label className="field">
                Model format / runtime
                <select
                  disabled={!canManage || busy}
                  value={modelType}
                  onChange={(e) => setModelType(e.target.value as any)}
                >
                  <option value="petals_hf">Distributed Petals / Hugging Face</option>
                  <option value="custom">Custom Private Model Config</option>
                </select>
              </label>

              <label className="field">
                Model identifier or repository
                <input
                  disabled={!canManage || busy}
                  required={!file}
                  placeholder="org/private-model"
                  value={sourceId}
                  onChange={(e) => setSourceId(e.target.value)}
                />
              </label>

              <label className="field">
                Model artifact (.safetensors / .bin)
                <input
                  type="file"
                  accept=".safetensors,.bin"
                  disabled={!canManage || busy}
                  onChange={(e) => void handleFile(e.target.files?.[0] || null)}
                />
                <small>Optional weight artifact upload; choose config.json below to fill model architecture fields automatically.</small>
              </label>
              <label className="field">
                Model config (JSON)
                <input type="file" accept=".json,application/json" disabled={!canManage || busy} onChange={(e) => void handleFile(e.target.files?.[0] || null)} />
                <small>Upload config.json to fill model name, type, identifier, layers, hidden size, quantization, and notes when present.</small>
              </label>
              {fileInfo && <div className="selection-note" role="status">{fileInfo}</div>}

              <div className="form-grid" style={{ gap: 12 }}>
                <label className="field">
                  Layers
                  <input
                    type="number"
                    min={1}
                    max={128}
                    disabled={!canManage || busy}
                    value={layers}
                    onChange={(e) => setLayers(Number(e.target.value))}
                  />
                </label>
                <label className="field">
                  Hidden size
                  <input
                    type="number"
                    min={128}
                    max={16384}
                    disabled={!canManage || busy}
                    value={hiddenSize}
                    onChange={(e) => setHiddenSize(Number(e.target.value))}
                  />
                </label>
              </div>

              <label className="field">
                Quantization / dtype
                <input
                  disabled={!canManage || busy}
                  value={quantization}
                  onChange={(e) => setQuantization(e.target.value)}
                />
              </label>

              <label className="field">
                Notes (private)
                <textarea
                  rows={2}
                  disabled={!canManage || busy}
                  placeholder="Optional configuration notes"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                />
              </label>

              <button type="submit" className="button" style={{ width: '100%' }} disabled={!canManage || busy}>
                {busy ? 'Saving model…' : 'Save to Private Workspace'}
              </button>
            </form>
          </div>
        </Section>
      </div>

      <Modal isOpen={!!editing} onClose={() => setEditing(null)} title="Configure private model" maxWidth="520px">
        {editing && (
          <form onSubmit={saveEdit}>
            <label className="field">
              Display name
              <input required value={editName} onChange={(e) => setEditName(e.target.value)} />
            </label>
            <div className="form-grid" style={{ gap: 12 }}>
              <label className="field">
                Layers
                <input type="number" min={1} max={128} value={editLayers} onChange={(e) => setEditLayers(Number(e.target.value))} />
              </label>
              <label className="field">
                Hidden size
                <input type="number" min={128} max={16384} value={editHidden} onChange={(e) => setEditHidden(Number(e.target.value))} />
              </label>
            </div>
            <label className="field">
              Notes
              <textarea rows={3} value={editDesc} onChange={(e) => setEditDesc(e.target.value)} />
            </label>
            <div className="form-actions">
              <button type="button" className="button secondary" onClick={() => setEditing(null)}>
                Cancel
              </button>
              <button type="submit" className="button" disabled={busy}>
                {busy ? 'Saving…' : 'Save configuration'}
              </button>
            </div>
          </form>
        )}
      </Modal>
    </AppLayout>
  )
}
