"""Local Petals job control. Provider credentials remain in the existing API."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import ipaddress
import itertools
import json
import math
import os
import re
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel
from typing import Union, Dict, Any, Optional
from xml.etree import ElementTree

import provider_sizing
from rate_limit import Quota

CATALOG = {
    "bigscience/bloom-560m": {"layers": 24, "hidden_size": 1024, "parameters": 559214592, "label": "BLOOM 560M · Base completion"},
    "bigscience/bloomz-560m": {"layers": 24, "hidden_size": 1024, "parameters": 559214592, "label": "BLOOMZ 560M · Recommended Q&A"},
    "TinyLlama/TinyLlama-1.1B-Chat-v1.0": {"layers": 22, "hidden_size": 2048, "parameters": 1100048384, "label": "TinyLlama 1.1B Chat · High accuracy"},
    "HuggingFaceTB/SmolLM-1.7B": {"layers": 24, "hidden_size": 2048, "parameters": 1711376384, "label": "SmolLM 1.7B · Llama · 2 safetensors shards"},
    "bigscience/bloom-7b1": {"layers": 30, "hidden_size": 4096, "parameters": 7069016064, "label": "BLOOM 7.1B · Sharded (2 shards, 8GB+ gateway)"},
}
PETALS_NETWORK_REVISION = 2
PETALS_CAPACITY_PROTOCOL = 2
# How long POST /jobs waits for the result; profiling goes on in the background after that.
SUBMIT_WAIT_SECONDS = 5.0


def parse_manifest(content, format="json", extra_catalog: Optional[Dict[str, dict]] = None):
    if isinstance(content, dict):
        value = dict(content)
    elif isinstance(content, str):
        if len(content.encode("utf-8")) > 65536:
            raise ValueError("Upload a JSON or XML manifest smaller than 64 KiB")
        if format == "json":
            try:
                value = json.loads(content)
            except Exception as exc:
                raise ValueError(f"Invalid JSON data: {exc}") from exc
        elif format == "xml":
            if re.search(r"<!DOCTYPE|<!ENTITY", content, re.I):
                raise ValueError("XML DTDs and entities are not supported")
            try:
                root = ElementTree.fromstring(content)
            except ElementTree.ParseError as exc:
                raise ValueError(f"Invalid XML data: {exc}") from exc
            if root.tag != "inference" or root.attrib:
                raise ValueError("XML root must be <inference> without attributes")
            value = {}
            for child in root:
                if child.tag in value or child.attrib or len(child):
                    raise ValueError("Use unique, flat XML fields without attributes")
                value[child.tag] = child.text or ""
        else:
            raise ValueError("Choose JSON or XML")
    else:
        raise ValueError("Upload a JSON or XML manifest")

    for key in ("max_new_tokens", "min_peers", "max_peers", "layers", "hidden_size"):
        if key in value:
            try:
                value[key] = int(value[key])
            except ValueError as exc:
                raise ValueError(f"{key} must be an integer") from exc
    for key in ("benchmark", "auto_peers"):
        if key in value:
            if isinstance(value[key], str):
                value[key] = value[key].strip().lower() == "true"
            elif not isinstance(value[key], bool):
                value[key] = False

    allowed_keys = {"model_id", "revision", "prompt", "max_new_tokens", "min_peers", "max_peers", "auto_peers", "benchmark", "layers", "hidden_size", "label", "weights_bytes", "planner"}
    if not isinstance(value, dict) or set(value) - allowed_keys:
        raise ValueError(f"Allowed fields: {', '.join(sorted(allowed_keys))}")
    if value.get("planner") is not None and value["planner"] not in PLANNERS:
        raise ValueError("planner must be one of " + ", ".join(PLANNERS))
    wb = value.pop("weights_bytes", None)
    if wb is not None and (isinstance(wb, bool) or not isinstance(wb, int) or wb <= 0):
        raise ValueError("weights_bytes must be a positive integer")
    combined_catalog = {**CATALOG, **(extra_catalog or {})}
    model_id = value.get("model_id")
    if not model_id:
        raise ValueError("model_id field is required")
    if model_id not in combined_catalog:
        raise ValueError(f"Unsupported pilot model: {model_id}. Supported models: {', '.join(combined_catalog)}")
    prompt = value.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000:
        raise ValueError("Prompt must contain 1–4000 characters")
    revision = value.get("revision", "main")
    if not isinstance(revision, str) or not re.fullmatch(r"main|[a-f0-9]{40}", revision):
        raise ValueError("Revision must be main or an immutable 40-character commit SHA")
    for name, default, lo, hi in (("max_new_tokens", 32, 1, 128), ("min_peers", 1, 1, 8), ("max_peers", 8, 1, 8)):
        val = value.get(name, default)
        if type(val) is not int or not lo <= val <= hi:
            raise ValueError(f"{name} must be an integer from {lo} to {hi}")
        value[name] = val
    if value["max_peers"] < value["min_peers"]:
        raise ValueError("max_peers must be at least min_peers")
    if type(value.get("benchmark", False)) is not bool:
        raise ValueError("benchmark must be true or false")
    allow_bench = os.getenv("COMPUTETORRENT_ALLOW_COORDINATOR_BENCHMARK", "0").strip().lower() in {"1", "true", "yes"}
    value["benchmark"] = bool(value.get("benchmark", False)) and allow_bench
    return {**value, "model_id": model_id, "revision": revision, "prompt": prompt.strip()}


def resolve_revision(spec, extra_catalog: Optional[Dict[str, dict]] = None):
    from model_architectures import inspect_hf_config, validate_checkpoint_weights
    combined_catalog = {**CATALOG, **(extra_catalog or {})}
    model_meta = combined_catalog[spec["model_id"]]
    hf_repo = model_meta.get("source_identifier") or spec["model_id"]
    url = f"https://huggingface.co/api/models/{hf_repo}/revision/{spec['revision']}?blobs=true"
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            metadata = json.load(response)
    except urllib.error.HTTPError as exc:
        if model_meta.get("is_private"):
            config = model_meta.get("hf_config") or model_meta.get("model_config")
            try:
                architecture = inspect_hf_config(config)
            except ValueError as config_error:
                raise RuntimeError(f"Private model architecture preflight failed: {config_error}") from exc
            return {**spec, **model_meta, **architecture, "weights_bytes": model_meta.get("weights_bytes") or 0}
        if exc.code in {401, 403}:
            raise RuntimeError(
                f"Model '{hf_repo}' is gated or private on Hugging Face (HTTP {exc.code}); "
                "use a public un-gated model or configure access credentials"
            ) from exc
        if exc.code == 404:
            raise RuntimeError(
                f"Model '{hf_repo}' at revision '{spec['revision']}' was not found on Hugging Face (HTTP 404)"
            ) from exc
        raise RuntimeError(f"Could not resolve model revision from Hugging Face (HTTP {exc.code}): {exc}") from exc
    except Exception as exc:
        if model_meta.get("is_private"):
            config = model_meta.get("hf_config") or model_meta.get("model_config")
            try:
                architecture = inspect_hf_config(config)
            except ValueError as config_error:
                raise RuntimeError(f"Private model architecture preflight failed: {config_error}") from exc
            return {**spec, **model_meta, **architecture, "weights_bytes": model_meta.get("weights_bytes") or 0}
        raise RuntimeError(f"Could not resolve model revision from Hugging Face: {exc}") from exc
    if metadata.get("gated") and not (os.getenv("HF_TOKEN") or os.getenv("HUGGING_FACE_HUB_TOKEN")):
        raise RuntimeError(
            f"Model '{hf_repo}' is gated on Hugging Face ('{metadata.get('gated')}'); "
            "use a public un-gated checkpoint or provide HF_TOKEN"
        )
    sha = metadata.get("sha", "")
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        if model_meta.get("is_private"):
            config = model_meta.get("hf_config") or model_meta.get("model_config")
            try:
                architecture = inspect_hf_config(config)
            except ValueError as config_error:
                raise RuntimeError(f"Private model architecture preflight failed: {config_error}") from config_error
            return {**spec, **model_meta, **architecture, "weights_bytes": model_meta.get("weights_bytes") or 0}
        raise RuntimeError("Hugging Face returned no immutable model revision")
    config_url = f"https://huggingface.co/{hf_repo}/resolve/{sha}/config.json"
    try:
        with urllib.request.urlopen(config_url, timeout=30) as response:
            hf_config = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code in {401, 403}:
            raise RuntimeError(
                f"Access denied reading config.json for gated/private model '{hf_repo}' (HTTP {exc.code})"
            ) from exc
        raise RuntimeError(f"Could not read model config.json for {hf_repo}@{sha} (HTTP {exc.code}): {exc}") from exc
    except Exception as exc:
        raise RuntimeError(f"Could not read model config.json for {hf_repo}@{sha}: {exc}") from exc
    try:
        architecture = inspect_hf_config(hf_config)
    except ValueError as exc:
        raise RuntimeError(f"Model architecture preflight failed for {hf_repo}@{sha}: {exc}") from exc
    siblings = metadata.get("siblings") or []
    try:
        weight_info = validate_checkpoint_weights(siblings, hf_repo)
    except ValueError as exc:
        raise RuntimeError(f"Model checkpoint preflight failed for {hf_repo}@{sha}: {exc}") from exc
    weights_bytes = int(weight_info["weights_bytes"])
    shard_manifest = None
    try:
        from shard_metadata import fetch_shard_manifest
        shard_manifest = fetch_shard_manifest(hf_repo, sha, siblings)
    except Exception:
        shard_manifest = None
    result = {
        **spec,
        "revision": sha,
        **model_meta,
        **architecture,
        "weights_bytes": weights_bytes,
        "weight_format": weight_info["weight_format"],
        "weight_file_count": weight_info["weight_file_count"],
    }
    if shard_manifest is not None:
        result["shard_manifest"] = shard_manifest
    return result


# name -> (record dtype, record quant_type, bytes per weight). 4-bit NF4 carries
# quantization tables, hence 4.25 bits as Petals measured.
WEIGHT_FORMATS = {
    "float32": ("float32", "none", 4), "bfloat16": ("bfloat16", "none", 2), "float16": ("float16", "none", 2),
    "int8": ("float16", "int8", 1), "nf4": ("float16", "nf4", 4.25 / 8),
}


def wanted_weights(device):
    """Weight format configured for up-to-date providers."""
    wanted = (os.getenv("COMPUTETORRENT_GPU_WEIGHTS", "float16") if device == "cuda"
              else os.getenv("COMPUTETORRENT_CPU_WEIGHTS", "float32")).strip().lower()
    return wanted if wanted in WEIGHT_FORMATS else "float32"


def planned_weights(info, device):
    """Weight format this provider will load, measure and be planned with.

    Providers that do not list formats run the older float32-only app.
    """
    wanted = wanted_weights(device)
    formats = info.get("profile", {}).get("petals_weight_formats")
    supported = formats.get(device) if isinstance(formats, dict) else None
    return wanted if isinstance(supported, list) and wanted in supported else "float32"


def transfer_compression():
    """How hidden states travel between the coordinator and providers."""
    wanted = os.getenv("COMPUTETORRENT_TRANSFER_COMPRESSION", "float16").strip().lower()
    return wanted if wanted in {"none", "float16", "8bit"} else "float16"


def estimated_block_mib(spec, info, device):
    """Weights of one layer plus 24 MiB of runtime overhead, before measuring."""
    return provider_sizing.block_mib(spec["hidden_size"], WEIGHT_FORMATS[planned_weights(info, device)][2])


def provider_capacity(spec, info, *, use_native=True):
    """Use the same current capability checks for initial and replacement stages."""
    profile = info.get("profile", {})
    if (info.get("busy") or info.get("state") in {"paused", "offline", "busy"}
            or profile.get("petals_enabled") is not True or profile.get("docker_ok") is not True
            or profile.get("petals_protocol_version") != 1
            or profile.get("petals_network_revision") != PETALS_NETWORK_REVISION
            or profile.get("petals_capacity_protocol") != PETALS_CAPACITY_PROTOCOL):
        return 0, "cpu"
    try:
        values = [float(profile.get(key, 0)) for key in
                  ("free_ram_gb", "memory_limit_gb", "disk_free_gb", "gpu_free_mib")]
        if any(not math.isfinite(v) or v < 0 for v in values):
            return 0, "cpu"
        ram, limit, disk, gpu = values
        ram = min(ram, limit)
        if ram < 0.4 or disk < 2:
            return 0, "cpu"
        cuda = bool(profile.get("petals_cuda_ready") and gpu >= 2048)
        # In Petals, CUDA servers host blocks directly in GPU VRAM.
        # System RAM only needs to be sufficient for buffers and host processes.
        # For CPU servers, blocks are hosted in system RAM.
        memory = gpu if cuda else ram * 1024
        per_block = estimated_block_mib(spec, info, "cuda" if cuda else "cpu")
        usable_memory = max(0.0, memory * 0.90 - 128) if cuda else max(0.0, memory * 0.90 - 256)
        cap = max(0, min(spec["layers"], int(usable_memory / per_block)))
        native = native_capacity(spec, info) if use_native else None
        if native and native["device"] == ("cuda" if cuda else "cpu"):
            bytes_per_block = native["block_bytes"] + native["cache_bytes_per_block"]
            current_budget = max(0, memory * 2**20 - native["reserve_bytes"])
            cap = max(0, min(spec["layers"], int(native["capacity_layers"]), int(current_budget / bytes_per_block)))
        return cap, "cuda" if cuda else "cpu"
    except (TypeError, ValueError, OverflowError):
        return 0, "cpu"


def native_capacity(spec, info):
    if native_capacity_error(spec, info) is not None:
        return None
    record = info.get("profile", {}).get("petals_capacity", {})
    try:
        profile = info.get("profile", {})
        expected_device = "cuda" if profile.get("petals_cuda_ready") and float(profile.get("gpu_free_mib", 0)) >= 2048 else "cpu"
        if record.get("device") != expected_device:
            return None
        if not -300 <= time.time() - float(record["measured_at"]) <= 3600:
            return None
        for key in ("block_bytes", "cache_bytes_per_block", "available_bytes", "reserve_bytes", "capacity_layers", "inference_rps"):
            value = float(record[key])
            if not math.isfinite(value) or value < 0:
                return None
        if record["block_bytes"] <= 0 or record["inference_rps"] <= 0:
            return None
        return record
    except (KeyError, TypeError, ValueError):
        return None


def native_capacity_error(spec, info):
    """Explain why a provider's native capacity record cannot be trusted."""
    record = info.get("profile", {}).get("petals_capacity")
    if not isinstance(record, dict):
        return "provider has not reported a native capacity record"
    expected_model_id = spec.get("source_identifier") or spec.get("model_id")
    if record.get("model_id") != expected_model_id:
        return f"model ID mismatch (expected {expected_model_id!r}, received {record.get('model_id')!r})"
    if record.get("revision") != spec.get("revision"):
        return f"revision mismatch (expected {spec.get('revision')!r}, received {record.get('revision')!r})"
    if record.get("source") != "petals-native-v1":
        return f"unsupported measurement source {record.get('source')!r}"
    weights = planned_weights(info, record.get("device"))
    if (record.get("dtype"), record.get("quant_type")) != WEIGHT_FORMATS[weights][:2]:
        return (f"measured with {record.get('dtype')!r}/{record.get('quant_type')!r} weights, "
                f"but {weights} is planned for this provider")
    if spec.get("adapter_id") and record.get("adapter_id") != spec["adapter_id"]:
        return f"architecture adapter mismatch (expected {spec['adapter_id']!r}, received {record.get('adapter_id')!r})"
    if spec.get("model_type") and record.get("model_type") != spec["model_type"]:
        return f"architecture type mismatch (expected {spec['model_type']!r}, received {record.get('model_type')!r})"
    for spec_key, record_key in (("layers", "architecture_layers"), ("hidden_size", "architecture_hidden_size"),
                                 ("num_attention_heads", "attention_heads"), ("num_key_value_heads", "kv_heads"),
                                 ("head_dim", "head_dim")):
        expected = spec.get(spec_key)
        actual = record.get(record_key)
        if expected is not None and actual != expected:
            return f"architecture field {record_key!r} mismatch (expected {expected!r}, received {actual!r})"
    dimension_keys = ("architecture_layers", "architecture_hidden_size", "attention_heads", "kv_groups", "kv_heads", "head_dim")
    if any(type(record.get(key)) is not int or record[key] <= 0 for key in dimension_keys):
        return "measurement is missing positive architecture dimensions"
    profile = info.get("profile", {})
    try:
        expected_device = "cuda" if profile.get("petals_cuda_ready") and float(profile.get("gpu_free_mib", 0)) >= 2048 else "cpu"
    except (TypeError, ValueError, OverflowError):
        return "provider GPU memory value is invalid"
    if record.get("device") != expected_device:
        return f"device mismatch (expected {expected_device!r}, received {record.get('device')!r})"
    try:
        age = time.time() - float(record["measured_at"])
    except (KeyError, TypeError, ValueError):
        return "measurement timestamp is missing or invalid"
    if not -300 <= age <= 3600:
        return f"measurement is stale or from the future (age {age:.1f}s; maximum age 3600s)"
    required = ("block_bytes", "cache_bytes_per_block", "available_bytes", "reserve_bytes",
                "capacity_layers", "inference_rps")
    for key in required:
        try:
            value = float(record[key])
        except (KeyError, TypeError, ValueError):
            return f"measurement field {key!r} is missing or not numeric"
        if not math.isfinite(value) or value < 0:
            return f"measurement field {key!r} is negative or non-finite"
    if float(record["block_bytes"]) <= 0:
        return "measured block_bytes must be positive"
    if float(record["inference_rps"]) <= 0:
        return "measured inference_rps must be positive"
    return None


def provider_weight(spec, info, cap, device):
    """Uncapped memory capacity for cold starts, not invented GPU speed ratios.

    Native per-block inference_rps is used instead when all candidates have
    matching fresh Petals measurements. Mixing those units is forbidden.
    """
    profile = info.get("profile", {})
    memory = float(profile.get("gpu_free_mib", 0)) if device == "cuda" else min(
        float(profile.get("free_ram_gb", 0)), float(profile.get("memory_limit_gb", 0))) * 1024
    per_block = estimated_block_mib(spec, info, device)
    reserve = 128 if device == "cuda" else 256
    return max(0.1, (memory * .90 - reserve) / per_block)


def replacement_stage(spec, stage, peers, assigned_nodes):
    """Pick only a spare that can host the entire interrupted contiguous range."""
    required = stage["end"] - stage["start"]
    candidates = []
    for node, info in peers.items():
        if node in assigned_nodes:
            continue
        capacity, device = provider_capacity(spec, info)
        if capacity >= required:
            candidates.append((capacity, node, device))
    if not candidates:
        return None
    _, node, device = min(candidates)
    return {**stage, "node_id": node, "device": device}


def baseline_candidates(spec, peers):
    """Providers with room for this model, the ones to use first at the front."""
    candidates = []
    for node, info in peers.items():
        cap, device = provider_capacity(spec, info)
        if cap > 0:
            candidates.append({"node_id": node, "capacity": cap, "device": device,
                               "weight": provider_weight(spec, info, cap, device), "count": 0})
    # All weights have the same units: native per-block rate or memory capacity.
    measured = {c["node_id"]: native_capacity(spec, peers[c["node_id"]]) for c in candidates}
    basis = "estimated_memory_capacity"
    if candidates and all(measured.values()):
        basis = "native_inference_rps"
        for c in candidates:
            c["weight"] = measured[c["node_id"]]["inference_rps"]
    candidates.sort(key=lambda x: (-x["weight"], -x["capacity"], x["node_id"]))
    return candidates, basis


def model_requirements(spec):
    """What a catalog or private model needs, whoever is online."""
    return provider_sizing.official_requirements(
        spec, *((name, WEIGHT_FORMATS[name][2]) for name in (wanted_weights("cpu"), wanted_weights("cuda"))))


