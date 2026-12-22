"""Actual Hugging Face shard metadata resolver for per-stage download tracking.

Uses real repository index JSON (model.safetensors.index.json or
pytorch_model.bin.index.json) and exact file sizes reported by the Hugging Face
API. Never approximates shard sizes via equal division across layers.
"""
from __future__ import annotations

import json
import re
import struct
import urllib.parse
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
_MAX_SAFETENSORS_HEADER_BYTES = 128 * 1024 * 1024


def _hf_resolve_url(hf_repo: str, revision: str, filename: str) -> str:
    quoted_repo = urllib.parse.quote(hf_repo, safe="/")
    quoted_rev = urllib.parse.quote(revision or "main", safe="")
    quoted_file = urllib.parse.quote(filename, safe="/")
    return f"https://huggingface.co/{quoted_repo}/resolve/{quoted_rev}/{quoted_file}"


def _fetch_safetensors_header(
    url: str,
    *,
    timeout: int = 20,
    opener=urllib.request.urlopen,
) -> Optional[Dict[str, Any]]:
    """Read only the tiny JSON header of a remote .safetensors file via HTTP Range."""
    try:
        req_len = urllib.request.Request(url, headers={"Range": "bytes=0-7"})
        with opener(req_len, timeout=timeout) as resp:
            status = getattr(resp, "status", None)
            if status is not None and status != 206:
                return None
            raw_len = resp.read(8)
        if len(raw_len) != 8:
            return None
        header_len = struct.unpack("<Q", raw_len)[0]
        if header_len <= 0 or header_len > _MAX_SAFETENSORS_HEADER_BYTES:
            return None
        req_hdr = urllib.request.Request(url, headers={"Range": f"bytes=8-{8 + header_len - 1}"})
        with opener(req_hdr, timeout=timeout) as resp:
            status = getattr(resp, "status", None)
            if status is not None and status != 206:
                return None
            raw_hdr = resp.read(header_len)
        if len(raw_hdr) != header_len:
            return None
        parsed = json.loads(raw_hdr.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def compute_layer_bytes_from_headers(
    headers_by_shard: Dict[str, Dict[str, Any]],
    weight_map: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, int], int]:
    """Compute exact per-layer and non-layer tensor byte totals from safetensors headers."""
    layer_bytes: Dict[int, int] = {}
    non_layer_bytes = 0
    seen_tensors: set[str] = set()
    for shard_name, header in (headers_by_shard or {}).items():
        if not isinstance(header, dict):
            continue
        for tensor_name, meta in header.items():
            if tensor_name == "__metadata__" or not isinstance(meta, dict):
                continue
            if weight_map is not None and weight_map.get(tensor_name) != shard_name:
                continue
            if tensor_name in seen_tensors:
                continue
            offsets = meta.get("data_offsets")
            if (
                not isinstance(offsets, list)
                or len(offsets) != 2
                or not (isinstance(offsets[0], int) and isinstance(offsets[1], int))
                or not (0 <= offsets[0] <= offsets[1])
            ):
                continue
            seen_tensors.add(tensor_name)
            nbytes = offsets[1] - offsets[0]
            layer_idx = extract_layer_index(tensor_name)
            if layer_idx is None:
                non_layer_bytes += nbytes
            else:
                layer_bytes[layer_idx] = layer_bytes.get(layer_idx, 0) + nbytes
    return {str(idx): total for idx, total in sorted(layer_bytes.items())}, non_layer_bytes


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
    layer_bytes: Optional[Dict[str, int]] = None,
    non_layer_bytes: Optional[int] = None,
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

    clean_layer_bytes = {
        str(k): int(v)
        for k, v in (layer_bytes or {}).items()
        if isinstance(v, int) and not isinstance(v, bool) and v > 0
    }
    clean_non_layer_bytes = (
        int(non_layer_bytes)
        if isinstance(non_layer_bytes, int) and not isinstance(non_layer_bytes, bool) and non_layer_bytes >= 0
        else None
    )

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
        resolved_fmt = fmt or ("safetensors" if (index_file or "").endswith("safetensors.index.json") else "bin")
        manifest: Dict[str, Any] = {
            "sharded": True,
            "index_file": index_file,
            "format": resolved_fmt,
            "total_bytes": sum(shard_sizes.values()),
            "shard_sizes": shard_sizes,
            "layer_shards": {str(idx): sorted(names) for idx, names in sorted(layer_shards.items())},
            "non_layer_shards": sorted(non_layer_shards),
        }
        if clean_layer_bytes:
            manifest["layer_bytes"] = clean_layer_bytes
            manifest["range_prefetch_supported"] = resolved_fmt == "safetensors"
        if clean_non_layer_bytes is not None:
            manifest["non_layer_bytes"] = clean_non_layer_bytes
        return manifest

    # Unsharded / single-file repo: report actual weight file sizes truthfully.
    st_files = {k: v for k, v in file_sizes.items() if k.endswith(".safetensors")}
    bin_files = {k: v for k, v in file_sizes.items() if k.endswith(".bin")}
    chosen = st_files if st_files else bin_files
    chosen_fmt = "safetensors" if st_files else ("bin" if bin_files else None)
    manifest = {
        "sharded": False,
        "index_file": None,
        "format": chosen_fmt,
        "total_bytes": sum(chosen.values()),
        "shard_sizes": dict(sorted(chosen.items())),
        "layer_shards": {},
        "non_layer_shards": sorted(chosen.keys()),
    }
    if clean_layer_bytes:
        manifest["layer_bytes"] = clean_layer_bytes
        manifest["range_prefetch_supported"] = chosen_fmt == "safetensors"
    if clean_non_layer_bytes is not None:
        manifest["non_layer_bytes"] = clean_non_layer_bytes
    return manifest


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
        url = _hf_resolve_url(hf_repo, revision, index_file)
        try:
            with opener(url, timeout=timeout) as response:
                raw = response.read(8 * 1024 * 1024)
            index_data = json.loads(raw.decode("utf-8"))
            if isinstance(index_data, dict) and isinstance(index_data.get("weight_map"), dict):
                layer_bytes = None
                non_layer_bytes = None
                if fmt == "safetensors":
                    shard_names = sorted({
                        name for name in index_data["weight_map"].values()
                        if isinstance(name, str) and name.endswith(".safetensors") and name in sibling_names
                    })
                    headers_by_shard: Dict[str, Dict[str, Any]] = {}
                    for shard_name in shard_names:
                        hdr = _fetch_safetensors_header(
                            _hf_resolve_url(hf_repo, revision, shard_name),
                            timeout=timeout,
                            opener=opener,
                        )
                        if hdr is None:
                            headers_by_shard = {}
                            break
                        headers_by_shard[shard_name] = hdr
                    if headers_by_shard:
                        layer_bytes, non_layer_bytes = compute_layer_bytes_from_headers(
                            headers_by_shard, index_data["weight_map"]
                        )
                return build_shard_manifest(
                    siblings,
                    index_data,
                    index_file=index_file,
                    fmt=fmt,
                    layer_bytes=layer_bytes,
                    non_layer_bytes=non_layer_bytes,
                )
        except Exception:
            continue
    # Single-file safetensors checkpoint: inspect its header so per-layer sizes are exact.
    if "model.safetensors" in sibling_names:
        hdr = _fetch_safetensors_header(
            _hf_resolve_url(hf_repo, revision, "model.safetensors"),
            timeout=timeout,
            opener=opener,
        )
        if hdr is not None:
            layer_bytes, non_layer_bytes = compute_layer_bytes_from_headers({"model.safetensors": hdr})
            return build_shard_manifest(siblings, layer_bytes=layer_bytes, non_layer_bytes=non_layer_bytes)
    return build_shard_manifest(siblings)


