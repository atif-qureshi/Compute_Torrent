"""Native Petals block sizing and compute measurement before placement.

Downloads config metadata only. The benchmark uses a fresh random block, not
pretrained weights or user prompts. CPU support is ComputeTorrent engineering;
upstream Petals automatic block-count selection targets GPUs.
"""
import gc
import os
import threading
import json
import math
from pathlib import Path
import time


def measure(request):
    import psutil
    import torch
    from petals.utils.auto_config import AutoDistributedConfig
    from petals.server.block_utils import get_block_size
    from petals.server.throughput import measure_compute_rps
    from petals.utils.convert_block import QuantType
    from model_adapter import inspect_distributed_config, limit_vram, refuse_pickle_weights, weight_format
    refuse_pickle_weights()
    spec, device = request["spec"], request["device"]
    if device not in {"cpu", "cuda"}:
        raise ValueError("Unsupported capacity-probe device")
    _, dtype_name, quant_name = weight_format(spec, device)
    dtype, quant_type = getattr(torch, dtype_name), QuantType[quant_name]
    torch.set_num_threads(max(1, int(request["cpu_limit"])))
    # Prefer the coordinator-resolved immutable revision, but don't let transient
    # Hub metadata/config lookup outages masquerade as lack of provider capacity.
    model_id = spec.get("source_identifier") or spec["model_id"]
    try:
        config = AutoDistributedConfig.from_pretrained(model_id, revision=spec["revision"])
    except Exception as exc:
        raise RuntimeError(
            f"Petals config loading failed for model '{model_id}' at revision '{spec['revision']}': "
            f"{type(exc).__name__}: {exc}. Check model access, config.json, revision, and Petals architecture support."
        ) from exc
    try:
        adapter_info = inspect_distributed_config(config)
    except ValueError as exc:
        raise RuntimeError(f"Petals architecture preflight failed for '{model_id}': {exc}") from exc
    block = get_block_size(config, "memory", dtype=dtype, quant_type=quant_type)
    cache = int(2 * adapter_info["num_attention_heads"] * adapter_info["head_dim"] * 1024 * torch.finfo(dtype).bits // 8
                / adapter_info["num_key_value_groups"])
    # tensor_parallel rejects a CUDA device object that has no index.
    torch_device = torch.device("cuda:0" if device == "cuda" else "cpu")
    vram = limit_vram(request["vram_limit_mib"]) if device == "cuda" and request.get("vram_limit_mib") else None
    rps = measure_compute_rps(config, torch_device, dtype,
        quant_type=quant_type, tensor_parallel_devices=(torch_device,),
        n_tokens=1, n_steps=16, inference=True)
    gc.collect()
    if device == "cuda":
        torch.cuda.empty_cache()
        available = torch.cuda.mem_get_info()[0]
        if vram is not None:
            available = min(available, vram)
        reserve = max(256 * 2**20, int(2 * 2**30 / 14336 * config.hidden_size))
    else:
        available = min(psutil.virtual_memory().available, int(request["memory_gb"] * 2**30))
        # psutil alone may report the Docker VM's RAM rather than this cgroup.
        for limit_file, used_file in (("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory.current"),
                                     ("/sys/fs/cgroup/memory/memory.limit_in_bytes", "/sys/fs/cgroup/memory/memory.usage_in_bytes")):
            try:
                available = min(available, max(0, int(Path(limit_file).read_text()) - int(Path(used_file).read_text())))
            except (OSError, ValueError):
                pass
        reserve = 256 * 2**20
    if not math.isfinite(rps) or rps <= 0:
        raise RuntimeError("Native Petals benchmark returned no usable throughput")
    return dict(model_id=spec["model_id"], revision=spec["revision"], device=device,
        dtype=dtype_name, quant_type=quant_name.lower(), block_bytes=block, cache_bytes_per_block=cache,
        available_bytes=available, reserve_bytes=reserve,
        capacity_layers=max(0, min(adapter_info["num_hidden_layers"], int((available - reserve) // (block + cache)))),
        inference_rps=rps, measured_at=time.time(), source="petals-native-v1",
        adapter_id=adapter_info["adapter_id"], model_type=adapter_info["model_type"],
        architecture_layers=adapter_info["num_hidden_layers"], architecture_hidden_size=adapter_info["hidden_size"],
        attention_heads=adapter_info["num_attention_heads"], kv_groups=adapter_info["num_key_value_groups"],
        kv_heads=adapter_info["num_key_value_heads"], head_dim=adapter_info["head_dim"])


if __name__ == "__main__":
    def lease_watch():
        while True:
            try:
                valid = time.time() - float(Path("/state/capacity-lease").read_text()) < 90
            except (OSError, ValueError):
                valid = False
            if not valid:
                os._exit(2)
            time.sleep(5)
    threading.Thread(target=lease_watch, daemon=True).start()
    request = json.loads(Path("/state/capacity-request.json").read_text())
    print("CT_CAPACITY " + json.dumps(measure(request)), flush=True)
