import React from 'react'
import { LiveSelection, ModelNeeds, parameterText, plural, SelectedProvider, shortageText } from '../lib/requirements'

function Item({ label, value, note, wide }: { label: string; value: React.ReactNode; note?: React.ReactNode; wide?: boolean }) {
  return (
    <div className={`req-item${wide ? ' req-item-wide' : ''}`}>
      <span className="req-label">{label}</span>
      <strong className="req-value">{value}</strong>
      {note && <small>{note}</small>}
    </div>
  )
}

/** What the model needs by itself. Never changes with who is online. */
export function ModelNeedsCard({ name, needs }: { name: string; needs: ModelNeeds }) {
  const weights = needs.weights_gb
  return (
    <section className="req-card" aria-labelledby="needs-title">
      <div className="req-card-head">
        <div>
          <h3 id="needs-title">What {name} needs</h3>
          <p>Fixed for this model, whoever is online.</p>
        </div>
        <span className="badge">Model</span>
      </div>
      <div className="req-grid">
        <Item label="Parameters" value={parameterText(needs.parameters)} />
        <Item label="Total layers" value={needs.layers} note="Shared out between the providers" />
        <Item
          label="Weight size"
          value={weights ? `${weights.float16} GB in float16` : needs.checkpoint_gb ? `${needs.checkpoint_gb} GB` : 'Not reported'}
          note={weights ? `${weights.float32} GB in float32` : undefined}
        />
        <Item label="Free RAM (CPU only)" value={`${needs.ram_gb} GB in total`} note={`All layers in ${needs.ram_format}`} />
        <Item label="Free VRAM (GPU only)" value={`${needs.vram_gb} GB in total`} note={`All layers in ${needs.vram_format}`} />
        <Item label="CPU" value={needs.cpu} />
        <Item wide label="GPU" value={needs.gpu} note="A run can mix CPU and GPU providers." />
      </div>
    </section>
  )
}

function rowNote(p: SelectedProvider, loaded: boolean) {
  if (p.paused) return 'Paused'
  if (loaded && p.expected) return 'Model already loaded'
  if (p.busy) return 'Busy with another run'
  if (!p.capacity_layers) return 'Not enough free memory, or not ready'
  return `Can hold ${plural(p.capacity_layers, 'layer')}${p.measured ? ' (measured)' : ''}`
}

/** What the network offers right now, and how many providers the run gets. */
export function LiveSelectionCard({ live }: { live: LiveSelection }) {
  const { status, min_providers: min, max_providers: max } = live
  const loaded = status === 'loaded'
  const badge = {
    smooth: ['positive', 'Enough capacity'], loaded: ['positive', 'Already loaded'], tight: ['attention', 'Just enough'],
    busy: ['attention', 'Providers busy'], short: ['negative', 'Not enough capacity'],
  }[status]
  const free = (device: string) =>
    Math.round(live.providers.filter(p => p.device === device && !p.busy && !p.paused).reduce((sum, p) => sum + (p.free_gb || 0), 0) * 10) / 10
  const gpus = live.providers.filter(p => p.device === 'cuda' && !p.busy && !p.paused).length
  const headline = {
    loaded: 'Your run will reuse the loaded model',
    busy: 'Your run will wait in the queue',
    short: 'This model cannot run yet',
    smooth: `${min === max ? '' : 'Up to '}${max} of ${plural(live.online_providers, 'online provider')} will be used`,
    tight: `${min === max ? '' : 'Up to '}${max} of ${plural(live.online_providers, 'online provider')} will be used`,
  }[status]
  return (
    <section className="req-card" aria-labelledby="live-title">
      <div className="req-card-head">
        <div>
          <h3 id="live-title">Your network right now</h3>
          <p>Live free memory of the online providers. Updates every few seconds.</p>
        </div>
        <span className={`badge ${badge[0]}`}>{badge[1]}</span>
      </div>
      <div className={`req-answer ${badge[0]}`} role="status">
        <strong>{headline}</strong>
        {(status === 'smooth' || status === 'tight') && (
          <p>
            {min === max
              ? `The model needs all ${plural(max || 0)} to fit.`
              : `The model fits on ${min}, and the run uses fewer than ${max} if that is faster.`}
            {status === 'tight' && live.smooth_shortage?.extra_providers
              ? ` For a comfortable margin, connect ${live.smooth_shortage.extra_providers} more.` : ''}
          </p>
        )}
        {loaded && <p>It is loaded on {plural(live.providers.filter(p => p.expected).length)}, so nothing has to be downloaded.</p>}
        {status === 'busy' && <p>The model fits once the busy providers finish their current work.</p>}
        {status === 'short' && live.shortage && (
          <p>
            {live.capable_providers
              ? `The online providers have room for ${live.layers - live.shortage.missing_layers} of ${live.layers} layers, so ${plural(live.shortage.missing_layers, 'layer')} cannot be placed. `
              : 'No online provider can take part right now. '}
            {shortageText(live.shortage)}
          </p>
        )}
      </div>
      <div className="req-grid">
        <Item label="Free RAM" value={`${free('cpu')} GB`} note="On CPU providers, within their limits" />
        <Item label="Free VRAM" value={gpus ? `${free('cuda')} GB` : 'No GPU online'} note={gpus ? `On ${plural(gpus, 'GPU provider')}` : undefined} />
      </div>
      {live.providers.length > 0 && (
        <ul className="req-providers" aria-label="Online providers">
          {live.providers.map(p => (
            <li key={p.node_id}>
              <span>
                <span className="mono">{p.node_id}</span>
                <small>{p.device === 'cuda' ? 'GPU' : 'CPU'} · {p.free_gb ?? '—'} GB free · {rowNote(p, loaded)}</small>
              </span>
              {p.expected && status !== 'busy' && <span className="badge positive">{loaded ? 'Loaded' : 'Likely pick'}</span>}
            </li>
          ))}
        </ul>
      )}
      {(status === 'smooth' || status === 'tight') && (
        <p className="req-foot">Memory is measured again when the run starts. If it has changed, the number of providers follows it.</p>
      )}
    </section>
  )
}
