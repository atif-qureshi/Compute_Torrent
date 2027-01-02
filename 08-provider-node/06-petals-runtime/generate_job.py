"""Generate tokens using assigned Petals stages."""
import contextlib
import copy
import importlib.util
import json
import math
import os
import queue
import re
import struct
import sys
import threading
import time
import uuid
from pathlib import Path


def atomic(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value))
    temp.replace(path)


def _model_cache_bytes(model_id: str) -> int:
    hub_cache = Path(os.getenv("HF_HUB_CACHE", str(Path(os.getenv("HF_HOME", "/cache/huggingface")) / "hub")))
    blobs_dir = hub_cache / ("models--" + model_id.replace("/", "--")) / "blobs"
    if not blobs_dir.is_dir():
        return 0
    total = 0
    try:
        for item in blobs_dir.iterdir():
            if item.is_file():
                try:
                    total += item.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _safe_perplexity(log_probs):
    if not log_probs:
        return None
    avg_nll = max(0.0, min(-sum(log_probs) / len(log_probs), 20.0))
    return round(math.exp(avg_nll), 3)


_QUESTION_PREFIXES = (
    "what ", "what's ", "who ", "who's ", "where ", "where's ",
    "when ", "why ", "how ", "which ", "is ", "are ", "was ",
    "were ", "can ", "could ", "do ", "does ", "did ",
    "name ", "define ", "explain ", "tell me ", "list ",
)
_INTERROGATIVE_PREFIXES = _QUESTION_PREFIXES[:19]
_STOP_MARKERS = ("\nQ:", "\nQuestion:", "\nUser:", "\n\nQ:", "<|user|>", "<|im_end|>")


def _format_prompt(model_id: str, tokenizer, raw_prompt: str):
    """Format user prompt cleanly for instruct/chat or base completion models."""
    text = (raw_prompt or "").strip()
    if not text:
        return raw_prompt or "", "raw"

    if getattr(tokenizer, "chat_template", None) and hasattr(tokenizer, "apply_chat_template"):
        try:
            rendered = tokenizer.apply_chat_template(
                [{"role": "user", "content": text}],
                tokenize=False,
                add_generation_prompt=True,
            )
            return rendered, "chat"
        except Exception:
            pass

    lower = text.lower()
    if any(marker in text for marker in ("\nA:", "\nAnswer:", "Answer:", "<|assistant|>")):
        return text, "raw"

    is_question = text.endswith("?") or lower.startswith(_QUESTION_PREFIXES)
    normalized = text
    if text[-1:] not in "?.!:" and lower.startswith(_INTERROGATIVE_PREFIXES):
        normalized = f"{text}?"

    mid = (model_id or "").lower()
    is_instruct = any(tag in mid for tag in ("bloomz", "instruct", "-chat", "alpaca", "vicuna"))
    if is_question and not is_instruct:
        return f"Q: {normalized}\nA:", "qa"
    return normalized, "raw"


def _block_repeated_ngrams(sequence, scores, ngram_size: int = 3):
    """Mask next tokens that would repeat any n-gram already present in `sequence`."""
    if ngram_size < 2 or len(sequence) < ngram_size - 1:
        return scores
    prefix = tuple(sequence[-(ngram_size - 1):])
    banned = set()
    for idx in range(len(sequence) - ngram_size + 1):
        if tuple(sequence[idx : idx + ngram_size - 1]) == prefix:
            banned.add(sequence[idx + ngram_size - 1])
    if not banned:
        return scores
    adjusted = scores.clone()
    for tok in banned:
        adjusted[tok] = float("-inf")
    return adjusted


def _clean_output_text(text: str, mode: str):
    """Trim chat/QA whitespace and cut cleanly before synthetic next-turn markers."""
    stopped = False
    cut_at = None
    for marker in _STOP_MARKERS:
        idx = text.find(marker)
        if idx != -1 and (cut_at is None or idx < cut_at):
            cut_at = idx
            stopped = True
    if cut_at is not None:
        text = text[:cut_at]
    if mode in ("qa", "chat"):
        text = text.lstrip()
    return text, stopped


def _extract_span_records(raw_spans, planned_start: int, planned_end: int):
    """Normalize Petals RemoteSpanInfo/dict entries into global [start, end) records."""
    records = []
    for sp in raw_spans or ():
        if isinstance(sp, dict):
            peer_id = sp.get("peer_id")
            raw_s = sp.get("start")
            raw_e = sp.get("end")
            server_info = sp.get("server_info")
        else:
            peer_id = getattr(sp, "peer_id", None)
            raw_s = getattr(sp, "start", None)
            raw_e = getattr(sp, "end", None)
            server_info = getattr(sp, "server_info", None)
        if peer_id is None or raw_s is None or raw_e is None:
            continue
        raw_s_i, raw_e_i = int(raw_s), int(raw_e)
        if planned_start > 0 and raw_s_i >= planned_start and raw_e_i <= planned_end:
            g_start, g_end = raw_s_i, raw_e_i
        else:
            g_start, g_end = planned_start + raw_s_i, planned_start + raw_e_i
        rec = {
            "peer_id": str(peer_id),
            "start": g_start,
            "end": g_end,
        }
        throughput = getattr(server_info, "throughput", None) if server_info is not None else None
        if isinstance(throughput, (int, float)) and math.isfinite(throughput) and throughput > 0:
            rec["dht_throughput"] = round(float(throughput), 4)
        records.append(rec)
    return records


