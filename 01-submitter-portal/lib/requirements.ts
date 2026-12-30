export type ModelRequirements = {
  min_providers: number
  max_providers: number
  capable_providers?: number
  total_online_providers?: number
  cluster_layer_capacity?: number
  cluster_can_host?: boolean
  total_ram_gb: number
  ram_per_provider_gb: number
  gpu_spec: string
  total_vram_gb: number
  vram_per_gpu_gb: number
  cpu_spec: string
  per_layer_mib: number
  estimated_model_memory_gb: number
  layers: number
  hidden_size: number
}

/**
 * Compute deterministic hardware & provider requirements for a model,
 * dynamically sized to the live system capacities of currently connected peers.
 * Uses backend-provided `model.requirements` when present, and falls back
 * to the exact same per-layer float32 + KV/runtime memory formula client-side.
 */
export function computeModelRequirements(model: any, eligibleNodes: any[] = []): ModelRequirements | null {
  if (!model) return null
  const backend = model.requirements
  if (
    backend &&
    typeof backend === 'object' &&
    typeof backend.min_providers === 'number' &&
    typeof backend.max_providers === 'number' &&
    typeof backend.total_ram_gb === 'number'
  ) {
    return backend as ModelRequirements
  }

  const layers = Math.max(1, Number(model.layers) || 24)
  const hiddenSize = Math.max(256, Number(model.hidden_size) || 1024)
  const perLayerMiB = Math.ceil((12 * hiddenSize * hiddenSize * 4) / (1024 * 1024)) + 24
  const totalLayerGb = (layers * perLayerMiB) / 1024

  const baselineMin = Math.max(1, Math.min(8, layers, Math.ceil(totalLayerGb / 4.5)))
  let minProviders = baselineMin
  let capableProviders = 0
  let clusterLayerCapacity = 0
  let clusterCanHost = false

  if (eligibleNodes.length > 0) {
    const caps = eligibleNodes
      .map((n) => {
        const p = n?.profile || {}
        const cuda = Boolean(p.petals_cuda_ready) && Number(p.gpu_free_mib || 0) >= 2048
        const usableMiB = cuda
          ? Math.max(0, Number(p.gpu_free_mib || 0) * 0.9 - 128)
          : Math.max(
              0,
              Math.min(Number(p.free_ram_gb || p.RAM || 0), Number(p.memory_limit_gb || p.RAM || 0)) * 1024 * 0.9 - 256
            )
        return Math.max(0, Math.min(layers, Math.floor(usableMiB / perLayerMiB)))
      })
      .filter((c) => c > 0)
      .sort((a, b) => b - a)

    capableProviders = caps.length
    clusterLayerCapacity = caps.reduce((acc, c) => acc + c, 0)
    if (caps.length > 0) {
      let covered = 0
      let needed = 0
      for (const c of caps) {
        covered += c
        needed += 1
        if (covered >= layers) break
      }
      if (covered >= layers) {
        clusterCanHost = true
        minProviders = Math.max(1, Math.min(8, needed))
      } else {
        const avgCap = Math.max(1, clusterLayerCapacity / caps.length)
        const estNeeded = Math.ceil(layers / avgCap)
        minProviders = Math.max(baselineMin, Math.min(8, Math.max(caps.length + 1, estNeeded)))
      }
    }
  }

  const modelIdealMax = Math.max(minProviders, Math.min(8, layers, Math.ceil(totalLayerGb / 1.5)))
  const maxProviders =
    capableProviders > 0 && clusterCanHost
      ? Math.max(minProviders, Math.min(modelIdealMax, capableProviders))
      : Math.max(minProviders, Math.min(8, layers, modelIdealMax))
  minProviders = Math.min(minProviders, maxProviders)

  const totalRamGb = Math.round(Math.max(1.5, totalLayerGb + minProviders * 0.6) * 10) / 10
  const ramPerProviderGb = Math.round(Math.max(1.0, totalRamGb / Math.max(1, minProviders)) * 10) / 10
  const totalVramGb = Math.round(Math.max(1.5, totalLayerGb * 1.15) * 10) / 10
  const vramPerGpuGb = Math.round(Math.max(1.0, totalVramGb / Math.max(1, minProviders)) * 10) / 10

  let gpuSpec = 'Optional · NVIDIA CUDA GPU (CC ≥ 7.0) or CPU-only'
  let cpuSpec = `2+ vCPU / node (x86_64 AVX2) · ${minProviders * 2}+ vCPU total`
  if (totalLayerGb > 10.0) {
    gpuSpec = 'Recommended · NVIDIA CUDA GPU (8+ GB VRAM/node) or 8-node CPU cluster'
    cpuSpec = `4+ vCPU / node (x86_64 AVX2/AVX-512) · ${minProviders * 4}+ vCPU total`
  } else if (totalLayerGb > 3.0) {
    gpuSpec = 'Optional · NVIDIA CUDA GPU (4+ GB VRAM/node) or multi-node CPU'
    cpuSpec = `2–4 vCPU / node (x86_64 AVX2) · ${minProviders * 2}+ vCPU total`
  }

  return {
    min_providers: minProviders,
    max_providers: maxProviders,
    capable_providers: capableProviders,
    total_online_providers: eligibleNodes.length,
    cluster_layer_capacity: clusterLayerCapacity,
    cluster_can_host: clusterCanHost,
    total_ram_gb: totalRamGb,
    ram_per_provider_gb: ramPerProviderGb,
    gpu_spec: gpuSpec,
    total_vram_gb: totalVramGb,
    vram_per_gpu_gb: vramPerGpuGb,
    cpu_spec: cpuSpec,
    per_layer_mib: perLayerMiB,
    estimated_model_memory_gb: Math.round(totalLayerGb * 10) / 10,
    layers,
    hidden_size: hiddenSize,
  }
}
