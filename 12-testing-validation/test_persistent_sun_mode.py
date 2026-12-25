"""Tests for Persistent Sun Multi-Request Mode (#5)."""
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator" / "app"))

from request_scheduler import RequestScheduler
from sun_optimizer import Server, Session
from sun_runtime import calibration_key, sun_plan


def _make_peer(rps, blocks_cap=24, mem_gb=8.0, digest="rt-digest-1", now=None):
    now = time.time() if now is None else now
    return {
        "busy": False,
        "state": "idle",
        "client_ip": "10.0.0.2",
        "server_host": "10.0.0.1",
        "network_mode": "LAN",
        "profile": {
            "petals_enabled": True,
            "docker_ok": True,
            "petals_protocol_version": 1,
            "petals_network_revision": 2,
            "petals_capacity_protocol": 2,
            "petals_runtime_digest": digest,
            "free_ram_gb": mem_gb,
            "memory_limit_gb": mem_gb,
            "disk_free_gb": 40.0,
            "gpu_free_mib": 0,
            "cpu_limit": 2,
            "petals_capacity": {
                "model_id": "HuggingFaceTB/SmolLM-1.7B",
                "revision": "a" * 40,
                "device": "cpu",
                "dtype": "float32",
                "quant_type": "none",
                "source": "petals-native-v1",
                "block_bytes": 250 * 1024 * 1024,
                "cache_bytes_per_block": 32 * 1024 * 1024,
                "available_bytes": int(mem_gb * 1024**3),
                "reserve_bytes": 256 * 1024 * 1024,
                "capacity_layers": blocks_cap,
                "inference_rps": rps,
                "measured_at": now,
                "adapter_id": "petals-llama-v1",
                "model_type": "llama",
                "architecture_layers": 24,
                "architecture_hidden_size": 2048,
                "attention_heads": 32,
                "kv_groups": 1,
                "kv_heads": 32,
                "head_dim": 64,
            },
        },
    }


def _cap_fn(spec, info):
    return int(info["profile"]["petals_capacity"]["capacity_layers"]), "cpu"


def _native_fn(spec, info):
    return info["profile"]["petals_capacity"]


class PersistentSunModeTests(unittest.TestCase):
    def test_sun_plan_persistent_mode_scales_memory_for_target_requests(self):
        now = time.time()
        spec = {
            "model_id": "HuggingFaceTB/SmolLM-1.7B",
            "revision": "a" * 40,
            "layers": 24,
            "hidden_size": 2048,
            "min_peers": 2,
            "max_peers": 4,
            "max_new_tokens": 32,
        }
        peers = {
            "n1": _make_peer(2.5, now=now),
            "n2": _make_peer(2.0, now=now),
            "n3": _make_peer(1.5, now=now),
        }
        cal = {
            calibration_key(spec, nid, info, "cpu"): {
                "source": "gateway-stage-rpc-residual-v1",
                "estimated_round_trip_seconds": 0.02,
                "measured_at": now,
                "transport": "direct",
            }
            for nid, info in peers.items()
        }
        plan, diag = sun_plan(
            spec, peers, _cap_fn, _native_fn, cal, now=now, target_requests=4, persistent=True
        )
        self.assertEqual(diag["algorithm"], "sun_cg_bp_ws_rr_persistent")
        self.assertEqual(diag["execution_mode"], "persistent")
        self.assertEqual(diag["target_requests"], 4)
        self.assertIn("persistent shared pool", diag["materialization"])
        self.assertTrue(all(st["allocation_basis"] == "sun_cg_bp_ws_rr_persistent" for st in plan))
        first_node = plan[0]["node_id"]
        mem_info = diag["memory_utilization_by_node"][first_node]
        self.assertEqual(mem_info["reserved_cache_bytes_target_r"], 4 * mem_info["cache_bytes"])

    def test_scheduler_active_sessions_for_pool_tracks_concurrent_reservations(self):
        sched = RequestScheduler(execution_mode="persistent")
        pool_key = ("HuggingFaceTB/SmolLM-1.7B", "a" * 40)
        servers = [
            Server("n1", 4000, 100, 50, 0.1, {"coordinator": 0.01}, 12),
            Server("n2", 4000, 100, 50, 0.1, {"coordinator": 0.01}, 12),
        ]
        plan = [
            {"node_id": "n1", "start": 0, "end": 12},
            {"node_id": "n2", "start": 12, "end": 24},
        ]
        now = time.time()
        ok1, _, _ = sched.try_reserve(
            request_id="req1", pool_key=pool_key, plan=plan, servers=servers, layers=24, target_requests=3, now=now
        )
        ok2, _, _ = sched.try_reserve(
            request_id="req2", pool_key=pool_key, plan=plan, servers=servers, layers=24, target_requests=3, now=now
        )
        self.assertTrue(ok1 and ok2)
        sessions = sched.active_sessions_for_pool(pool_key)
        self.assertEqual(len(sessions["n1"]), 2)
        self.assertEqual(len(sessions["n2"]), 2)
        sched.release("req1")
        self.assertEqual(len(sched.active_sessions_for_pool(pool_key)["n1"]), 1)


if __name__ == "__main__":
    unittest.main()