def build_route_proof(plan, stage_sequences):
    """Compare coordinator planned layer ranges against actual Petals DHT spans."""
    stages_out = []
    mismatched = []
    for idx, stage_plan in enumerate(plan or ()):
        planned_start = int(stage_plan["start"])
        planned_end = int(stage_plan["end"])
        planned_peer = stage_plan.get("peer_id")
        raw_spans = stage_sequences[idx] if idx < len(stage_sequences) else []
        actual_spans = _extract_span_records(raw_spans, planned_start, planned_end)
        ordered = sorted(actual_spans, key=lambda r: (r["start"], r["end"]))
        cursor = planned_start
        contiguous = bool(ordered)
        for span in ordered:
            if span["start"] != cursor or span["end"] <= span["start"]:
                contiguous = False
                break
            cursor = span["end"]
        contiguous = contiguous and (cursor == planned_end)
        peer_matched = bool(ordered) and (
            all(span["peer_id"] == str(planned_peer) for span in ordered)
            if planned_peer
            else True
        )
        matched = contiguous and peer_matched
        actual_peer_ids = []
        for span in ordered:
            if span["peer_id"] not in actual_peer_ids:
                actual_peer_ids.append(span["peer_id"])
        entry = {
            "stage_index": idx,
            "node_id": stage_plan.get("node_id"),
            "planned_peer_id": str(planned_peer) if planned_peer else None,
            "planned_start": planned_start,
            "planned_end": planned_end,
            "planned_transport": stage_plan.get("transport"),
            "actual_peer_ids": actual_peer_ids,
            "actual_spans": ordered,
            "peer_matched": peer_matched,
            "range_matched": contiguous,
            "matches_plan": matched,
        }
        stages_out.append(entry)
        if not matched:
            mismatched.append({
                "stage_index": idx,
                "node_id": stage_plan.get("node_id"),
                "planned_peer_id": entry["planned_peer_id"],
                "actual_peer_ids": actual_peer_ids,
                "planned_range": [planned_start, planned_end],
                "actual_spans": [[s["start"], s["end"]] for s in ordered],
                "peer_matched": peer_matched,
                "range_matched": contiguous,
            })
    return {
        "source": "petals-dht-sequence-manager-v1",
        "verified_at": time.time(),
        "planned_stage_count": len(plan or ()),
        "actual_stage_count": len(stages_out),
        "all_stages_matched": bool(stages_out) and not mismatched,
        "mismatched_stages": mismatched,
        "stages": stages_out,
    }


def prepare_resume_state(prompt_ids, max_new_tokens, resume_from_token_ids=None):
    """Build (prefill_ids, prior_output_ids, remaining_tokens) for checkpointed KV recovery."""
    base_prompt = [int(t) for t in (prompt_ids or ())]
    limit = max(0, int(max_new_tokens or 0))
    resumed = [
        int(t)
        for t in (resume_from_token_ids or ())
        if isinstance(t, int) and not isinstance(t, bool) and t >= 0
    ]
    if limit > 0 and len(resumed) > limit:
        resumed = resumed[:limit]
    remaining = max(0, limit - len(resumed))
    return base_prompt + resumed, resumed, remaining


def _emit(progress, status, extra=None):
    if extra is None:
        progress(status)
        return
    try:
        progress(status, extra)
    except TypeError:
        progress(status)


def execute(job, progress, replacements=None):
    from model_adapter import refuse_pickle_weights
    refuse_pickle_weights()
    managers = []
    try:
        return _execute(job, progress, managers, replacements)
    finally:
        unique = {id(manager): manager for manager in managers}.values()
        dhts = {}
        for manager in unique:
            dhts[id(manager.dht)] = manager.dht
            try:
                manager.shutdown()
            except Exception:
                pass
        for dht in dhts.values():
            try:
                dht.shutdown()
            except Exception:
                pass


def prefetch_client_non_layer_weights(
    model_id: str,
    revision: str,
    *,
    cache_root: str = "/cache/ct-client",
    on_progress=None,
):
    """Download ONLY non-layer tensors (embeddings, norms, lm_head) via HTTP Range.

    Avoids pulling multi-gigabyte Transformer layer shards onto the coordinator/gateway
    just to instantiate AutoDistributedModelForCausalLM. Returns (client_dir, total_bytes)
    on success, or None to fall back cleanly to upstream HF/Petals downloading.
    """
    if os.getenv("COMPUTETORRENT_CLIENT_RANGE_PREFETCH", "1").strip().lower() in {"0", "false", "no"}:
        return None
    if not model_id or not isinstance(model_id, str) or Path(model_id).is_dir():
        return None

    from layer_server import (
        _build_local_layer_header,
        _cached_safetensors_valid,
        _extract_layer_index,
        _fetch_bytes,
        _hf_file_url,
        _read_safetensors_header,
        _stream_range_into_file,
    )

    rev = revision or "main"
    config_raw = _fetch_bytes(_hf_file_url(model_id, rev, "config.json"), allow_404=True)
    if not config_raw:
        return None
    json.loads(config_raw.decode("utf-8"))

    index_raw = _fetch_bytes(_hf_file_url(model_id, rev, "model.safetensors.index.json"), allow_404=True)
    weight_map = None
    if index_raw:
        index_data = json.loads(index_raw.decode("utf-8"))
        if isinstance(index_data, dict) and isinstance(index_data.get("weight_map"), dict):
            weight_map = index_data["weight_map"]
    else:
        single_url = _hf_file_url(model_id, rev, "model.safetensors")
        try:
            _, single_header = _read_safetensors_header(single_url)
            weight_map = {k: "model.safetensors" for k in single_header if k != "__metadata__"}
        except Exception:
            return None

    if not weight_map:
        return None

    non_layer_tensors = []
    needed_shards = set()
    for tensor_name, shard_name in sorted(weight_map.items()):
        if _extract_layer_index(tensor_name) is None and isinstance(shard_name, str) and shard_name.endswith(".safetensors"):
            non_layer_tensors.append((tensor_name, shard_name))
            needed_shards.add(shard_name)

    if not non_layer_tensors:
        return None

    shard_urls = {}
    shard_headers = {}
    for shard_name in sorted(needed_shards):
        url = _hf_file_url(model_id, rev, shard_name)
        shard_urls[shard_name] = url
        shard_headers[shard_name] = _read_safetensors_header(url)

    specs = []
    for tensor_name, shard_name in non_layer_tensors:
        data_start, header = shard_headers[shard_name]
        meta = header.get(tensor_name)
        if not isinstance(meta, dict):
            raise RuntimeError(f"Non-layer tensor {tensor_name!r} missing from {shard_name}")
        offsets = meta.get("data_offsets")
        if (
            not isinstance(offsets, list)
            or len(offsets) != 2
            or not (isinstance(offsets[0], int) and isinstance(offsets[1], int))
            or not (0 <= offsets[0] <= offsets[1])
        ):
            raise RuntimeError(f"Invalid data_offsets for non-layer tensor {tensor_name!r}")
        specs.append((tensor_name, shard_name, data_start, meta["dtype"], meta["shape"], offsets[0], offsets[1]))

    header_bytes, total_data_bytes, coalesced = _build_local_layer_header(specs)
    expected_file_bytes = 8 + len(header_bytes) + total_data_bytes

    repo_slug = re.sub(r"[^A-Za-z0-9._-]+", "--", model_id)
    rev_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", rev)
    client_dir = Path(cache_root) / f"{repo_slug}--{rev_slug}"
    client_dir.mkdir(parents=True, exist_ok=True)
    final_path = client_dir / "model.safetensors"

    if not _cached_safetensors_valid(final_path, expected_file_bytes):
        downloaded = 0
        last_ts = time.perf_counter()
        last_b = 0

        def _on_bytes(delta):
            nonlocal downloaded, last_ts, last_b
            downloaded = max(0, downloaded + delta)
            if callable(on_progress):
                now = time.perf_counter()
                dt = now - last_ts
                if dt >= 0.4 or downloaded >= total_data_bytes:
                    spd = max(0, int((downloaded - last_b) / max(dt, 0.001)))
                    last_ts, last_b = now, downloaded
                    on_progress(downloaded, total_data_bytes, spd)

        if callable(on_progress):
            on_progress(0, total_data_bytes, 0)
        tmp_path = client_dir / f".model.safetensors.{os.getpid()}.tmp"
        try:
            with tmp_path.open("wb") as out_fp:
                out_fp.write(struct.pack("<Q", len(header_bytes)))
                out_fp.write(header_bytes)
                for shard_name, r0, r1 in coalesced:
                    _stream_range_into_file(shard_urls[shard_name], r0, r1, out_fp, _on_bytes)
            if tmp_path.stat().st_size != expected_file_bytes:
                raise RuntimeError(f"Client non-layer safetensors size mismatch: {tmp_path.stat().st_size} != {expected_file_bytes}")
            os.replace(tmp_path, final_path)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    elif callable(on_progress):
        on_progress(total_data_bytes, total_data_bytes, 0)

    (client_dir / "config.json").write_bytes(config_raw)
    gen_cfg = _fetch_bytes(_hf_file_url(model_id, rev, "generation_config.json"), allow_404=True)
    if gen_cfg:
        (client_dir / "generation_config.json").write_bytes(gen_cfg)
    print(
        f"[ct-client-slice] Ready non-layer weights for {model_id}@{rev[:12]}: "
        f"{total_data_bytes / (1024**2):.1f} MiB ({len(specs)} tensors) at {client_dir}",
        flush=True,
    )
    return client_dir, total_data_bytes


