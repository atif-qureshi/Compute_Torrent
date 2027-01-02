"""Pinned Petals server adapter with an explicit, truthful readiness signal.

Includes an HTTP Range-request safetensors prefetcher so each provider downloads
only the exact weight tensors belonging to its assigned Transformer layers
instead of pulling entire multi-gigabyte shard files.
"""
import json
import os
import shutil
import re
import signal
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# Increase Hivemind time tolerance to handle minor clock skew
# Default is 3 seconds; increase to 10 to be more forgiving
os.environ.setdefault("HIVEMIND_TIME_TOLERANCE", "10")

_LAYER_PATTERNS = (
    re.compile(r"(?:^|\.)h\.(\d+)(?:\.|$)"),
    re.compile(r"(?:^|\.)layers\.(\d+)(?:\.|$)"),
    re.compile(r"(?:^|\.)block\.(\d+)(?:\.|$)"),
    re.compile(r"(?:^|\.)blocks\.(\d+)(?:\.|$)"),
)
_MAX_HEADER_BYTES = 128 * 1024 * 1024
_STREAM_CHUNK_BYTES = 1024 * 1024


def emit(**state):
    print("CT_STATUS " + json.dumps(state), flush=True)


def _slice_log(message):
    print(f"[ct-slice] {message}", flush=True)


def _extract_layer_index(tensor_name):
    if not isinstance(tensor_name, str):
        return None
    for pattern in _LAYER_PATTERNS:
        match = pattern.search(tensor_name)
        if match:
            return int(match.group(1))
    return None


class _SameHostAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Drop Authorization headers when redirecting to a different host (e.g. CDN)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        old_host = urllib.parse.urlsplit(req.full_url).hostname
        new_host = urllib.parse.urlsplit(newurl).hostname
        if old_host != new_host:
            new_req.remove_header("Authorization")
            new_req.headers.pop("Authorization", None)
            new_req.unredirected_hdrs.pop("Authorization", None)
        return new_req


_OPENER = urllib.request.build_opener(_SameHostAuthRedirectHandler())


