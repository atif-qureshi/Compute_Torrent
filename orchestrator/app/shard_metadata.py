"""Actual Hugging Face shard metadata resolver for per-stage download tracking.

Uses real repository index JSON (model.safetensors.index.json or
pytorch_model.bin.index.json) and exact file sizes reported by the Hugging Face
API. Never approximates shard sizes via equal division across layers.
"""
from __future__ import annotations

import json
import re
import urllib.request
from typing import Any, Dict, Iterable, List, Optional, Tuple

_LAYER_PATTERNS = (
    re.compile(r"(?:^|\.)h\.(\d+)(?:\.|$)"),
    re.compile(r"(?:^|\.)layers\.(\d+)(?:\.|$)"),
    re.compile(r"(?:^|\.)block\.(\d+)(?:\.|$)"),
    re.compile(r"(?:^|\.)blocks\.(\d+)(?:\.|$)"),
)

_INDEX_CANDIDATES = (
    ("model.safetensors.index.json", "safetensors"),
    ("pytorch_model.bin.index.json", "bin"),
)


def extract_layer_index(tensor_name: str) -> Optional[int]:
    """Return the Transformer block index for a weight tensor name, or None."""
    if not isinstance(tensor_name, str):
        return None
    for pattern in _LAYER_PATTERNS:
        match = pattern.search(tensor_name)
        if match:
            return int(match.group(1))
    return None


def build_shard_manifest(
    siblings: Iterable[Dict[str, Any]],
    index_data: Optional[Dict[str, Any]] = None,
    *,
    index_file: Optional[str] = None,
    fmt: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a shard manifest from real HF sibling sizes and optional index JSON."""
    file_sizes: Dict[str, int] = {}
    for entry in siblings or ():
        if not isinstance(entry, dict):
            continue
        name = entry.get("rfilename")
        size = entry.get("size")
        if isinstance(name, str) and name and isinstance(size, int) and not isinstance(size, bool) and size > 0:
            file_sizes[name] = size

    if isinstance(index_data, dict) and isinstance(index_data.get("weight_map"), dict):
        weight_map: Dict[str, str] = index_data["weight_map"]
        layer_shards: Dict[int, set[str]] = {}
        non_layer_shards: set[str] = set()
        used_shards: set[str] = set()
        for tensor_name, shard_name in weight_map.items():
            if not isinstance(shard_name, str) or shard_name not in file_sizes:
                continue
            used_shards.add(shard_name)
            layer_idx = extract_layer_index(tensor_name)
            if layer_idx is None:
                non_layer_shards.add(shard_name)
            else:
                layer_shards.setdefault(layer_idx, set()).add(shard_name)
        shard_sizes = {name: file_sizes[name] for name in sorted(used_shards)}
        return {
            "sharded": True,
            "index_file": index_file,
            "format": fmt or ("safetensors" if (index_file or "").endswith("safetensors.index.json") else "bin"),
            "total_bytes": sum(shard_sizes.values()),
            "shard_sizes": shard_sizes,
            "layer_shards": {str(idx): sorted(names) for idx, names in sorted(layer_shards.items())},
            "non_layer_shards": sorted(non_layer_shards),
        }

    # Unsharded / single-file repo: report actual weight file sizes truthfully.
    st_files = {k: v for k, v in file_sizes.items() if k.endswith(".safetensors")}
    bin_files = {k: v for k, v in file_sizes.items() if k.endswith(".bin")}
    chosen = st_files if st_files else bin_files
    chosen_fmt = "safetensors" if st_files else ("bin" if bin_files else None)
    return {
        "sharded": False,
        "index_file": None,
        "format": chosen_fmt,
        "total_bytes": sum(chosen.values()),
        "shard_sizes": dict(sorted(chosen.items())),
        "layer_shards": {},
        "non_layer_shards": sorted(chosen.keys()),
    }


def fetch_shard_manifest(
    hf_repo: str,
    revision: str,
    siblings: Iterable[Dict[str, Any]],
    *,
    timeout: int = 20,
    opener=urllib.request.urlopen,
) -> Dict[str, Any]:
    """Resolve real shard metadata from Hugging Face without downloading weights."""
    sibling_names = {
        entry.get("rfilename")
        for entry in (siblings or ())
        if isinstance(entry, dict) and isinstance(entry.get("rfilename"), str)
    }
    for index_file, fmt in _INDEX_CANDIDATES:
        if index_file not in sibling_names:
            continue
        url = f"https://huggingface.co/{hf_repo}/resolve/{revision}/{index_file}"
        try:
            with opener(url, timeout=timeout) as response:
                raw = response.read(8 * 1024 * 1024)
            index_data = json.loads(raw.decode("utf-8"))
            if isinstance(index_data, dict) and isinstance(index_data.get("weight_map"), dict):
                return build_shard_manifest(siblings, index_data, index_file=index_file, fmt=fmt)
        except Exception:
            continue
    return build_shard_manifest(siblings)


def stage_shard_info(manifest: Optional[Dict[str, Any]], start: int, end: int) -> Dict[str, Any]:
    """Return exact shard filenames and byte totals required for layers [start, end)."""
    if not isinstance(manifest, dict):
        return {
            "sharded": False,
            "expected_shards": [],
            "expected_shard_sizes": {},
            "expected_bytes": 0,
        }
    shard_sizes: Dict[str, int] = manifest.get("shard_sizes") or {}
    if not manifest.get("sharded"):
        ordered = sorted(shard_sizes.keys())
        exact = {name: int(shard_sizes[name]) for name in ordered if int(shard_sizes[name]) > 0}
        return {
            "sharded": False,
            "expected_shards": list(exact.keys()),
            "expected_shard_sizes": exact,
            "expected_bytes": sum(exact.values()),
        }

    layer_shards: Dict[str, List[str]] = manifest.get("layer_shards") or {}
    needed: set[str] = set()
    for layer_idx in range(int(start), int(end)):
        for shard_name in layer_shards.get(str(layer_idx), ()):
            if shard_name in shard_sizes:
                needed.add(shard_name)
    exact = {name: int(shard_sizes[name]) for name in sorted(needed)}
    return {
        "sharded": True,
        "expected_shards": list(exact.keys()),
        "expected_shard_sizes": exact,
        "expected_bytes": sum(exact.values()),
    }


def layer_aligned_boundaries(manifest: Optional[Dict[str, Any]], layers: int) -> List[int]:
    """Boundaries that keep every weight file on one provider only.

    A cut is safe when no checkpoint file contains tensors from layers on both
    sides. Petals downloads files, so splitting at any other cut makes both
    providers fetch the same complete shard.
    """
    layers = int(layers)
    if layers <= 0:
        return [0]
    if not isinstance(manifest, dict) or not manifest.get("sharded"):
        return list(range(layers + 1))
    layer_shards = manifest.get("layer_shards") or {}
    if not isinstance(layer_shards, dict):
        return [0, layers]

    files_by_layer = [set(layer_shards.get(str(idx), ())) for idx in range(layers)]
    # Incomplete indexes cannot prove that a cut is safe.
    if any(not files for files in files_by_layer):
        return [0, layers]
    prefix: List[set[str]] = [set()]
    for files in files_by_layer:
        prefix.append(prefix[-1] | files)
    suffix: List[set[str]] = [set() for _ in range(layers + 1)]
    for idx in range(layers - 1, -1, -1):
        suffix[idx] = suffix[idx + 1] | files_by_layer[idx]

    boundaries = [0]
    boundaries.extend(cut for cut in range(1, layers) if prefix[cut].isdisjoint(suffix[cut]))
    boundaries.append(layers)
    return boundaries