def _pick_client_dtype(client_source: str, client_total_bytes: int, torch_mod):
    """Select client module dtype to prevent OOM on low-RAM coordinators.

    Large embedding tables (e.g. BLOOM-7B1: 1,960 MiB in fp16 -> 3,920 MiB in fp32)
    double peak RAM when cast to float32. Keeping >= 256 MiB non-layer weights in
    their native half precision cuts coordinator RSS by 2-3x while keeping layer
    RPCs and logits in float32.
    """
    override = os.getenv("COMPUTETORRENT_CLIENT_DTYPE", "").strip().lower()
    if override == "float32":
        return torch_mod.float32
    if override == "float16":
        return torch_mod.float16
    if override == "bfloat16":
        return torch_mod.bfloat16

    threshold = int(os.getenv("COMPUTETORRENT_CLIENT_HALF_THRESHOLD_BYTES", str(256 * 1024 * 1024)))
    if int(client_total_bytes or 0) < threshold:
        return torch_mod.float32

    src_path = Path(client_source)
    if src_path.is_dir():
        st_path = src_path / "model.safetensors"
        if st_path.is_file():
            try:
                with st_path.open("rb") as fp:
                    hdr_len = struct.unpack("<Q", fp.read(8))[0]
                    if 0 < hdr_len < 64 * 1024 * 1024:
                        hdr = json.loads(fp.read(hdr_len).decode("utf-8"))
                        dtypes = {
                            meta.get("dtype")
                            for k, meta in hdr.items()
                            if k != "__metadata__" and isinstance(meta, dict)
                        }
                        if "BF16" in dtypes:
                            return torch_mod.bfloat16
                        if "F16" in dtypes:
                            return torch_mod.float16
            except Exception:
                pass
        cfg_path = src_path / "config.json"
        if cfg_path.is_file():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                td = str(cfg.get("torch_dtype") or "").lower()
                if td == "bfloat16":
                    return torch_mod.bfloat16
                if td == "float16":
                    return torch_mod.float16
            except Exception:
                pass
    return torch_mod.float16


def _promote_small_norms_to_float32(model, torch_mod):
    """Cast tiny 1D LayerNorm/RMSNorm modules to float32 so CPU norms never fail on Half."""
    containers = [
        model,
        getattr(model, "transformer", None),
        getattr(model, "model", None),
    ]
    for container in containers:
        if container is None:
            continue
        for attr in ("word_embeddings_layernorm", "ln_f", "norm"):
            mod = getattr(container, attr, None)
            if mod is not None and hasattr(mod, "to"):
                try:
                    mod.to(dtype=torch_mod.float32)
                except Exception:
                    pass


def _compute_lm_head_logits(lm_head, normed, torch_mod, chunk_rows: int = 8192):
    """Compute final logits in float32 without materializing a full float32 copy of a half-precision lm_head."""
    weight = getattr(lm_head, "weight", None)
    if weight is None or getattr(weight, "dtype", None) == torch_mod.float32:
        return lm_head(normed)
    bias = getattr(lm_head, "bias", None)
    x = normed.float()
    vocab_size = int(weight.shape[0])
    step = max(1024, int(chunk_rows))
    parts = []
    for start in range(0, vocab_size, step):
        end = min(vocab_size, start + step)
        w_chunk = weight[start:end].float()
        b_chunk = bias[start:end].float() if bias is not None else None
        parts.append(torch_mod.nn.functional.linear(x, w_chunk, b_chunk))
    return torch_mod.cat(parts, dim=-1)


def pin_stage_to_peer(sequence_manager, peer_id):
    """Keep this stage on the provider the coordinator chose.

    In a shared pool several providers advertise the same layers, and Petals
    would pick among them by its own rule, ignoring Sun's route and its cache
    reservation. The config object is shared by all stages, hence the copy.
    """
    if not peer_id:
        return
    sequence_manager.config = copy.copy(sequence_manager.config)
    sequence_manager.config.allowed_servers = [str(peer_id)]
    # Petals' own retry cannot continue a session after its first step (the new
    # server starts at position 0, which it then rejects); StageRunner can.
    sequence_manager.config.max_retries = 1
    sequence_manager.allowed_servers = sequence_manager._peer_ids_to_set([str(peer_id)])