def live_selection(spec, peers):
    """How many of these providers a run of this model should use, and which.

    The portal shows this and auto_peer_limits() plans with it, so the number on
    the screen is the number the run gets as long as the providers stay the same.
    """
    spec = {**spec, "layers": max(1, int(spec.get("layers") or 24)), "hidden_size": int(spec.get("hidden_size") or 1024)}
    if not spec.get("revision") or spec["revision"] == "main":
        # The catalog names no commit: use the one the newest measurements are for.
        wanted = spec.get("source_identifier") or spec.get("model_id")
        records = [r for r in ((i.get("profile") or {}).get("petals_capacity") for i in peers.values())
                   if isinstance(r, dict) and r.get("model_id") == wanted
                   and type(r.get("measured_at")) in (int, float)]
        spec["revision"] = max(records, key=lambda r: r["measured_at"])["revision"] if records else None
    ordered, basis = baseline_candidates(spec, peers)
    capacities, needs = [c["capacity"] for c in ordered], model_requirements(spec)
    blocks = needs["ram_per_layer_mib"], needs["vram_per_layer_mib"]
    result = provider_sizing.size_selection(spec["layers"], capacities)
    chosen = provider_sizing.keep_enough_capacity(ordered, spec["layers"], result["max_providers"] or 0)
    found, expected, rows = {c["node_id"]: c for c in ordered}, {c["node_id"] for c in chosen}, []
    for node, info in peers.items():
        profile, one = info.get("profile") or {}, found.get(node)
        try:
            gpu = float(profile.get("gpu_free_mib") or 0)
            ram = min(float(profile.get("free_ram_gb") or 0), float(profile.get("memory_limit_gb") or 0))
        except (TypeError, ValueError):
            gpu, ram = 0.0, 0.0
        device = one["device"] if one else "cuda" if profile.get("petals_cuda_ready") and gpu >= 2048 else "cpu"
        free = gpu / 1024 if device == "cuda" else ram
        rows.append({
            "node_id": node, "device": device, "free_gb": round(free, 1) if math.isfinite(free) else None,
            "capacity_layers": one["capacity"] if one else 0, "expected": node in expected,
            "measured": bool(one and native_capacity(spec, info)),
            "busy": bool(info.get("busy") or info.get("state") == "busy"), "paused": info.get("state") == "paused",
        })
    rows.sort(key=lambda r: (not r["expected"], -r["capacity_layers"], r["node_id"]))
    return {
        **result, "layers": spec["layers"], "online_providers": len(peers), "capable_providers": len(ordered),
        "layer_capacity": sum(capacities), "basis": basis, "providers": rows,
        "shortage": None if result["can_host"] else provider_sizing.shortage(spec["layers"], capacities, *blocks),
        "smooth_shortage": provider_sizing.shortage(spec["layers"], capacities, *blocks, comfortable=True)
        if result["can_host"] and not result["smooth"] else None,
    }


def auto_peer_limits(spec, peers):
    """The recipe with min/max providers sized to these peers, if it asked for that.

    Peers that cannot hold the model leave the limits wide open, so that the
    planner reports its own reason.
    """
    if not spec.get("auto_peers"):
        return spec
    sized = live_selection(spec, peers)
    return {**spec, "min_peers": sized["min_providers"] or 1,
            "max_peers": sized["max_providers"] or provider_sizing.MAX_PROVIDERS}


def baseline_placement(spec, peers):
    """
    Allocate model layers according to Petals capacity-aware load balancing.
    Peers with higher capacity (e.g. GPUs, more VRAM/RAM) receive proportionally
    more layers. Weaker devices receive smaller segments, avoiding equal-split bottlenecks.
    """
    candidates, basis = baseline_candidates(spec, peers)
    candidates = provider_sizing.keep_enough_capacity(candidates, spec["layers"], spec.get("max_peers", 8))
    min_p = spec.get("min_peers", 2)
    if len(candidates) < min_p:
        raise ValueError(f"Need at least {min_p} connected layer provider(s), but found {len(candidates)}")
    
    total_cap = sum(c["capacity"] for c in candidates)
    if total_cap < spec["layers"]:
        raise ValueError(f"Connected providers can host {total_cap} of {spec['layers']} layers; free more RAM or connect another capable PC")
    
    total_layers = spec["layers"]
    num_candidates = len(candidates)

    # 1. Base allocation: every participating candidate gets at least 1 layer
    # if total_layers >= num_candidates
    if total_layers >= num_candidates:
        for c in candidates:
            c["count"] = 1
        remaining = total_layers - num_candidates
    else:
        remaining = total_layers

    # 2. Distribute remaining layers proportionally according to capacity weight:
    # Each step selects the candidate whose current allocation is furthest below
    # its capacity-weighted fair share (arg min count / weight), subject to physical capacity cap.
    for _ in range(remaining):
        eligible = [c for c in candidates if c["count"] < c["capacity"]]
        if not eligible:
            raise ValueError(f"Provider memory limits prevent allocating all {total_layers} layers")
        c = min(eligible, key=lambda c: (c["count"] / c["weight"], -c["capacity"]))
        c["count"] += 1
    
    # 3. Create contiguous pipeline stages [start, end) in a stable deterministic
    # order: place the highest-share provider first, then order remaining
    # providers by node_id so similar-speed peers never swap layer ranges between
    # runs and invalidate their local per-layer safetensors cache.
    active_candidates = [item for item in candidates if item["count"] > 0]
    max_count = max((item["count"] for item in active_candidates), default=0)
    plan, start = [], 0
    for c in sorted(active_candidates, key=lambda x: (0 if x["count"] == max_count else 1, x["node_id"])):
        plan.append({
            "node_id": c["node_id"],
            "start": start,
            "end": start + c["count"],
            "device": c["device"],
            "capacity_layers": c["capacity"],
            "allocation_weight": round(c["weight"], 4),
            "allocation_basis": basis
        })
        start += c["count"]

    return plan


def shard_aware_placement(spec, peers):
    """Place contiguous layer groups without assigning one file to two nodes.

    Hugging Face/Petals downloads whole checkpoint shard files. We therefore
    only cut the pipeline where the index proves the files on either side are
    disjoint. Capacity still determines which providers can host each group;
    this may produce uneven ranges or use fewer providers than are connected.
    """
    from shard_metadata import layer_aligned_boundaries

    manifest = spec.get("shard_manifest") or {}
    layers = int(spec["layers"])
    boundaries = layer_aligned_boundaries(manifest, layers)
    if len(boundaries) < 3:
        if int(spec.get("min_peers", 1)) == 1:
            for node, info in peers.items():
                capacity, device = provider_capacity(spec, info)
                if capacity >= layers:
                    return [{"node_id": node, "start": 0, "end": layers, "device": device,
                             "capacity_layers": capacity, "allocation_weight": 1.0,
                             "allocation_basis": "shard_aware_capacity"}]
        raise ValueError(
            "This checkpoint has no safe layer-aligned shard split; using multiple providers would download a shard more than once"
        )

    candidates = []
    for node, info in peers.items():
        capacity, device = provider_capacity(spec, info)
        if capacity <= 0:
            continue
        measured = native_capacity(spec, info)
        weight = (float(measured["inference_rps"]) if measured else
                  float(provider_weight(spec, info, capacity, device)))
        candidates.append({"node_id": node, "capacity": capacity, "device": device,
                           "weight": max(weight, 1e-9)})
    candidates.sort(key=lambda item: (-item["weight"], -item["capacity"], item["node_id"]))
    candidates = provider_sizing.keep_enough_capacity(candidates, layers, int(spec.get("max_peers", 8)))
    min_peers = int(spec.get("min_peers", 1))
    max_stages = min(len(candidates), len(boundaries) - 1, int(spec.get("max_peers", 8)))

    # Maximize safe provider participation first, then choose the most balanced
    # capacity-weighted contiguous partition that fits every provider.
    for stage_count in range(max_stages, min_peers - 1, -1):
        best = None
        for selected in itertools.combinations(candidates, stage_count):
            total_weight = sum(item["weight"] for item in selected)
            states = {0: (0.0, [])}
            for stage_idx, provider in enumerate(selected):
                next_states = {}
                remaining_stages = stage_count - stage_idx - 1
                for start_idx, (cost, ranges) in states.items():
                    last_end_idx = len(boundaries) - 1 - remaining_stages
                    for end_idx in range(start_idx + 1, last_end_idx + 1):
                        start, end = boundaries[start_idx], boundaries[end_idx]
                        count = end - start
                        if count > provider["capacity"]:
                            continue
                        share_error = count / layers - provider["weight"] / total_weight
                        candidate_cost = cost + share_error * share_error
                        previous = next_states.get(end_idx)
                        if previous is None or candidate_cost < previous[0]:
                            next_states[end_idx] = (candidate_cost, ranges + [(start, end, provider)])
                states = next_states
                if not states:
                    break
            result = states.get(len(boundaries) - 1)
            if result and (best is None or result[0] < best[0]):
                best = result
        if best is not None:
            plan = []
            for start, end, provider in best[1]:
                plan.append({
                    "node_id": provider["node_id"], "start": start, "end": end,
                    "device": provider["device"], "capacity_layers": provider["capacity"],
                    "allocation_weight": round(provider["weight"], 4),
                    "allocation_basis": "shard_aware_capacity",
                })
            return plan

    raise ValueError(
        f"Layer-aligned shard groups cannot fit across {min_peers} or more providers; connect providers with more per-node capacity or use a checkpoint with smaller layer-aligned shards"
    )


PLANNERS = ("auto", "baseline", "sun", "petals")


def planner_policy(spec):
    """One request may name its planner, so experiments can alternate them."""
    policy = spec.get("planner") or os.getenv("COMPUTETORRENT_PLANNER", "auto")
    if policy not in PLANNERS:
        raise ValueError("COMPUTETORRENT_PLANNER must be " + ", ".join(PLANNERS[:-1]) + " or " + PLANNERS[-1])
    return policy


def known_links(spec, peers, calibration):
    """Measured round trips to the coordinator, for Petals' routing."""
    from sun_runtime import calibration_key, CalibrationUnavailable
    links = {}
    for node, info in peers.items():
        try:
            record = (calibration or {}).get(calibration_key(spec, node, info, provider_capacity(spec, info)[1])) or {}
        except (CalibrationUnavailable, KeyError, TypeError):
            continue
        value = record.get("estimated_round_trip_seconds")
        if type(value) in (int, float) and math.isfinite(value) and value >= 0:
            links[node] = float(value)
    return links


def petals_placement(spec, peers, calibration=None):
    """The original Petals placement and routing. Returns (route, all hosted ranges)."""
    import petals_placement as petals
    hosts, devices, block_seconds = [], {}, {}
    for node, info in peers.items():  # Connection order is the joining order.
        capacity, device = provider_capacity(spec, info)
        native = native_capacity(spec, info)
        if capacity < 1 or not native:
            continue
        hosts.append((node, capacity, native["inference_rps"]))
        devices[node], block_seconds[node] = device, 1 / float(native["inference_rps"])
    spans = petals.place(spec["layers"], hosts)
    chain = petals.route(spec["layers"], spans, block_seconds, known_links(spec, peers, calibration))
    if chain is None:
        raise ValueError(f"Petals' placement leaves some of the {spec['layers']} layers without a provider")
    def stage(node, start, end):
        return dict(node_id=node, start=start, end=end, device=devices[node], capacity_layers=dict(
            (h[0], h[1]) for h in hosts)[node], allocation_basis="petals_original")
    return [stage(*c) for c in chain], [stage(n, a, b) for n, (a, b) in spans.items()]


def petals_pool_route(spec, pool, peers, measured, sessions, calibration):
    """Petals' choice in a warm pool: prefers free caches, never predicts a wait."""
    import petals_placement as petals
    from sun_runtime import as_placements, pool_servers
    from sun_optimizer import Infeasible, cache_wait
    servers = pool_servers(pool, measured) or []
    ready = {s.node_id: s for s in (pool.live_stages(serving_only=True)
                                    if pool.covers(pool.live_stages(serving_only=True)) else pool.live_stages())}
    if {s.node_id for s in servers} < set(ready):
        return None
    models = {s.node_id: s for s in servers}
    hosting = as_placements([dict(node_id=s.node_id, start=s.start, end=s.end) for s in pool.live_stages()], servers)
    placed, now = {h.node_id: h for h in hosting}, time.time()
    def wait(node, blocks):
        return cache_wait(models[node], placed[node], blocks, (sessions or {}).get(node, ()), now)
    chain = petals.route(pool.layers, {n: (s.start, s.end) for n, s in ready.items()},
                         {n: models[n].decode_seconds for n in ready}, known_links(spec, peers, calibration),
                         has_cache=lambda n, blocks: wait(n, blocks) == 0)
    if chain is None or any(not math.isfinite(wait(n, b - a)) for n, a, b in chain):
        raise Infeasible("No Petals route through the pool can hold this request")
    plan = [dict(node_id=n, start=a, end=b, device=ready[n].device, peer_id=ready[n].peer_id,
                 transport=ready[n].transport, allocation_basis="petals_original") for n, a, b in chain]
    waiting = max(wait(n, b - a) for n, a, b in chain)
    if waiting > 0:
        raise Infeasible("Petals chose a server whose cache is full; it retries until there is room")
    return plan, servers, hosting, dict(algorithm="petals_original_pool_reuse", wait_seconds=0.0)


def cached_affinity_placement(spec, peers, past_jobs):
    """Reuse the most recent verified serving split when the same providers still fit.

    Prevents unnecessary multi-GB layer re-downloads after orchestrator restarts
    or small micro-benchmark fluctuations when every provider already cached its
    assigned layer slices on disk.
    """
    if not past_jobs:
        return None
    model_id = spec.get("model_id")
    revision = spec.get("revision")
    layers = int(spec["layers"])
    min_peers = int(spec.get("min_peers", 1))
    max_peers = int(spec.get("max_peers", 8))

    eligible = {}
    for node, info in peers.items():
        cap, dev = provider_capacity(spec, info)
        if cap > 0:
            measured = native_capacity(spec, info)
            weight = (float(measured["inference_rps"]) if measured else
                      float(provider_weight(spec, info, cap, dev)))
            eligible[node] = (cap, dev, max(weight, 1e-9))
    if len(eligible) < min_peers:
        return None
    eligible_nodes = set(eligible)

    ordered = sorted(
        (j for j in past_jobs if isinstance(j, dict)),
        key=lambda j: float(j.get("updated_at") or j.get("created_at") or 0.0),
        reverse=True,
    )
    for job in ordered:
        j_spec = job.get("spec") or {}
        if j_spec.get("model_id") != model_id or j_spec.get("revision") != revision:
            continue
        prev_plan = job.get("plan")
        if not isinstance(prev_plan, list) or not (min_peers <= len(prev_plan) <= max_peers):
            continue
        prev_nodes = [st.get("node_id") for st in prev_plan]
        if len(set(prev_nodes)) != len(prev_nodes) or set(prev_nodes) != eligible_nodes:
            continue
        stage_status = job.get("stage_status") or {}
        # Require every stage in the past job to have actually reached 'serving'
        # (confirming its assigned layer files were verified and cached on disk).
        all_served = True
        cursor = 0
        reused = []
        for st in prev_plan:
            nid = st["node_id"]
            start, end = int(st["start"]), int(st["end"])
            if start != cursor or end <= start:
                all_served = False
                break
            st_info = stage_status.get(nid) or {}
            st_prog = st_info.get("progress") or {}
            if st_info.get("status") != "serving" and st_prog.get("phase") != "serving":
                all_served = False
                break
            cap, dev, weight = eligible[nid]
            if (end - start) > cap:
                all_served = False
                break
            reused.append({
                "node_id": nid,
                "start": start,
                "end": end,
                "device": dev,
                "capacity_layers": cap,
                "allocation_weight": round(weight, 4),
                "allocation_basis": "cached_layer_affinity",
            })
            cursor = end
        if all_served and cursor == layers:
            return reused
    return None


def last_sun_plan(spec, past_jobs):
    """Most recent Sun split of this checkpoint that every provider really served."""
    jobs = [j for j in past_jobs or [] if isinstance(j, dict)
            and str((j.get("optimizer") or {}).get("algorithm", "")).startswith("sun_cg_bp")
            and (j.get("spec") or {}).get("model_id") == spec.get("model_id")
            and (j.get("spec") or {}).get("revision") == spec.get("revision")
            and isinstance(j.get("plan"), list) and j["plan"]]
    for job in sorted(jobs, key=lambda j: float(j.get("updated_at") or j.get("created_at") or 0), reverse=True):
        status = job.get("stage_status") or {}
        if job.get("status") == "completed" or all(
                (status.get(s["node_id"]) or {}).get("status") == "serving" for s in job["plan"]):
            return job["plan"]
    return None


def placement(
    spec,
    peers,
    *,
    calibration=None,
    policy=None,
    diagnostics=None,
    target_requests=1,
    past_jobs=None,
    persistent=False,
    active_sessions=None,
):
    """Auto always runs Sun's plan once native and activation-path measurements exist.

    Before that it needs one ordinary run to collect them: a cached split, a
    shard-aligned split or the capacity baseline, in that order.
    """
    from sun_runtime import sun_plan, CalibrationUnavailable
    from sun_optimizer import Infeasible
    policy = policy or planner_policy(spec)
    note = diagnostics if diagnostics is not None else {}

    def _attach_sun_shadow(chosen_plan):
        """Record comparable Sun vs chosen-plan predicted timings when calibration exists."""
        if calibration is None:
            return
        try:
            s_plan, s_ev = sun_plan(
                spec, peers, provider_capacity, native_capacity, calibration,
                baseline_plan=chosen_plan, target_requests=target_requests,
                persistent=persistent, active_sessions=active_sessions,
            )
            note["sun_shadow_comparison"] = {
                "sun_algorithm": s_ev.get("algorithm"),
                "sun_estimated_per_token_seconds": s_ev.get("estimated_per_token_seconds"),
                "baseline_estimated_per_token_seconds": s_ev.get("baseline_estimated_per_token_seconds"),
                "sun_layer_ranges": [
                    {"node_id": st["node_id"], "start": st["start"], "end": st["end"]}
                    for st in s_plan
                ],
                "include_prefill_eq8": s_ev.get("include_prefill_eq8"),
            }
            if "baseline_estimated_per_token_seconds" in s_ev:
                note.setdefault("baseline_estimated_per_token_seconds", s_ev["baseline_estimated_per_token_seconds"])
            if "estimated_per_token_seconds" in s_ev:
                note.setdefault("estimated_per_token_seconds", s_ev["estimated_per_token_seconds"])
        except (CalibrationUnavailable, Infeasible, ValueError) as exc:
            note["sun_shadow_reason"] = str(exc)[:300]

    if policy == 'petals':
        plan, hosted = petals_placement(spec, peers, calibration)
        note.update(algorithm='petals_original', requested_policy=policy, hosted_ranges=hosted,
                    layer_ranges=[{"node_id": s["node_id"], "start": s["start"], "end": s["end"]} for s in plan],
                    explanation="Petals' own block placement and routing, for comparison.")
        _attach_sun_shadow(plan)
        return plan

    if policy != 'baseline' and calibration is not None:
        try:
            baseline = baseline_placement(spec, peers)
        except ValueError:
            baseline = None
        try:
            plan, evidence = sun_plan(spec, peers, provider_capacity, native_capacity, calibration,
                                      baseline_plan=baseline, target_requests=target_requests,
                                      persistent=persistent, active_sessions=active_sessions,
                                      previous_plan=None if persistent else last_sun_plan(spec, past_jobs))
            note.update(evidence, predicted_plan_valid=True, requested_policy=policy)
            base_cost = evidence.get('baseline_estimated_per_token_seconds')
            if base_cost is not None:
                # Reported, never acted on: Sun's plan runs whenever it is feasible.
                note['baseline_predicted_faster'] = base_cost < evidence['estimated_per_token_seconds']
            return plan
        except (CalibrationUnavailable, Infeasible) as error:
            if policy == 'sun':
                raise ValueError('Sun planner prerequisites: ' + str(error)) from error
            note.update(fallback_reason=str(error))
    elif policy == 'sun':
        raise ValueError('Sun planner requires measured activation calibration')
    # Reached only for the baseline policy, or in auto while Sun has no
    # measurements yet. The run made here supplies them for the next request.
    # An explicit baseline must not inherit a split that another planner made.
    reused_plan = cached_affinity_placement(spec, peers, past_jobs if policy != 'baseline' else [
        j for j in past_jobs or [] if (j.get('optimizer') or {}).get('requested_policy') == 'baseline'])
    if reused_plan is not None:
        note.update(
            algorithm="cached_layer_affinity",
            requested_policy=policy,
            shard_download_deduplication=True,
            planned_provider_count=len(reused_plan),
            layer_ranges=[{"node_id": stage["node_id"], "start": stage["start"], "end": stage["end"]}
                          for stage in reused_plan],
            explanation="Reused verified cached layer ranges for the same provider set to avoid re-downloading weights.",
        )
        _attach_sun_shadow(reused_plan)
        return reused_plan
    manifest = spec.get("shard_manifest")
    if isinstance(manifest, dict) and manifest.get("sharded"):
        try:
            plan = shard_aware_placement(spec, peers)
        except ValueError as shard_error:
            # Some valid checkpoints place tensors for distant layers in the
            # same large safetensors file. Refusing the run would make those
            # models unusable; fall back to the ordinary capacity planner and
            # expose why a shard may be downloaded by more than one provider.
            plan = baseline_placement(spec, peers)
            note.update(
                algorithm="baseline_shard_overlap_fallback",
                requested_policy=policy,
                shard_download_deduplication=False,
                shard_deduplication_reason=str(shard_error),
                planned_provider_count=len(plan),
                layer_ranges=[{"node_id": stage["node_id"], "start": stage["start"], "end": stage["end"]}
                              for stage in plan],
                explanation="No feasible exclusive shard split; using normal capacity-aware layers. Some weight files may be downloaded on multiple providers.",
            )
            _attach_sun_shadow(plan)
            return plan
        note.update(
            algorithm="shard_aware_capacity",
            requested_policy=policy,
            shard_download_deduplication=True,
            planned_provider_count=len(plan),
            layer_ranges=[{"node_id": stage["node_id"], "start": stage["start"], "end": stage["end"]}
                          for stage in plan],
            explanation="Layer cuts keep every indexed weight shard on one provider; layer ranges may be uneven.",
        )
        _attach_sun_shadow(plan)
        return plan
    note.update(algorithm='baseline', requested_policy=policy)
    plan = baseline_placement(spec, peers)
    if policy == 'baseline':
        _attach_sun_shadow(plan)
    return plan


