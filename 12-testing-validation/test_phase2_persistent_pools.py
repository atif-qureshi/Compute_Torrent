"""Phase 2 Persistent Model Pool Manager, PetalsControl idempotency, and P0 scheduling tests."""
import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator" / "app"))

from model_pool_manager import ModelPoolManager, is_pool_prefix, pool_hash, shared_dht_prefix
from request_scheduler import RequestScheduler
from sun_optimizer import Server, cg_block_placement
from sun_runtime import sun_plan, calibration_key

pc_spec = importlib.util.spec_from_file_location(
    "petals_control", ROOT / "08-provider-node" / "05-desktop-app-shell" / "petals_control.py"
)
petals_control = importlib.util.module_from_spec(pc_spec)
sys.modules[pc_spec.name] = petals_control
pc_spec.loader.exec_module(petals_control)


class PersistentPoolTests(unittest.TestCase):
    def test_different_models_receive_separate_pools_and_shared_dht_namespace(self):
        mgr = ModelPoolManager(idle_ttl_seconds=60.0)
        plan = [{"node_id": "n1", "start": 0, "end": 12, "device": "cpu"}, {"node_id": "n2", "start": 12, "end": 24, "device": "cpu"}]
        p1, reused1 = mgr.get_or_create_pool(model_id="bigscience/bloom-560m", revision="a" * 40, layers=24, plan=plan)
        self.assertFalse(reused1)
        self.assertTrue(is_pool_prefix(p1.dht_prefix))
        self.assertEqual(p1.dht_prefix, shared_dht_prefix("bigscience/bloom-560m", "a" * 40))

        # Same model on idle peers -> reused
        p1_again, reused1_again = mgr.get_or_create_pool(model_id="bigscience/bloom-560m", revision="a" * 40, layers=24, plan=plan)
        self.assertTrue(reused1_again)
        self.assertIs(p1, p1_again)

        # Different model on idle peers -> separate pool ID & DHT prefix
        p2, reused2 = mgr.get_or_create_pool(model_id="TinyLlama/TinyLlama-1.1B-Chat-v1.0", revision="b" * 40, layers=22, plan=[
            {"node_id": "n1", "start": 0, "end": 11, "device": "cpu"},
            {"node_id": "n2", "start": 11, "end": 22, "device": "cpu"},
        ])
        self.assertFalse(reused2)
        self.assertNotEqual(p1.pool_id, p2.pool_id)
        self.assertNotEqual(p1.dht_prefix, p2.dht_prefix)

    def test_concurrent_sessions_share_pool_and_cannot_terminate_while_active(self):
        mgr = ModelPoolManager(idle_ttl_seconds=10.0)
        plan = [{"node_id": "n1", "start": 0, "end": 24, "device": "cpu"}]
        pool, _ = mgr.get_or_create_pool(model_id="m", revision="r" * 40, layers=24, plan=plan, now=100.0)
        mgr.mark_stage_serving(pool.pool_id, "n1", peer_id="12D3KooWTest")
        self.assertTrue(pool.is_healthy())

        mgr.acquire_session(pool.pool_id, "req-1", now=101.0)
        mgr.acquire_session(pool.pool_id, "req-2", now=102.0)

        # Cannot remove or reconfigure while active sessions exist
        with self.assertRaises(RuntimeError):
            mgr.remove_pool(pool.pool_id)
        with self.assertRaises(RuntimeError):
            mgr.get_or_create_pool(model_id="m", revision="r" * 40, layers=24, plan=[{"node_id": "n2", "start": 0, "end": 24, "device": "cpu"}])

        # Cancelling/finishing req-1 leaves req-2 intact and pool alive
        rem = mgr.release_session(pool.pool_id, "req-1", now=105.0)
        self.assertEqual(rem, 1)
        self.assertEqual(mgr.expired_idle_pools(now=200.0), [])

        # Releasing last session allows idle expiration after TTL
        rem2 = mgr.release_session(pool.pool_id, "req-2", now=106.0)
        self.assertEqual(rem2, 0)
        self.assertEqual(mgr.expired_idle_pools(now=110.0), [])
        expired = mgr.expired_idle_pools(now=120.0)
        self.assertEqual([p.pool_id for p in expired], [pool.pool_id])
        mgr.remove_pool(pool.pool_id)
        self.assertIsNone(mgr.get(pool.pool_id))

    def test_duplicate_peer_assignment_across_active_pools_is_blocked(self):
        mgr = ModelPoolManager()
        pool1, _ = mgr.get_or_create_pool(model_id="m1", revision="1" * 40, layers=12, plan=[{"node_id": "n1", "start": 0, "end": 12, "device": "cpu"}])
        mgr.acquire_session(pool1.pool_id, "req-1")
        with self.assertRaises(RuntimeError):
            mgr.get_or_create_pool(model_id="m2", revision="2" * 40, layers=12, plan=[{"node_id": "n1", "start": 0, "end": 12, "device": "cpu"}])

    def test_peer_disconnection_marks_pool_degraded_and_eligible_for_cleanup_when_idle(self):
        mgr = ModelPoolManager(idle_ttl_seconds=300.0)
        pool, _ = mgr.get_or_create_pool(model_id="m1", revision="1" * 40, layers=12, plan=[{"node_id": "n1", "start": 0, "end": 12, "device": "cpu"}], now=0.0)
        mgr.mark_stage_serving(pool.pool_id, "n1", peer_id="peer-1")
        mgr.acquire_session(pool.pool_id, "req-1", now=1.0)
        degraded = mgr.mark_peer_disconnected("n1")
        self.assertEqual(degraded.state, "degraded")
        # Not expired while req-1 is still active
        self.assertEqual(mgr.expired_idle_pools(now=2.0), [])
        mgr.release_session(pool.pool_id, "req-1", now=3.0)
        # Immediately eligible once active sessions drain
        self.assertEqual([p.pool_id for p in mgr.expired_idle_pools(now=3.0)], [pool.pool_id])