def stage_shard_info(manifest: Optional[Dict[str, Any]], start: int, end: int) -> Dict[str, Any]:
    """Return exact shard filenames and byte totals required for layers [start, end).

    When safetensors per-layer byte sizes are available (matching the runtime's
    HTTP Range prefetcher), ``expected_bytes`` and ``assigned_layer_bytes``
    report the exact byte total for layers ``[start, end)`` without double-
    counting shared shard files. ``whole_shard_bytes`` is always preserved so
    whole-shard fallbacks can report accurate denominators too.
    """
    if not isinstance(manifest, dict):
        return {
            "sharded": False,
            "expected_shards": [],
            "expected_shard_sizes": {},
            "expected_bytes": 0,
            "whole_shard_bytes": 0,
            "assigned_layer_bytes": None,
            "download_mode": "whole_shard",
        }
    shard_sizes: Dict[str, int] = manifest.get("shard_sizes") or {}
    layer_bytes_map: Dict[str, int] = manifest.get("layer_bytes") or {}
    target_layers = list(range(int(start), int(end)))
    has_exact_layer_bytes = (
        bool(manifest.get("range_prefetch_supported"))
        and bool(target_layers)
        and all(
            isinstance(layer_bytes_map.get(str(idx)), int) and int(layer_bytes_map[str(idx)]) > 0
            for idx in target_layers
        )
    )
    assigned_layer_bytes = (
        sum(int(layer_bytes_map[str(idx)]) for idx in target_layers)
        if has_exact_layer_bytes
        else None
    )

    if not manifest.get("sharded"):
        ordered = sorted(shard_sizes.keys())
        exact = {name: int(shard_sizes[name]) for name in ordered if int(shard_sizes[name]) > 0}
        whole_bytes = sum(exact.values())
        return {
            "sharded": False,
            "expected_shards": list(exact.keys()),
            "expected_shard_sizes": exact,
            "whole_shard_bytes": whole_bytes,
            "assigned_layer_bytes": assigned_layer_bytes,
            "expected_bytes": assigned_layer_bytes if assigned_layer_bytes is not None else whole_bytes,
            "download_mode": "layer_slice" if assigned_layer_bytes is not None else "whole_shard",
        }

    layer_shards: Dict[str, List[str]] = manifest.get("layer_shards") or {}
    needed: set[str] = set()
    for layer_idx in target_layers:
        for shard_name in layer_shards.get(str(layer_idx), ()):
            if shard_name in shard_sizes:
                needed.add(shard_name)
    exact = {name: int(shard_sizes[name]) for name in sorted(needed)}
    whole_bytes = sum(exact.values())
    return {
        "sharded": True,
        "expected_shards": list(exact.keys()),
        "expected_shard_sizes": exact,
        "whole_shard_bytes": whole_bytes,
        "assigned_layer_bytes": assigned_layer_bytes,
        "expected_bytes": assigned_layer_bytes if assigned_layer_bytes is not None else whole_bytes,
        "download_mode": "layer_slice" if assigned_layer_bytes is not None else "whole_shard",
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
