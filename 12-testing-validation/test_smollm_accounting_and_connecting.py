"""Regression tests for SmolLM-1.7B shard accounting, AWS connecting flow, and UI copy."""
import asyncio
import importlib.util
import io
import json
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


shard_metadata = _load("shard_metadata", "orchestrator/app/shard_metadata.py")
petals_control = _load("petals_control", "08-provider-node/05-desktop-app-shell/petals_control.py")
bootstrap_probe = _load("bootstrap_probe", "08-provider-node/06-petals-runtime/bootstrap_probe.py")


def _make_safetensors_bytes(tensor_sizes: dict[str, int]) -> bytes:
    header = {"__metadata__": {"format": "pt"}}
    offset = 0
    for name, nbytes in tensor_sizes.items():
        header[name] = {"dtype": "F32", "shape": [nbytes // 4], "data_offsets": [offset, offset + nbytes]}
        offset += nbytes
    raw_hdr = json.dumps(header, separators=(",", ":")).encode("utf-8")
    return struct.pack("<Q", len(raw_hdr)) + raw_hdr


class _RangeResponse(io.BytesIO):
    def __init__(self, payload: bytes, status: int = 200):
        super().__init__(payload)
        self.status = status

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False


class SmolLMAccountingAndConnectingTests(unittest.TestCase):
    def test_smollm_three_provider_split_avoids_double_counting_straddling_shards(self):
        """Provider 2 (layers 14-18) straddling a 2-shard checkpoint must report exact layer bytes, not full 6.38 GB."""
        layer_bytes = 250 * 1024 * 1024  # 250 MiB per layer * 24 = 6000 MiB
        embed_bytes = 260 * 1024 * 1024  # embeddings + norm
        head_bytes = 273 * 1024 * 1024   # lm_head

        # Shard 1 holds embeddings + layers 0..17 (~4.66 GiB); Shard 2 holds layers 18..23 + lm_head (~1.72 GiB)
        shard1_tensors = {"model.embed_tokens.weight": embed_bytes}
        shard2_tensors = {"lm_head.weight": head_bytes}
        weight_map = {"model.embed_tokens.weight": "model-00001-of-00002.safetensors"}
        for idx in range(24):
            tname = f"model.layers.{idx}.self_attn.q_proj.weight"
            if idx <= 17:
                shard1_tensors[tname] = layer_bytes
                weight_map[tname] = "model-00001-of-00002.safetensors"
            else:
                shard2_tensors[tname] = layer_bytes
                weight_map[tname] = "model-00002-of-00002.safetensors"
        weight_map["lm_head.weight"] = "model-00002-of-00002.safetensors"

        shard1_hdr_blob = _make_safetensors_bytes(shard1_tensors)
        shard2_hdr_blob = _make_safetensors_bytes(shard2_tensors)
        shard1_size = sum(shard1_tensors.values())
        shard2_size = sum(shard2_tensors.values())
        total_checkpoint = shard1_size + shard2_size

        siblings = [
            {"rfilename": "model.safetensors.index.json", "size": 4096},
            {"rfilename": "model-00001-of-00002.safetensors", "size": shard1_size},
            {"rfilename": "model-00002-of-00002.safetensors", "size": shard2_size},
        ]
        index_blob = json.dumps({"weight_map": weight_map}).encode("utf-8")

        def fake_opener(req_or_url, timeout=20):
            url = req_or_url.full_url if hasattr(req_or_url, "full_url") else str(req_or_url)
            rng = req_or_url.get_header("Range") if hasattr(req_or_url, "get_header") else None
            if url.endswith("model.safetensors.index.json"):
                return _RangeResponse(index_blob, status=200)
            blob = shard1_hdr_blob if "00001-of-00002" in url else shard2_hdr_blob
            assert rng and rng.startswith("bytes=")
            lo, hi = (int(x) for x in rng[6:].split("-"))
            return _RangeResponse(blob[lo : hi + 1], status=206)

        manifest = shard_metadata.fetch_shard_manifest(
            "HuggingFaceTB/SmolLM-1.7B",
            "d7449ff7241c863f3e8accc475155f0f97afa011",
            siblings,
            opener=fake_opener,
        )
        self.assertTrue(manifest["range_prefetch_supported"])
        self.assertEqual(manifest["total_bytes"], total_checkpoint)
        self.assertEqual(manifest["non_layer_bytes"], embed_bytes + head_bytes)

        p1 = shard_metadata.stage_shard_info(manifest, 0, 14)   # layers 0..13 (14 layers)
        p2 = shard_metadata.stage_shard_info(manifest, 14, 19)  # layers 14..18 (5 layers, straddling!)
        p3 = shard_metadata.stage_shard_info(manifest, 19, 24)  # layers 19..23 (5 layers)

        for p in (p1, p2, p3):
            self.assertEqual(p["download_mode"], "layer_slice")
            self.assertEqual(p["expected_bytes"], p["assigned_layer_bytes"])

        # Provider 2 straddles both shards: whole_shard_bytes is the full checkpoint,
        # but expected_bytes MUST be only its 5 assigned layers!
        self.assertEqual(p2["whole_shard_bytes"], total_checkpoint)
        self.assertEqual(p2["expected_bytes"], 5 * layer_bytes)
        self.assertLess(p2["expected_bytes"], total_checkpoint)

        # Collectively, the 3 disjoint providers + non-layer embeddings/head equal the exact checkpoint size.
        self.assertEqual(
            p1["expected_bytes"] + p2["expected_bytes"] + p3["expected_bytes"] + manifest["non_layer_bytes"],
            total_checkpoint,
        )

    def test_whole_shard_fallback_reports_truthful_mode_when_headers_unavailable(self):
        siblings = [
            {"rfilename": "pytorch_model.bin.index.json", "size": 1024},
            {"rfilename": "pytorch_model-00001-of-00002.bin", "size": 4_000_000_000},
            {"rfilename": "pytorch_model-00002-of-00002.bin", "size": 2_000_000_000},
        ]
        index_data = {
            "weight_map": {
                "model.layers.0.weight": "pytorch_model-00001-of-00002.bin",
                "model.layers.1.weight": "pytorch_model-00002-of-00002.bin",
            }
        }
        manifest = shard_metadata.build_shard_manifest(
            siblings, index_data, index_file="pytorch_model.bin.index.json", fmt="bin"
        )
        info = shard_metadata.stage_shard_info(manifest, 0, 2)
        self.assertEqual(info["download_mode"], "whole_shard")
        self.assertIsNone(info["assigned_layer_bytes"])
        self.assertEqual(info["expected_bytes"], 6_000_000_000)
        self.assertEqual(info["whole_shard_bytes"], 6_000_000_000)

    def test_petals_control_connecting_does_not_fabricate_zero_byte_download_and_tracks_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = petals_control.PetalsControl(tmp)
            ctrl.job_id = "a" * 32
            ctrl.container = "ct-layer-test"
            ctrl.phase = "loading_model"
            folder = ctrl.root / ctrl.job_id
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "request.json").write_text(
                json.dumps(
                    {
                        "job_id": ctrl.job_id,
                        "spec": {"model_id": "HuggingFaceTB/SmolLM-1.7B", "weights_bytes": 6_850_000_000},
                        "stage": {
                            "start": 14,
                            "end": 19,
                            "expected_bytes": 1_310_000_000,
                            "assigned_layer_bytes": 1_310_000_000,
                            "whole_shard_bytes": 6_850_000_000,
                            "download_mode": "layer_slice",
                            "expected_shards": ["model-00001-of-00002.safetensors", "model-00002-of-00002.safetensors"],
                            "sharded": True,
                        },
                    }
                ),
                encoding="utf-8",
            )
            # 1) During connecting: no fake downloaded_bytes=0 / percent=0; surfaces connect_step & assigned target
            (folder / "status.json").write_text(
                json.dumps(
                    {
                        "job_id": ctrl.job_id,
                        "status": "connecting",
                        "connect_step": "Verifying coordinator DHT bootstrap handshake",
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(petals_control, "command", return_value="true"):
                st = ctrl.status(renew=False)
            self.assertEqual(st["status"], "connecting")
            self.assertIsNone(st["progress"]["downloaded_bytes"])
            self.assertIsNone(st["progress"]["percent"])
            self.assertEqual(st["progress"]["total_bytes"], 1_310_000_000)
            self.assertEqual(st["progress"]["download_mode"], "layer_slice")
            self.assertEqual(st["progress"]["connect_step"], "Verifying coordinator DHT bootstrap handshake")

            # 2) If Range prefetch falls back to whole_shard, denominator switches truthfully to whole_shard_bytes
            (folder / "status.json").write_text(
                json.dumps({"job_id": ctrl.job_id, "status": "loading"}),
                encoding="utf-8",
            )
            (folder / "slice_progress.json").write_text(
                json.dumps(
                    {
                        "job_id": ctrl.job_id,
                        "phase": "loading",
                        "mode": "whole_shard",
                        "fallback_reason": "HTTP 200 instead of 206",
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(petals_control, "command", side_effect=["true", "500000000"]):
                st_fb = ctrl.status(renew=False)
            self.assertEqual(st_fb["progress"]["download_mode"], "whole_shard")
            self.assertEqual(st_fb["progress"]["total_bytes"], 6_850_000_000)
            self.assertEqual(st_fb["progress"]["downloaded_bytes"], 500_000_000)
            self.assertEqual(st_fb["progress"]["fallback_reason"], "HTTP 200 instead of 206")

    def test_bootstrap_probe_times_out_cleanly_instead_of_hanging_in_connecting(self):
        async def hanging_create_peer(**kwargs):
            await asyncio.sleep(10)

        with self.assertRaises(RuntimeError) as ctx:
            asyncio.run(
                bootstrap_probe.reachable_bootstrap(
                    ["/ip4/54.1.2.3/tcp/31331/p2p/12D3KooWTestPeerId1234567890"],
                    attempts=1,
                    create_peer=hanging_create_peer,
                    per_attempt_timeout=0.05,
                )
            )
        self.assertIn("timed out", str(ctx.exception))
        self.assertIn("54.1.2.3", str(ctx.exception))

    def test_ui_copy_has_no_local_docker_desktop_disk_stats_note(self):
        for rel in ("01-submitter-portal/components/RunDetail.tsx", "Website/components/RunDetail.tsx"):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("Docker Desktop Disk R/W", text)
            self.assertIn("Total checkpoint weight size", text)
            self.assertIn("assigned layers", text)
            self.assertIn("whole shards", text)

    def test_local_slice_hook_strips_block_prefix_for_petals_state_dict(self):
        """Regression test for AssertionError: self_attn.q_proj.weight not in state dict."""
        import sys
        import types

        layer_server = _load("layer_server", "08-provider-node/06-petals-runtime/layer_server.py")

        fake_fp = types.ModuleType("petals.server.from_pretrained")
        fake_fp._load_state_dict_from_repo = lambda *a, **kw: {"fallback": True}
        fake_petals_server = types.ModuleType("petals.server")
        fake_petals_server.from_pretrained = fake_fp
        fake_petals = types.ModuleType("petals")
        fake_petals.server = fake_petals_server

        fake_st_torch = types.ModuleType("safetensors.torch")
        fake_st_torch.load_file = lambda path, device="cpu": {
            "model.layers.18.self_attn.q_proj.weight": "q_tensor",
            "model.layers.18.mlp.gate_proj.weight": "gate_tensor",
        }
        fake_st = types.ModuleType("safetensors")
        fake_st.torch = fake_st_torch

        with tempfile.TemporaryDirectory() as tmp:
            stage_dir = Path(tmp) / "stage-18-24"
            stage_dir.mkdir(parents=True)
            (stage_dir / "layer-00018.safetensors").write_bytes(b"stub")
            with patch.dict(
                sys.modules,
                {
                    "petals": fake_petals,
                    "petals.server": fake_petals_server,
                    "petals.server.from_pretrained": fake_fp,
                    "safetensors": fake_st,
                    "safetensors.torch": fake_st_torch,
                },
            ):
                layer_server.install_local_slice_hooks(stage_dir, ["layer-00018.safetensors"])
                state = fake_fp._load_state_dict_from_repo(str(stage_dir), "model.layers.18.")
                self.assertIn("self_attn.q_proj.weight", state)
                self.assertIn("mlp.gate_proj.weight", state)
                self.assertNotIn("model.layers.18.self_attn.q_proj.weight", state)
                self.assertEqual(state["self_attn.q_proj.weight"], "q_tensor")

    def test_client_non_layer_range_prefetch_downloads_only_embeddings_and_head(self):
        """Coordinator client prefetch must fetch only non-layer tensors, skipping all Transformer layers."""
        import sys

        runtime_dir = str(ROOT / "08-provider-node" / "06-petals-runtime")
        if runtime_dir not in sys.path:
            sys.path.insert(0, runtime_dir)
        generate_job = _load("generate_job", "08-provider-node/06-petals-runtime/generate_job.py")
        import layer_server

        def _build_full_shard(tensors: dict[str, bytes]) -> bytes:
            hdr = {"__metadata__": {"format": "pt"}}
            offset = 0
            body = bytearray()
            for name, raw in tensors.items():
                hdr[name] = {"dtype": "U8", "shape": [len(raw)], "data_offsets": [offset, offset + len(raw)]}
                body.extend(raw)
                offset += len(raw)
            hdr_bytes = json.dumps(hdr, separators=(",", ":")).encode("utf-8")
            return struct.pack("<Q", len(hdr_bytes)) + hdr_bytes + bytes(body)

        shard1 = _build_full_shard({
            "model.embed_tokens.weight": b"E" * 64,
            "model.layers.0.self_attn.q_proj.weight": b"L" * 4096,
        })
        shard2 = _build_full_shard({
            "model.layers.23.mlp.down_proj.weight": b"M" * 4096,
            "model.norm.weight": b"N" * 16,
            "lm_head.weight": b"H" * 64,
        })
        index_json = json.dumps({
            "weight_map": {
                "model.embed_tokens.weight": "model-00001-of-00002.safetensors",
                "model.layers.0.self_attn.q_proj.weight": "model-00001-of-00002.safetensors",
                "model.layers.23.mlp.down_proj.weight": "model-00002-of-00002.safetensors",
                "model.norm.weight": "model-00002-of-00002.safetensors",
                "lm_head.weight": "model-00002-of-00002.safetensors",
            }
        }).encode("utf-8")
        config_json = json.dumps({"model_type": "llama", "architectures": ["LlamaForCausalLM"]}).encode("utf-8")

        range_bytes_fetched = []

        class _FakeOpener:
            def open(self, req, timeout=60):
                url = req.full_url
                rng = req.get_header("Range")
                if url.endswith("config.json"):
                    return _RangeResponse(config_json, status=200)
                if url.endswith("generation_config.json"):
                    import urllib.error
                    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
                if url.endswith("model.safetensors.index.json"):
                    return _RangeResponse(index_json, status=200)
                blob = shard1 if "00001-of-00002" in url else shard2
                lo, hi = (int(x) for x in rng[6:].split("-"))
                chunk = blob[lo : hi + 1]
                range_bytes_fetched.append(len(chunk))
                return _RangeResponse(chunk, status=206)

        with tempfile.TemporaryDirectory() as tmp, patch.object(layer_server, "_OPENER", _FakeOpener()):
            client_dir, total_bytes = generate_job.prefetch_client_non_layer_weights(
                "HuggingFaceTB/SmolLM-1.7B", "d7449ff7241c863f3e8accc475155f0f97afa011", cache_root=tmp
            )
            self.assertEqual(total_bytes, 64 + 16 + 64)
            st_file = client_dir / "model.safetensors"
            self.assertTrue(st_file.is_file())
            raw = st_file.read_bytes()
            hlen = struct.unpack("<Q", raw[:8])[0]
            hdr = json.loads(raw[8 : 8 + hlen].decode("utf-8"))
            self.assertIn("model.embed_tokens.weight", hdr)
            self.assertIn("model.norm.weight", hdr)
            self.assertIn("lm_head.weight", hdr)
            self.assertNotIn("model.layers.0.self_attn.q_proj.weight", hdr)
            self.assertNotIn("model.layers.23.mlp.down_proj.weight", hdr)
            # Confirm we never downloaded the 8192 bytes of Transformer layer weights
            self.assertLess(sum(range_bytes_fetched), 2000)

    def test_cached_affinity_placement_reuses_last_serving_split_and_skips_cancelled(self):
        """Must reuse the latest job where all stages served, ignoring cancelled partial runs."""
        import sys
        import types

        orch_app = str(ROOT / "orchestrator" / "app")
        if orch_app not in sys.path:
            sys.path.insert(0, orch_app)
        fake_fastapi = types.ModuleType("fastapi")
        fake_fastapi.APIRouter = object
        fake_fastapi.HTTPException = Exception
        fake_fastapi.Request = object
        fake_fastapi.Response = object
        fake_pydantic = types.ModuleType("pydantic")
        fake_pydantic.BaseModel = object
        with patch.dict(sys.modules, {"fastapi": fake_fastapi, "pydantic": fake_pydantic}):
            distributed = _load("distributed_test_mod", "orchestrator/app/distributed.py")

        spec = {
            "model_id": "HuggingFaceTB/SmolLM-1.7B",
            "revision": "d7449ff7241c863f3e8accc475155f0f97afa011",
            "layers": 24,
            "hidden_size": 2048,
            "weights_bytes": 6845530528,
            "min_peers": 2,
            "max_peers": 4,
            "shard_manifest": {"sharded": True},
        }
        def _peer(ram):
            return {"profile": {
                "petals_enabled": True, "docker_ok": True,
                "petals_protocol_version": 1, "petals_network_revision": 2, "petals_capacity_protocol": 2,
                "free_ram_gb": ram, "memory_limit_gb": ram, "disk_free_gb": 30, "gpu_free_mib": 0,
            }}

        peers = {
            "seeder-c5b5": _peer(8.0),
            "seeder-0354": _peer(6.0),
            "seeder-39f0": _peer(6.0),
        }
        past_jobs = [
            {
                "id": "served-job",
                "created_at": 100.0,
                "updated_at": 200.0,
                "spec": {"model_id": spec["model_id"], "revision": spec["revision"]},
                "plan": [
                    {"node_id": "seeder-c5b5", "start": 0, "end": 11},
                    {"node_id": "seeder-0354", "start": 11, "end": 17},
                    {"node_id": "seeder-39f0", "start": 17, "end": 24},
                ],
                "stage_status": {
                    "seeder-c5b5": {"status": "serving"},
                    "seeder-0354": {"status": "serving"},
                    "seeder-39f0": {"status": "serving"},
                },
            },
            {
                "id": "cancelled-rotated-job",
                "created_at": 300.0,
                "updated_at": 350.0,
                "spec": {"model_id": spec["model_id"], "revision": spec["revision"]},
                "plan": [
                    {"node_id": "seeder-0354", "start": 0, "end": 10},
                    {"node_id": "seeder-39f0", "start": 10, "end": 17},
                    {"node_id": "seeder-c5b5", "start": 17, "end": 24},
                ],
                "stage_status": {
                    "seeder-0354": {"status": "stopped"},
                    "seeder-39f0": {"status": "stopped"},
                    "seeder-c5b5": {"status": "stopped"},
                },
            },
        ]
        diag = {}
        plan = distributed.placement(spec, peers, diagnostics=diag, past_jobs=past_jobs)
        self.assertEqual([(s["node_id"], s["start"], s["end"]) for s in plan], [
            ("seeder-c5b5", 0, 11),
            ("seeder-0354", 11, 17),
            ("seeder-39f0", 17, 24),
        ])
        self.assertEqual(diag["algorithm"], "cached_layer_affinity")


if __name__ == "__main__":
    unittest.main()