class PetalsControlPoolIdempotencyTests(unittest.TestCase):
    def test_reuse_persistent_container_and_ignore_per_request_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = petals_control.PetalsControl(tmp)
            pid = pool_hash("bigscience/bloom-560m", "a" * 40)
            prefix = "ct-pool-" + pid
            data = {
                "job_id": "a" * 32,
                "pool_id": pid,
                "persistent": True,
                "prefix": prefix,
                "spec": {"model_id": "bigscience/bloom-560m", "revision": "a" * 40},
                "stage": {"node_id": "n1", "start": 0, "end": 12, "device": "cpu"},
                "bootstrap": ["/ip4/127.0.0.1/tcp/31331/p2p/12D3KooWTest"],
            }
            with patch.object(ctrl, "_start") as mock_start, patch.object(ctrl, "_is_container_running", return_value=True), patch.object(petals_control, "command") as mock_cmd:
                res1 = ctrl.ensure_pool(data, "http://127.0.0.1:8001", 2, 4)
                self.assertEqual(res1["status"], "started")
                self.assertEqual(mock_start.call_count, 1)

                # Second request for the same pool reuses without calling _start or stop()!
                data2 = {**data, "job_id": "b" * 32}
                res2 = ctrl.ensure_pool(data2, "http://127.0.0.1:8001", 2, 4)
                self.assertEqual(res2["status"], "reused")
                self.assertEqual(mock_start.call_count, 1)

                # Per-request stop(job_id=...) must NOT terminate the persistent pool!
                ctrl.stop(job_id="b" * 32)
                self.assertTrue(ctrl.persistent)
                self.assertEqual(ctrl.pool_id, pid)
                mock_cmd.assert_not_called()

                # Explicit pool_id stop DOES terminate the pool
                ctrl.stop(pool_id=pid)
                self.assertFalse(ctrl.persistent)
                self.assertIsNone(ctrl.pool_id)

    def test_ephemeral_mode_remains_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctrl = petals_control.PetalsControl(tmp)
            data = {
                "job_id": "c" * 32,
                "prefix": "ct-" + "c" * 32,
                "spec": {"model_id": "bigscience/bloom-560m", "revision": "a" * 40},
                "stage": {"node_id": "n1", "start": 0, "end": 12, "device": "cpu"},
                "bootstrap": ["/ip4/127.0.0.1/tcp/31331/p2p/12D3KooWTest"],
            }
            with patch.object(ctrl, "_start") as mock_start:
                ctrl.start(data, "http://127.0.0.1:8001", 2, 4)
                self.assertFalse(ctrl.persistent)
                self.assertEqual(ctrl.job_id, "c" * 32)
                self.assertEqual(mock_start.call_count, 1)
                ctrl.stop(job_id="c" * 32)
                self.assertIsNone(ctrl.job_id)