RESTART_ERROR = "Coordinator restarted; resubmit to allocate fresh peer sessions"
RESUME_WAIT_SECONDS = float(os.getenv("COMPUTETORRENT_RESUME_WAIT_SECONDS", "180"))
# What a user chose. The rest of a stored spec was looked up and is looked up again.
RECIPE_FIELDS = ("model_id", "revision", "prompt", "max_new_tokens", "min_peers", "max_peers", "auto_peers", "benchmark",
                 "planner")
MAX_RESTARTS = 3  # A run that takes the coordinator down with it must not do so forever.

# What lists of jobs show. Everything else is loaded for one job at a time.
_SUMMARY_FIELDS = ("id", "owner_user_id", "status", "created_at", "updated_at", "error", "progress", "queue_position",
                   "queue_reason", "estimated_wait_seconds", "retried_from",
                   *("spec." + name for name in ("model_id", "revision", "prompt", "max_new_tokens", "min_peers",
                                                 "max_peers", "auto_peers", "label")),
                   *("metrics." + name for name in ("model_load_seconds", "distributed_generation_seconds",
                                                    "generated_tokens", "total_seconds", "elapsed_seconds", "percent",
                                                    "throughput_tokens_per_sec", "baseline_token_match_pct")))


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        with self.db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS optimizer_calibration (key TEXT PRIMARY KEY, body TEXT NOT NULL)")
        with self.db() as db:
            unfinished = db.execute("SELECT body FROM jobs WHERE json_extract(body, '$.status') "
                                    "NOT IN ('completed', 'failed', 'cancelled')").fetchall()
        # Runs that a restart interrupted. install() continues them once providers are back.
        self.interrupted = []
        for job in (json.loads(row[0]) for row in unfinished):
            job["restarts"] = int(job.get("restarts") or 0) + 1
            if job["restarts"] > MAX_RESTARTS or RESUME_WAIT_SECONDS <= 0:
                job.update(status="failed", error=RESTART_ERROR)
            else:
                self.interrupted.append(job)
                job.update(status="queued", queue_reason="The coordinator restarted; waiting for providers to reconnect")
            self.save(job)

    def db(self):
        return sqlite3.connect(self.path, timeout=15)

    def encode(self, job):
        """The text to store. Made by the thread that owns `job`, as others may change it."""
        self.settle_stages(job)
        job["updated_at"] = time.time()
        return json.dumps(job)

    def write(self, job_id, body):
        with self.db() as db:
            db.execute("INSERT OR REPLACE INTO jobs VALUES (?, ?)", (job_id, body))

    def save(self, job):
        self.write(job["id"], self.encode(job))

    @staticmethod
    def _owner_filter(owners):
        if owners is None:
            return "", []
        owner = "json_extract(body, '$.owner_user_id')"
        values = [name for name in owners if name is not None]
        return (f"WHERE ({owner} IN ({', '.join('?' * len(values))}){f' OR {owner} IS NULL' if None in owners else ''})",
                values)

    def summaries(self, owners=None):
        """The latest 100 jobs without their bulk: timings, logs and stage details stay in get()."""
        where, values = self._owner_filter(owners)
        columns = ", ".join(f"json_extract(body, '$.{field}')" for field in _SUMMARY_FIELDS)
        with self.db() as db:
            rows = db.execute(f"SELECT json_extract(body, '$.plan'), {columns} FROM jobs {where} "
                              "ORDER BY rowid DESC LIMIT 100", values).fetchall()
        found = []
        for plan, *fields in rows:
            job = {"spec": {}, "metrics": {}, "plan": [
                {key: stage.get(key) for key in ("node_id", "start", "end", "device")} for stage in json.loads(plan or "[]")]}
            for field, value in zip(_SUMMARY_FIELDS, fields):
                group, _, name = field.rpartition(".")
                if value is not None:
                    (job[group] if group else job)[name] = bool(value) if name == "auto_peers" else value
            if "prompt" in job["spec"]:
                job["spec"]["prompt"] = job["spec"]["prompt"][:160]
            found.append(job)
        return found

    def all(self, owners=None):
        """The latest 100 jobs: of everybody, or only of these owners (None: no owner)."""
        where, values = self._owner_filter(owners)
        with self.db() as db:
            rows = db.execute(f"SELECT body FROM jobs {where} ORDER BY rowid DESC LIMIT 100", values).fetchall()
        return [self.settle_stages(json.loads(r[0])) for r in rows]

    def arrivals(self, limit=2000):
        """Request history for load estimates; all() is cut at 100 full jobs."""
        fields = ("status", "created_at", "spec.model_id", "spec.revision",
                  "metrics.distributed_generation_seconds", "metrics.model_load_seconds")
        columns = ", ".join(f"json_extract(body, '$.{f}')" for f in fields)
        with self.db() as db:
            rows = db.execute(f"SELECT {columns} FROM jobs ORDER BY json_extract(body, '$.created_at') DESC LIMIT ?",
                              (limit,)).fetchall()
        return [dict(status=r[0], created_at=r[1], spec=dict(model_id=r[2], revision=r[3]),
                     metrics=dict(distributed_generation_seconds=r[4], model_load_seconds=r[5])) for r in rows]

    def open_jobs(self, owner):
        with self.db() as db:
            return db.execute("SELECT COUNT(*) FROM jobs WHERE json_extract(body, '$.owner_user_id') = ? AND "
                              "json_extract(body, '$.status') NOT IN ('completed', 'failed', 'cancelled')", (owner,)).fetchone()[0]

    def calibrations(self):
        with self.db() as db:
            return {key: json.loads(body) for key,body in db.execute('SELECT key,body FROM optimizer_calibration')}

    def save_calibrations(self, records):
        with self.db() as db:
            db.executemany('INSERT OR REPLACE INTO optimizer_calibration VALUES (?, ?)',
                           [(key,json.dumps(value)) for key,value in records.items()])
            # Bound persisted measurement history; old evidence is not routing input.
            for key,body in db.execute('SELECT key,body FROM optimizer_calibration').fetchall():
                if time.time()-json.loads(body).get('measured_at',0)>86400:
                    db.execute('DELETE FROM optimizer_calibration WHERE key=?',(key,))

    @staticmethod
    def settle_stages(job):
        if job.get("status") in {"failed", "cancelled"}:
            for state in job.get("stage_status", {}).values():
                if state.get("status") not in {"failed", "stopped", "completed"}:
                    state.update(last_status=state.get("status"), status="stopped")
        return job

    def get(self, id):
        with self.db() as db:
            row = db.execute("SELECT body FROM jobs WHERE id=?", (id,)).fetchone()
        if not row:
            raise HTTPException(404, "Unknown distributed job")
        return self.settle_stages(json.loads(row[0]))


class Upload(BaseModel):
    content: Union[str, Dict[str, Any], Any]
    format: str = "json"


_SAFE_PROFILE_KEYS = (
    "cpu_model", "cpu_cores", "physical_cores", "logical_cores",
    "RAM", "free_ram_gb", "memory_limit_gb",
    "GPU", "VRAM", "gpu_free_mib", "gpu_limit_mib", "gpu_devices", "CUDA",
    "disk_free_gb", "cpu_load_pct", "docker_ok",
    "petals_image_ready", "petals_cuda_ready", "petals_enabled",
    "petals_protocol_version", "petals_network_revision",
    "petals_capacity_protocol", "petals_relay_protocol",
    "petals_provider_build", "petals_runtime_digest", "petals_cuda_runtime_digest",
    "uptime_seconds", "latency_ms",
)


def provider_release_alignment(profile: dict, latest_manifest: Optional[dict]) -> dict:
    """Compare a provider's reported build & runtime digest against the coordinator release manifest."""
    prof = profile if isinstance(profile, dict) else {}
    provider_build = str(prof.get("petals_provider_build") or "").strip() or None
    cpu_digest = str(prof.get("petals_runtime_digest") or "").strip() or None
    cuda_digest = str(prof.get("petals_cuda_runtime_digest") or "").strip() or None
    if not isinstance(latest_manifest, dict):
        return {
            "aligned": True,
            "stale_build": False,
            "stale_runtime_digest": False,
            "provider_build": provider_build,
            "expected_build": None,
            "runtime_digest_matched": None,
            "warning": None,
        }
    expected_build = str(latest_manifest.get("version") or latest_manifest.get("petals_provider_build") or "").strip() or None
    expected_cpu = str(latest_manifest.get("cpu_runtime_digest") or "").strip() or None
    expected_cuda = str(latest_manifest.get("cuda_runtime_digest") or "").strip() or None

    stale_build = bool(expected_build and provider_build != expected_build)
    digest_checks = []
    if expected_cpu and cpu_digest:
        digest_checks.append(cpu_digest == expected_cpu)
    if expected_cuda and cuda_digest:
        digest_checks.append(cuda_digest == expected_cuda)
    runtime_digest_matched = all(digest_checks) if digest_checks else None
    stale_runtime_digest = (runtime_digest_matched is False)

    warnings = []
    if stale_build:
        warnings.append(f"Provider build {provider_build or 'unknown'} differs from latest release {expected_build}")
    if stale_runtime_digest:
        warnings.append("Provider Petals runtime digest does not match latest published release")
    return {
        "aligned": not stale_build and not stale_runtime_digest,
        "stale_build": stale_build,
        "stale_runtime_digest": stale_runtime_digest,
        "provider_build": provider_build,
        "expected_build": expected_build,
        "runtime_digest_matched": runtime_digest_matched,
        "warning": "; ".join(warnings) if warnings else None,
    }


def sanitize_shared_profile(profile: dict) -> dict:
    if not isinstance(profile, dict):
        return {}
    return {k: profile[k] for k in _SAFE_PROFILE_KEYS if k in profile}