def allow_direct_transfer(session_module):
    """Let a step name the providers that should get its output directly.

    Petals servers can push an output to the next server, but this Petals
    version stopped asking them to: it always sends a position, and the code
    that names the next servers is the `else` of that.
    """
    from hivemind import MSGPackSerializer
    session_class = session_module._ServerInferenceSession
    if hasattr(session_class, "ct_metadata"):
        return
    original = session_class._step

    async def _step(self, request):
        if self.ct_metadata:
            request.metadata = MSGPackSerializer.dumps({**MSGPackSerializer.loads(request.metadata), **self.ct_metadata})
        return await original(self, request)
    session_class.ct_metadata, session_class._step = None, _step


class StageReplaced(Exception):
    """The coordinator named another provider while this one was being called."""


class StageRunner:
    """Runs the stages of one request and repairs only the one that breaks.

    Every stage keeps the inputs it was sent. When its provider fails, those
    inputs are replayed on a new session for that stage alone; the attention
    caches of all other providers stay as they are (Petals, section 3.2).

    The replacement may be several providers that share the lost layers
    (Petals, algorithm 3). The first gets the replayed inputs, and each next
    one gets the full replay output of the one before it.
    """

    def __init__(self, remote, plan, managers, *, replacements=None, report=None, wait_seconds=900,
                 direct=False):
        self.remote, self.plan, self.managers = remote, plan, managers
        self.replacements, self.report = replacements or dict, report or (lambda peer, error: None)
        self.wait_seconds, self.max_length = wait_seconds, None
        self.stages = [None] * len(plan)
        self.sessions = [None] * len(plan)
        self.history = [[] for _ in plan]
        # For a stage that came from splitting a lost one and has not run yet:
        # the lost stage. Its history is the full output of the stage before it.
        self.inherited = [None] * len(plan)
        self.events, self._used, self._abandoned = [], set(), []
        self.direct, self.pushed, self._run, self._step = direct, set(), uuid.uuid4().hex, -1
        for index in range(len(plan)):
            self._bind(index)

    def _bind(self, index):
        assigned = self.plan[index]
        self.stages[index] = stage = self.remote[assigned["start"]:assigned["end"]]
        pin_stage_to_peer(stage.sequence_manager, assigned.get("peer_id"))
        self.managers.append(stage.sequence_manager)

    def adopt(self, index):
        """Switch to the provider the coordinator chose instead, if it did."""
        changed = False
        while True:
            peer = self.plan[index].get("peer_id")
            new = self.replacements().get(str(peer)) if peer else None
            if not new or peer in self._used:
                return changed
            self._used.add(peer)
            old = self.plan[index]
            chain = self._chain(old, new)
            if chain is None:
                print(f"[recovery] ignored a replacement that does not cover stage {index}: {new}", flush=True)
                return changed
            self._abandon(index)
            extra = len(chain) - 1
            self.plan[index:index + 1] = chain
            self.stages[index:index + 1] = [None] * len(chain)
            self.sessions[index:index + 1] = [None] * len(chain)
            self.history[index:index + 1] = [self.history[index]] + [[] for _ in range(extra)]
            self.inherited[index:index + 1] = [self.inherited[index]] + [
                old if self.history[index] else None] * extra
            self.pushed = {i if i <= index else i + extra for i in self.pushed}
            for position in range(index, index + len(chain)):
                self._bind(position)
                self.stages[position].sequence_manager.update(wait=False)
            print(f"[recovery] stage {index} moves to "
                  + ", ".join(f"{s.get('node_id')} ({s['start']}-{s['end'] - 1})" for s in chain), flush=True)
            changed = True

    @staticmethod
    def _chain(old, new):
        """The stages that take over `old`, or None if they leave a gap."""
        if not isinstance(new, list):
            return [{**old, **new, "start": old["start"], "end": old["end"]}]
        boundary = old["start"]
        for part in new:
            if part.get("start") != boundary or part.get("end", 0) <= boundary:
                return None
            boundary = part["end"]
        return [{**old, **part} for part in new] if boundary == old["end"] else None

    def _abandon(self, index):
        session, self.sessions[index] = self.sessions[index], None
        if session is None:
            return
        self._abandoned.append(session)  # Its destructor would block on a dead peer.
        from hivemind.moe.client.remote_expert_worker import RemoteExpertWorker
        from hivemind.proto import runtime_pb2
        for server in getattr(session, "_server_sessions", []):
            inbox, server._outputs_stream, server.closed = server._inputs_queue, None, True
            if inbox is not None:  # Lets a provider that is still alive free its cache.
                RemoteExpertWorker.run_coroutine(inbox.put(runtime_pb2.ExpertRequest()))

    def _next_servers(self, index):
        """Whom this stage's provider should send its output to, besides us.

        Only between providers that listen on an address of their own. Behind
        the relay the bytes would cross the coordinator's computer anyway.
        """
        chain = []
        for a, b in zip(self.plan[index:], self.plan[index + 1:]):
            session = self.sessions[index + len(chain) + 1]
            servers = getattr(session, "_server_sessions", None)
            if (a.get("transport"), b.get("transport")) != ("direct", "direct") or not servers or not servers[0].stepped:
                break
            # The span counts from the start of its own stage; the provider needs layers.
            chain.append((servers[0].span.peer_id.to_base58(), servers[0].session_id, b["start"], b["end"]))
        return chain

    def _call(self, index, count, reconnect=False):
        """One call that a replacement can interrupt: a silent peer may hang for minutes."""
        stage, session = self.stages[index], self.sessions[index]
        if session is None:
            from petals.client.inference_session import InferenceSession
            session = self.sessions[index] = InferenceSession(stage.sequence_manager, self.max_length)
        rebuild = not session.position
        inputs = self.history[index][-1]
        if rebuild and len(self.history[index]) > 1:
            import torch
            inputs = torch.cat(self.history[index], dim=1)
        if self.direct and not rebuild:
            # Every fourth token takes the ordinary way: Sun's model needs each
            # provider's own round trip, which overlapping transfers hide.
            chain = self._next_servers(index) if self._step % 4 else []
            for server in session._server_sessions:
                # The same step ID everywhere makes a provider that got the push
                # ignore our own copy of that input, whichever comes first.
                server.ct_metadata = dict(step_id=f"{self._run}-{self._step}", **({"next_servers": chain} if chain else {}))
            self.pushed.update(range(index + 1, index + 1 + len(chain)))
        answers = queue.Queue()

        def work():
            import torch
            try:
                if reconnect:
                    self._look_up_again(stage.sequence_manager)
                with torch.inference_mode():
                    answers.put((session.step(inputs), None))
            except BaseException as exc:
                answers.put((None, exc))
        threading.Thread(target=work, daemon=True).start()
        while True:
            try:
                output, error = answers.get(timeout=.25)
            except queue.Empty:
                if self.adopt(index):
                    raise StageReplaced("the coordinator replaced this provider during the call")
                continue
            if error is not None:
                raise error
            if index + 1 < len(self.plan) and self.inherited[index + 1] is not None:
                self.history[index + 1] = [output]  # Everything so far, not only the new tokens.
            return output[:, -count:]

    @staticmethod
    def _look_up_again(manager):
        for peer in manager.allowed_servers or ():
            manager.on_request_success(peer)  # Lifts the short ban after a failure.
        with manager._thread_start_lock:
            if not manager.is_alive():
                manager._thread.start()
        manager.update(wait=True)

    def step(self, index, hidden):
        """Returns (output, whether this call had to recover)."""
        if index == 0:
            self._step += 1
            self.pushed = set()
        lost = self.inherited[index]
        if lost is None:
            self.history[index].append(hidden)
        moved_from, started = lost or self.plan[index], time.perf_counter()
        moved = self.adopt(index) or lost is not None
        self.inherited[index] = None
        try:
            output = self._call(index, hidden.shape[1], reconnect=moved)
            if moved and (lost is not None or len(self.history[index]) > 1):
                self._record(index, moved_from, started, 0, "replaced between tokens")
            return output, moved
        except (ValueError, TypeError, AttributeError):
            raise  # Our own mistake; another provider would not help.
        except Exception as exc:
            return self._recover(index, hidden.shape[1], moved_from, exc), True

    def _record(self, index, old, started, waited, error):
        new = self.plan[index]
        self.events.append({
            "stage_index": index, "start": new["start"], "end": new["end"],
            "from_node": old.get("node_id"), "to_node": new.get("node_id"),
            "same_provider": old.get("peer_id") == new.get("peer_id"),
            "replayed_tokens": int(sum(part.shape[1] for part in self.history[index])),
            "waited_seconds": round(waited, 3), "recovery_seconds": round(time.perf_counter() - started, 3),
            "error": str(error)[:240],
        })

    def _recover(self, index, count, old, error):
        started, tries = time.perf_counter(), 0
        while True:
            failed = self.plan[index]
            print(f"[recovery] stage {index} on {failed.get('node_id')} failed: "
                  f"{type(error).__name__}: {str(error)[:200]}", flush=True)
            self._abandon(index)
            if not isinstance(error, StageReplaced):
                if time.perf_counter() - started > self.wait_seconds:
                    raise RuntimeError(f"Layer provider {failed.get('peer_id')} failed and was not replaced: {error}")
                # A short interruption heals by itself; report only what lasts.
                if tries >= 2:
                    self.report(failed.get("peer_id"), error)
                wake = time.perf_counter() + min(5, .5 * 2 ** tries)
                while not self.adopt(index) and time.perf_counter() < wake:
                    time.sleep(.1)
                tries = tries + 1 if self.plan[index] is failed else 0
            ready = time.perf_counter()
            try:
                output = self._call(index, count, reconnect=True)
            except (ValueError, TypeError, AttributeError):
                raise
            except Exception as exc:
                error = exc
                continue
            self._record(index, old, started, ready - started, error)
            print(f"[recovery] stage {index} restored on {self.plan[index].get('node_id')}: "
                  f"{self.events[-1]}", flush=True)
            return output

    def close(self):
        for index, session in enumerate(self.sessions):
            if session is not None:
                try:
                    session.close()
                except Exception:
                    self._abandon(index)


