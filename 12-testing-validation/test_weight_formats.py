"""One weight format is planned, measured and loaded for each provider."""
import importlib.util
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator/app"))
import distributed
from sun_optimizer import Server, cg_block_placement, suggest_request_target
from sun_runtime import calibration_key


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


runtime = module("ct_model_adapter", "08-provider-node/06-petals-runtime/model_adapter.py")
control = module("ct_petals_control", "08-provider-node/05-desktop-app-shell/petals_control.py")
SPEC = dict(model_id="bigscience/bloom-7b1", revision="a" * 40, layers=30, hidden_size=4096)


def peer(cuda=True, formats=True, dtype="float16", quant="none"):
    device = "cuda" if cuda else "cpu"
    profile = {**control.provider_identity(), "petals_enabled": True, "docker_ok": True, "petals_protocol_version": 1,
        "free_ram_gb": 12, "memory_limit_gb": 12, "disk_free_gb": 50, "gpu_free_mib": 15000 if cuda else 0,
        "petals_cuda_ready": cuda, "petals_runtime_digest": "c", "petals_cuda_runtime_digest": "g",
        "petals_capacity": dict(model_id=SPEC["model_id"], revision=SPEC["revision"], source="petals-native-v1",
            device=device, dtype=dtype, quant_type=quant, block_bytes=4 * 10**8, cache_bytes_per_block=16 * 10**6,
            available_bytes=15 * 10**9, reserve_bytes=10**9, capacity_layers=30, inference_rps=50,
            measured_at=time.time(), architecture_layers=30, architecture_hidden_size=4096, attention_heads=32,
            kv_groups=1, kv_heads=32, head_dim=128)}
    if not formats:
        profile.pop("petals_weight_formats")
    return dict(state="idle", busy=False, profile=profile)


class WeightFormatTests(unittest.TestCase):
    def test_coordinator_and_runtime_agree_on_every_format(self):
        self.assertEqual({n: (d, q.lower()) for n, (d, q) in runtime.WEIGHT_FORMATS.items()},
                         {n: v[:2] for n, v in distributed.WEIGHT_FORMATS.items()})
        declared = control.provider_identity()["petals_weight_formats"]
        self.assertEqual(set(declared["cpu"]), set(runtime.CPU_FORMATS))
        self.assertEqual(set(declared["cuda"]), set(runtime.WEIGHT_FORMATS))

    def test_gpu_defaults_to_float16_cpu_and_old_apps_stay_float32(self):
        self.assertEqual(distributed.planned_weights(peer(), "cuda"), "float16")
        self.assertEqual(distributed.planned_weights(peer(cuda=False), "cpu"), "float32")
        self.assertEqual(distributed.planned_weights(peer(formats=False), "cuda"), "float32")
        for name in ("float32", "int8", "nf4"):
            with patch.dict(os.environ, COMPUTETORRENT_GPU_WEIGHTS=name):
                self.assertEqual(distributed.planned_weights(peer(), "cuda"), name)
        with patch.dict(os.environ, COMPUTETORRENT_CPU_WEIGHTS="int8"):
            self.assertEqual(distributed.planned_weights(peer(cuda=False), "cpu"), "float32")

    def test_smaller_weights_let_a_gpu_hold_more_layers_before_measuring(self):
        layers = {}
        for name in ("float32", "float16", "int8", "nf4"):
            with patch.dict(os.environ, COMPUTETORRENT_GPU_WEIGHTS=name):
                layers[name] = distributed.provider_capacity({**SPEC, "layers": 200}, peer(), use_native=False)[0]
        self.assertEqual(layers, dict(float32=16, float16=32, int8=61, nf4=106))

    def test_a_measurement_in_another_format_is_not_trusted(self):
        self.assertIsNone(distributed.native_capacity_error(SPEC, peer()))
        self.assertIn("float16 is planned", distributed.native_capacity_error(SPEC, peer(dtype="float32")))
        with patch.dict(os.environ, COMPUTETORRENT_GPU_WEIGHTS="nf4"):
            self.assertIn("nf4 is planned", distributed.native_capacity_error(SPEC, peer()))
            self.assertIsNone(distributed.native_capacity_error(SPEC, peer(quant="nf4")))
        self.assertNotEqual(calibration_key(SPEC, "n", peer(), "cuda"),
                            calibration_key(SPEC, "n", peer(quant="nf4"), "cuda"))

    def test_runtime_rejects_formats_a_cpu_cannot_run(self):
        self.assertEqual(runtime.weight_format({}, "cpu"), ("float32", "float32", "NONE"))
        self.assertEqual(runtime.weight_format({"weights": "nf4"}, "cuda"), ("nf4", "float16", "NF4"))
        for name in ("int8", "nf4", "float16", "unknown"):
            with self.assertRaises(ValueError):
                runtime.weight_format({"weights": name}, "cpu")

    def test_sun_places_a_float16_gpu_next_to_a_float32_cpu(self):
        gpu = Server("gpu", 1000, 50, 10, .01, {"c": .01})
        cpu = Server("cpu", 1000, 100, 20, .1, {"c": .01})
        placed = {p.node_id: p.end - p.start for p in cg_block_placement([gpu, cpu], 20, 1, ["c"])}
        self.assertEqual(placed, {"gpu": 16, "cpu": 8})
        # With the larger sizes: floor((2000 - 100*12) / (20*12)) = 3.
        self.assertEqual(suggest_request_target([gpu, cpu], 10, [50]), 3)


if __name__ == "__main__":
    unittest.main()