def install(app, manager, get_user_models=None, get_node_owner=None, event_cb=None):
    from fault_tolerance import FailureDetectionManager, RecoveryPolicy, find_replacement_chain
    from model_pool_manager import ModelPoolManager, is_pool_prefix
    from request_scheduler import RequestScheduler

    router = APIRouter(prefix="/api/distributed")
    store = Store(Path(os.getenv("COMPUTETORRENT_JOB_DATA", "runtime/distributed")) / "jobs.sqlite3")
    running = {}
    preparing = {}  # Jobs being resolved, profiled or planned, by ID.
    submissions = set()
    scheduler = RequestScheduler()
    pool_manager = ModelPoolManager(
        idle_ttl_seconds=float(os.getenv("COMPUTETORRENT_POOL_IDLE_TTL", "300"))
    )
    failure_detector = FailureDetectionManager()
    recovery_policy = RecoveryPolicy(
        max_retries=int(os.getenv("COMPUTETORRENT_MAX_RECOVERY_RETRIES", "3")),
        base_backoff_seconds=float(os.getenv("COMPUTETORRENT_RECOVERY_BACKOFF_SECONDS", "0.5")),
        max_recovery_duration_seconds=float(os.getenv("COMPUTETORRENT_MAX_RECOVERY_DURATION_SECONDS", "600")),
    )
    # Petals runs cost no credits, so these limits protect the providers. 0 turns one off.
    job_quota = Quota(max(0, int(os.getenv("COMPUTETORRENT_JOBS_PER_HOUR", "60"))), 3600)
    max_open_jobs = max(0, int(os.getenv("COMPUTETORRENT_OPEN_JOBS_PER_USER", "5")))
    dispatch_lock = asyncio.Lock()
    # One thread for all job storage: requests never wait for the disk, and writes
    # of the same job cannot overtake each other.
    store_thread = ThreadPoolExecutor(1, thread_name_prefix="ct-job-store")

    async def in_store(function, *arguments):
        return await asyncio.get_running_loop().run_in_executor(store_thread, lambda: function(*arguments))

    async def user_catalog(principal):
        """_user_catalog reads the accounts database."""
        return await asyncio.get_running_loop().run_in_executor(None, _user_catalog, principal)

    async def save_job(job):
        await in_store(store.write, job["id"], store.encode(job))

    join_checked, pool_moved = {}, {}  # When a provider was last looked at, a pool last rearranged.
    queue_drain_lock = asyncio.Lock()

    def _emit(level, category, message, *, node_id=None, task_id=None, details=None):
        if callable(event_cb):
            try:
                event_cb(level, category, message, node_id=node_id, task_id=task_id, details=details)
            except Exception:
                pass

    def _principal(request: Request):
        """Who is asking. The middleware checks this too; a gap there must not open these routes."""
        principal = getattr(request.state, "principal", None)
        if principal is None:
            raise HTTPException(401, "Authentication required")
        return principal

    def _user_catalog(principal) -> Dict[str, dict]:
        if not callable(get_user_models) or not principal:
            return {}
        try:
            items = get_user_models(principal.user_id) or []
        except Exception:
            return {}
        out: Dict[str, dict] = {}
        for item in items:
            model_key = item.get("id")
            if not model_key:
                continue
            cfg = item.get("config") or {}
            out[model_key] = {
                "layers": int(cfg.get("layers") or 24),
                "hidden_size": int(cfg.get("hidden_size") or 1024),
                "label": item.get("name") or model_key,
                "source_identifier": item.get("source_identifier"),
                "model_type": item.get("model_type") or "custom",
                "is_private": True,
                "owner_user_id": principal.user_id,
                "weights_bytes": item.get("file_size_bytes") or 0,
            }
        return out

    def gateway(path, body=None, timeout=15):
        url = os.getenv("COMPUTETORRENT_PETALS_URL", "http://127.0.0.1:8002").rstrip("/") + path
        req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": "Bearer " + os.getenv("COMPUTETORRENT_API_TOKEN", ""), "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                raw = exc.read(2048).decode("utf-8", errors="replace").strip()
                parsed = json.loads(raw) if raw.startswith("{") else None
                detail = parsed.get("detail", raw) if isinstance(parsed, dict) else raw
            except Exception:
                detail = str(exc)
            raise RuntimeError(f"Petals gateway {path} failed (HTTP {exc.code}): {detail or exc.reason}") from exc

    @router.get("/catalog")
    async def catalog(request: Request):
        principal = _principal(request)
        def entry(model):
            return {**model, "requirements": model_requirements(model), "selection": _selection_now(model)}
        private = [entry({"model_id": k, **v}) for k, v in (await user_catalog(principal)).items()]
        return [*private, *(entry({"model_id": k, **v, "is_private": False}) for k, v in CATALOG.items())]

    stale_stop_sent = {}
    reconcile_task = None
    rebalance_history = []

    def _record_rebalance(event_type, reason, *, pool_id=None, affected_nodes=None, details=None):
        entry = {
            "timestamp": time.time(),
            "event": event_type,
            "reason": reason,
            "pool_id": pool_id,
            "affected_nodes": list(affected_nodes or []),
            "details": details or {},
        }
        rebalance_history.append(entry)
        if len(rebalance_history) > 50:
            del rebalance_history[:-50]
        _emit("INFO", "rebalance", f"{event_type}: {reason}", details=entry)
        return entry

    async def reconcile_stale_sessions():
        sender = getattr(manager, "send_to_seeder", None)
        if not callable(sender):
            return
        now = time.monotonic()
        for node, info in list(manager.seeder_info.items()):
            if node not in manager.active_seeders:
                failure_detector.record_disconnect(node, reason="not_in_active_seeders")
                continue
            failure_detector.record_heartbeat(node)
            profile = info.get("profile", {})
            petals_state = profile.get("petals") if isinstance(profile, dict) else None
            if not isinstance(petals_state, dict):
                continue
            stale_job_id = petals_state.get("job_id")
            petals_pool_id = petals_state.get("pool_id")
            petals_prefix = petals_state.get("prefix")
            petals_status = str(petals_state.get("status") or "").lower()
            if petals_state.get("persistent") or is_pool_prefix(petals_prefix):
                if petals_pool_id and pool_manager.has_active_pool(petals_pool_id):
                    continue
                known_pool = pool_manager.get(petals_pool_id) if petals_pool_id else None
                if known_pool is not None and known_pool.active_sessions and node in known_pool.stages:
                    continue  # Back after a lost connection, and still computing an answer.
                # Orphan persistent pool (e.g. after coordinator restart or pool retirement).
                # Omit job_id so older providers (which only forward job_id) also stop the container.
                orphan_key = f"pool:{petals_pool_id or petals_prefix or 'orphan'}"
                if petals_status in {"accepted", "loading", "serving", "connecting", "starting"}:
                    if now - stale_stop_sent.get((node, orphan_key), 0.0) >= 10.0:
                        stale_stop_sent[(node, orphan_key)] = now
                        stop_payload = {"type": "petals_stop", "force": True}
                        if petals_pool_id:
                            stop_payload["pool_id"] = petals_pool_id
                        try:
                            await sender(stop_payload, node)
                        except Exception:
                            pass
                        if info.get("state") != "paused":
                            info["busy"] = False
                            info["state"] = "online"
                continue
            if not stale_job_id or stale_job_id in running or petals_status not in {"accepted", "loading", "serving"}:
                continue
            try:
                known = await in_store(store.get, stale_job_id)
            except Exception:
                known = None
            if not known or known.get("status") not in {"completed", "failed", "cancelled"}:
                continue
            if now - stale_stop_sent.get((node, stale_job_id), 0.0) < 10.0:
                continue
            stale_stop_sent[(node, stale_job_id)] = now
            try:
                await sender({"type": "petals_stop", "job_id": stale_job_id}, node)
            except Exception:
                pass

    @router.get("/status")
    async def status(request: Request):
        uid = _principal(request).user_id
        await reconcile_stale_sessions()
        try:
            state = await asyncio.to_thread(gateway, "/health")
        except Exception:
            state = {"status": "unavailable", "detail": "Start the Petals gateway with the local Compose stack"}
        manifest_reader = getattr(app.state, "read_provider_update_manifest", None)
        latest_manifest = manifest_reader() if callable(manifest_reader) else None
        strict_digest = os.getenv("COMPUTETORRENT_REQUIRE_LATEST_PROVIDER_DIGEST", "0").strip().lower() in {"1", "true", "yes"}
        warm_pool_nodes = _persistent_pool_nodes()
        providers = []
        for node, info in manager.seeder_info.items():
            if node not in manager.active_seeders:
                continue
            profile = info.get("profile", {})
            alignment = provider_release_alignment(profile, latest_manifest)
            in_warm_pool = node in warm_pool_nodes and info.get("state") != "paused"
            effective_info = {**info, "busy": False, "state": "idle"} if in_warm_pool else info
            reason = None
            if (profile.get("petals_protocol_version") != 1
                    or profile.get("petals_network_revision") != PETALS_NETWORK_REVISION):
                reason = "Install the latest provider app and reconnect"
            elif profile.get("petals_enabled") is not True:
                reason = "Enable Share model layers in the provider app"
            elif profile.get("docker_ok") is not True:
                reason = "Start the Docker runtime on this provider"
            elif (info.get("busy") or info.get("state") in {"paused", "busy"}) and not in_warm_pool:
                reason = "Provider is busy or paused"
            elif strict_digest and alignment.get("stale_runtime_digest"):
                reason = "Provider runtime digest is out of date; update the provider app"
            elif provider_capacity(CATALOG["bigscience/bloom-560m"], effective_info)[0] == 0:
                reason = "No verified layer capacity; refresh RAM, memory limit, disk and GPU telemetry"
            owner_id = (info["owner_user_id"] if "owner_user_id" in info
                        else get_node_owner(node) if callable(get_node_owner) else None)
            # Sanitized shared telemetry: never leak private model names, job IDs, prompts, or layer logs
            providers.append({
                "node_id": node,
                "state": info.get("state", "online"),
                "busy": bool(info.get("busy")),
                "persistent_pool_active": in_warm_pool,
                "network_mode": info.get("network_mode", "LAN"),
                "latency_ms": info.get("latency_ms") or profile.get("latency_ms"),
                "profile": sanitize_shared_profile(profile),
                "owner_is_self": bool(uid and owner_id == uid),
                "layer_ready": reason is None,
                "layer_reason": reason,
                "runtime_installed": bool(profile.get("petals_image_ready")),
                "release_alignment": alignment,
            })
        return {
            **state,
            "providers": providers,
            "required_network_revision": PETALS_NETWORK_REVISION,
            "expected_provider_release": (
                {
                    "version": latest_manifest.get("version"),
                    "sha256": latest_manifest.get("sha256"),
                    "cpu_runtime_digest": latest_manifest.get("cpu_runtime_digest"),
                    "cuda_runtime_digest": latest_manifest.get("cuda_runtime_digest"),
                    "signed": bool(latest_manifest.get("signed")),
                    "checksum_verified": bool(latest_manifest.get("checksum_verified")),
                }
                if isinstance(latest_manifest, dict)
                else None
            ),
            "scheduler": scheduler.snapshot(),
            "pools": pool_manager.snapshot(),
            "peer_health": failure_detector.snapshot(),
            "rebalance_history": rebalance_history[-10:],
        }

    def _pool_snapshots():
        snap = pool_manager.snapshot()
        if isinstance(snap, dict):
            pools_map = snap.get("pools")
            if isinstance(pools_map, dict):
                return list(pools_map.values())
            if isinstance(pools_map, list):
                return list(pools_map)
            return []
        return list(snap) if isinstance(snap, list) else []

    def _persistent_pool_nodes():
        if scheduler.execution_mode != "persistent":
            return set()
        nodes = set()
        for pool_snap in _pool_snapshots():
            if pool_snap.get("state") in {"initializing", "ready", "degraded"}:
                stages = pool_snap.get("stages") or {}
                if isinstance(stages, dict):
                    nodes.update(stages.keys())
        return nodes

    def _warm_pool(spec):
        """The loaded pool a request for this model would share, if there is one."""
        if scheduler.execution_mode != "persistent":
            return None
        for snap in _pool_snapshots():
            if snap.get("model_id") != spec.get("model_id") or spec.get("revision") not in (None, "main", snap.get("revision")):
                continue
            pool = pool_manager.get(snap["pool_id"])
            if pool is not None and pool.covers([st for st in pool.live_stages() if st.node_id in manager.active_seeders]):
                return pool
        return None

    def _planning_peers(spec, *, ignore_busy=False):
        """Connected providers as the next dispatch of this model would see them."""
        warm, reserved = _persistent_pool_nodes(), scheduler.active_nodes()
        peers = {}
        for n, i in manager.seeder_info.items():
            if n not in manager.active_seeders:
                continue
            if i.get("state") not in {"paused", "offline"}:
                if n in warm or ignore_busy:
                    i = {**i, "busy": False, "state": "idle"}
                elif n in reserved:
                    i = {**i, "busy": True}
            if native_capacity(spec, i) and provider_capacity(spec, i)[0] == 0:
                # Measured while its memory was full. It is measured again before
                # the run, so go by the memory that it reports now.
                i = {**i, "profile": {k: v for k, v in i["profile"].items() if k != "petals_capacity"}}
            peers[n] = i
        return peers

    def _selection_now(spec):
        """The live half of the portal's capacity check."""
        pool = _warm_pool(spec)
        found = live_selection(spec, _planning_peers(spec))
        if pool is not None:
            # Already loaded: a run takes a route through these and loads nothing.
            nodes = {st.node_id for st in pool.live_stages()}
            for row in found["providers"]:
                row["expected"] = row["node_id"] in nodes
            return {**found, "can_host": True, "smooth": True, "status": "loaded", "shortage": None,
                    "smooth_shortage": None, "min_providers": 1,
                    "max_providers": min(provider_sizing.MAX_PROVIDERS, len(nodes))}
        status = "smooth" if found["smooth"] else "tight" if found["can_host"] else "short"
        if status == "short" and live_selection(spec, _planning_peers(spec, ignore_busy=True))["can_host"]:
            status = "busy"  # It fits once running work finishes, so a run would queue.
        return {**found, "status": status}

    @router.get("/dht")
    async def dht_discovery(request: Request, prefix: Optional[str] = None, layers: Optional[int] = None):
        """Return live Petals DHT layer advertisers, health, stale records, and rebalance history."""
        _principal(request)
        targets = []
        if prefix and layers:
            targets.append({"kind": "query", "id": prefix, "prefix": prefix, "layers": int(layers)})
        else:
            for pool_snap in _pool_snapshots():
                if pool_snap.get("state") in {"initializing", "ready", "degraded"}:
                    targets.append({
                        "kind": "pool",
                        "id": pool_snap["pool_id"],
                        "model_id": pool_snap["model_id"],
                        "prefix": pool_snap["dht_prefix"],
                        "layers": int(pool_snap["layers"]),
                    })
            for jid in list(running.keys()):
                try:
                    jobj = await in_store(store.get, jid)
                except Exception:
                    continue
                if jobj.get("prefix") and (jobj.get("spec") or {}).get("layers"):
                    if not any(t["prefix"] == jobj["prefix"] for t in targets):
                        targets.append({
                            "kind": "job",
                            "id": jid,
                            "model_id": jobj["spec"].get("model_id"),
                            "prefix": jobj["prefix"],
                            "layers": int(jobj["spec"]["layers"]),
                        })

        inspections = []
        for target in targets:
            try:
                dht_info = await asyncio.to_thread(
                    gateway,
                    "/dht/inspect",
                    {"prefix": target["prefix"], "num_blocks": target["layers"]},
                    20,
                )
                inspections.append({**target, **dht_info})
            except Exception as exc:
                inspections.append({**target, "error": str(exc)[:300], "coverage_complete": False})

        return {
            "inspected_at": time.time(),
            "targets": inspections,
            "peer_health": failure_detector.snapshot(),
            "pools": pool_manager.snapshot(),
            "rebalance_history": rebalance_history[-25:],
        }

    @router.post("/pools/rebalance")
    async def trigger_pool_rebalance(request: Request, force: bool = False):
        """Retire degraded or under-utilized idle persistent pools so next request re-runs CG-BP."""
        # It can unload everybody's warm models, and users choose their own role.
        if not _principal(request).is_operator:
            raise HTTPException(403, "Only the operator can trigger rebalancing")
        events = await _rebalance_idle_pools(force=force)
        return {
            "rebalanced_count": len(events),
            "events": events,
            "pools": pool_manager.snapshot(),
        }

    def _job_owners(principal):
        """Whose jobs this caller may see."""
        return {None, "web-portal", "operator", "admin"} if principal.is_operator else {principal.user_id}

    def _owns_job(principal, job_obj: dict) -> bool:
        return job_obj.get("owner_user_id") in _job_owners(principal)

    @router.get("/jobs")
    async def jobs(request: Request, response: Response = None):
        """Recent jobs in short. GET /jobs/{id} has the plan, timings, logs and result of one."""
        found = await in_store(store.summaries, _job_owners(_principal(request)))
        if response is None:  # Called directly, not over HTTP.
            return found
        tag = '"' + hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest()[:32] + '"'
        headers = {"ETag": tag, "Cache-Control": "private, no-cache"}
        if tag in request.headers.get("if-none-match", ""):
            return Response(status_code=304, headers=headers)
        response.headers.update(headers)
        return found

    @router.get("/jobs/{id}")
    async def job(id: str, request: Request):
        principal = _principal(request)
        found = await in_store(store.get, id)
        if not _owns_job(principal, found):
            raise HTTPException(404, "Unknown distributed job")
        return found

    async def profile_capacity(job, peers, save=save_job):
        eligible = [n for n, info in peers.items()
                    if info.get("profile", {}).get("petals_capacity_protocol") == PETALS_CAPACITY_PROTOCOL
                    and provider_capacity(job["spec"], info, use_native=False)[0] > 0][:32]
        if not eligible:
            return
        # Reuse fresh valid native capacity records (< 1 hour old for the exact
        # same model, revision, and device) instead of re-benchmarking every run.
        # An exhausted record (no room for one layer) is measured again: memory may
        # have been freed since, and trusting it would shut the peer out for an hour.
        targets = [n for n in eligible if native_capacity(job["spec"], peers[n]) is None
                   or provider_capacity(job["spec"], peers[n])[0] == 0]
        if not targets:
            job["capacity_measurements"] = {n: native_capacity(job["spec"], manager.seeder_info[n]) for n in eligible}
            await save(job)
            return
        job.update(status="profiling_capacity")
        await save(job)
        # Automatic limits are worked out again from these measurements.
        min_required = 1 if job["spec"].get("auto_peers") else int(job["spec"].get("min_peers", 1))
        failed_cap_nodes = {}
        try:
            active_targets = []
            for node in targets:
                info = manager.seeder_info.get(node)
                if not info or node not in manager.active_seeders:
                    failed_cap_nodes[node] = "disconnected before capacity probe"
                    continue
                info["capacity_reservation"] = job["id"]
                info.pop("capacity_response", None)
                _, device = provider_capacity(job["spec"], info)
                ok = await manager.send_to_seeder({"type": "petals_capacity", "job_id": job["id"],
                    "spec": {
                        "model_id": job["spec"].get("source_identifier") or job["spec"]["model_id"],
                        "revision": job["spec"]["revision"],
                        "weights": planned_weights(info, device),
                    }, "device": device}, node)
                if not ok:
                    info.pop("capacity_reservation", None)
                    failed_cap_nodes[node] = "disconnected before native capacity measurement"
                    _emit("WARNING", "block", f"Skipping {node} during capacity profiling (disconnected)", node_id=node, task_id=job["id"])
                    continue
                active_targets.append(node)
            deadline = time.monotonic() + 3600
            stale_cap_limit = max(20.0, float(os.getenv("COMPUTETORRENT_INFERENCE_HEARTBEAT_TIMEOUT", "45")))
            pending = set(active_targets)
            while pending and time.monotonic() < deadline:
                for node in tuple(pending):
                    age_fn = getattr(manager, "control_age", None)
                    age = age_fn(node) if callable(age_fn) else None
                    if node not in manager.active_seeders or (isinstance(age, (int, float)) and age >= stale_cap_limit):
                        failed_cap_nodes[node] = "disconnected or heartbeat timed out during capacity measurement"
                        _emit("WARNING", "block", f"Dropped {node} from capacity profiling (disconnected/stale)", node_id=node, task_id=job["id"])
                        pending.remove(node)
                        continue
                    response = manager.seeder_info[node].get("capacity_response", {})
                    if response.get("job_id") != job["id"]:
                        continue
                    if response.get("error"):
                        failed_cap_nodes[node] = str(response["error"])[:300]
                        _emit("WARNING", "block", f"Dropped {node} from capacity profiling: {failed_cap_nodes[node][:140]}", node_id=node, task_id=job["id"])
                        pending.remove(node)
                        continue
                    record = native_capacity(job["spec"], manager.seeder_info[node])
                    if record is None:
                        detail = native_capacity_error(job["spec"], manager.seeder_info[node]) or "unknown validation failure"
                        failed_cap_nodes[node] = detail[:300]
                        _emit("WARNING", "block", f"Dropped {node} from capacity profiling (invalid record: {detail[:120]})", node_id=node, task_id=job["id"])
                        pending.remove(node)
                        continue
                    manager.seeder_info[node].update(state=response.get("state", "idle"), busy=False)
                    pending.remove(node)
                if pending:
                    await asyncio.sleep(1)
            for node in pending:
                failed_cap_nodes[node] = "native capacity probe timed out"
            healthy_eligible = [
                n for n in eligible
                if n not in failed_cap_nodes and n in manager.active_seeders and native_capacity(job["spec"], manager.seeder_info.get(n, {})) is not None
            ]
            if failed_cap_nodes:
                job["capacity_failures"] = failed_cap_nodes
            if len(healthy_eligible) < min_required:
                sample_err = next(iter(failed_cap_nodes.values()), "insufficient healthy providers")
                raise RuntimeError(
                    f"Capacity profiling left only {len(healthy_eligible)}/{min_required} healthy provider(s): {sample_err}"
                )
            job["capacity_measurements"] = {n: native_capacity(job["spec"], manager.seeder_info[n]) for n in healthy_eligible}
            await save(job)
        finally:
            for node in targets:
                info = manager.seeder_info.get(node, {})
                if info.get("capacity_reservation") == job["id"]:
                    info.pop("capacity_reservation", None)

    async def build_start(job, stage, health, relay_leases, lease_ids):
        """The petals_start message for one stage, with its relay lease if needed."""
        stage_payload = dict(stage)
        manifest = job.get("spec", {}).get("shard_manifest")
        if isinstance(manifest, dict):
            try:
                from shard_metadata import stage_shard_info
                shard_info = stage_shard_info(manifest, stage["start"], stage["end"])
                if shard_info.get("expected_bytes", 0) > 0:
                    stage_payload.update(shard_info)
                    stage.update(shard_info)
            except Exception:
                pass
        message = {"type": "petals_start", "job_id": job["id"],
            # Private catalog IDs (mdl-...) are coordinator aliases, not
            # Hugging Face model IDs. The provider runtime must receive the
            # resolved source repository to load the selected layer blocks.
            "spec": {"model_id": job["spec"].get("source_identifier") or job["spec"]["model_id"],
                     "revision": job["spec"]["revision"],
                     "weights": planned_weights(manager.seeder_info[stage["node_id"]], stage["device"]),
                     "weights_bytes": int(job["spec"].get("weights_bytes") or 0)},
            "stage": stage_payload, "prefix": job["prefix"], "bootstrap": health["bootstrap"],
            "transfer": transfer_compression()}
        message["stage"].pop("peer_id", None)
        if job.get("persistent"):
            message["persistent"] = True
            message["pool_id"] = job.get("pool_id")
            spec_tokens = int(job["spec"].get("max_new_tokens") or 32)
            target_r = int(job.get("optimizer", {}).get("target_requests") or 1)
            pool_obj = pool_manager.get(job.get("pool_id"))
            model = pool_obj.servers.get(stage["node_id"]) if pool_obj else None
            if model is not None:
                # The scheduler admits sessions up to this server's real
                # memory, so its cache limit must allow the same number.
                blocks = stage["end"] - stage["start"]
                spare = max(0, model.memory_bytes - model.block_bytes * blocks)
                target_r = max(target_r, min(32, int(spare // (model.cache_bytes * blocks))))
            # Align Petals server KV cache with Sun |R| * (prompt + output)
            message["attn_cache_tokens"] = max(1024, target_r * (256 + spec_tokens))
            message["num_handlers"] = max(2, min(16, target_r * 2))
        policy = os.getenv("COMPUTETORRENT_PETALS_NETWORK_POLICY", "auto")
        if health.get("relay_enabled"):
            if manager.seeder_info[stage["node_id"]].get("profile", {}).get("petals_relay_protocol") != 1:
                raise RuntimeError("Update the provider app before using hybrid Petals routing")
            lease = await asyncio.to_thread(gateway, "/routes", {"job_id": job["id"], "node_id": stage["node_id"]})
            relay_leases[stage["node_id"]] = lease
            lease_ids.add(lease["id"])
            message.update(relay=lease, network_policy=policy)
        elif policy == "relay":
            raise RuntimeError("Relay-only routing requested, but the gateway relay is disabled")
        return message

    async def _make_free(nid):
        """Stop whatever this provider still runs and give it a moment."""
        cur_info = manager.seeder_info.get(nid, {})
        cur_petals = (cur_info.get("profile") or {}).get("petals") or {}
        if cur_info.get("state") != "busy" and cur_petals.get("status") in {None, "idle", "stopped", "cancelled"}:
            return
        try:
            await manager.send_to_seeder({"type": "petals_stop", "force": True}, nid)
        except Exception:
            pass
        wait_until = time.monotonic() + 8.0
        while time.monotonic() < wait_until:
            latest_info = manager.seeder_info.get(nid, {})
            latest_petals = (latest_info.get("profile") or {}).get("petals") or {}
            if latest_info.get("state") != "busy" and latest_petals.get("status") in {None, "idle", "stopped", "cancelled", "failed"}:
                break
            await asyncio.sleep(0.5)

    async def run(job, extra_catalog=None, preplanned=None):
        assigned_sessions = {}
        reserved_nodes = set()
        relay_leases = {}
        lease_ids = set()
        reserved_in_scheduler = preplanned is not None
        async def assignment(stage, health):
            return await build_start(job, stage, health, relay_leases, lease_ids)
        try:
            job.update(status="resolving")
            await save_job(job)
            if preplanned is None:
                job["spec"] = await asyncio.to_thread(resolve_revision, job["spec"], extra_catalog)
            health = await asyncio.to_thread(gateway, "/health")
            if health.get("status") != "ready" or not health.get("bootstrap"):
                raise RuntimeError("Petals DHT gateway is not ready")
            lan_resolver = getattr(app.state, "current_host_lan_state", None)
            if callable(lan_resolver):
                lan_ip = (lan_resolver() or {}).get("lan_ip")
                if lan_ip:
                    def _rewrite_local_bootstrap(addr: str) -> str:
                        match = re.match(r"^/ip4/([^/]+)(/tcp/31331/.*)$", addr)
                        if not match:
                            return addr
                        try:
                            parsed_ip = ipaddress.IPv4Address(match.group(1))
                        except ValueError:
                            return addr
                        # Only rewrite loopback/private LAN addresses; never clobber
                        # a public AWS/cloud IP with a local private LAN IP.
                        if parsed_ip.is_loopback or parsed_ip.is_private:
                            return f"/ip4/{lan_ip}{match.group(2)}"
                        return addr

                    health = {
                        **health,
                        "bootstrap": [_rewrite_local_bootstrap(str(m)) for m in health["bootstrap"]],
                    }
            if preplanned is not None:
                plan, decision = preplanned
            else:
                peers = {n: i for n, i in manager.seeder_info.items() if n in manager.active_seeders}
                await profile_capacity(job, peers)
                peers = {n: i for n, i in manager.seeder_info.items() if n in manager.active_seeders}
                decision = {}
                job["spec"] = auto_peer_limits(job["spec"], peers)
                calibrations, past_jobs = await in_store(store.calibrations), await in_store(store.all)
                plan = placement(job["spec"], peers, calibration=calibrations, diagnostics=decision, past_jobs=past_jobs)
                pool_key = (job["spec"]["model_id"], job["spec"]["revision"])
                admitted, _, _ = scheduler.try_reserve(
                    request_id=job["id"],
                    pool_key=pool_key,
                    plan=plan,
                    output_tokens=int(job["spec"].get("max_new_tokens") or 32),
                )
                if not admitted:
                    raise RuntimeError("Peer resources became unavailable before reservation")
                reserved_in_scheduler = True
            manifest = job.get("spec", {}).get("shard_manifest")
            if isinstance(manifest, dict):
                try:
                    from shard_metadata import stage_shard_info
                    for stage in plan:
                        shard_info = stage_shard_info(manifest, stage["start"], stage["end"])
                        if shard_info.get("expected_bytes", 0) > 0:
                            stage.update(shard_info)
                except Exception:
                    pass
            is_persistent = bool(job.get("persistent"))
            pool_id = job.get("pool_id")
            job['optimizer'] = decision
            job.update(
                plan=plan,
                status="loading",
                prefix=job.get("prefix") or ("ct-" + job["id"]),
                stage_status={stage["node_id"]: {"status": "assigning"} for stage in plan},
                metrics={
                    "provider_count": len(plan),
                    "max_new_tokens": int(job["spec"].get("max_new_tokens") or 32),
                    "weights_bytes": int(job["spec"].get("weights_bytes") or 0) or None,
                    "non_layer_bytes": int(manifest.get("non_layer_bytes") or 0) or None if isinstance(manifest, dict) else None,
                    "elapsed_seconds": 0.0,
                    "capacity_inference_rps_total": round(sum(float((job.get("capacity_measurements", {}).get(s["node_id"]) or {}).get("inference_rps") or 0) for s in plan), 2) or None,
                },
            )
            job_wall_started = time.monotonic()
            await save_job(job)
            _emit("INFO", "block", f"Allocated {len(plan)} Petals layer stages for {job['spec']['model_id']}", task_id=job["id"], details={"plan": plan})
            existing_pool = pool_manager.get(pool_id) if (is_persistent and pool_id) else None
            if existing_pool is not None:
                existing_pool.spec, existing_pool.health = dict(job["spec"]), dict(health)
            if existing_pool is not None and getattr(existing_pool, "retired_nodes", None):
                to_retire = list(existing_pool.retired_nodes)
                existing_pool.retired_nodes.clear()
                for rnid in to_retire:
                    if rnid in manager.active_seeders:
                        try:
                            await manager.send_to_seeder({"type": "petals_stop", "pool_id": pool_id, "force": True}, rnid)
                        except Exception:
                            pass
            if not is_persistent:
                for stage in plan:
                    manager.seeder_info[stage["node_id"]]["busy"] = True
            async def _start_stage(stage, status):
                """Stop whatever nid runs, then ask it to load this range."""
                nid = stage["node_id"]
                await _make_free(nid)
                message = await assignment(stage, health)
                ok = await manager.send_to_seeder(message, nid)
                status[nid] = {"status": "sent" if ok else "delivery_failed"}
                _emit("INFO" if ok else "WARNING", "block", f"Assigned layers {stage['start']}-{stage['end'] - 1} to {nid}", node_id=nid, task_id=job["id"])
                return ok

            def _hosted(stage):
                """The whole range this provider loads; the request may use part of it."""
                held = existing_pool.stages.get(stage["node_id"]) if existing_pool else None
                return stage if held is None else dict(
                    node_id=held.node_id, start=held.start, end=held.end, device=held.device)

            for stage in plan:
                nid = stage["node_id"]
                assigned_sessions[nid] = manager.active_seeders.get(nid)
                reserved_nodes.add(nid)
                if not is_persistent:
                    manager.seeder_info[nid]["busy"] = True
                existing_stage = existing_pool.stages.get(nid) if existing_pool else None
                if existing_stage is not None and existing_stage.status == "serving" and existing_stage.peer_id:
                    if existing_stage.relay_lease:
                        relay_leases[nid] = existing_stage.relay_lease
                    job["stage_status"][nid] = {
                        "status": "serving",
                        "peer_id": existing_stage.peer_id,
                        "transport": existing_stage.transport,
                        "reused_pool": True,
                    }
                elif existing_stage is not None and existing_stage.started_by:
                    # Another request is already loading this range: share it.
                    if existing_stage.relay_lease:
                        relay_leases[nid] = existing_stage.relay_lease
                    job["stage_status"][nid] = {"status": "sent", "shared_with": existing_stage.started_by}
                else:
                    if existing_stage is not None:
                        existing_stage.started_by = job["id"]
                    await _start_stage(_hosted(stage), job["stage_status"])
                    if existing_stage is not None:
                        existing_stage.relay_lease = relay_leases.get(nid)
                await save_job(job)
            # Sun's extra copies load alongside. This request never waits for
            # them and never fails because of them.
            for held in list(existing_pool.stages.values()) if existing_pool else []:
                nid = held.node_id
                if held.started_by or held.status != "initializing" or nid in {s["node_id"] for s in plan}:
                    continue
                held.started_by = job["id"]
                copies = job.setdefault("replica_status", {})
                try:
                    delivered = await _start_stage(
                        dict(node_id=nid, start=held.start, end=held.end, device=held.device), copies)
                    held.relay_lease = relay_leases.get(nid)
                except Exception as exc:
                    delivered = False
                    copies[nid] = {"status": "failed", "error": str(exc)[:200]}
                if not delivered:
                    pool_manager.drop_stage(pool_id, nid)
                await save_job(job)
            # Never interpret container startup as model readiness. The gateway
            # checks actual DHT layer coverage before opening inference sessions.
            deadline = time.monotonic() + 3600
            connect_timeout = max(15.0, float(os.getenv("COMPUTETORRENT_CONNECT_TIMEOUT_SECONDS", "120")))
            stage_connect_started = {stage["node_id"]: time.monotonic() for stage in plan}
            pre_download_statuses = {"assigning", "sent", "preparing_runtime", "starting_container", "starting", "connecting"}
            failed_setup_nodes = set()
            setup_replacements = 0
            max_setup_replacements = max(2, len(plan))

            async def _share_setup_stage(stage, failed_nid, reason_code, detail_error, active_peers, excluded):
                """No provider has room for the whole lost stage: several take a part each."""
                nonlocal setup_replacements
                chain = find_replacement_chain(
                    existing_pool, failed_nid, stage["start"], stage["end"], peers_info=active_peers,
                    capacity_fn=provider_capacity, spec=job["spec"], excluded_nodes=excluded)
                if not chain:
                    return False
                setup_replacements += 1
                event = {"timestamp": time.time(), "reason": reason_code, "from_node": failed_nid,
                         "to_node": chain[0]["node_id"],
                         "to_nodes": [{k: part[k] for k in ("node_id", "start", "end")} for part in chain],
                         "start": stage["start"], "end": stage["end"], "error": str(detail_error)[:300]}
                job.setdefault("optimizer", {}).setdefault("execution_deviations", []).append(event)
                job["optimizer"]["predicted_plan_valid"] = False
                job.setdefault("recovery_events", []).append(event)
                scheduler.reassign(job["id"], failed_nid, chain[0]["node_id"], chain)
                if existing_pool is not None:
                    pool_manager.drop_stage(pool_id, failed_nid)
                at = next(i for i, s in enumerate(plan) if s is stage)
                parts = [{**stage, **{k: part[k] for k in ("node_id", "start", "end", "device")}} for part in chain]
                plan[at:at + 1] = parts
                # Reserve all of them before the first await.
                for part, chosen in zip(parts, chain):
                    nid = part["node_id"]
                    assigned_sessions[nid] = manager.active_seeders.get(nid)
                    if chosen["reused_replica"]:
                        held = existing_pool.stages[nid]
                        if held.relay_lease:
                            relay_leases[nid] = held.relay_lease
                        job["stage_status"][nid] = {"status": "serving", "peer_id": held.peer_id,
                                                    "transport": held.transport, "reused_pool": True}
                        continue
                    reserved_nodes.add(nid)
                    if existing_pool is not None:
                        pool_manager.add_replica_stage(pool_id, nid, part["start"], part["end"],
                                                       device=part["device"]).started_by = job["id"]
                    else:
                        manager.seeder_info[nid]["busy"] = True
                    job["stage_status"][nid] = {"status": "assigning"}
                    stage_connect_started[nid] = time.monotonic()
                _emit("WARNING", "block", f"Replaced provider {failed_nid} by {', '.join(p['node_id'] for p in parts)} "
                      f"for layers {stage['start']}-{stage['end'] - 1} during setup ({reason_code})", task_id=job["id"])
                await save_job(job)
                for part, chosen in zip(parts, chain):
                    if not chosen["reused_replica"]:
                        await _start_stage(part, job["stage_status"])
                        if existing_pool is not None and part["node_id"] in existing_pool.stages:
                            existing_pool.stages[part["node_id"]].relay_lease = relay_leases.get(part["node_id"])
                await save_job(job)
                return True

            async def _replace_setup_stage(stage, failed_nid, reason_code, detail_error):
                nonlocal setup_replacements
                failed_setup_nodes.add(failed_nid)
                # Best-effort cleanup of the failed stage on the original provider
                if failed_nid in manager.seeder_info and not is_persistent:
                    manager.seeder_info[failed_nid]["busy"] = False
                if failed_nid in manager.active_seeders:
                    try:
                        stop_msg = (
                            {"type": "petals_stop", "pool_id": pool_id, "force": True}
                            if is_persistent
                            else {"type": "petals_stop", "job_id": job["id"]}
                        )
                        await manager.send_to_seeder(stop_msg, failed_nid)
                    except Exception:
                        pass
                old_lease = relay_leases.pop(failed_nid, None)
                if old_lease:
                    try:
                        await asyncio.to_thread(gateway, "/routes/revoke", {"id": old_lease["id"]}, 10)
                    except Exception:
                        pass
                if setup_replacements >= max_setup_replacements:
                    return False
                assigned_nodes = {s["node_id"] for s in plan if s["node_id"] != failed_nid}
                active_peers = {
                    n: info for n, info in manager.seeder_info.items()
                    if n in manager.active_seeders
                }
                if is_persistent:
                    pool_manager.mark_peer_disconnected(failed_nid)
                    copy = next((c for c in existing_pool.live_stages()
                                 if c.start <= stage["start"] and c.end >= stage["end"] and c.started_by
                                 and c.node_id in active_peers and c.node_id not in assigned_nodes | failed_setup_nodes),
                                None) if existing_pool else None
                    if copy is not None:
                        event = {"timestamp": time.time(), "reason": reason_code, "from_node": failed_nid,
                                 "to_node": copy.node_id, "start": stage["start"], "end": stage["end"],
                                 "reused_replica": True, "error": str(detail_error)[:300]}
                        job.setdefault("optimizer", {}).setdefault("execution_deviations", []).append(event)
                        job.setdefault("recovery_events", []).append(event)
                        stage.update(node_id=copy.node_id, device=copy.device)
                        assigned_sessions[copy.node_id] = manager.active_seeders[copy.node_id]
                        if copy.relay_lease:
                            relay_leases[copy.node_id] = copy.relay_lease
                        job["stage_status"][copy.node_id] = {"status": "sent", "shared_with": copy.started_by}
                        stage_connect_started[copy.node_id] = time.monotonic()
                        scheduler.reassign(job["id"], failed_nid, copy.node_id)
                        await save_job(job)
                        return True
                # Reload everything the lost provider hosted, so other routes
                # that crossed its remaining layers stay possible.
                whole = _hosted(stage)
                replacement = (replacement_stage(job["spec"], whole, active_peers, assigned_nodes | failed_setup_nodes)
                               or replacement_stage(job["spec"], stage, active_peers, assigned_nodes | failed_setup_nodes))
                if not replacement:
                    return await _share_setup_stage(stage, failed_nid, reason_code, detail_error,
                                                    active_peers, assigned_nodes | failed_setup_nodes)
                loaded = {"start": replacement["start"], "end": replacement["end"]}
                replacement = {**replacement, "start": stage["start"], "end": stage["end"]}
                setup_replacements += 1
                replacement_id = replacement["node_id"]
                dev_event = {
                    "timestamp": time.time(),
                    "reason": reason_code,
                    "from_node": failed_nid,
                    "to_node": replacement_id,
                    "start": stage["start"],
                    "end": stage["end"],
                    "error": str(detail_error)[:300],
                }
                job.setdefault("optimizer", {}).setdefault("execution_deviations", []).append(dev_event)
                job["optimizer"]["predicted_plan_valid"] = False
                job.setdefault("recovery_events", []).append(dev_event)
                stage.update(replacement)
                if is_persistent and pool_id:
                    try:
                        pool_manager.replace_failed_stage(
                            pool_id,
                            failed_nid,
                            replacement_id,
                            int(loaded["start"]),
                            int(loaded["end"]),
                            device=str(replacement.get("device", "cpu")),
                        )
                        existing_pool.stages[replacement_id].started_by = job["id"]
                    except Exception:
                        pass
                assigned_sessions[replacement_id] = manager.active_seeders[replacement_id]
                reserved_nodes.add(replacement_id)
                scheduler.reassign(job["id"], failed_nid, replacement_id)
                if not is_persistent:
                    manager.seeder_info[replacement_id]["busy"] = True
                job["stage_status"][replacement_id] = {"status": "assigning"}
                stage_connect_started[replacement_id] = time.monotonic()
                _emit(
                    "WARNING",
                    "block",
                    f"Replaced provider {failed_nid} -> {replacement_id} for layers {stage['start']}-{stage['end'] - 1} during setup ({reason_code})",
                    node_id=replacement_id,
                    task_id=job["id"],
                )
                await save_job(job)
                message = await assignment({**stage, **loaded}, health)
                if is_persistent and existing_pool and replacement_id in existing_pool.stages:
                    existing_pool.stages[replacement_id].relay_lease = relay_leases.get(replacement_id)
                ok = await manager.send_to_seeder(message, replacement_id)
                if not ok:
                    job["stage_status"][replacement_id] = {"status": "delivery_failed"}
                    await save_job(job)
                    return True
                job["stage_status"][replacement_id] = {"status": "sent"}
                await save_job(job)
                return True

            setup_stale_hb_limit = max(15.0, float(os.getenv("COMPUTETORRENT_INFERENCE_HEARTBEAT_TIMEOUT", "45")))
            verified_routes = set()
            while time.monotonic() < deadline:
                reassigned = False
                ready = []
                for stage in plan:
                    stage_nid = stage["node_id"]
                    age_fn = getattr(manager, "control_age", None)
                    stage_age = age_fn(stage_nid) if callable(age_fn) else None
                    stale_stage = isinstance(stage_age, (int, float)) and stage_age >= setup_stale_hb_limit
                    if (stage_nid not in manager.active_seeders
                            or manager.active_seeders[stage_nid] is not assigned_sessions[stage_nid]
                            or stale_stage
                            or (existing_pool is not None and (
                                stage_nid not in existing_pool.stages
                                or existing_pool.stages[stage_nid].status == "failed"))
                            or job["stage_status"].get(stage_nid, {}).get("status") == "delivery_failed"):
                        disconnected_id = stage_nid
                        print(f"[RECOVERY] Layer provider {disconnected_id} disconnected/stale during stage setup. Searching for replacement...")
                        job["stage_status"][disconnected_id] = {"status": "disconnected"}
                        await save_job(job)
                        replaced = await _replace_setup_stage(
                            stage,
                            disconnected_id,
                            "provider_replaced_before_generation",
                            f"Provider {disconnected_id} disconnected or heartbeat timed out during stage setup",
                        )
                        if replaced:
                            reassigned = True
                            break
                        raise RuntimeError(f"Layer provider {disconnected_id} disconnected and no alternative provider is available to host layers {stage['start']}-{stage['end']}. Reconnect providers and resubmit.")

                    existing_stage = existing_pool.stages.get(stage["node_id"]) if existing_pool else None
                    if (
                        is_persistent
                        and existing_stage is not None
                        and existing_stage.status == "serving"
                        and existing_stage.peer_id
                    ):
                        if existing_stage.relay_lease and stage["node_id"] not in relay_leases:
                            relay_leases[stage["node_id"]] = existing_stage.relay_lease
                        if getattr(existing_stage, "route_verified", False):
                            verified_routes.add((stage["node_id"], existing_stage.peer_id))
                        ready.append({**stage, "peer_id": existing_stage.peer_id, "transport": existing_stage.transport})
                        continue
                    nid = stage["node_id"]
                    p = manager.seeder_info[nid].get("profile", {}).get("petals", {})
                    lp = manager.seeder_info[nid].get("layer_progress")
                    # A shared stage keeps reporting the request that started it.
                    owner = (existing_stage.started_by if existing_stage else None) or job["id"]
                    if isinstance(lp, dict) and lp.get("job_id") and lp.get("job_id") != owner:
                        lp = None
                    # Newly started stages must match their starter's ID so a stale status.json
                    # from a previous persistent pool run can never supply an old peer_id.
                    if p.get("job_id") == owner:
                        merged_p = {**p, **({"progress": lp} if isinstance(lp, dict) and lp and "progress" not in p else {})}
                        job["stage_status"][nid] = merged_p
                        if merged_p.get("error") or merged_p.get("status") == "failed":
                            err_detail = merged_p.get("error") or "failed during layer preparation (no error detail reported)"
                            print(f"[RECOVERY] Layer provider {nid} failed during stage setup ({err_detail}). Searching for replacement...")
                            replaced = await _replace_setup_stage(
                                stage,
                                nid,
                                "provider_setup_error_replaced",
                                err_detail,
                            )
                            if replaced:
                                reassigned = True
                                break
                            raise RuntimeError(f"Provider {nid}: {err_detail}")
                        if merged_p.get("status") not in pre_download_statuses:
                            stage_connect_started.pop(nid, None)
                        if merged_p.get("peer_id") and merged_p.get("status") == "serving" and merged_p.get("network_revision") == PETALS_NETWORK_REVISION:
                            job["stage_status"][nid] = {**merged_p, "status": "serving"}
                            transport = merged_p.get("transport", "direct")
                            if is_persistent and pool_id:
                                pool_manager.mark_stage_serving(
                                    pool_id,
                                    nid,
                                    peer_id=merged_p["peer_id"],
                                    transport=transport,
                                    relay_lease=relay_leases.get(nid),
                                )
                            ready.append({**stage, "peer_id": merged_p["peer_id"], "transport": transport})
                    else:
                        # Still awaiting first matching job heartbeat from provider
                        pass

                    cur_state = job["stage_status"].get(nid, {})
                    cur_status = cur_state.get("status") or "assigning"
                    if cur_status in pre_download_statuses:
                        started_at = stage_connect_started.setdefault(nid, time.monotonic())
                        stalled_for = time.monotonic() - started_at
                        if stalled_for >= connect_timeout:
                            step = cur_state.get("connect_step") or (cur_state.get("progress") or {}).get("connect_step")
                            target_bootstrap = cur_state.get("bootstrap") or health.get("bootstrap") or []
                            bootstrap_hint = f" (bootstrap: {target_bootstrap[0]})" if target_bootstrap else ""
                            step_hint = f" at step '{step}'" if step else ""
                            err_msg = (
                                f"Provider {nid} (layers {stage['start']}–{stage['end'] - 1}) timed out after "
                                f"{int(stalled_for)}s stuck in '{cur_status}'{step_hint} before model download started"
                                f"{bootstrap_hint}. Verify coordinator DHT reachability (TCP 31331 / security group) or WSS relay."
                            )
                            job["stage_status"][nid] = {**cur_state, "status": "failed", "error": err_msg}
                            await save_job(job)
                            replaced = await _replace_setup_stage(
                                stage,
                                nid,
                                "provider_setup_timeout_replaced",
                                err_msg,
                            )
                            if replaced:
                                reassigned = True
                                break
                            raise RuntimeError(err_msg)

                if reassigned:
                    await asyncio.sleep(1)
                    continue

                job.setdefault("metrics", {})["elapsed_seconds"] = round(time.monotonic() - job_wall_started, 1)
                if len(ready) == len(plan):
                    # Verify WSS relay worker identities before starting inference;
                    # if any stage fails verification, replace only that stage with a standby node.
                    probe_replaced = False
                    for idx, stage in enumerate(ready):
                        if stage.get("transport") != "wss":
                            continue
                        route_key = (stage["node_id"], stage["peer_id"])
                        if route_key in verified_routes:
                            continue
                        lease = relay_leases.get(stage["node_id"])
                        probe_err = None
                        if not lease:
                            probe_err = "Provider reported an unassigned relay route"
                        else:
                            for probe_attempt in range(3):
                                probe_err = None
                                try:
                                    proof = await asyncio.to_thread(
                                        gateway, "/routes/probe",
                                        {"id": lease["id"], "peer_id": stage["peer_id"]}, 95,
                                    )
                                    if proof.get("status") != "verified" or proof.get("peer_id") != stage["peer_id"]:
                                        probe_err = "Gateway could not verify the relayed worker identity"
                                except Exception as exc:
                                    probe_err = f"Relay route probe failed: {str(exc)[:200]}"
                                if not probe_err:
                                    break
                                if probe_attempt < 2:
                                    await asyncio.sleep(2.0)
                        if probe_err:
                            replaced = await _replace_setup_stage(
                                plan[idx],
                                stage["node_id"],
                                "provider_route_probe_replaced",
                                probe_err,
                            )
                            if replaced:
                                probe_replaced = True
                                break
                            raise RuntimeError(probe_err)
                        verified_routes.add(route_key)
                        if is_persistent and existing_pool is not None and stage["node_id"] in existing_pool.stages:
                            existing_pool.stages[stage["node_id"]].route_verified = True
                    if probe_replaced:
                        await asyncio.sleep(1)
                        continue
                    decision = job.get('optimizer', {})
                    for stage in ready:
                        calibrated = decision.get('calibration', {}).get(stage['node_id'])
                        if calibrated and not calibrated.get('assumed') and calibrated.get('transport') != stage.get('transport'):
                            decision['predicted_plan_valid'] = False
                            decision.setdefault('execution_deviations', []).append({
                                'reason': 'transport_changed_after_planning', 'node_id': stage['node_id'],
                                'planned_transport': calibrated.get('transport'), 'actual_transport': stage.get('transport')})
                    job["plan"] = ready
                    break
                await save_job(job)
                await asyncio.sleep(2)
            else:
                raise RuntimeError("Provider model download/startup exceeded 60 minutes. Check provider disk space, Hugging Face connectivity, and model cache; resume by resubmitting after the download has cached.")

            async def _load_part(part, pool_obj):
                """Load one part of a lost stage on a provider and wait until it serves."""
                nid = part["node_id"]
                assigned_sessions[nid] = manager.active_seeders.get(nid)
                reserved_nodes.add(nid)
                job["stage_status"][nid] = {"status": "assigning"}
                await save_job(job)
                try:
                    await _make_free(nid)
                    if not is_persistent:
                        manager.seeder_info[nid]["busy"] = True
                    if pool_obj is not None:
                        # Registered at once: a second request that lost the same
                        # provider then waits for this copy instead of loading it again.
                        held = pool_manager.add_replica_stage(pool_id, nid, part["start"], part["end"], device=part["device"])
                        held.started_by = job["id"]
                    part = dict(part)  # Gets the download size of its own layers.
                    message = await assignment(part, health)
                    if pool_obj is not None:
                        held.relay_lease = relay_leases.get(nid)
                    if not await manager.send_to_seeder(message, nid):
                        raise RuntimeError(f"Replacement provider {nid} disconnected during dispatch")
                    load_deadline = time.monotonic() + 300
                    while True:
                        if time.monotonic() >= load_deadline:
                            raise RuntimeError(f"Replacement provider {nid} timed out waiting to serve")
                        age_fn = getattr(manager, "control_age", None)
                        age = age_fn(nid) if callable(age_fn) else None
                        if (nid not in manager.active_seeders or manager.active_seeders[nid] is not assigned_sessions[nid]
                                or (isinstance(age, (int, float)) and age >= setup_stale_hb_limit)):
                            raise RuntimeError(f"Replacement provider {nid} disconnected during recovery")
                        p = manager.seeder_info.get(nid, {}).get("profile", {}).get("petals", {})
                        if p.get("job_id") == job["id"]:
                            job["stage_status"][nid] = p
                            if p.get("error") or p.get("status") == "failed":
                                raise RuntimeError(f"Replacement provider {nid} failed during recovery: {p.get('error') or 'layer load failed'}")
                            if p.get("peer_id") and p.get("status") == "serving":
                                break
                        await asyncio.sleep(1)
                    ready_part = {**part, "peer_id": p["peer_id"], "transport": p.get("transport", "direct")}
                    if ready_part["transport"] == "wss":
                        lease = relay_leases.get(nid)
                        if not lease:
                            raise RuntimeError("Replacement provider reported an unassigned relay route")
                        proof = await asyncio.to_thread(
                            gateway, "/routes/probe", {"id": lease["id"], "peer_id": ready_part["peer_id"]}, 95)
                        if proof.get("status") != "verified" or proof.get("peer_id") != ready_part["peer_id"]:
                            raise RuntimeError("Gateway could not verify the replacement relayed worker identity")
                    if pool_obj is not None:
                        pool_manager.mark_stage_serving(pool_id, nid, peer_id=ready_part["peer_id"],
                                                        transport=ready_part["transport"], relay_lease=relay_leases.get(nid))
                    return ready_part
                except Exception as exc:
                    if pool_obj is not None:
                        pool_manager.drop_stage(pool_id, nid)
                    elif nid in manager.seeder_info:
                        manager.seeder_info[nid]["busy"] = False
                    if nid in manager.active_seeders:
                        try:
                            await manager.send_to_seeder({"type": "petals_stop", "job_id": job["id"]}, nid)
                        except Exception:
                            pass
                    bad_lease = relay_leases.pop(nid, None)
                    if bad_lease:
                        try:
                            await asyncio.to_thread(gateway, "/routes/revoke", {"id": bad_lease["id"]}, 10)
                        except Exception:
                            pass
                    _emit("WARNING", "block", f"Recovery candidate {nid} failed ({str(exc)[:140]}); trying others", node_id=nid, task_id=job["id"])
                    return None

            async def _replacement_chain(lost_nid, lost_stage, pool_obj, since, reason):
                """Providers that serve all layers of a lost stage (Petals, algorithm 3).

                A candidate that fails is banned and only the layers still
                missing are planned again. Without candidates, wait for one: a
                copy may be loading, or a provider may (re)join.
                """
                loaded, failed_here, announced = {}, {}, False
                start, end = lost_stage["start"], lost_stage["end"]
                while True:
                    others = {s["node_id"] for s in job["plan"] if s["node_id"] != lost_nid}
                    excluded = recovery_policy.excluded_nodes(job["id"], now=time.time()) | others | {
                        n for n, until in failed_here.items() if until > time.monotonic()}
                    online = {n: i for n, i in manager.seeder_info.items() if n in manager.active_seeders}
                    for nid in [n for n in loaded if n not in online]:
                        loaded.pop(nid)
                    in_use = scheduler.active_nodes()
                    movable, cost = {}, None
                    if pool_obj is not None:
                        from pool_rebalancer import unloaded_peers
                        from sun_optimizer import Infeasible, cache_wait
                        # Idle copies of other layers may move here to close the gap (Petals, section 3.3).
                        movable = {n: i for n, i in unloaded_peers(pool_obj, online).items()
                                   if n in pool_obj.stages and n not in in_use and n not in loaded
                                   and pool_obj.stages[n].status == "serving"}
                        sessions = scheduler.active_sessions_for_pool((job["spec"]["model_id"], job["spec"]["revision"]))

                        def cost(nid, blocks):
                            model, held = pool_obj.servers.get(nid), pool_obj.stages.get(nid)
                            if model is None:
                                return None
                            if (held is not None and held.status == "serving" and nid not in movable and nid not in loaded
                                    and cache_wait(model, held, blocks, sessions.get(nid, ()), time.time()) > 0):
                                return math.inf  # Full: this copy cannot take the session now.
                            try:
                                return model.edge_seconds("coordinator", blocks, int(job["spec"].get("max_new_tokens") or 32))
                            except Infeasible:
                                return None
                    # A provider may return under its old name once its ban is over.
                    chain = find_replacement_chain(
                        pool_obj, "" if lost_nid not in excluded else lost_nid, start, end, peers_info=online,
                        health_mgr=failure_detector, capacity_fn=provider_capacity, spec=job["spec"],
                        excluded_nodes=excluded, loaded=loaded, movable=movable, cost_fn=cost)
                    if chain is None:
                        waited = time.monotonic() - since
                        loading = pool_obj is not None and any(
                            c.status == "initializing" and c.start < end and c.end > start and c.node_id in online
                            and c.node_id not in excluded for c in pool_obj.live_stages())
                        if waited >= (max(300.0, replacement_wait) if loading else replacement_wait):
                            raise RuntimeError(f"{reason}. No healthy replica or replacement provider is available.")
                        if not announced:
                            announced = True
                            _emit("WARNING", "block", f"Job {job['id'][:10]} waits for a provider for layers {start}-{end - 1}", task_id=job["id"])
                        await asyncio.sleep(2)
                        continue
                    missing_parts = [part for part in chain if not part["peer_id"]]
                    if not missing_parts:
                        for part in chain:
                            nid = part["node_id"]
                            assigned_sessions[nid] = manager.active_seeders.get(nid)
                            if part["reused_replica"] and pool_obj.stages[nid].relay_lease:
                                relay_leases[nid] = pool_obj.stages[nid].relay_lease
                        unused = loaded.keys() - {part["node_id"] for part in chain}
                        for nid in unused if pool_obj is None else ():
                            await manager.send_to_seeder({"type": "petals_stop", "job_id": job["id"]}, nid)
                            manager.seeder_info[nid]["busy"] = False
                        return chain
                    for part, result in zip(missing_parts, await asyncio.gather(
                            *(_load_part(part, pool_obj) for part in missing_parts))):
                        if result is None:
                            failed_here[part["node_id"]] = time.monotonic() + 60
                        else:
                            loaded[part["node_id"]] = result

            gateway_state = None  # What a running gateway job said about a replacement.
            # Providers whose connection to us broke: {node: (since, tokens by then)}.
            # Tokens that keep coming prove that their layers are still served.
            control_lost = {}
            control_grace = max(0.0, float(os.getenv("COMPUTETORRENT_CONTROL_LOSS_GRACE_SECONDS", "10")))
            replacement_wait = max(0.0, float(os.getenv("COMPUTETORRENT_REPLACEMENT_WAIT_SECONDS", "180")))
            while True:
                if gateway_state is None:
                    job["status"] = "downloading_model"
                    await save_job(job)
                    gateway_job = {
                        **job,
                        "transfer": transfer_compression(),
                        "direct_transfer": os.getenv("COMPUTETORRENT_DIRECT_TRANSFER", "1") == "1",
                        "spec": {
                            **job["spec"],
                            "model_id": job["spec"].get("source_identifier") or job["spec"]["model_id"],
                        },
                    }
                    await asyncio.to_thread(gateway, "/jobs", gateway_job)
                deadline = time.monotonic() + 3600
                failed_mid_node = None
                mid_error = None
                gateway_running = True
                stale_hb_limit = max(15.0, float(os.getenv("COMPUTETORRENT_INFERENCE_HEARTBEAT_TIMEOUT", "45")))
                while time.monotonic() < deadline:
                    missing = []
                    # A finished answer needs none of its providers any more.
                    tokens_now = int((job.get("metrics") or {}).get("generated_tokens") or 0)
                    for stage in job["plan"] if gateway_state != "finished" else ():
                        nid = stage["node_id"]
                        age_fn = getattr(manager, "control_age", None)
                        age = age_fn(nid) if callable(age_fn) else None
                        online = (nid in manager.active_seeders
                                  and not (isinstance(age, (int, float)) and age >= stale_hb_limit))
                        if online and manager.active_seeders[nid] is not assigned_sessions.get(nid):
                            back = manager.seeder_info.get(nid, {}).get("profile", {}).get("petals", {})
                            if back.get("status") == "serving" and back.get("peer_id") == stage.get("peer_id"):
                                # It reconnected and never stopped serving. If its caches
                                # are gone after all, the gateway reports that stage.
                                assigned_sessions[nid] = manager.active_seeders[nid]
                            else:
                                online = False
                        if not online:
                            since, tokens_then = control_lost.setdefault(nid, (time.monotonic(), tokens_now))
                            if tokens_now > tokens_then:
                                control_lost[nid] = (time.monotonic(), tokens_now)
                            elif time.monotonic() - since >= control_grace:
                                missing.append(nid)
                            continue
                        control_lost.pop(nid, None)
                        p_live = manager.seeder_info.get(nid, {}).get("profile", {}).get("petals", {})
                        if p_live.get("job_id") == job["id"] and (p_live.get("status") in {"failed", "stopped"} or p_live.get("error")):
                            missing.append(nid)
                    if missing:
                        failed_mid_node = missing[0]
                        failure_detector.record_disconnect(failed_mid_node, reason="disconnected_during_inference")
                        if is_persistent:
                            for mid in missing:
                                pool_manager.mark_peer_disconnected(mid)
                        mid_error = (
                            "Layer provider disconnected during inference: " + ", ".join(missing)
                        )
                        break
                    response = await asyncio.to_thread(gateway, "/jobs/" + job["id"])
                    if response["status"] in {"completed", "failed"}:
                        if response["status"] == "failed" and (
                                recovery_policy.is_recoverable(str(response.get("error") or ""))
                                or any(s.get("peer_id") and s["peer_id"] in str(response.get("error")) for s in job["plan"])):
                            mid_error = str(response.get("error") or "gateway failure")
                            gateway_running = False
                            # Identify the failing stage node even if its TCP WebSocket hasn't closed yet
                            # (e.g. sudden power loss / internet cut without TCP FIN).
                            for stage in job["plan"]:
                                nid = stage["node_id"]
                                pid = stage.get("peer_id") or ""
                                age_fn = getattr(manager, "control_age", None)
                                age = age_fn(nid) if callable(age_fn) else None
                                p_live = manager.seeder_info.get(nid, {}).get("profile", {}).get("petals", {})
                                if (
                                    (pid and pid in mid_error)
                                    or (isinstance(age, (int, float)) and age >= 12.0)
                                    or (p_live.get("job_id") == job["id"] and (p_live.get("status") in {"failed", "stopped"} or p_live.get("error")))
                                ):
                                    failed_mid_node = nid
                                    failure_detector.record_disconnect(nid, reason="inferred_dead_from_gateway_error")
                                    break
                            break
                        prev_metrics = {k: v for k, v in (job.get("metrics") or {}).items() if k in {"capacity_inference_rps_total", "weights_bytes"}}
                        job.update(response)
                        if isinstance(job.get("metrics"), dict) and prev_metrics:
                            job["metrics"] = {**prev_metrics, **job["metrics"]}
                        if response["status"] == "completed":
                            job.pop("partial_result", None)
                            job.pop("_checkpoint_token_ids", None)
                            job.pop("resume_from_token_ids", None)
                            _emit("INFO", "task", f"Distributed job {job['id'][:10]} completed ({job.get('metrics', {}).get('generated_tokens', 0)} tokens)", task_id=job["id"])
                        else:
                            _emit("ERROR", "task", f"Distributed job {job['id'][:10]} failed: {job.get('error') or 'gateway failure'}", task_id=job["id"])
                        for st in job.get("plan") or []:
                            nid = st["node_id"]
                            cur_p = manager.seeder_info.get(nid, {}).get("profile", {}).get("petals", {})
                            cur_lp = manager.seeder_info.get(nid, {}).get("layer_progress")
                            if cur_p.get("job_id") == job["id"]:
                                job.setdefault("stage_status", {})[nid] = {**cur_p, **({"progress": cur_lp} if isinstance(cur_lp, dict) and cur_lp and "progress" not in cur_p else {})}
                        if isinstance(response.get("gateway_log_tail"), list):
                            job["gateway_log_tail"] = response["gateway_log_tail"]
                        route_proof = response.get("route_proof") or (job.get("metrics") or {}).get("route_proof")
                        if isinstance(route_proof, dict):
                            job["route_proof"] = route_proof
                            if not route_proof.get("all_stages_matched"):
                                opt = job.setdefault("optimizer", {})
                                opt["predicted_plan_valid"] = False
                                opt.setdefault("execution_deviations", []).append({
                                    "reason": "dht_route_mismatch",
                                    "mismatched_stages": route_proof.get("mismatched_stages") or [],
                                })
                        from sun_runtime import evaluate_plan_vs_actual, record_calibration
                        try:
                            if response["status"] == "completed":
                                job.setdefault("optimizer", {})["evaluation"] = evaluate_plan_vs_actual(job)
                        except Exception as eval_error:
                            job.setdefault("optimizer", {})["evaluation_error"] = str(eval_error)[:300]
                        try:
                            previous = await in_store(store.calibrations)
                            await in_store(store.save_calibrations, record_calibration(job,
                                {n:i for n,i in manager.seeder_info.items() if n in manager.active_seeders}, native_capacity, previous_records=previous))
                        except Exception as calibration_error:
                            # Optional performance telemetry cannot turn a completed
                            # completed inference into a failed inference.
                            job.setdefault('optimizer', {})['calibration_error'] = str(calibration_error)[:300]
                        break
                    # The gateway may see a dead stage before its heartbeat stops.
                    lost = next((s for s in job["plan"] if response.get("failed_peer_id")
                                 and s.get("peer_id") == response["failed_peer_id"]), None)
                    if lost is not None:
                        failed_mid_node = lost["node_id"]
                        failure_detector.record_disconnect(failed_mid_node, reason="stage_failed_during_inference")
                        if is_persistent:
                            pool_manager.mark_peer_disconnected(failed_mid_node)
                        mid_error = f"Layer provider {failed_mid_node} failed during inference: {str(response.get('last_error') or '')[:240]}"
                        break
                    if response.get("status") != job.get("status"):
                        _emit("INFO", "block" if response.get("status") in {"connecting_layers", "downloading_model"} else "task", f"Job {job['id'][:10]} phase -> {response.get('status')}", task_id=job["id"])
                    job["status"] = response["status"]
                    job["progress"] = response.get("progress", 0)
                    if response.get("partial_result") is not None:
                        job["partial_result"] = response["partial_result"]
                    if isinstance(response.get("generated_token_ids"), list) and response["generated_token_ids"]:
                        job["_checkpoint_token_ids"] = [
                            int(t) for t in response["generated_token_ids"]
                            if isinstance(t, int) and not isinstance(t, bool) and t >= 0
                        ]
                    if isinstance(response.get("gateway_log_tail"), list):
                        job["gateway_log_tail"] = response["gateway_log_tail"]
                    live_metrics = {
                        key: response[key]
                        for key in (
                            "downloaded_bytes", "total_bytes", "percent", "speed_bps",
                            "generated_tokens", "max_new_tokens", "model_load_seconds",
                            "distributed_generation_seconds", "throughput_tokens_per_sec",
                            "latency_per_token_ms", "prefill_latency_seconds",
                            "token_confidence_pct", "perplexity", "finite_logits_pct",
                        )
                        if key in response and response[key] is not None
                    }
                    live_metrics["elapsed_seconds"] = round(time.monotonic() - job_wall_started, 1)
                    job.setdefault("metrics", {}).update(live_metrics)
                    stage_map = {**job.get("stage_status", {})}
                    for st in job.get("plan") or []:
                        nid = st["node_id"]
                        cur_p = manager.seeder_info.get(nid, {}).get("profile", {}).get("petals", {})
                        cur_lp = manager.seeder_info.get(nid, {}).get("layer_progress")
                        if cur_p.get("job_id") == job["id"]:
                            stage_map[nid] = {**cur_p, **({"progress": cur_lp} if isinstance(cur_lp, dict) and cur_lp and "progress" not in cur_p else {})}
                    stage_map["coordinator"] = {
                        "status": response.get("status", "running"),
                        **{k: response[k] for k in ("stage_detail", "downloaded_bytes", "total_bytes", "percent", "speed_bps", "elapsed_seconds", "generated_tokens", "max_new_tokens") if k in response},
                    }
                    job["stage_status"] = stage_map
                    await save_job(job)
                    await asyncio.sleep(2)
                else:
                    raise RuntimeError("Model download or inference exceeded 60 minutes. Check the coordinator Hugging Face cache and gateway log, then retry after the checkpoint has downloaded.")

                if mid_error is None:
                    break

                should_retry, backoff, retry_reason = recovery_policy.begin_attempt(
                    job["id"], failed_node_id=failed_mid_node, error_message=mid_error
                )
                if not should_retry:
                    raise RuntimeError(f"{mid_error}. Recovery stopped ({retry_reason}); resubmit to restart.")

                recovery_started = time.monotonic()
                job["status"] = "recovering"
                await save_job(job)
                _emit("WARNING", "block", f"Recovering job {job['id'][:10]} after {mid_error} (backoff {backoff:.1f}s)", task_id=job["id"])
                # With a known failed stage the gateway keeps its job and the other
                # providers keep their caches; only that stage will be replayed.
                gateway_state = None
                if not (gateway_running and failed_mid_node):
                    gateway_running = False
                    try:
                        await asyncio.to_thread(gateway, "/cancel", {"id": job["id"]})
                    except Exception:
                        pass
                    await asyncio.sleep(backoff)

                checkpoint_tokens = list(job.get("_checkpoint_token_ids") or [])
                if checkpoint_tokens:
                    job["resume_from_token_ids"] = checkpoint_tokens
                recovery_mode = "checkpoint_prefill_resume" if checkpoint_tokens else "full_restart_from_prompt"

                if failed_mid_node:
                    failed_stage = next((s for s in job["plan"] if s["node_id"] == failed_mid_node), None)
                    if failed_stage is None:
                        raise RuntimeError(mid_error)
                    # Release old failed provider's lease / busy flag cleanly
                    if not is_persistent and failed_mid_node in manager.seeder_info:
                        manager.seeder_info[failed_mid_node]["busy"] = False
                    old_mid_lease = relay_leases.pop(failed_mid_node, None)
                    if old_mid_lease:
                        try:
                            await asyncio.to_thread(gateway, "/routes/revoke", {"id": old_mid_lease["id"]}, 10)
                        except Exception:
                            pass
                    pool_obj = pool_manager.get(pool_id) if (is_persistent and pool_id) else None
                    chain = await _replacement_chain(failed_mid_node, failed_stage, pool_obj, recovery_started, mid_error)
                    if gateway_running:
                        recovery_policy.recovered(job["id"])
                    scheduler.reassign(job["id"], failed_mid_node, chain[0]["node_id"], chain)
                    if pool_obj is not None and getattr(pool_obj.stages.get(failed_mid_node), "status", None) == "failed":
                        pool_manager.drop_stage(pool_id, failed_mid_node)
                    offers = [{k: rep[k] for k in ("node_id", "peer_id", "device", "transport") if rep.get(k)} for rep in chain]
                    offer = {"stage": offers[0]} if len(chain) == 1 else {
                        "stages": [{**o, "start": rep["start"], "end": rep["end"]} for o, rep in zip(offers, chain)]}
                    if gateway_running:
                        try:
                            answer = await asyncio.to_thread(gateway, "/jobs/replace", {
                                "id": job["id"], "failed_peer_id": failed_stage["peer_id"], **offer})
                            gateway_state = answer.get("status")
                        except Exception as exc:
                            print(f"[RECOVERY] Gateway cannot replace one stage ({exc}); restarting from the checkpoint")
                        if gateway_state not in {"accepted", "finished"}:
                            gateway_state = None
                            try:
                                await asyncio.to_thread(gateway, "/cancel", {"id": job["id"]})
                            except Exception:
                                pass
                        else:
                            recovery_mode = "failed_stage_only" if gateway_state == "accepted" else "finished_without_replacement"
                            job.pop("resume_from_token_ids", None)
                    if gateway_state != "finished":
                        job["plan"] = [
                            part for s in job["plan"]
                            for part in ([{**s, **rep} for rep in chain] if s["node_id"] == failed_mid_node else [s])
                        ]
                    rec_event = {
                        "timestamp": time.time(),
                        "reason": "mid_inference_recovery",
                        "from_node": failed_mid_node,
                        "to_node": chain[0]["node_id"],
                        "to_nodes": [{k: rep[k] for k in ("node_id", "start", "end")} for rep in chain],
                        "reused_replica": all(rep.get("reused_replica") for rep in chain),
                        "recovery_mode": recovery_mode,
                        "resumed_tokens": len(checkpoint_tokens),
                        # Until the replacement was ready. The gateway measures the
                        # replay itself: metrics.stage_recoveries.
                        "recovery_seconds": round(time.monotonic() - recovery_started, 2),
                    }
                    job.setdefault("recovery_events", []).append(rec_event)
                    job.setdefault("optimizer", {})["predicted_plan_valid"] = False
                    job.setdefault("optimizer", {}).setdefault("execution_deviations", []).append(rec_event)
                    await save_job(job)
                else:
                    rec_event = {
                        "timestamp": time.time(),
                        "reason": "mid_inference_gateway_retry",
                        "error": str(mid_error)[:240],
                        "recovery_mode": recovery_mode,
                        "resumed_tokens": len(checkpoint_tokens),
                        "recovery_seconds": round(time.monotonic() - recovery_started, 2),
                    }
                    job.setdefault("recovery_events", []).append(rec_event)
                    await save_job(job)
        except asyncio.CancelledError:
            job.update(status="cancelled", error="Stopped by operator")
            _emit("WARNING", "task", f"Distributed job {job['id'][:10]} cancelled", task_id=job["id"])
        except Exception as exc:
            job.update(status="failed", error=str(exc)[:1000])
            _emit("ERROR", "task", f"Distributed job {job['id'][:10]} failed: {str(exc)[:300]}", task_id=job["id"])
        finally:
            try:
                await asyncio.to_thread(gateway, "/cancel", {"id": job["id"]})
            except Exception:
                pass
            failed_or_cancelled = job.get("status") in {"failed", "cancelled"}
            stop_persistent_pool = False
            if job.get("persistent") and job.get("pool_id"):
                pool_manager.release_session(job["pool_id"], job["id"])
                if failed_or_cancelled:
                    pool_obj = pool_manager.get(job["pool_id"])
                    if pool_obj is None or not pool_obj.active_sessions:
                        stop_persistent_pool = True
                        if pool_obj is not None:
                            reserved_nodes.update(pool_obj.stages.keys())
                            lease_ids.update(st.relay_lease["id"] for st in pool_obj.stages.values() if st.relay_lease)
                            for nid in pool_obj.stages:
                                assigned_sessions.setdefault(nid, manager.active_seeders.get(nid))
                        pool_manager.remove_pool(job["pool_id"])

            if not job.get("persistent") or stop_persistent_pool:
                for node in reserved_nodes:
                    stop_msg = (
                        {"type": "petals_stop", "pool_id": job.get("pool_id"), "force": True}
                        if stop_persistent_pool
                        else {"type": "petals_stop", "job_id": job["id"], "force": True}
                    )
                    try:
                        await manager.send_to_seeder(stop_msg, node)
                    except Exception:
                        pass
                    # Do not clear a different connection's subsequent reservation.
                    if manager.active_seeders.get(node) is not assigned_sessions.get(node):
                        continue
                    node_info = manager.seeder_info.get(node, {})
                    node_info["busy"] = False
                    if node_info.get("state") != "paused":
                        node_info["state"] = "idle"
                    node_info.pop("layer_progress", None)
                    profile = node_info.get("profile", {})
                    if stop_persistent_pool or profile.get("petals", {}).get("job_id") == job["id"]:
                        profile["petals"] = {"status": "idle"}
                for route_id in lease_ids:
                    try:
                        await asyncio.to_thread(gateway, "/routes/revoke", {"id": route_id})
                    except Exception:
                        pass  # Broker expiry is an independent upper bound.
            await save_job(job)
            running.pop(job["id"], None)
            recovery_policy.clear(job["id"])
            if reserved_in_scheduler:
                scheduler.release(job["id"])
            asyncio.create_task(_drain_queue())

    def _preflight_peers(combined_catalog, spec):
        # When checking whether a newly submitted job can *ever* fit on the
        # connected cluster, ignore transient busy flags if other jobs are active
        # OR when providers are hosting a reusable warm persistent pool.
        has_active = scheduler.snapshot()["active_count"] > 0 or bool(running)
        warm_pool_nodes = _persistent_pool_nodes()
        return {
            n: {
                **i,
                **(
                    {"busy": False, "state": "idle"}
                    if (has_active or n in warm_pool_nodes)
                    and i.get("state") not in {"paused", "offline"}
                    and (i.get("busy") or i.get("state") == "busy")
                    else {}
                ),
                "profile": {k: v for k, v in i.get("profile", {}).items() if k != "petals_capacity"},
            }
            for n, i in manager.seeder_info.items()
            if n in manager.active_seeders
        }

    def _cluster_peers_ignoring_busy():
        """Return active connected peers treating transiently busy ones as available."""
        active_set = scheduler.active_nodes()
        return {
            n: {
                **i,
                **({"busy": False, "state": "idle"} if (n in active_set or i.get("busy") or i.get("state") == "busy") else {}),
            }
            for n, i in manager.seeder_info.items()
            if n in manager.active_seeders and i.get("state") not in {"paused", "offline"}
        }

    def _dispatch_wait_reason(peers_available, peers_total):
        """Build a concise human-readable reason when a job must wait in queue."""
        busy_count = sum(
            1 for n, i in manager.seeder_info.items()
            if n in manager.active_seeders and (n in scheduler.active_nodes() or i.get("busy") or i.get("state") == "busy")
        )
        paused_count = sum(
            1 for n, i in manager.seeder_info.items()
            if n in manager.active_seeders and i.get("state") == "paused"
        )
        return (
            f"Waiting for busy provider(s) to finish "
            f"(available={len(peers_available)}, busy={busy_count}, paused={paused_count}, connected={peers_total})"
        )

    def _pool_usable(pool, connected):
        """Can a new request run on this pool without loading anything?"""
        if pool is None:
            return False
        for nid in [n for n in pool.stages if n not in connected]:
            pool_manager.mark_peer_disconnected(nid)
        return pool.state in {"initializing", "ready"}

    async def _prepare_job_inputs(job, extra_catalog=None):
        """Resolve revision and profile unmeasured peers OUTSIDE dispatch_lock."""
        if job.get("status") == "queued":
            job.update(status="resolving")
            job.pop("queue_position", None)
            job.pop("estimated_wait_seconds", None)
            await save_job(job)
        preflight_resolved = job.pop("_preflight_resolved_spec", None)
        if isinstance(preflight_resolved, dict) and preflight_resolved.get("revision"):
            resolved_spec = preflight_resolved
        else:
            resolved_spec = await asyncio.to_thread(resolve_revision, job["spec"], extra_catalog)
        job["spec"] = resolved_spec
        peers = {n: i for n, i in manager.seeder_info.items() if n in manager.active_seeders}
        if scheduler.execution_mode == "ephemeral":
            active_set = scheduler.active_nodes()
            peers = {
                n: i for n, i in peers.items()
                if n not in active_set and not i.get("busy") and i.get("state") not in {"paused", "offline", "busy"}
            }
        else:
            existing_pool = pool_manager.get_by_model(resolved_spec["model_id"], resolved_spec["revision"])
            if _pool_usable(existing_pool, peers):
                return resolved_spec
            warm_nodes = _persistent_pool_nodes()
            peers = {
                n: ({**i, "busy": False, "state": "idle"} if n in warm_nodes and i.get("state") not in {"paused", "offline"} else i)
                for n, i in peers.items()
            }
        await profile_capacity(job, peers)
        return resolved_spec

    async def _try_dispatch_job(job, extra_catalog=None, *, resolved_spec=None):
        """Fast atomic planning, Sun KV-cache reservation, pool acquisition, and dispatch under dispatch_lock."""
        from sun_runtime import (prepare_sun_servers, CalibrationUnavailable, as_placements,
                                 covering_chain, hosting_from_plan, pool_route)
        from sun_optimizer import Infeasible, suggest_request_target
        from load_estimator import estimate_arrivals

        if resolved_spec is None:
            resolved_spec = job["spec"]
        # Read everything first. From here to the reservation nothing may wait, or
        # providers and pools could change under the plan.
        calibrations = await in_store(store.calibrations)
        past_jobs, arrivals = await in_store(store.all), await in_store(store.arrivals)
        all_connected = {n: i for n, i in manager.seeder_info.items() if n in manager.active_seeders}
        peers = all_connected
        if scheduler.execution_mode == "ephemeral":
            active_set = scheduler.active_nodes()
            peers = {
                n: i for n, i in all_connected.items()
                if n not in active_set and not i.get("busy") and i.get("state") not in {"paused", "offline", "busy"}
            }
        else:
            warm_nodes = _persistent_pool_nodes()
            peers = {
                n: ({**i, "busy": False, "state": "idle"} if n in warm_nodes and i.get("state") not in {"paused", "offline"} else i)
                for n, i in all_connected.items()
            }

        sun_servers = None
        configured_target_r = max(1, int(os.getenv("COMPUTETORRENT_TARGET_REQUESTS", "1")))
        if scheduler.execution_mode == "persistent":
            configured_target_r = max(configured_target_r, 2)
        target_r = configured_target_r
        # One-provider-per-request mode never holds two sessions on a server, so
        # there the estimate is only reported and memory is not set aside for it.
        load = estimate_arrivals(arrivals, resolved_spec["model_id"], resolved_spec["revision"], time.time())
        try:
            sun_servers, _, _, _ = prepare_sun_servers(
                resolved_spec, peers, provider_capacity, native_capacity, calibrations
            )
            if scheduler.execution_mode == "persistent":
                # Before there is history, plan for what is in front of us.
                counts = load["counts"] or [len(running) + scheduler.snapshot()["queued_count"] + 1]
                suggested = suggest_request_target(sun_servers, resolved_spec["layers"], counts)
                target_r = max(configured_target_r, suggested or 1)
                load["bound_19_limited"] = suggested is None or suggested < load.get("mean_plus_deviation", 1)
        except (CalibrationUnavailable, Infeasible, ValueError):
            sun_servers = None

        pool_key = (resolved_spec["model_id"], resolved_spec["revision"])
        active_sessions = (
            scheduler.active_sessions_for_pool(pool_key)
            if scheduler.execution_mode == "persistent"
            else None
        )

        decision = {}
        reused_existing_pool = None
        hosting_servers, hosting_ranges = None, None
        if scheduler.execution_mode == "persistent":
            existing_pool = pool_manager.get_by_model(resolved_spec["model_id"], resolved_spec["revision"])
            if (existing_pool is not None and resolved_spec.get("planner")
                    and existing_pool.policy != resolved_spec["planner"]):
                if existing_pool.active_sessions:
                    job["queue_reason"] = "Waiting until the pool of another planner is idle"
                    return False, 1.0
            elif _pool_usable(existing_pool, all_connected):
                reused_existing_pool = existing_pool
                try:
                    routed = (petals_pool_route(resolved_spec, existing_pool, all_connected, sun_servers,
                                                active_sessions, calibrations)
                              if existing_pool.policy == "petals" else
                              pool_route(resolved_spec, existing_pool, sun_servers, active_sessions))
                except Infeasible as exc:
                    job["queue_reason"] = f"Waiting for KV-cache capacity on persistent pool ({str(exc)[:120]})"
                    return False, 1.0
                if routed is not None:
                    plan, hosting_servers, hosting_ranges, route_note = routed
                    decision.update({"algorithm": "sun_ws_rr_persistent_pool_reuse", **route_note})
                else:
                    plan = covering_chain(existing_pool)
                    decision.update(algorithm="persistent_pool_reuse",
                                    fallback_reason="The pool has no Sun measurements yet")
                decision.update(
                    execution_mode="persistent",
                    pool_id=existing_pool.pool_id,
                    pool_reused=True,
                    active_pool_sessions=len(existing_pool.active_sessions),
                    target_requests=existing_pool.target_requests,
                    predicted_plan_valid=True,
                    layer_ranges=[{"node_id": st["node_id"], "start": st["start"], "end": st["end"]} for st in plan],
                    explanation="Chose this request's own route through the shared pool and reserved its KV cache.",
                )

        if reused_existing_pool is None:
            # Sized again now that every provider has been measured for this model.
            resolved_spec = auto_peer_limits(resolved_spec, peers)
            try:
                planning_started = time.perf_counter()
                plan = placement(
                    resolved_spec,
                    peers,
                    calibration=calibrations,
                    diagnostics=decision,
                    target_requests=target_r,
                    past_jobs=past_jobs,
                    persistent=(scheduler.execution_mode == "persistent"),
                    active_sessions=active_sessions,
                )
            except ValueError as exc:
                # Only queue when the cluster *can* satisfy the job once busy peers free up.
                # Otherwise fail fast with the exact planner reason instead of looping forever.
                has_busy = (
                    scheduler.execution_mode == "ephemeral"
                    and any(
                        n in scheduler.active_nodes() or i.get("busy") or i.get("state") == "busy"
                        for n, i in all_connected.items()
                    )
                )
                if has_busy:
                    try:
                        everyone = _cluster_peers_ignoring_busy()
                        placement(
                            auto_peer_limits(resolved_spec, everyone),
                            everyone,
                            calibration=calibrations,
                            diagnostics={},
                            target_requests=target_r,
                            past_jobs=past_jobs,
                            persistent=False,
                        )
                    except ValueError as infeasible_exc:
                        raise ValueError(
                            f"{infeasible_exc} (also unschedulable right now: {exc})"
                        ) from infeasible_exc
                    job["queue_reason"] = _dispatch_wait_reason(peers, len(all_connected))
                    return False, 1.0
                raise ValueError(str(exc)) from exc
            decision["planner_seconds"] = round(time.perf_counter() - planning_started, 6)
            target_r = int(decision.get("target_requests") or target_r)
            if scheduler.execution_mode == "persistent":
                pool_hosting = hosting_from_plan(
                    plan, decision, {n: provider_capacity(resolved_spec, i)[1] for n, i in peers.items()})
                if sun_servers and {h["node_id"] for h in pool_hosting} <= {sv.node_id for sv in sun_servers}:
                    hosting_servers = sun_servers
                    hosting_ranges = as_placements(pool_hosting, sun_servers)

        decision["load_estimate"] = load
        admitted, reserved_route, est_wait = scheduler.try_reserve(
            request_id=job["id"],
            pool_key=pool_key,
            plan=plan,
            servers=hosting_servers if scheduler.execution_mode == "persistent" else sun_servers,
            hosting=hosting_ranges,
            layers=resolved_spec.get("layers"),
            output_tokens=int(resolved_spec.get("max_new_tokens") or 32),
            target_requests=target_r,
        )
        if not admitted:
            job["queue_reason"] = (
                f"Waiting for KV-cache capacity on persistent pool (est. wait {est_wait:.1f}s)"
                if scheduler.execution_mode == "persistent"
                else "Waiting for reserved peer/KV-cache capacity to free up"
            )
            return False, est_wait

        if reserved_route is not None:
            decision.setdefault("estimated_per_token_seconds", reserved_route.per_token_seconds)
            decision.setdefault("estimated_generation_seconds", reserved_route.completion_estimate_seconds)
            decision["reserved_wait_seconds"] = round(reserved_route.wait_seconds, 6)

        if scheduler.execution_mode == "persistent":
            try:
                if reused_existing_pool is not None:
                    pool, _reused = reused_existing_pool, True
                else:
                    pool, _reused = pool_manager.get_or_create_pool(
                        model_id=resolved_spec["model_id"],
                        revision=resolved_spec["revision"],
                        layers=resolved_spec["layers"],
                        plan=pool_hosting,
                        target_requests=target_r,
                    )
                    pool.servers = {sv.node_id: sv for sv in hosting_servers or []}
                    pool.algorithm = decision.get("algorithm")
                    pool.policy = planner_policy(resolved_spec)
                pool_manager.acquire_session(pool.pool_id, job["id"])
                job["persistent"] = True
                job["pool_id"] = pool.pool_id
                job["prefix"] = pool.dht_prefix
                decision["pool_id"] = pool.pool_id
                decision["pool_reused"] = bool(_reused)
                decision["active_pool_sessions"] = len(pool.active_sessions)
            except Exception as pool_exc:
                scheduler.release(job["id"])
                job["queue_reason"] = f"Waiting for persistent pool transition ({str(pool_exc)[:120]})"
                return False, 1.0

        job["spec"] = resolved_spec
        if scheduler.execution_mode == "ephemeral":
            for st in plan:
                if st["node_id"] in manager.seeder_info:
                    manager.seeder_info[st["node_id"]]["busy"] = True
        job.pop("queue_position", None)
        job.pop("estimated_wait_seconds", None)
        job.pop("queue_reason", None)
        running[job["id"]] = asyncio.create_task(run(job, extra_catalog=extra_catalog, preplanned=(plan, decision)))
        return True, 0.0

    async def _prepare_cancellable(job, extra_catalog):
        """Resolve and profile as a task that DELETE /jobs/{id} can stop."""
        entry = preparing[job["id"]]
        entry["task"] = asyncio.create_task(_prepare_job_inputs(job, extra_catalog))
        try:
            return await entry["task"]
        except asyncio.CancelledError:
            if not entry["cancelled"]:
                raise
            return None

    async def _stop_if_cancelled(job):
        """True when the job was cancelled while it was prepared; stops its run if one started."""
        if not preparing[job["id"]]["cancelled"]:
            return False
        scheduler.cancel_queued(job["id"])
        if job["id"] in running:
            await asyncio.sleep(0)  # Let run() begin, so that it also cleans up.
            running[job["id"]].cancel()
        job.update(status="cancelled", error="Stopped by operator")
        await save_job(job)
        return True

    async def _drain_queue():
        # The completion callback and periodic reconciler can both wake this.
        async with queue_drain_lock:
            while True:
                async with dispatch_lock:
                    item = scheduler.pop_queued()
                    if item is None:
                        break
                    queued_job = item["job"]
                    if queued_job.get("status") == "cancelled":
                        continue
                    preparing[queued_job["id"]] = {"job": queued_job, "task": None, "cancelled": False}
                try:
                    if not await _dispatch_queued(item):
                        break
                finally:
                    preparing.pop(queued_job["id"], None)

    async def _dispatch_queued(item):
        """Start one request taken from the queue; False when it must wait again."""
        job = item["job"]

        async def fail(exc):
            job.update(status="failed", error=str(exc)[:1000])
            for field in ("queue_position", "estimated_wait_seconds", "queue_reason"):
                job.pop(field, None)
            await save_job(job)
            _emit("ERROR", "task", f"Distributed job {job['id'][:10]} failed: {str(exc)[:300]}", task_id=job["id"])
            return True

        # Prepare/profile outside dispatch_lock
        try:
            item["resolved_spec"] = item.get("resolved_spec") or await _prepare_cancellable(job, item.get("extra_catalog"))
        except Exception as exc:
            return await _stop_if_cancelled(job) or await fail(exc)
        async with dispatch_lock:
            if await _stop_if_cancelled(job):
                return True
            try:
                dispatched, est_wait = await _try_dispatch_job(
                    job, item.get("extra_catalog"), resolved_spec=item["resolved_spec"])
            except Exception as exc:
                return await _stop_if_cancelled(job) or await fail(exc)
            if await _stop_if_cancelled(job):
                return True
            if not dispatched:
                job.update(status="queued", estimated_wait_seconds=est_wait)
                await save_job(job)
                scheduler.requeue_front(item)
            return dispatched

    async def _submit_or_queue(job, extra_catalog):
        """Start a job. Long preparation continues after the answer, which then shows its state."""
        preparing[job["id"]] = {"job": job, "task": None, "cancelled": False}
        task = asyncio.create_task(_prepare_and_dispatch(job, extra_catalog))
        submissions.add(task)
        task.add_done_callback(submissions.discard)
        await asyncio.wait({task}, timeout=SUBMIT_WAIT_SECONDS)
        return task.result() if task.done() else dict(job)

    async def _prepare_and_dispatch(job, extra_catalog):
        try:
            resolved_spec = await _prepare_cancellable(job, extra_catalog)
            async with dispatch_lock:
                if await _stop_if_cancelled(job):
                    return job
                dispatched, est_wait = await _try_dispatch_job(job, extra_catalog, resolved_spec=resolved_spec)
                if await _stop_if_cancelled(job):
                    return job
                if not dispatched:
                    pos = scheduler.enqueue({"job": job, "extra_catalog": extra_catalog, "resolved_spec": resolved_spec})
                    reason = job.get("queue_reason") or "Waiting for eligible providers to become available"
                    job.update(status="queued", queue_position=pos, estimated_wait_seconds=est_wait)
                    job.setdefault("gateway_log_tail", []).append(f"[scheduler] Queued at position #{pos}: {reason}")
                    await save_job(job)
                    _emit("INFO", "task", f"Queued distributed job {job['id'][:10]} (position #{pos}, est. wait {est_wait:.1f}s): {reason}", task_id=job["id"])
        except Exception as exc:
            if not await _stop_if_cancelled(job):
                job.update(status="failed", error=str(exc)[:1000])
                await save_job(job)
                _emit("ERROR", "task", f"Distributed job {job['id'][:10]} failed: {str(exc)[:300]}", task_id=job["id"])
        finally:
            preparing.pop(job["id"], None)
        return job

    async def _run_full_preflight(spec, extra_catalog, combined_catalog):
        """Run complete pre-submit preflight: access, config/adapter/dtype, weights/shards, and cluster hardware."""
        resolved = await asyncio.to_thread(resolve_revision, spec, extra_catalog)
        full_spec = {**combined_catalog[spec["model_id"]], **resolved}
        if spec.get("auto_peers"):
            pool = _warm_pool(full_spec)
            if pool is not None:
                from sun_runtime import covering_chain
                return resolved, covering_chain(pool)
            found = _selection_now(full_spec)
            if found["status"] == "short":
                raise ValueError(provider_sizing.shortage_text(found["shortage"], found["layers"]))
            peers = _planning_peers(full_spec, ignore_busy=found["status"] == "busy")
            return resolved, baseline_placement(auto_peer_limits(full_spec, peers), peers)
        preflight_peers = _preflight_peers(combined_catalog, resolved)
        plan = baseline_placement(full_spec, preflight_peers)
        return resolved, plan

    @router.post("/preflight")
    async def preflight_endpoint(upload: Upload, request: Request):
        """Validate model access, architecture, checkpoint weights, and cluster hardware before submitting."""
        principal = _principal(request)
        await reconcile_stale_sessions()
        extra_catalog = await user_catalog(principal)
        combined_catalog = {**CATALOG, **extra_catalog}
        try:
            spec = parse_manifest(upload.content, upload.format, extra_catalog=extra_catalog)
            resolved, plan = await _run_full_preflight(spec, extra_catalog, combined_catalog)
        except (ValueError, RuntimeError) as exc:
            return {
                "ok": False,
                "reason": str(exc),
            }
        return {
            "ok": True,
            "model_id": resolved["model_id"],
            "revision": resolved["revision"],
            "architecture": resolved.get("architecture"),
            "adapter_id": resolved.get("adapter_id"),
            "model_type": resolved.get("model_type"),
            "dtype": resolved.get("dtype"),
            "layers": resolved.get("layers"),
            "hidden_size": resolved.get("hidden_size"),
            "weights_bytes": resolved.get("weights_bytes"),
            "weight_format": resolved.get("weight_format"),
            "sharded": bool((resolved.get("shard_manifest") or {}).get("sharded")),
            "eligible_providers": len(plan),
            "planned_layer_ranges": [
                {"node_id": s["node_id"], "start": s["start"], "end": s["end"], "device": s["device"]}
                for s in plan
            ],
        }

    @router.post("/jobs", status_code=202)
    async def submit(upload: Upload, request: Request):
        principal = _principal(request)
        await reconcile_stale_sessions()
        if getattr(manager, "global_assignment_paused", False):
            raise HTTPException(409, "Task assignment is currently paused by the administrator")
        if not principal.is_operator and principal.role not in {"requester", "full_node"}:
            raise HTTPException(403, "Model Requester or Full Node role is required to submit inference jobs")
        if not principal.is_operator:
            if max_open_jobs and await in_store(store.open_jobs, principal.user_id) >= max_open_jobs:
                raise HTTPException(429, f"You already have {max_open_jobs} runs in progress. Wait for one to finish or cancel it.")
            wait = job_quota.take(principal.user_id)
            if wait:
                raise HTTPException(429, f"Too many runs in the last hour. Try again in {math.ceil(wait / 60)} minute(s).",
                                    headers={"Retry-After": str(wait)})
        extra_catalog = await user_catalog(principal)
        combined_catalog = {**CATALOG, **extra_catalog}
        try:
            spec = parse_manifest(upload.content, upload.format, extra_catalog=extra_catalog)
            resolved_preflight, _ = await _run_full_preflight(spec, extra_catalog, combined_catalog)
        except (ValueError, RuntimeError) as exc:
            print(f"[SUBMIT_ERROR] 422: {exc}", flush=True)
            raise HTTPException(422, str(exc)) from exc
        job = {
            "id": uuid.uuid4().hex,
            "owner_user_id": principal.user_id,
            "spec": spec,
            "_preflight_resolved_spec": resolved_preflight,
            "status": "queued",
            "created_at": time.time(),
        }
        await save_job(job)
        _emit("INFO", "task", f"Accepted distributed job {job['id'][:10]} ({spec['model_id']})", task_id=job["id"])
        return await _submit_or_queue(job, extra_catalog)

    async def _continue_interrupted(job):
        """Finish a run that the last coordinator process left behind.

        Its answer may be complete at the gateway already. Otherwise it starts again
        from the tokens saved so far, on whatever providers are connected by then.
        """
        job_id = job["id"]
        # From the start, so that the user can cancel it at any moment.
        entry = preparing[job_id] = {"job": job, "task": None, "cancelled": False}
        try:
            left = await asyncio.to_thread(gateway, "/jobs/" + job_id)
            if left.get("status") == "completed":
                job.update(left)
                for field in ("queue_reason", "partial_result", "_checkpoint_token_ids", "resume_from_token_ids"):
                    job.pop(field, None)
                preparing.pop(job_id, None)
                await save_job(job)
                return
            await asyncio.to_thread(gateway, "/cancel", {"id": job_id})
        except Exception as exc:
            print(f"[RESTART] No gateway state for {job_id[:10]}: {exc}", flush=True)
        if entry["cancelled"]:
            preparing.pop(job_id, None)
            return
        tokens = job.get("_checkpoint_token_ids") or job.get("resume_from_token_ids")
        spec = job.get("spec") or {}
        clean = {key: spec[key] for key in RECIPE_FIELDS if key in spec}
        # Nothing that describes the old providers may reach the new plan.
        kept = ("id", "owner_user_id", "created_at", "restarts", "retried_from")
        fresh = {**{key: job[key] for key in kept if key in job}, "status": "queued", "queue_reason": job.get("queue_reason"),
                 **({"resume_from_token_ids": tokens, "_checkpoint_token_ids": tokens} if tokens else {})}
        job.clear()
        job.update(fresh, spec=clean)
        deadline, reason = time.monotonic() + RESUME_WAIT_SECONDS, RESTART_ERROR
        try:
            owner = type("Owner", (), {"user_id": job.get("owner_user_id")})()
            catalog_ = await user_catalog(owner) if owner.user_id else {}
            while time.monotonic() < deadline and not entry["cancelled"]:
                try:
                    known = {**CATALOG, **catalog_}
                    job["spec"] = parse_manifest(clean, "json", extra_catalog=catalog_)
                    full = {**job["spec"], **known[job["spec"]["model_id"]]}
                    peers = _preflight_peers(known, job["spec"])
                    baseline_placement(auto_peer_limits(full, peers), peers)
                    break
                except ValueError as exc:  # Not enough providers yet.
                    reason = f"{RESTART_ERROR} ({str(exc)[:200]})"
                    await asyncio.sleep(3)
            else:
                if not entry["cancelled"]:
                    job.pop("queue_reason", None)
                    job.update(status="failed", error=reason)
                    await save_job(job)
                return
        finally:
            preparing.pop(job_id, None)
        job.pop("queue_reason", None)
        _emit("INFO", "task", f"Continuing job {job_id[:10]} after the restart ({len(tokens or [])} tokens kept)", task_id=job_id)
        await _submit_or_queue(job, catalog_)

    async def retry_job(job_id: str):
        await reconcile_stale_sessions()
        if getattr(manager, "global_assignment_paused", False):
            raise HTTPException(409, "Task assignment is currently paused by the administrator")
        old = await in_store(store.get, job_id)
        if old.get("status") not in {"failed", "cancelled"}:
            raise HTTPException(409, f"Only failed or cancelled distributed jobs can be retried (current state: {old.get('status')})")
        old_spec = dict(old.get("spec") or {})
        clean_spec = {
            k: old_spec[k]
            for k in RECIPE_FIELDS
            if k in old_spec
        }
        # Allow retrying pinned SHAs or main cleanly
        if old_spec.get("model_id") in CATALOG and not clean_spec.get("revision"):
            clean_spec["revision"] = "main"
        extra_catalog = {}
        if callable(get_user_models) and old.get("owner_user_id"):
            class _OwnerProxy:
                user_id = old["owner_user_id"]
            extra_catalog = await user_catalog(_OwnerProxy())
        combined_catalog = {**CATALOG, **extra_catalog}
        try:
            spec = parse_manifest(clean_spec, "json", extra_catalog=extra_catalog)
            preflight = _preflight_peers(combined_catalog, spec)
            full_spec = {**spec, **combined_catalog[spec["model_id"]]}
            if not (spec.get("auto_peers") and _warm_pool(full_spec)):
                baseline_placement(auto_peer_limits(full_spec, preflight), preflight)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        new_job = {
            "id": uuid.uuid4().hex,
            "owner_user_id": old.get("owner_user_id") or "web-portal",
            "spec": spec,
            "status": "queued",
            "created_at": time.time(),
            "retried_from": job_id,
        }
        await save_job(new_job)
        return await _submit_or_queue(new_job, extra_catalog)

    app.state.distributed_controls = {
        "store": store,
        "running": running,
        "retry_job": retry_job,
        "scheduler": scheduler,
        "pool_manager": pool_manager,
        "failure_detector": failure_detector,
        "recovery_policy": recovery_policy,
    }

    @router.delete("/jobs/{id}")
    async def cancel(id: str, request: Request):
        principal = _principal(request)
        job = await in_store(store.get, id)
        if not _owns_job(principal, job):
            raise HTTPException(404, "Unknown distributed job")
        removed = scheduler.cancel_queued(id)
        if removed is not None:
            removed["job"].update(status="cancelled", error="Stopped by operator")
            await save_job(removed["job"])
            _emit("WARNING", "task", f"Cancelled queued job {id[:10]}", task_id=id)
            return {"id": id, "status": "cancelled"}
        if id in running:
            running[id].cancel()
            return {"id": id, "status": "cancelling"}
        entry = preparing.get(id)
        if entry is not None:
            entry["cancelled"] = True
            if entry["task"] is not None:
                entry["task"].cancel()
            entry["job"].update(status="cancelled", error="Stopped by operator")
            await save_job(entry["job"])
            _emit("WARNING", "task", f"Cancelled job {id[:10]} while it was being prepared", task_id=id)
            return {"id": id, "status": "cancelled"}
        return {"id": id, "status": job["status"]}

    async def _cleanup_idle_pools():
        sender = getattr(manager, "send_to_seeder", None)
        for pool in pool_manager.expired_idle_pools():
            for nid in list(pool.stages.keys()):
                if callable(sender):
                    try:
                        await sender({"type": "petals_stop", "pool_id": pool.pool_id, "force": True}, nid)
                    except Exception:
                        pass
                if nid in manager.seeder_info and manager.seeder_info[nid].get("state") != "paused":
                    manager.seeder_info[nid]["busy"] = False
                    manager.seeder_info[nid]["state"] = "online"
            pool_manager.remove_pool(pool.pool_id)
            _record_rebalance("pool_idle_expired", "Expired idle persistent pool", pool_id=pool.pool_id, affected_nodes=list(pool.stages.keys()))

    async def _refresh_pool_stages():
        """Notice copies that finished loading, failed, or whose provider left.

        Requests only watch their own route, so nobody else tracks the extras.
        """
        for snap in _pool_snapshots():
            pool = pool_manager.get(snap["pool_id"])
            if pool is None:
                continue
            for nid, held in list(pool.stages.items()):
                if nid not in manager.active_seeders:
                    if held.status != "failed":
                        pool_manager.mark_peer_disconnected(nid)
                        held.link_lost = True
                    continue
                report = (manager.seeder_info.get(nid, {}).get("profile") or {}).get("petals") or {}
                if (held.status == "failed" and held.link_lost and report.get("status") == "serving"
                        and report.get("peer_id") == held.peer_id):
                    pool_manager.mark_stage_serving(pool.pool_id, nid, peer_id=held.peer_id, transport=held.transport)
                    continue
                if held.status != "initializing" or not held.started_by or report.get("job_id") != held.started_by:
                    continue
                if report.get("error") or report.get("status") == "failed":
                    if held.started_by not in running:
                        pool_manager.drop_stage(pool.pool_id, nid)
                        _record_rebalance("pool_copy_failed", str(report.get("error") or "layer load failed")[:200],
                                          pool_id=pool.pool_id, affected_nodes=[nid])
                    continue
                if not (report.get("peer_id") and report.get("status") == "serving"
                        and report.get("network_revision") == PETALS_NETWORK_REVISION):
                    continue
                transport = report.get("transport", "direct")
                if transport == "wss":
                    if not held.relay_lease:
                        continue
                    try:
                        proof = await asyncio.to_thread(gateway, "/routes/probe",
                                                        {"id": held.relay_lease["id"], "peer_id": report["peer_id"]}, 95)
                    except Exception:
                        continue
                    if proof.get("status") != "verified" or proof.get("peer_id") != report["peer_id"]:
                        continue
                    held.route_verified = True
                pool_manager.mark_stage_serving(pool.pool_id, nid, peer_id=report["peer_id"],
                                                transport=transport, relay_lease=held.relay_lease)
                _record_rebalance("pool_copy_ready", f"Layers {held.start}-{held.end - 1} are ready on {nid}",
                                  pool_id=pool.pool_id, affected_nodes=[nid])

    async def _rebalance_idle_pools(force: bool = False):
        """Retire degraded idle pools (peer left) and optionally rebalance idle pools when new peers join or forced."""
        sender = getattr(manager, "send_to_seeder", None)
        events = []
        active_peer_ids = set(manager.active_seeders.keys())
        for snap in _pool_snapshots():
            pid = snap["pool_id"]
            if snap["active_session_count"] > 0:
                continue
            stage_nodes = list((snap.get("stages") or {}).keys())
            missing_nodes = [n for n in stage_nodes if n not in active_peer_ids]
            unhealthy_nodes = [n for n in stage_nodes if not failure_detector.is_available(n)]
            pool = pool_manager.get(pid)
            if pool is None:
                continue
            for nid in missing_nodes:
                pool_manager.mark_peer_disconnected(nid)
            usable = [st for st in pool.live_stages() if st.node_id not in unhealthy_nodes]
            degraded = not pool.covers(usable)
            if not degraded and missing_nodes:
                # Only copies were lost: every layer still has a host.
                for nid in missing_nodes:
                    pool_manager.drop_stage(pid, nid)
                events.append(_record_rebalance("pool_copy_lost", "A provider left; other copies still cover its layers",
                                                pool_id=pid, affected_nodes=missing_nodes))
            extra_online_peers = active_peer_ids - set(stage_nodes)
            should_retire = degraded or force
            if not should_retire:
                continue
            for nid in stage_nodes:
                if callable(sender) and nid in active_peer_ids:
                    try:
                        await sender({"type": "petals_stop", "pool_id": pid, "force": True}, nid)
                    except Exception:
                        pass
                if nid in manager.seeder_info and manager.seeder_info[nid].get("state") != "paused":
                    manager.seeder_info[nid]["busy"] = False
                    manager.seeder_info[nid]["state"] = "online"
            pool_manager.remove_pool(pid)
            reason = (
                f"Retired degraded idle pool (missing={missing_nodes}, unhealthy={unhealthy_nodes}) for fresh CG-BP re-planning"
                if degraded
                else f"Retired idle pool to rebalance across {len(active_peer_ids)} online providers (+{len(extra_online_peers)} new)"
            )
            events.append(
                _record_rebalance(
                    "pool_retired_for_rebalance",
                    reason,
                    pool_id=pid,
                    affected_nodes=stage_nodes,
                    details={"degraded": degraded, "forced": bool(force), "new_peers": sorted(extra_online_peers)},
                )
            )
        return events

    async def _load_in_background(pool, held):
        """Load a pool stage that no request is waiting for."""
        held.started_by = uuid.uuid4().hex
        leases, nid = {}, held.node_id
        try:
            await _make_free(nid)
            message = await build_start(
                dict(id=held.started_by, spec=pool.spec, prefix=pool.dht_prefix, persistent=True,
                     pool_id=pool.pool_id, optimizer={"target_requests": pool.target_requests}),
                dict(node_id=nid, start=held.start, end=held.end, device=held.device), pool.health, leases, set())
            held.relay_lease = leases.get(nid)
            ok = await manager.send_to_seeder(message, nid)
        except Exception as exc:
            print(f"[REBALANCE] {nid} could not load layers {held.start}-{held.end - 1}: {exc}", flush=True)
            ok = False
        if not ok and pool.stages.get(nid) is held:
            pool_manager.drop_stage(pool.pool_id, nid)
        return ok

    async def _welcome_new_providers():
        """Give providers that joined a warm pool some of its layers."""
        if scheduler.execution_mode != "persistent":
            return
        calibrations = await in_store(store.calibrations)
        import pool_rebalancer
        connected = {n: i for n, i in manager.seeder_info.items() if n in manager.active_seeders}
        in_pools = _persistent_pool_nodes()
        for key in [k for k in join_checked if k[1] not in connected]:
            join_checked.pop(key)  # It left; look at it again when it returns.
        for snap in _pool_snapshots():
            pool = pool_manager.get(snap["pool_id"])
            if pool is None or pool.state != "ready" or not pool.spec or not pool.health:
                continue
            spec, now = {**pool.spec, "min_peers": 1}, time.monotonic()
            joiners = {n: i for n, i in connected.items() if n not in in_pools and n not in scheduler.active_nodes()
                       and now - join_checked.get((pool.pool_id, n), -1e9) >= 600
                       and provider_capacity(spec, i, use_native=False)[0] > 0}
            if joiners:
                join_checked.update({(pool.pool_id, n): now for n in joiners})
                try:
                    await profile_capacity(dict(id=uuid.uuid4().hex, spec=spec), joiners, save=lambda _: asyncio.sleep(0))
                except RuntimeError as exc:
                    print(f"[REBALANCE] New providers could not be measured: {exc}", flush=True)
            # Rearranging stops providers, so only while nobody uses the pool.
            if (pool.policy in {"auto", "sun"} and not pool.active_sessions and now - pool_moved.get(pool.pool_id, -1e9) >= 600
                    and await _rearrange_idle_pool(pool)):
                continue
            for nid in joiners:
                native = native_capacity(spec, manager.seeder_info.get(nid, {}))
                async with dispatch_lock:
                    if (native is None or nid not in manager.active_seeders or nid in _persistent_pool_nodes()
                            or pool_manager.get(pool.pool_id) is not pool):
                        continue
                    found = pool_rebalancer.join_range(pool, native)
                    if found is None:
                        continue
                    held = pool_manager.add_replica_stage(pool.pool_id, nid, *found, device=native["device"])
                    held.started_by = "background"  # Requests must not start it a second time.
                    model = pool_rebalancer.server_model(spec, nid, connected, provider_capacity,
                                                         native_capacity, calibrations)
                    if model is not None:
                        pool.servers[nid] = model
                if await _load_in_background(pool, held):
                    _record_rebalance("provider_joined_pool", f"{nid} adds a copy of layers {found[0]}-{found[1] - 1}, "
                                      "the ones served slowest", pool_id=pool.pool_id, affected_nodes=[nid])

    async def _rearrange_idle_pool(pool):
        import pool_rebalancer
        calibrations = await in_store(store.calibrations)
        async with dispatch_lock:
            if pool.active_sessions or pool_manager.get(pool.pool_id) is not pool or pool.state != "ready":
                return False
            peers = {n: i for n, i in manager.seeder_info.items() if n in manager.active_seeders}
            found = pool_rebalancer.better_placement(
                auto_peer_limits(pool.spec, pool_rebalancer.unloaded_peers(pool, peers)), pool, peers, provider_capacity, native_capacity, calibrations)
            if found is None:
                return False
            hosting, decision, measured = found
            moved, _ = pool_manager.get_or_create_pool(
                model_id=pool.model_id, revision=pool.revision, layers=pool.layers, plan=hosting,
                target_requests=decision["target_requests"])
            moved.servers = {sv.node_id: sv for sv in measured}
            moved.algorithm, moved.spec, moved.health = decision["algorithm"], pool.spec, pool.health
            moved.policy = pool.policy
            retired, moved.retired_nodes = moved.retired_nodes - set(moved.stages), set()
            loading = [st for st in moved.stages.values() if st.status == "initializing"]
            for st in loading:
                st.started_by = "background"
            pool_moved[pool.pool_id] = time.monotonic()
        before, after = decision["pool_before_estimated_per_token_seconds"], decision["estimated_per_token_seconds"]
        _record_rebalance(
            "pool_rearranged", "Moved an idle pool to Sun's placement for the providers that are here now",
            pool_id=pool.pool_id, affected_nodes=sorted(retired | {st.node_id for st in loading}),
            details={"predicted_seconds_per_token_before": before, "predicted_seconds_per_token_after": after,
                     "layer_ranges": [{k: h[k] for k in ("node_id", "start", "end")} for h in hosting]})
        for nid in retired & set(manager.active_seeders):
            await manager.send_to_seeder({"type": "petals_stop", "pool_id": pool.pool_id, "force": True}, nid)
        await asyncio.gather(*(_load_in_background(moved, st) for st in loading))
        return True

    @app.on_event("startup")
    async def startup_reconciler():
        nonlocal reconcile_task

        async def _reconcile_loop():
            pool_refresh = pool_growth = None
            while True:
                try:
                    await reconcile_stale_sessions()
                    if pool_refresh is None or pool_refresh.done():
                        # Probing a relayed copy can take a minute; do not hold up the loop.
                        pool_refresh = asyncio.create_task(_refresh_pool_stages())
                    if pool_growth is None or pool_growth.done():
                        pool_growth = asyncio.create_task(_welcome_new_providers())
                    await _cleanup_idle_pools()
                    await _rebalance_idle_pools(force=False)
                    if scheduler.snapshot()["queued_count"]:
                        await _drain_queue()
                except Exception:
                    pass
                await asyncio.sleep(5)

        reconcile_task = asyncio.create_task(_reconcile_loop())
        while store.interrupted:
            task = asyncio.create_task(_continue_interrupted(store.interrupted.pop(0)))
            submissions.add(task)
            task.add_done_callback(submissions.discard)

    @app.on_event("shutdown")
    async def shutdown():
        if reconcile_task is not None:
            reconcile_task.cancel()
        tasks = list(running.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    app.include_router(router)