class PlacementReservationConsistencyTests(unittest.TestCase):
    def test_sun_plan_and_online_allocator_use_identical_target_requests(self):
        now = time.time()
        spec = {"model_id": "bigscience/bloom-560m", "revision": "a" * 40, "layers": 8, "min_peers": 2, "max_peers": 4, "max_new_tokens": 8}
        peers = {}
        cal = {}
        for nid, rps in [("a", 40.0), ("b", 10.0)]:
            info = {
                "state": "idle", "client_ip": "10.0.0.2", "server_host": "10.0.0.1:8001", "network_mode": "LAN",
                "profile": {
                    "petals_enabled": True, "docker_ok": True, "petals_protocol_version": 1, "petals_network_revision": 2,
                    "free_ram_gb": 4, "memory_limit_gb": 4, "disk_free_gb": 10, "gpu_free_mib": 0, "cpu_limit": 2,
                    "petals_runtime_digest": "r1",
                    "petals_capacity": {
                        "model_id": spec["model_id"], "revision": spec["revision"], "source": "petals-native-v1",
                        "dtype": "float32", "quant_type": "none", "device": "cpu",
                        "block_bytes": 100_000_000, "cache_bytes_per_block": 10_000_000,
                        "available_bytes": 4 * 2**30, "reserve_bytes": 256 * 2**20,
                        "capacity_layers": 8, "inference_rps": rps, "measured_at": now,
                    },
                },
            }
            peers[nid] = info
            cal[calibration_key(spec, nid, info, "cpu")] = {
                "source": "gateway-stage-rpc-residual-v1", "estimated_round_trip_seconds": 0.01,
                "estimated_block_seconds": 1.0 / rps, "measured_at": now, "transport": "direct",
            }
        cap_fn = lambda s, i: (i["profile"]["petals_capacity"]["capacity_layers"], "cpu")
        nat_fn = lambda s, i: i["profile"]["petals_capacity"]
        plan, _ = sun_plan(spec, peers, cap_fn, nat_fn, cal, now=now, target_requests=3)

        sched = RequestScheduler(execution_mode="persistent")
        servers = [
            Server("a", 4 * 2**30 - 256 * 2**20, 100_000_000, 10_000_000, 1.0 / 40.0, {"coordinator": 0.01}, 8),
            Server("b", 4 * 2**30 - 256 * 2**20, 100_000_000, 10_000_000, 1.0 / 10.0, {"coordinator": 0.01}, 8),
        ]
        ok, route, _ = sched.try_reserve(
            request_id="req-sync", pool_key=("bigscience/bloom-560m", "a" * 40),
            plan=plan, servers=servers, layers=8, output_tokens=8, target_requests=3, now=now,
        )
        self.assertTrue(ok)
        self.assertEqual(
            [(s["node_id"], s["start"], s["end"]) for s in plan],
            [(s.node_id, s.start, s.end) for s in route.stages],
        )

    def test_coordinator_restart_recovery_orphan_pool_detection(self):
        # Fresh ModelPoolManager after restart has no active pools -> has_active_pool returns False
        # so reconcile_stale_sessions can safely clean up orphaned containers.
        fresh_mgr = ModelPoolManager()
        pid = pool_hash("bigscience/bloom-560m", "a" * 40)
        self.assertFalse(fresh_mgr.has_active_pool(pid))


if __name__ == "__main__":
    unittest.main()