def _hf_headers(byte_range=None):
    headers = {"User-Agent": "ComputeTorrent-Petals-SliceLoader/1.0"}
    token = os.getenv("HF_TOKEN") or os.getenv("HUGGING_FACE_HUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if byte_range is not None:
        headers["Range"] = byte_range
    return headers


def _hf_file_url(model_id, revision, filename):
    quoted_repo = urllib.parse.quote(model_id, safe="/")
    quoted_rev = urllib.parse.quote(revision or "main", safe="")
    quoted_file = urllib.parse.quote(filename, safe="/")
    return f"https://huggingface.co/{quoted_repo}/resolve/{quoted_rev}/{quoted_file}"


def _fetch_bytes(url, start=None, end=None, timeout=60, allow_404=False):
    """Fetch a full file or an exact inclusive byte range [start, end]."""
    byte_range = f"bytes={start}-{end}" if start is not None and end is not None else None
    expected_len = (end - start + 1) if byte_range is not None else None
    last_error = None
    for attempt in range(3):
        req = urllib.request.Request(url, headers=_hf_headers(byte_range=byte_range))
        try:
            with _OPENER.open(req, timeout=timeout) as response:
                status = getattr(response, "status", response.getcode())
                if byte_range is not None and status != 206:
                    raise RuntimeError(f"Server did not honor HTTP Range (status {status})")
                data = response.read(expected_len + 1 if expected_len is not None else 16 * 1024 * 1024)
                if expected_len is not None and len(data) != expected_len:
                    raise RuntimeError(f"Short Range read: expected {expected_len} bytes, got {len(data)}")
                return data
        except urllib.error.HTTPError as exc:
            if allow_404 and exc.code == 404:
                return None
            last_error = exc
            if exc.code in {401, 403, 404, 416}:
                raise
        except Exception as exc:
            last_error = exc
        if attempt < 2:
            time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(f"Failed to fetch {url}: {last_error}")


def _read_safetensors_header(shard_url, timeout=60):
    """Return (data_start_offset, header_dict) using two tiny HTTP Range reads."""
    raw_len = _fetch_bytes(shard_url, 0, 7, timeout=timeout)
    header_len = struct.unpack("<Q", raw_len)[0]
    if header_len <= 0 or header_len > _MAX_HEADER_BYTES:
        raise RuntimeError(f"Invalid safetensors header length: {header_len}")
    raw_header = _fetch_bytes(shard_url, 8, 8 + header_len - 1, timeout=timeout)
    header = json.loads(raw_header.decode("utf-8"))
    if not isinstance(header, dict):
        raise RuntimeError("Invalid safetensors header JSON")
    return 8 + header_len, header


def _write_progress(progress_path, payload):
    if not progress_path:
        return
    path = Path(progress_path)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _stream_range_into_file(url, start_incl, end_incl, out_fp, on_bytes, timeout=180):
    """Stream exact inclusive HTTP byte range [start_incl, end_incl] into out_fp."""
    expected_len = end_incl - start_incl + 1
    if expected_len <= 0:
        return
    last_error = None
    start_pos = out_fp.tell()
    for attempt in range(3):
        out_fp.seek(start_pos)
        out_fp.truncate(start_pos)
        received = 0
        req = urllib.request.Request(url, headers=_hf_headers(byte_range=f"bytes={start_incl}-{end_incl}"))
        try:
            with _OPENER.open(req, timeout=timeout) as response:
                status = getattr(response, "status", response.getcode())
                if status != 206:
                    raise RuntimeError(f"Server did not honor HTTP Range (status {status})")
                while received < expected_len:
                    to_read = min(_STREAM_CHUNK_BYTES, expected_len - received)
                    chunk = response.read(to_read)
                    if not chunk:
                        break
                    out_fp.write(chunk)
                    received += len(chunk)
                    on_bytes(len(chunk))
                if received != expected_len:
                    raise RuntimeError(f"Incomplete Range stream: expected {expected_len}, got {received}")
                return
        except Exception as exc:
            last_error = exc
            if received:
                on_bytes(-received)
            if isinstance(exc, urllib.error.HTTPError) and exc.code in {401, 403, 404, 416}:
                raise
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Range download failed for bytes {start_incl}-{end_incl}: {last_error}")


def _build_local_layer_header(tensor_specs):
    """Build an 8-byte-aligned safetensors header dict and bytes for one layer."""
    header = {"__metadata__": {"format": "pt"}}
    offset = 0
    ordered_writes = []
    for name, shard_name, data_start, dtype, shape, orig_b0, orig_b1 in tensor_specs:
        nbytes = orig_b1 - orig_b0
        header[name] = {
            "dtype": dtype,
            "shape": shape,
            "data_offsets": [offset, offset + nbytes],
        }
        if nbytes > 0:
            ordered_writes.append((shard_name, data_start + orig_b0, data_start + orig_b1 - 1))
        offset += nbytes
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    pad = (8 - (len(header_bytes) % 8)) % 8
    if pad:
        header_bytes += b" " * pad
    # Merge adjacent exact byte ranges from the same shard into one HTTP request.
    coalesced = []
    for shard_name, r0, r1 in ordered_writes:
        if coalesced and coalesced[-1][0] == shard_name and coalesced[-1][2] + 1 == r0:
            coalesced[-1] = (shard_name, coalesced[-1][1], r1)
        else:
            coalesced.append((shard_name, r0, r1))
    return header_bytes, offset, coalesced


def _link_or_copy(src, dst):
    dst = Path(dst)
    src = Path(src)
    if dst.exists() or dst.is_symlink():
        if dst.is_symlink() and dst.resolve() == src.resolve():
            return
        try:
            if dst.exists() and os.path.samefile(src, dst):
                return
        except OSError:
            pass
        dst.unlink(missing_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        try:
            dst.symlink_to(src)
        except OSError:
            import shutil
            shutil.copy2(src, dst)


def _cached_safetensors_valid(path, expected_total_bytes):
    if not path.is_file():
        return False
    try:
        size = path.stat().st_size
        if size != expected_total_bytes or size < 8:
            return False
        with path.open("rb") as fp:
            header_len = struct.unpack("<Q", fp.read(8))[0]
        return 0 < header_len <= size - 8
    except OSError:
        return False


def prune_layer_cache(cache_root, keep, limit_bytes, *, max_age_days=30, now=None):
    """Delete the models used longest ago until the rest fits. Returns what was deleted.

    `keep` is the model being loaded. Models used within the last hour stay too, as
    another provider on this computer may share the cache and still be reading them.
    """
    now = time.time() if now is None else now
    models = []
    for folder in Path(cache_root).glob("*--*"):
        if folder.is_dir() and folder != keep:
            marker = folder / ".last-used"
            used = (marker if marker.exists() else folder).stat().st_mtime
            files = {(s.st_dev, s.st_ino): s.st_size for s in (f.stat() for f in folder.rglob("*") if f.is_file())}
            models.append((used, sum(files.values()), folder))  # A file linked twice takes its space once.
    total, deleted = sum(size for _, size, _ in models), []
    for used, size, folder in sorted(models, key=lambda m: (m[0], str(m[2]))):
        if now - used < 3600 or (total <= limit_bytes and now - used < max_age_days * 86400):
            continue
        shutil.rmtree(folder, ignore_errors=True)
        total -= size
        deleted.append(folder.name)
    return deleted


def prefetch_safetensors_layers(
    model_id,
    revision,
    start,
    end,
    *,
    job_id="",
    cache_root="/cache/ct-layers",
    progress_path="/state/slice_progress.json",
):
    """Download only assigned Transformer layers [start, end) via HTTP Range.

    Returns (stage_dir, layer_files, total_data_bytes) on success, or None to
    fall back cleanly to upstream Petals downloading.
    """
    if os.getenv("COMPUTETORRENT_RANGE_PREFETCH", "1").strip().lower() in {"0", "false", "no"}:
        return None
    if not model_id or not isinstance(model_id, str) or Path(model_id).is_dir():
        return None
    rev = revision or "main"
    config_raw = _fetch_bytes(_hf_file_url(model_id, rev, "config.json"), allow_404=True)
    if not config_raw:
        return None
    json.loads(config_raw.decode("utf-8"))  # Validate config JSON early.

    index_raw = _fetch_bytes(_hf_file_url(model_id, rev, "model.safetensors.index.json"), allow_404=True)
    weight_map = None
    if index_raw:
        index_data = json.loads(index_raw.decode("utf-8"))
        if isinstance(index_data, dict) and isinstance(index_data.get("weight_map"), dict):
            weight_map = index_data["weight_map"]
    else:
        # Support single-file large model.safetensors checkpoints as well.
        single_url = _hf_file_url(model_id, rev, "model.safetensors")
        try:
            _, single_header = _read_safetensors_header(single_url)
            weight_map = {k: "model.safetensors" for k in single_header if k != "__metadata__"}
        except Exception:
            return None

    if not weight_map:
        return None

    target_layers = list(range(int(start), int(end)))
    tensors_by_layer = {layer_idx: [] for layer_idx in target_layers}
    needed_shards = set()
    for tensor_name, shard_name in weight_map.items():
        layer_idx = _extract_layer_index(tensor_name)
        if layer_idx in tensors_by_layer and isinstance(shard_name, str) and shard_name.endswith(".safetensors"):
            tensors_by_layer[layer_idx].append((tensor_name, shard_name))
            needed_shards.add(shard_name)

    missing_layers = [idx for idx in target_layers if not tensors_by_layer[idx]]
    if missing_layers:
        _slice_log(f"Missing safetensors mapping for layers {missing_layers[:5]}; falling back to upstream Petals")
        return None

    _slice_log(
        f"Reading {len(needed_shards)} safetensors header(s) for {model_id}@{rev[:12]} "
        f"layers {start}-{end - 1}..."
    )
    shard_headers = {}
    shard_urls = {}
    for shard_name in sorted(needed_shards):
        url = _hf_file_url(model_id, rev, shard_name)
        shard_urls[shard_name] = url
        shard_headers[shard_name] = _read_safetensors_header(url)

    repo_slug = re.sub(r"[^A-Za-z0-9._-]+", "--", model_id)
    rev_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", rev)
    repo_dir = Path(cache_root) / f"{repo_slug}--{rev_slug}"
    blocks_dir = repo_dir / "blocks"
    stage_dir = repo_dir / f"stage-{start}-{end}"
    blocks_dir.mkdir(parents=True, exist_ok=True)
    stage_dir.mkdir(parents=True, exist_ok=True)
    (repo_dir / ".last-used").write_text(str(int(time.time())))
    try:
        limit = float(os.getenv("COMPUTETORRENT_LAYER_CACHE_GB", "50")) * 1024 ** 3
        for name in prune_layer_cache(cache_root, repo_dir, limit):
            _slice_log(f"Deleted cached layers of {name} to free disk space")
    except (OSError, ValueError) as exc:
        _slice_log(f"Could not clean up the layer cache: {exc}")

    layer_plans = []
    total_data_bytes = 0
    total_cached_bytes = 0
    local_weight_map = {}

    for layer_idx in target_layers:
        specs = []
        for tensor_name, shard_name in sorted(tensors_by_layer[layer_idx]):
            data_start, header = shard_headers[shard_name]
            meta = header.get(tensor_name)
            if not isinstance(meta, dict):
                raise RuntimeError(f"Tensor {tensor_name!r} missing from header of {shard_name}")
            offsets = meta.get("data_offsets")
            if (
                not isinstance(offsets, list)
                or len(offsets) != 2
                or not (isinstance(offsets[0], int) and isinstance(offsets[1], int))
                or not (0 <= offsets[0] <= offsets[1])
            ):
                raise RuntimeError(f"Invalid data_offsets for tensor {tensor_name!r}")
            specs.append((tensor_name, shard_name, data_start, meta["dtype"], meta["shape"], offsets[0], offsets[1]))

        header_bytes, layer_data_bytes, coalesced = _build_local_layer_header(specs)
        filename = f"layer-{layer_idx:05d}.safetensors"
        final_path = blocks_dir / filename
        expected_file_bytes = 8 + len(header_bytes) + layer_data_bytes
        is_cached = _cached_safetensors_valid(final_path, expected_file_bytes)
        if is_cached:
            total_cached_bytes += layer_data_bytes
        total_data_bytes += layer_data_bytes
        for tensor_name, *_ in specs:
            local_weight_map[tensor_name] = filename
        layer_plans.append((layer_idx, filename, final_path, header_bytes, layer_data_bytes, coalesced, is_cached))

    layer_files = [entry[1] for entry in layer_plans]
    downloaded_bytes = total_cached_bytes
    layers_completed = sum(1 for entry in layer_plans if entry[6])
    started_at = time.monotonic()
    last_report = 0.0
    last_bytes = downloaded_bytes
    last_ts = started_at
    speed_bps = 0

    def report_progress(force=False):
        nonlocal last_report, last_bytes, last_ts, speed_bps
        now = time.monotonic()
        if not force and now - last_report < 0.5:
            return
        dt = now - last_ts
        if dt >= 0.4:
            speed_bps = max(0, int((downloaded_bytes - last_bytes) / dt))
            last_bytes = downloaded_bytes
            last_ts = now
        last_report = now
        _write_progress(
            progress_path,
            {
                "job_id": job_id,
                "phase": "loading",
                "mode": "safetensors-range",
                "downloaded_bytes": downloaded_bytes,
                "total_bytes": total_data_bytes,
                "cached_bytes": total_cached_bytes,
                "speed_bps": speed_bps,
                "layer_files": layer_files,
                "layers_completed": layers_completed,
                "layers_total": len(layer_plans),
                "updated_at": int(time.time()),
            },
        )

    def add_bytes(delta):
        nonlocal downloaded_bytes
        downloaded_bytes = max(0, downloaded_bytes + delta)
        report_progress(force=False)

    _slice_log(
        f"Exact assigned size for layers {start}-{end - 1}: "
        f"{total_data_bytes / (1024**3):.2f} GiB across {len(layer_plans)} layer file(s) "
        f"({total_cached_bytes / (1024**3):.2f} GiB cached)"
    )
    report_progress(force=True)

    for layer_idx, filename, final_path, header_bytes, layer_data_bytes, coalesced, is_cached in layer_plans:
        if is_cached:
            continue
        tmp_path = blocks_dir / f".{filename}.{os.getpid()}.tmp"
        try:
            with tmp_path.open("wb") as out_fp:
                out_fp.write(struct.pack("<Q", len(header_bytes)))
                out_fp.write(header_bytes)
                for shard_name, r0, r1 in coalesced:
                    _stream_range_into_file(shard_urls[shard_name], r0, r1, out_fp, add_bytes)
            expected_file_bytes = 8 + len(header_bytes) + layer_data_bytes
            actual_size = tmp_path.stat().st_size
            if actual_size != expected_file_bytes:
                raise RuntimeError(f"{filename} size mismatch: expected {expected_file_bytes}, wrote {actual_size}")
            os.replace(tmp_path, final_path)
            layers_completed += 1
            _slice_log(
                f"Fetched layer {layer_idx} ({layer_data_bytes / (1024**2):.1f} MiB) "
                f"[{layers_completed}/{len(layer_plans)}]"
            )
            report_progress(force=True)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    (stage_dir / "config.json").write_bytes(config_raw)
    (stage_dir / "model.safetensors.index.json").write_text(
        json.dumps(
            {
                "metadata": {"total_size": total_data_bytes, "source_model_id": model_id, "source_revision": rev},
                "weight_map": local_weight_map,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    for _, filename, final_path, *_ in layer_plans:
        _link_or_copy(final_path, stage_dir / filename)

    report_progress(force=True)
    return stage_dir, layer_files, total_data_bytes


def install_local_slice_hooks(stage_dir, layer_files):
    """Ensure Petals reads our local stage_dir files without calling HF Hub."""
    stage_dir = Path(stage_dir)
    stage_dir_str = str(stage_dir)
    allowed = {"config.json", "model.safetensors.index.json", *layer_files}

    def _matches_stage(repo_or_model):
        if not isinstance(repo_or_model, (str, os.PathLike)):
            return False
        return os.path.normpath(str(repo_or_model)) == os.path.normpath(stage_dir_str)

    try:
        import huggingface_hub
    except ImportError:
        huggingface_hub = None

    try:
        from petals.server import from_pretrained as petals_fp
    except ImportError:
        petals_fp = None

    def _wrap_hf_download(orig):
        def _local_or_remote(repo_id, filename, *args, **kwargs):
            if _matches_stage(repo_id):
                local_path = stage_dir / filename
                if local_path.is_file():
                    return str(local_path)
            return orig(repo_id, filename, *args, **kwargs)
        return _local_or_remote

    def _wrap_list_repo_files(orig):
        def _local_or_remote(repo_id, *args, **kwargs):
            if _matches_stage(repo_id):
                return sorted(allowed)
            return orig(repo_id, *args, **kwargs)
        return _local_or_remote

    def _wrap_file_exists(orig):
        def _local_or_remote(repo_id, filename, *args, **kwargs):
            if _matches_stage(repo_id):
                return (stage_dir / filename).is_file()
            return orig(repo_id, filename, *args, **kwargs)
        return _local_or_remote

    if huggingface_hub is not None:
        if hasattr(huggingface_hub, "hf_hub_download"):
            huggingface_hub.hf_hub_download = _wrap_hf_download(huggingface_hub.hf_hub_download)
        if hasattr(huggingface_hub, "list_repo_files"):
            huggingface_hub.list_repo_files = _wrap_list_repo_files(huggingface_hub.list_repo_files)
        if hasattr(huggingface_hub, "file_exists"):
            huggingface_hub.file_exists = _wrap_file_exists(huggingface_hub.file_exists)

    if petals_fp is not None:
        if hasattr(petals_fp, "hf_hub_download"):
            petals_fp.hf_hub_download = _wrap_hf_download(petals_fp.hf_hub_download)
        if hasattr(petals_fp, "list_repo_files"):
            petals_fp.list_repo_files = _wrap_list_repo_files(petals_fp.list_repo_files)
        if hasattr(petals_fp, "file_exists"):
            petals_fp.file_exists = _wrap_file_exists(petals_fp.file_exists)
        if hasattr(petals_fp, "get_file_from_repo"):
            orig_get = petals_fp.get_file_from_repo

            def _local_get_file(model_name, filename, *args, **kwargs):
                if _matches_stage(model_name):
                    local_path = stage_dir / filename
                    if local_path.is_file():
                        return str(local_path)
                return orig_get(model_name, filename, *args, **kwargs)

            petals_fp.get_file_from_repo = _local_get_file

        if hasattr(petals_fp, "_load_state_dict_from_repo"):
            orig_load = petals_fp._load_state_dict_from_repo

            def _local_load_state_dict(model_name, block_prefix, *args, **kwargs):
                if _matches_stage(model_name):
                    from safetensors.torch import load_file

                    prefix = str(block_prefix)

                    def _strip_prefix(raw_dict):
                        # Petals load_pretrained_block expects keys relative to block_prefix
                        # (e.g. "self_attn.q_proj.weight", not "model.layers.18.self_attn.q_proj.weight").
                        stripped = {
                            (k[len(prefix):] if k.startswith(prefix) else k): v
                            for k, v in raw_dict.items()
                            if k.startswith(prefix)
                        }
                        if stripped:
                            return stripped
                        # Fallback: strip any leading "<prefix>.<layer_idx>." pattern if config prefix differs
                        layer_re = re.compile(r"^(?:[^.]+\.)*?(?:layers|h|block|blocks)\.\d+\.")
                        return {layer_re.sub("", k, count=1): v for k, v in raw_dict.items()}

                    block_match = re.search(r"(\d+)\.?$", prefix)
                    if block_match:
                        layer_file = stage_dir / f"layer-{int(block_match.group(1)):05d}.safetensors"
                        if layer_file.is_file():
                            return _strip_prefix(load_file(str(layer_file), device="cpu"))
                    index_path = stage_dir / "model.safetensors.index.json"
                    if index_path.is_file():
                        idx = json.loads(index_path.read_text(encoding="utf-8"))
                        wmap = idx.get("weight_map") or {}
                        files = sorted({fname for key, fname in wmap.items() if key.startswith(prefix)})
                        if files:
                            merged = {}
                            for fname in files:
                                part = load_file(str(stage_dir / fname), device="cpu")
                                for k, v in part.items():
                                    if k.startswith(prefix):
                                        merged[k[len(prefix):]] = v
                            if merged:
                                return merged
                return orig_load(model_name, block_prefix, *args, **kwargs)

            petals_fp._load_state_dict_from_repo = _local_load_state_dict


def serve(request):
    import hivemind
    from model_adapter import CUDA_OVERHEAD_MIB, TransferCodec, limit_vram, refuse_pickle_weights, weight_format
    refuse_pickle_weights()
    import torch
    vram_limit = request.get("vram_limit_mib") if request["stage"]["device"] == "cuda" else None
    vram = {}

    def report_vram():
        if vram:
            used = torch.cuda.memory_reserved(0) // 2**20 + CUDA_OVERHEAD_MIB
            _write_progress("/state/vram.json", {**vram, "used_mib": used})

    def apply_vram_limit():
        if vram_limit and not vram:
            limit_vram(vram_limit)
            vram.update(limit_mib=vram_limit, enforced=True)
            _slice_log(f"GPU memory limited to {vram_limit} MiB")
            report_vram()

    try:
        _orig_dht_init = hivemind.DHT.__init__

        def _patched_dht_init(self, *args, **kwargs):
            kwargs["ensure_bootstrap_success"] = False
            result = _orig_dht_init(self, *args, **kwargs)
            # The DHT process has forked by now, and nothing was loaded on the GPU yet.
            apply_vram_limit()
            return result

        hivemind.DHT.__init__ = _patched_dht_init
    except Exception:
        pass

    from hivemind.proto.runtime_pb2 import CompressionType
    from petals.server import server as petals_server_mod
    from petals.server.server import Server
    from petals.utils.convert_block import QuantType

    spec, stage = request["spec"], request["stage"]
    is_wss = request.get("transport") == "wss"
    weights, dtype_name, quant_name = weight_format(spec, stage["device"])
    _slice_log(f"Loading weights as {weights}")
    from petals.server import block_functions
    # Before Server() forks its request handlers, so that they inherit it.
    TransferCodec(request.get("transfer") or "none").install(block_functions)

    # Keep at least one CPU core responsive for p2pd, DHT announcements, and WSS
    # relay heartbeats during heavy float32 CPU forward passes.
    if stage.get("device") == "cpu":
        try:
            avail_cpus = int(os.getenv("OMP_NUM_THREADS") or (os.cpu_count() or 2))
            torch.set_num_threads(max(1, min(4, avail_cpus - 1 if avail_cpus > 1 else 1)))
        except Exception:
            pass

    # Make ModuleAnnouncerThread resilient:
    # 1) Over WSS relay, providers never talk directly to each other's EC2-only
    #    127.0.0.1 relay ports, so skip _ping_next_servers() to avoid hangs.
    # 2) Never let a transient DHT/relay error kill the announcer thread permanently.
    try:
        _announcer_cls = petals_server_mod.ModuleAnnouncerThread
        if is_wss and not getattr(_announcer_cls, "_ct_wss_ping_patched", False):
            def _skip_ping_next_servers(self):
                return {}
            _announcer_cls._ping_next_servers = _skip_ping_next_servers
            _announcer_cls._ct_wss_ping_patched = True

        if not getattr(_announcer_cls, "_ct_resilient_run_patched", False):
            _orig_announcer_run = _announcer_cls.run

            def _resilient_announcer_run(self):
                while True:
                    try:
                        _orig_announcer_run(self)
                        return
                    except Exception as exc:
                        _slice_log(
                            f"DHT announcer recovered from transient error ({type(exc).__name__}: {exc}); retrying in 5s"
                        )
                        if self.server_info.state == petals_server_mod.ServerState.OFFLINE:
                            return
                        self.trigger.wait(5)
                        self.trigger.clear()

            _announcer_cls.run = _resilient_announcer_run
            _announcer_cls._ct_resilient_run_patched = True
    except Exception:
        pass

    model_source = spec["model_id"]
    model_revision = spec["revision"]

    try:
        slice_result = prefetch_safetensors_layers(
            spec["model_id"],
            spec["revision"],
            stage["start"],
            stage["end"],
            job_id=request.get("job_id", ""),
        )
        if slice_result is not None:
            stage_dir, layer_files, total_data_bytes = slice_result
            install_local_slice_hooks(stage_dir, layer_files)
            model_source = str(stage_dir)
            model_revision = None
            _slice_log(
                f"Loading Petals layers {stage['start']}-{stage['end'] - 1} from exact slice dir "
                f"{stage_dir} ({total_data_bytes / (1024**3):.2f} GiB)"
            )
    except Exception as exc:
        _slice_log(f"Range prefetch failed ({exc}); falling back to upstream Petals download")
        _write_progress(
            "/state/slice_progress.json",
            {
                "job_id": request.get("job_id", ""),
                "phase": "loading",
                "mode": "whole_shard",
                "fallback_reason": str(exc)[:300],
                "updated_at": int(time.time()),
            },
        )
        model_source = spec["model_id"]
        model_revision = spec["revision"]

    server = None

    def stop(*_):
        if server is None:
            raise SystemExit(0)
        server.stop.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server = Server(
            initial_peers=request["bootstrap"], dht_prefix=request["prefix"],
            converted_model_name_or_path=model_source, revision=model_revision,
            block_indices=f"{stage['start']}:{stage['end']}", device=stage["device"],
            torch_dtype=dtype_name, quant_type=QuantType[quant_name], compression=CompressionType.NONE,
            host_maddrs=[f"/ip4/0.0.0.0/tcp/{int(request.get('listen_port') or 31330)}"], announce_maddrs=request["advertise_maddrs"],
            # WSS mapped workers are DHT clients; direct LAN servers remain full peers.
            reachable_via_relay=is_wss, use_relay=True, use_auto_relay=True,
            skip_reachability_check=True,
            auto_nat=True, nat_port_map=False, startup_timeout=45,
            inference_max_length=int(request.get("inference_max_length") or 512),
            attn_cache_tokens=int(request.get("attn_cache_tokens") or 1024),
            num_handlers=int(request.get("num_handlers") or 2),
            max_disk_space=8 * 1024**3, throughput="auto", balance_quality=0,
            update_period=20, expiration=300,
            request_timeout=300, step_timeout=300,
        )
        apply_vram_limit()  # Does nothing if it was already applied.
        emit(status="loading", peer_id=str(server.dht.peer_id))

        def monitor():
            previous = None
            while not server.stop.is_set():
                container = server.module_container
                ready = container is not None and container.ready.is_set() and container.is_healthy()
                status = "serving" if ready else "loading"
                if status != previous:
                    emit(status=status, peer_id=str(server.dht.peer_id))
                    previous = status
                report_vram()
                time.sleep(1)

        threading.Thread(target=monitor, daemon=True).start()
        server.run()
    finally:
        if server is not None:
            server.shutdown()


if __name__ == "__main__":
    serve(json.loads(Path("/state/request.json").read_text()))