def _execute(job, progress, managers, replacements=None):
    started = time.perf_counter()
    import torch
    from transformers import AutoTokenizer
    from petals import AutoDistributedModelForCausalLM
    from petals.client import inference_session as petals_session
    from model_adapter import TransferCodec

    transfer = TransferCodec(job.get("transfer") or "none").install(petals_session)
    if job.get("direct_transfer"):
        allow_direct_transfer(petals_session)

    spec = job["spec"]
    repo_id = spec.get("source_identifier") or spec["model_id"]
    revision = spec.get("revision") if spec.get("revision") != "main" else None
    weights_bytes = int(spec.get("weights_bytes") or 0)
    torch.set_num_threads(2)

    client_source = repo_id
    client_revision = revision
    client_total_bytes = weights_bytes
    used_client_slice = False

    def _emit_client_slice_progress(dl_bytes, tot_bytes, speed_bps):
        pct = min(99, max(0, int((dl_bytes * 100) / tot_bytes))) if tot_bytes > 0 and dl_bytes < tot_bytes else (100 if tot_bytes > 0 else None)
        detail = (
            "Head weights cached · Loading embeddings into RAM…"
            if tot_bytes > 0 and dl_bytes >= tot_bytes
            else "Downloading head weights…"
        )
        _emit(progress, "downloading_model", {
            "stage_detail": detail,
            "downloaded_bytes": dl_bytes,
            "total_bytes": tot_bytes or None,
            "percent": pct,
            "speed_bps": speed_bps,
            "elapsed_seconds": round(time.perf_counter() - started, 1),
        })

    _emit(progress, "downloading_model", {
        "stage_detail": "Checking local cache & model headers…",
        "elapsed_seconds": round(time.perf_counter() - started, 1),
    })

    try:
        prefetched = prefetch_client_non_layer_weights(
            repo_id,
            revision or "main",
            on_progress=_emit_client_slice_progress,
        )
        if prefetched is not None:
            client_dir, client_total_bytes = prefetched
            client_source = str(client_dir)
            client_revision = None
            used_client_slice = True
    except Exception as exc:
        print(f"[ct-client-slice] Range prefetch failed ({exc}); falling back to full HF client download", flush=True)

    stop_dl_watch = threading.Event()
    dl_thread = None

    def watch_download():
        last_bytes = _model_cache_bytes(repo_id)
        last_t = time.perf_counter()
        while not stop_dl_watch.is_set():
            now_bytes = _model_cache_bytes(repo_id)
            now_t = time.perf_counter()
            dt = max(now_t - last_t, 0.001)
            speed_bps = max(0, int((now_bytes - last_bytes) / dt))
            last_bytes, last_t = now_bytes, now_t
            percent = None
            if weights_bytes > 0 and now_bytes > 0:
                percent = min(99, max(1, int((now_bytes * 100) / weights_bytes)))
            _emit(progress, "downloading_model", {
                "stage_detail": "Downloading model files…",
                "downloaded_bytes": now_bytes,
                "total_bytes": weights_bytes or None,
                "percent": percent,
                "speed_bps": speed_bps,
                "elapsed_seconds": round(now_t - started, 1),
            })
            stop_dl_watch.wait(2.0)

    if not used_client_slice:
        _emit(progress, "downloading_model", {
            "stage_detail": "Downloading model files…",
            "downloaded_bytes": _model_cache_bytes(repo_id),
            "total_bytes": weights_bytes or None,
            "percent": 0 if weights_bytes else None,
            "elapsed_seconds": 0.0,
        })
        dl_thread = threading.Thread(target=watch_download, daemon=True)
        dl_thread.start()
    try:
        if used_client_slice:
            _emit(progress, "downloading_model", {
                "stage_detail": "Loading tokenizer & embeddings into RAM…",
                "downloaded_bytes": client_total_bytes,
                "total_bytes": client_total_bytes or None,
                "percent": 100 if client_total_bytes else None,
                "elapsed_seconds": round(time.perf_counter() - started, 1),
            })
        tokenizer = AutoTokenizer.from_pretrained(repo_id, revision=revision, trust_remote_code=False)
        client_dtype = _pick_client_dtype(client_source, client_total_bytes, torch)
        use_low_mem = importlib.util.find_spec("accelerate") is not None
        load_kwargs = dict(
            revision=client_revision,
            initial_peers=job["bootstrap"],
            dht_prefix=job["prefix"],
            torch_dtype=client_dtype,
            allowed_servers=job.get("allowed_servers") or [s["peer_id"] for s in job["plan"]],
            max_retries=4,
            connect_timeout=30,
            ping_timeout=10,
            ban_timeout=5,
            request_timeout=300,
            use_server_to_server=False,
            show_route=True,
            trust_remote_code=False,
        )
        if use_low_mem:
            try:
                model = AutoDistributedModelForCausalLM.from_pretrained(
                    client_source,
                    low_cpu_mem_usage=True,
                    **load_kwargs,
                )
            except TypeError:
                use_low_mem = False
                model = AutoDistributedModelForCausalLM.from_pretrained(
                    client_source,
                    **load_kwargs,
                )
        else:
            model = AutoDistributedModelForCausalLM.from_pretrained(
                client_source,
                **load_kwargs,
            )
        _promote_small_norms_to_float32(model, torch)
        print(
            f"[ct-client-load] Loaded {repo_id} client modules in {client_dtype} "
            f"(low_cpu_mem_usage={use_low_mem}, slice_bytes={client_total_bytes})",
            flush=True,
        )
    finally:
        stop_dl_watch.set()
        if dl_thread is not None:
            dl_thread.join(timeout=1.0)

    model.eval()
    _emit(progress, "connecting_layers", {
        "stage_detail": "Connecting to layer providers…",
        "downloaded_bytes": client_total_bytes if used_client_slice else _model_cache_bytes(repo_id),
        "total_bytes": client_total_bytes or None,
        "percent": 100 if client_total_bytes else None,
        "elapsed_seconds": round(time.perf_counter() - started, 1),
    })

    remote = getattr(model, "transformer", getattr(model, "model", None))
    if hasattr(remote, "h"):
        remote = remote.h
    elif hasattr(remote, "layers"):
        remote = remote.layers
    elif hasattr(model, "layers"):
        remote = model.layers
    managers.append(remote.sequence_manager)
    latest = {}

    def report_failure(peer_id, error):
        _emit(progress, "recovering", {**latest, "failed_peer_id": peer_id, "last_error": str(error)[:300]})

    runner = StageRunner(remote, job["plan"], managers, replacements=replacements, report=report_failure,
                         direct=bool(job.get("direct_transfer")))
    stages = runner.stages
    deadline = time.monotonic() + 180
    last_connect_err = None
    attempt_idx = 0
    stage_sequences = []
    while True:
        index = 0
        while index < len(stages):  # A replacement can split a stage.
            runner.adopt(index)
            index += 1
        try:
            stage_sequences = [
                layer_stage.sequence_manager.make_sequence(mode="min_latency")
                for layer_stage in stages
            ]
            break
        except Exception as exc:
            attempt_idx += 1
            last_connect_err = f"{type(exc).__name__}: {exc}"
            elapsed = round(time.perf_counter() - started, 1)
            if attempt_idx == 1 or attempt_idx % 4 == 0:
                print(f"[connecting_layers] attempt={attempt_idx} elapsed={elapsed}s: {last_connect_err}", flush=True)
            if time.monotonic() > deadline:
                raise RuntimeError(
                    f"No complete Petals route after 3 minutes; model layers are unavailable ({last_connect_err[:300]})"
                )
            _emit(progress, "connecting_layers", {
                "elapsed_seconds": elapsed,
                "last_error": last_connect_err[:300],
            })
            time.sleep(5)
            for layer_stage in stages:
                if layer_stage.sequence_manager.is_alive():
                    layer_stage.sequence_manager.update(wait=False)

    model_load_seconds = time.perf_counter() - started
    rpc_timings = []
    chosen_probs = []
    log_probs = []
    finite_logit_steps = 0

    formatted_prompt, prompt_mode = _format_prompt(repo_id, tokenizer, spec["prompt"])

    def build_live_metrics(output_ids, gen_elapsed, prefill_sec):
        count = len(output_ids)
        partial = ""
        if count:
            partial, _ = _clean_output_text(tokenizer.decode(output_ids, skip_special_tokens=True), prompt_mode)
        return {
            "partial_result": partial,
            "generated_tokens": count,
            "generated_token_ids": [int(t) for t in output_ids],
            "max_new_tokens": int(spec["max_new_tokens"]),
            "model_load_seconds": round(model_load_seconds, 3),
            "distributed_generation_seconds": round(gen_elapsed, 3),
            "throughput_tokens_per_sec": round(count / gen_elapsed, 2) if gen_elapsed > 0 and count > 0 else 0.0,
            "latency_per_token_ms": round((gen_elapsed / count) * 1000, 2) if count > 0 else 0.0,
            "prefill_latency_seconds": round(prefill_sec, 3) if prefill_sec is not None else None,
            "token_confidence_pct": round(100.0 * sum(chosen_probs) / len(chosen_probs), 2) if chosen_probs else None,
            "perplexity": _safe_perplexity(log_probs),
            "finite_logits_pct": round(100.0 * finite_logit_steps / count, 2) if count else None,
            "elapsed_seconds": round(time.perf_counter() - started, 2),
        }

    def generate(prompt, limit):
        nonlocal finite_logit_steps, stage_sequences
        tokens = tokenizer(prompt, return_tensors="pt")["input_ids"]
        if tokens.shape[1] + limit > 512:
            raise ValueError("Prompt plus output exceeds the small-model limit of 512 tokens")
        original = tokens.clone()
        prompt_ids = original[0].tolist()
        prefill_ids, resumed_output, remaining_limit = prepare_resume_state(
            prompt_ids, limit, job.get("resume_from_token_ids")
        )
        output = list(resumed_output)
        tokens = torch.tensor([prefill_ids], dtype=torch.long)
        if resumed_output:
            print(
                f"[recovery] Resuming generation from checkpoint with {len(resumed_output)} prior token(s); "
                f"rebuilding KV state via single prefill pass for {remaining_limit} remaining token(s).",
                flush=True,
            )
        gen_started = time.perf_counter()
        prefill_sec = None
        _emit(progress, "running", build_live_metrics(output, 0.0, None))
        if remaining_limit <= 0:
            return original, output, 0.0
        runner.max_length = len(prompt_ids) + limit
        with torch.inference_mode(), contextlib.closing(runner):
            for step in range(remaining_limit):
                if hasattr(model, "transformer") and hasattr(model.transformer, "word_embeddings"):
                    embeds = model.transformer.word_embeddings(tokens).float()
                    hidden = model.transformer.word_embeddings_layernorm(embeds) if hasattr(model.transformer, "word_embeddings_layernorm") else embeds
                elif hasattr(model, "model") and hasattr(model.model, "embed_tokens"):
                    hidden = model.model.embed_tokens(tokens).float()
                else:
                    hidden = model.get_input_embeddings()(tokens).float()
                if hidden.dtype != torch.float32:
                    hidden = hidden.float()
                step_rpc_sum = 0.0
                index = -1
                while index + 1 < len(stages):  # Recovery can split a stage into several.
                    index += 1
                    rpc_started = time.perf_counter()
                    hidden, recovered = runner.step(index, hidden)
                    rpc_elapsed = time.perf_counter() - rpc_started
                    assignment = job['plan'][index]
                    if step == 0 or step == 1 or (step + 1) % 8 == 0:
                        phase_lbl = 'prefill' if step == 0 else f'decode step {step}'
                        print(
                            f"[stage {index}] {assignment['node_id']} layers {assignment['start']}-{assignment['end'] - 1} "
                            f"{phase_lbl} ({int(tokens.shape[1])} tok) in {rpc_elapsed:.2f}s",
                            flush=True,
                        )
                    step_rpc_sum += rpc_elapsed
                    rpc_timings.append(dict(
                        node_id=assignment['node_id'],
                        # Recovery is reported apart; it must not teach the
                        # planner that a provider is slow.
                        phase=('recovery' if recovered else 'prefill' if step == 0 else
                               'decode_direct' if index in runner.pushed else 'decode'),
                        blocks=assignment['end'] - assignment['start'],
                        input_tokens=int(tokens.shape[1]),
                        seconds=rpc_elapsed,
                    ))
                if step == 0:
                    prefill_sec = step_rpc_sum
                if hasattr(model, "lm_head"):
                    ln = getattr(getattr(model, "transformer", getattr(model, "model", None)), "ln_f", None) or getattr(getattr(model, "model", None), "norm", None)
                    last_hidden = hidden[:, -1:, :].float()
                    normed = ln(last_hidden) if ln else last_hidden
                    logits = _compute_lm_head_logits(model.lm_head, normed, torch)
                else:
                    logits = model(inputs_embeds=hidden).logits

                step_logits = logits[0, -1].float()
                filtered_logits = _block_repeated_ngrams(prompt_ids + output, step_logits, ngram_size=3)
                if len(output) == 0 and limit > 1 and tokenizer.eos_token_id is not None:
                    filtered_logits = filtered_logits.clone()
                    filtered_logits[tokenizer.eos_token_id] = float("-inf")
                token = int(filtered_logits.argmax())
                try:
                    if bool(torch.isfinite(step_logits).all().item()):
                        finite_logit_steps += 1
                    safe_logits = torch.nan_to_num(step_logits, nan=-1e9, posinf=1e4, neginf=-1e9)
                    probs = torch.softmax(safe_logits, dim=-1)
                    logp = torch.log_softmax(safe_logits, dim=-1)
                    chosen_probs.append(float(probs[token].item()))
                    log_probs.append(float(logp[token].item()))
                except Exception:
                    pass

                output.append(token)
                decoded_so_far, hit_stop = _clean_output_text(tokenizer.decode(output, skip_special_tokens=True), prompt_mode)
                latest.update(build_live_metrics(output, time.perf_counter() - gen_started, prefill_sec))
                _emit(progress, "running", dict(latest))
                tokens = torch.tensor([[token]], dtype=torch.long)
                if token == tokenizer.eos_token_id or hit_stop:
                    break
                if prompt_mode == "qa" and len(output) >= 6 and decoded_so_far.rstrip().endswith(".") and decoded_so_far.endswith("\n"):
                    break
            # Capture the actual peer spans used during the live session if Petals exposes them.
            if len(stage_sequences) != len(runner.sessions):
                stage_sequences = [[] for _ in runner.sessions]
            for idx, sess in enumerate(runner.sessions):
                try:
                    server_sessions = getattr(sess, "_server_sessions", None)
                    if server_sessions:
                        live_spans = [getattr(ss, "span", None) for ss in server_sessions if getattr(ss, "span", None) is not None]
                        if live_spans and idx < len(stage_sequences):
                            stage_sequences[idx] = live_spans
                except Exception:
                    pass
        return original, output, time.perf_counter() - gen_started

    original, output, generation_seconds = generate(formatted_prompt, spec["max_new_tokens"])
    route_proof = build_route_proof(job.get("plan") or [], stage_sequences)
    print(
        f"[route_proof] all_stages_matched={route_proof['all_stages_matched']} "
        f"stages={route_proof['actual_stage_count']}/{route_proof['planned_stage_count']} "
        f"mismatches={len(route_proof['mismatched_stages'])}",
        flush=True,
    )
    dist_text, _ = _clean_output_text(tokenizer.decode(output, skip_special_tokens=True), prompt_mode)
    tokens_count = len(output)
    throughput = round(tokens_count / generation_seconds, 2) if generation_seconds > 0 else 0.0
    latency_per_token_ms = round((generation_seconds / tokens_count) * 1000, 2) if tokens_count > 0 else 0.0
    prefill_seconds = round(sum(t['seconds'] for t in rpc_timings if t.get('phase') == 'prefill'), 3)

    resumed_count = len(job.get("resume_from_token_ids") or [])
    metrics = {
        "model_load_seconds": round(model_load_seconds, 3),
        "distributed_generation_seconds": round(generation_seconds, 3),
        "throughput_tokens_per_sec": throughput,
        "latency_per_token_ms": latency_per_token_ms,
        "prefill_latency_seconds": prefill_seconds,
        "total_seconds": round(time.perf_counter() - started, 3),
        "generated_tokens": tokens_count,
        "max_new_tokens": int(spec["max_new_tokens"]),
        "provider_count": len(job["plan"]),
        "token_confidence_pct": round(100.0 * sum(chosen_probs) / len(chosen_probs), 2) if chosen_probs else None,
        "perplexity": _safe_perplexity(log_probs),
        "finite_logits_pct": round(100.0 * finite_logit_steps / max(1, tokens_count - resumed_count), 2) if tokens_count > resumed_count else (100.0 if tokens_count else None),
        "recovery_resumed_tokens": resumed_count,
        "recovery_mode": ("failed_stage_only" if runner.events else
                          "checkpoint_prefill_resume" if resumed_count > 0 else "none"),
        "stage_recoveries": runner.events,
        "stage_rpc_timings": rpc_timings,
        "transfer_compression": transfer.mode,
        "direct_transfer_calls": sum(t["phase"] == "decode_direct" for t in rpc_timings),
        "activation_bytes_sent": transfer.sent,
        "activation_bytes_received": transfer.received,
        "activation_bytes_as_float32": transfer.uncompressed,
        "route_proof": route_proof,
    }

    allow_bench = os.getenv("COMPUTETORRENT_ALLOW_COORDINATOR_BENCHMARK", "0").strip().lower() in {"1", "true", "yes"}
    if spec.get("benchmark", False) and allow_bench:
        from transformers import AutoModelForCausalLM

        _emit(progress, "benchmarking", {
            "partial_result": dist_text,
            "generated_tokens": tokens_count,
            "max_new_tokens": int(spec["max_new_tokens"]),
            "model_load_seconds": metrics["model_load_seconds"],
            "distributed_generation_seconds": metrics["distributed_generation_seconds"],
            "throughput_tokens_per_sec": throughput,
            "latency_per_token_ms": latency_per_token_ms,
            "prefill_latency_seconds": prefill_seconds,
            "token_confidence_pct": metrics["token_confidence_pct"],
            "perplexity": metrics["perplexity"],
            "finite_logits_pct": metrics["finite_logits_pct"],
            "elapsed_seconds": round(time.perf_counter() - started, 2),
        })
        reference = AutoModelForCausalLM.from_pretrained(
            repo_id,
            revision=revision,
            torch_dtype=torch.float32,
            trust_remote_code=False,
        ).eval()
        baseline_started = time.perf_counter()
        with torch.inference_mode():
            baseline = reference.generate(
                original,
                max_new_tokens=spec["max_new_tokens"],
                do_sample=False,
                no_repeat_ngram_size=3,
                use_cache=True,
                pad_token_id=tokenizer.eos_token_id,
            )
        baseline_seconds = round(time.perf_counter() - baseline_started, 3)
        raw_baseline_out = baseline[0, original.shape[1]:].tolist()
        baseline_out = []
        for tok in raw_baseline_out:
            baseline_out.append(tok)
            decoded_base, hit_stop = _clean_output_text(tokenizer.decode(baseline_out, skip_special_tokens=True), prompt_mode)
            if hit_stop or (prompt_mode == "qa" and len(baseline_out) >= 6 and decoded_base.rstrip().endswith(".") and decoded_base.endswith("\n")):
                break
        baseline_tokens = len(baseline_out)
        baseline_text, _ = _clean_output_text(tokenizer.decode(baseline_out, skip_special_tokens=True), prompt_mode)
        compared = max(len(output), len(baseline_out))
        matches = sum(1 for a, b in zip(output, baseline_out) if a == b)
        prefix_matches = 0
        for a, b in zip(output, baseline_out):
            if a != b:
                break
            prefix_matches += 1
        metrics.update(
            single_node_reference_seconds=baseline_seconds,
            single_node_reference_tokens=baseline_tokens,
            single_node_throughput_tokens_per_sec=round(baseline_tokens / baseline_seconds, 2) if baseline_seconds > 0 else 0.0,
            speedup=round(baseline_seconds / generation_seconds, 2) if generation_seconds > 0 else None,
            single_node_reference_text=baseline_text,
            baseline_token_match_pct=round(100.0 * matches / compared, 2) if compared > 0 else 100.0,
            baseline_prefix_match_tokens=prefix_matches,
            baseline_compared_tokens=compared,
            baseline_exact_text_match=(dist_text == baseline_text),
            total_seconds=round(time.perf_counter() - started, 3),
            reference_device="coordinator_cpu",
        )

    return {"status": "completed", "result": dist_text, "metrics": metrics, "route_proof": route_proof, "error": None}


if __name__ == "__main__":
    request = Path(sys.argv[1])
    job = json.loads(request.read_text())
    output_path = request.with_name(job["id"] + ".result.json")
    try:
        replacement_file = request.with_name(job["id"] + ".replacement.json")

        def replacements():
            try:
                return json.loads(replacement_file.read_text())
            except (OSError, ValueError):
                return {}

        result = execute(
            job,
            lambda status, extra=None: atomic(
                request.with_name(job["id"] + ".progress.json"),
                {"status": status, **(extra or {})},
            ),
            replacements,
        )
    except Exception as exc:
        import traceback
        traceback.print_exc()
        result = {"status": "failed", "error": str(exc)[:1000]}
    atomic(output_path, result)
