/**
 * Both halves of the capacity check come from the coordinator, which plans the
 * run with the same numbers. Nothing is recalculated here.
 */
export type ModelNeeds = {
  parameters: number | null
  layers: number
  weights_gb: { float32: number; float16: number } | null
  checkpoint_gb: number | null
  ram_gb: number
  ram_format: string
  vram_gb: number
  vram_format: string
  gpu: string
  cpu: string
}

export type Shortage = {
  missing_layers: number
  ram_gb: number
  vram_gb: number
  extra_providers: number | null
  like_free_ram_gb: number | null
  free_ram_per_provider_gb: number
}

export type SelectedProvider = {
  node_id: string
  device: string
  free_gb: number | null
  capacity_layers: number
  expected: boolean
  measured: boolean
  busy: boolean
  paused: boolean
}

export type LiveSelection = {
  status: 'smooth' | 'tight' | 'short' | 'busy' | 'loaded'
  min_providers: number | null
  max_providers: number | null
  layers: number
  online_providers: number
  capable_providers: number
  layer_capacity: number
  providers: SelectedProvider[]
  shortage: Shortage | null
  smooth_shortage: Shortage | null
}

/** Missing only while an older coordinator is still running. */
export const modelNeeds = (model: any): ModelNeeds | null =>
  typeof model?.requirements?.ram_gb === 'number' ? model.requirements : null
export const liveSelection = (model: any): LiveSelection | null =>
  typeof model?.selection?.status === 'string' ? model.selection : null

export const plural = (count: number, word = 'provider') => `${count} ${word}${count === 1 ? '' : 's'}`

export function parameterText(count: number | null) {
  if (!count) return 'Not reported'
  return count >= 1e9 ? `${(count / 1e9).toFixed(1)} billion` : `${Math.round(count / 1e6)} million`
}

export function shortageText(need: Shortage) {
  const ways = [`free about ${need.ram_gb} GB more RAM on the online providers`]
  if (need.like_free_ram_gb) ways[0] = `connect a provider with ${need.ram_gb} GB of free RAM`
  ways.push(`add a GPU with ${need.vram_gb} GB of free VRAM`)
  if (need.extra_providers) {
    ways.push(`connect ${need.extra_providers} more ${need.extra_providers === 1 ? 'provider' : 'providers'} ${
      need.like_free_ram_gb ? `with ${need.like_free_ram_gb} GB of free RAM each` : 'like the ones online'}`)
  }
  const text = `${ways.slice(0, -1).join(', ')}, or ${ways[ways.length - 1]}.`
  const limit = need.extra_providers ? '' : ` A run uses at most 8 providers, so each needs about ${need.free_ram_per_provider_gb} GB of free RAM.`
  return text[0].toUpperCase() + text.slice(1) + limit
}
