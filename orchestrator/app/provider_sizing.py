"""How much a model needs, and how many of the connected providers it should use.

Two separate answers, and only arithmetic (distributed.py supplies the peers):
* official_requirements: depends on the model alone, whoever is online;
* size_selection / shortage: depends on the layers each online provider can hold.

The portal shows these numbers and the coordinator plans with the same ones.
"""
import math

MAX_PROVIDERS = 8          # Upper bound of min_peers/max_peers in a recipe.
LAYER_OVERHEAD_MIB = 24    # Runtime memory of one layer on top of its weights.
USABLE = 0.90              # Share of free memory that may be planned with.
CPU_RESERVE_MIB, GPU_RESERVE_MIB = 256, 128
MIN_GPU_MIB = 2048         # provider_capacity() ignores GPUs with less free memory.
REFERENCE_FREE_RAM_GB = 8  # Example computer when nobody suitable is online.


def block_mib(hidden_size, bytes_per_weight):
    """Weights of one layer plus runtime overhead, before anything is measured."""
    return math.ceil(12 * hidden_size ** 2 * bytes_per_weight / 2 ** 20) + LAYER_OVERHEAD_MIB


def free_gb_needed(mib, *, gpu=False):
    """Free memory one machine must report to be given this much of the model."""
    needed = (mib + (GPU_RESERVE_MIB if gpu else CPU_RESERVE_MIB)) / USABLE
    return max(MIN_GPU_MIB, needed) / 1024 if gpu else needed / 1024


def round_up(gb):
    return math.ceil(round(gb * 10, 6)) / 10


def official_requirements(spec, cpu_format, gpu_format):
    """What the model needs by itself. Formats are (name, bytes per weight)."""
    layers = max(1, int(spec.get("layers") or 24))
    hidden = max(1, int(spec.get("hidden_size") or 1024))
    cpu_block, gpu_block = block_mib(hidden, cpu_format[1]), block_mib(hidden, gpu_format[1])
    ram, vram = free_gb_needed(layers * cpu_block), free_gb_needed(layers * gpu_block, gpu=True)
    parameters = int(spec.get("parameters") or 0) or None
    checkpoint = int(spec.get("weights_bytes") or 0) or None
    if ram <= 4:
        gpu, cpu = "Optional: runs well on CPU only", "2+ vCPU per provider (x86-64 with AVX2)"
    elif ram <= 14:
        gpu, cpu = "Optional, but faster with an NVIDIA CUDA GPU", "2 to 4 vCPU per provider (x86-64 with AVX2)"
    else:
        gpu, cpu = "Recommended: NVIDIA CUDA GPU", "4+ vCPU per provider (x86-64 with AVX2 or AVX-512)"
    return {
        "parameters": parameters, "layers": layers, "hidden_size": hidden,
        "weights_gb": {name: round(parameters * size / 2 ** 30, 1) for name, size in
                       (("float32", 4), ("float16", 2))} if parameters else None,
        "checkpoint_gb": round(checkpoint / 2 ** 30, 1) if checkpoint else None,
        "ram_gb": round_up(ram), "ram_format": cpu_format[0],
        "vram_gb": round_up(vram), "vram_format": gpu_format[0],
        "ram_per_layer_mib": cpu_block, "vram_per_layer_mib": gpu_block,
        "gpu": gpu, "cpu": cpu,
    }


def size_selection(layers, capacities):
    """Fewest providers that fit the model, and how many run it comfortably.

    min: the fewest that together hold every layer.
    max: enough that every layer would still fit without the largest of them, so
    no provider has to be filled to its limit. If that many are not online, one
    more than the minimum when there is one.
    """
    caps = sorted((min(layers, int(c)) for c in capacities if c > 0), reverse=True)[:MAX_PROVIDERS]
    total = 0
    fit = smooth = None
    for count, cap in enumerate(caps, 1):
        total += cap
        if fit is None and total >= layers:
            fit = count
        if total - caps[0] >= layers:
            smooth = count
            break
    if fit is None:
        return {"can_host": False, "smooth": False, "min_providers": None, "max_providers": None}
    return {"can_host": True, "smooth": smooth is not None, "min_providers": fit,
            "max_providers": smooth or min(fit + 1, len(caps))}


def shortage(layers, capacities, cpu_block, gpu_block, *, comfortable=False):
    """What is missing before the model fits (or, comfortable, runs smoothly)."""
    caps = sorted((min(layers, int(c)) for c in capacities if c > 0), reverse=True)[:MAX_PROVIDERS]
    missing = layers - sum(caps) + (caps[0] if comfortable and caps else 0)
    if missing <= 0:
        return None
    typical = sum(caps) / len(caps) if caps else math.floor(
        (REFERENCE_FREE_RAM_GB * 1024 * USABLE - CPU_RESERVE_MIB) / cpu_block)
    extra = math.ceil(missing / typical) if typical >= 1 else None
    if extra is not None and len(caps) + extra > MAX_PROVIDERS:
        extra = None  # More of the same cannot help: a run uses at most 8.
    return {
        "missing_layers": missing,
        # Growing a provider that already takes part: its reserve is already counted.
        "ram_gb": round_up((missing * cpu_block / USABLE / 1024) if caps else free_gb_needed(missing * cpu_block)),
        "vram_gb": round_up(free_gb_needed(missing * gpu_block, gpu=True)),
        "extra_providers": extra,
        "like_free_ram_gb": None if caps else REFERENCE_FREE_RAM_GB,
        "free_ram_per_provider_gb": round_up(free_gb_needed(math.ceil(layers / MAX_PROVIDERS) * cpu_block)),
    }


def shortage_text(need, layers):
    """One plain sentence for errors; the portal words its own from the numbers."""
    text = (f"The online providers cannot hold {need['missing_layers']} of the model's {layers} layers. "
            f"Free about {need['ram_gb']} GB more RAM, or add a GPU with {need['vram_gb']} GB of free VRAM")
    if need["extra_providers"]:
        like = (f"with {need['like_free_ram_gb']} GB of free RAM" if need["like_free_ram_gb"]
                else "like the ones online")
        return text + f", or connect {need['extra_providers']} more provider(s) {like}."
    return text + (f". A run uses at most {MAX_PROVIDERS} providers, so they need about "
                   f"{need['free_ram_per_provider_gb']} GB of free RAM each.")


def keep_enough_capacity(ordered, layers, limit):
    """The first `limit` candidates, exchanged for larger ones only if they cannot hold the model."""
    chosen, spare = list(ordered[:limit]), sorted(ordered[limit:], key=lambda c: -c["capacity"])
    while spare and chosen and sum(c["capacity"] for c in chosen) < layers:
        smallest = min(chosen, key=lambda c: c["capacity"])
        if spare[0]["capacity"] <= smallest["capacity"]:
            break
        chosen.remove(smallest)
        chosen.append(spare.pop(0))
    return [c for c in ordered if any(c is k for k in chosen)]
