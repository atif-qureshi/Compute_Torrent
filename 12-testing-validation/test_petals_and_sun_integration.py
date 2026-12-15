"""Focused unit tests verifying Petals Appendix D load balancing and Sun et al. Eq. 8 bridge."""
import importlib.util
import math
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator" / "app"))

from sun_optimizer import (
    Infeasible,
    OnlineAllocator,
    Placement,
    Server,
    Session,
    cache_wait,
    cg_block_placement,
    cg_bprr,
    performance_bounds,
    shortest_route,
    suggest_request_target,
)
from sun_runtime import CalibrationUnavailable, calibration_key, record_calibration, sun_plan

from shard_metadata import build_shard_manifest, extract_layer_index, stage_shard_info
from request_scheduler import RequestScheduler

spec = importlib.util.spec_from_file_location("layer_planner", ROOT / "05-allocator-churn" / "layer_planner.py")
layer_planner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = layer_planner
spec.loader.exec_module(layer_planner)

pc_spec = importlib.util.spec_from_file_location(
    "petals_control", ROOT / "08-provider-node" / "05-desktop-app-shell" / "petals_control.py"
)
petals_control = importlib.util.module_from_spec(pc_spec)
sys.modules[pc_spec.name] = petals_control
pc_spec.loader.exec_module(petals_control)


def _mock_capacity(model_spec, info):
    profile = info["profile"]
    cap = int(profile["petals_capacity"]["capacity_layers"])
    return cap, profile["petals_capacity"]["device"]


def _mock_native(model_spec, info):
    return info["profile"].get("petals_capacity")


def _peer(node, rps=10.0, capacity_layers=12, memory_gb=4, now=None):
    now = time.time() if now is None else now
    model_id = "bigscience/bloom-560m"
    revision = "a" * 40
    return {
        "state": "idle",
        "client_ip": "192.168.1.5",
        "server_host": "192.168.1.7:8001",
        "network_mode": "LAN",
        "profile": {
            "petals_enabled": True,
            "docker_ok": True,
            "petals_protocol_version": 1,
            "petals_network_revision": 2,
            "free_ram_gb": memory_gb,
            "memory_limit_gb": memory_gb,
            "disk_free_gb": 10,
            "gpu_free_mib": 0,
            "cpu_limit": 2,
            "petals_runtime_digest": "runtime-v1",
            "petals_capacity": {
                "model_id": model_id,
                "revision": revision,
                "source": "petals-native-v1",
                "dtype": "float32",
                "quant_type": "none",
                "device": "cpu",
                "block_bytes": 100_000_000,
                "cache_bytes_per_block": 1_000_000,
                "available_bytes": memory_gb * 2**30,
                "reserve_bytes": 256 * 2**20,
                "capacity_layers": capacity_layers,
                "inference_rps": rps,
                "measured_at": now,
            },
        },
    }


class PetalsAppendixDTests(unittest.TestCase):
    def test_lexicographic_sorted_beats_arithmetic_mean(self):
        # Block 0 has throughput 0 (dead bottleneck). Interval [0,4) has sorted [0, 100, 100, 100] (mean 75).
        # Interval [1,5) has sorted [70, 70, 70, 100] (mean 77.5).
        # Even worse: [4,8) has sorted [70, 70, 70, 70] (mean 70).
        # Arithmetic mean would pick [4,8) and leave block 0 DEAD (throughput 0)!
        # Petals Appendix D Eq. (1) must pick [0,4).
        throughput = [0.0, 100.0, 100.0, 100.0, 70.0, 70.0, 70.0, 70.0]
        self.assertEqual(layer_planner.choose_underprovisioned_interval(8, throughput, 4), (0, 4))

    def test_tie_breaks_leftmost(self):
        throughput = [10.0, 10.0, 10.0, 10.0, 10.0, 10.0]
        self.assertEqual(layer_planner.choose_underprovisioned_interval(6, throughput, 3), (0, 3))

    def test_covers_multiple_minimums_first(self):
        # [2,5) covers two 1.0 bottlenecks; [0,3) covers only one.
        throughput = [5.0, 5.0, 1.0, 1.0, 5.0, 5.0]
        self.assertEqual(layer_planner.choose_underprovisioned_interval(6, throughput, 3), (1, 4))

    def test_rebalance_threshold_20_percent(self):
        self.assertTrue(layer_planner.should_rebalance(0.0, 5.0))
        self.assertFalse(layer_planner.should_rebalance(10.0, 11.9))
        self.assertTrue(layer_planner.should_rebalance(10.0, 12.0))
        self.assertFalse(layer_planner.should_rebalance(10.0, 0.0))

    def test_low_latency_chain_preserves_contiguous_order(self):
        servers = [
            {"peer_id": "a", "start_layer": 0, "end_layer": 4, "compute_ms_per_layer": 5.0},
            {"peer_id": "b", "start_layer": 4, "end_layer": 8, "compute_ms_per_layer": 5.0},
            {"peer_id": "slow", "start_layer": 4, "end_layer": 8, "compute_ms_per_layer": 50.0},
        ]
        rtt = {("a", "b"): 2.0, ("a", "slow"): 1.0}
        self.assertEqual(
            layer_planner.choose_low_latency_chain(8, servers, rtt, client_rtt_ms={"a": 1.0}),
            ["a", "b"],
        )


class SunRuntimePrefillAndGuardTests(unittest.TestCase):
    def test_record_calibration_learns_prefill_linear_fit(self):
        now = time.time()
        model_spec = {"model_id": "bigscience/bloom-560m", "revision": "a" * 40, "layers": 12}
        peers = {"a": _peer("a", rps=50.0, now=now)}
        key = calibration_key(model_spec, "a", peers["a"], "cpu")
        previous = {
            key: {
                "observations": [{"blocks": 2, "rpc_seconds": 0.05, "measured_at": now - 1, "transport": "direct"}],
                "prefill_observations": [{"blocks": 2, "rpc_seconds": 0.14, "measured_at": now - 1, "transport": "direct"}],
            }
        }
        job = {
            "id": "job1",
            "spec": model_spec,
            "status": "completed",
            "plan": [{"node_id": "a", "start": 0, "end": 4, "device": "cpu", "transport": "direct"}],
            "metrics": {
                "stage_rpc_timings": (
                    [{"node_id": "a", "blocks": 4, "phase": "decode", "seconds": 0.09} for _ in range(4)]
                    + [{"node_id": "a", "blocks": 4, "phase": "prefill", "seconds": 0.24}]
                )
            },
        }
        out = record_calibration(job, peers, _mock_native, now=now, previous_records=previous)
        rec = out[key]
        self.assertEqual(rec["source"], "gateway-stage-linear-fit-v1")
        self.assertAlmostEqual(rec["estimated_prefill_block_seconds"], 0.05)
        self.assertAlmostEqual(rec["estimated_prefill_round_trip_seconds"], 0.04)

    def test_sun_plan_uses_eq8_when_prefill_available_and_guards_baseline_key(self):
        now = time.time()
        model_spec = {"model_id": "bigscience/bloom-560m", "revision": "a" * 40, "layers": 8, "min_peers": 2, "max_peers": 4, "max_new_tokens": 4}
        peers = {
            "a": _peer("a", rps=20.0, capacity_layers=8, now=now),
            "b": _peer("b", rps=10.0, capacity_layers=8, now=now),
        }
        cal = {}
        for node, info in peers.items():
            key = calibration_key(model_spec, node, info, "cpu")
            cal[key] = {
                "source": "gateway-stage-linear-fit-v1",
                "estimated_round_trip_seconds": 0.01,
                "estimated_block_seconds": 0.02 if node == "a" else 0.05,
                "estimated_prefill_round_trip_seconds": 0.02,
                "estimated_prefill_block_seconds": 0.08 if node == "a" else 0.20,
                "measured_at": now,
                "transport": "direct",
            }
        # Baseline plan includes an unknown/skipped node -> must NOT raise KeyError!
        baseline_with_skipped = [{"node_id": "skipped_node", "start": 0, "end": 4}, {"node_id": "b", "start": 4, "end": 8}]
        plan, diag = sun_plan(model_spec, peers, _mock_capacity, _mock_native, cal, now=now, baseline_plan=baseline_with_skipped)
        self.assertTrue(diag["include_prefill_eq8"])
        self.assertEqual(diag["objective"], "estimated_total_per_token_latency_eq8")
        self.assertNotIn("baseline_estimated_per_token_seconds", diag)
        self.assertEqual(plan[0]["start"], 0)
        self.assertEqual(plan[-1]["end"], 8)

        # With matching baseline nodes, apples-to-apples Eq. 8 comparison is populated.
        baseline_valid = [{"node_id": "a", "start": 0, "end": 4}, {"node_id": "b", "start": 4, "end": 8}]
        _, diag2 = sun_plan(model_spec, peers, _mock_capacity, _mock_native, cal, now=now, baseline_plan=baseline_valid)
        self.assertIn("baseline_estimated_per_token_seconds", diag2)
        self.assertLessEqual(diag2["estimated_per_token_seconds"], diag2["baseline_estimated_per_token_seconds"])


class SunOptimizerCoreTests(unittest.TestCase):
    def test_cg_bp_and_ws_rr(self):
        peers = [Server("fast", 60, 10, 2, 0.01, {"c": 0.02}), Server("medium", 36, 10, 2, 0.02, {"c": 0.02}), Server("slow", 48, 10, 2, 0.03, {"c": 0.02})]
        p = cg_block_placement(peers, 6, 1, ["c"])
        self.assertEqual([(x.node_id, x.start, x.end) for x in p], [("fast", 0, 5), ("medium", 3, 6), ("slow", 0, 4)])
        route = shortest_route(peers, p, 6, "c", 10, {"fast": [Session("busy", 5, 100)]}, 0, waiting=True)
        self.assertEqual(route.stages[0].start, 0)
        self.assertEqual(route.stages[-1].end, 6)

    def test_prefill_eq8_and_bounds(self):
        s = Server("a", 100, 10, 2, 0.1, {"c": 0.2}, prefill_seconds=0.4, prefill_latency={"c": 1.0})
        self.assertAlmostEqual(s.edge_seconds("c", 2, 4, True), ((1.0 + 0.8) + 3 * (0.2 + 0.2)) / 4)
        self.assertEqual(suggest_request_target([Server("a", 1000, 10, 2, 0.01, {"c": 0.02})], 4, [2, 2, 2]), 2)
        b = performance_bounds([Server(str(i), 6, 2, 1, 1, {"c": 10}) for i in range(4)], 2, {"c": 4})
        self.assertLessEqual(b["lower_bound_seconds"], 12)
        self.assertGreaterEqual(b["upper_bound_seconds"], 22)

    def test_online_allocator_reserves_real_memory(self):
        alloc = OnlineAllocator([Server("a", 48, 10, 2, 0.01, {"c": 0.02})], 4)
        self.assertTrue(alloc.admit("r1", "c", 10, 0)[1])
        self.assertFalse(alloc.admit("r2", "c", 10, 100)[1])
        with self.assertRaises(RuntimeError):
            alloc.reconfigure([Server("a", 48, 10, 2, 0.01, {"c": 0.02})])
        alloc.complete("r1")
        self.assertTrue(alloc.admit("r2", "c", 10, 100)[1])


class ShardMetadataAndProgressTests(unittest.TestCase):
    def test_extract_layer_index_supports_standard_architectures(self):
        self.assertEqual(extract_layer_index("transformer.h.0.self_attention.dense.weight"), 0)
        self.assertEqual(extract_layer_index("model.layers.17.mlp.down_proj.weight"), 17)
        self.assertEqual(extract_layer_index("gpt_neox.layers.5.attention.dense.bias"), 5)
        self.assertIsNone(extract_layer_index("transformer.word_embeddings.weight"))
        self.assertIsNone(extract_layer_index("lm_head.weight"))

    def test_sharded_manifest_uses_exact_uneven_sizes_not_equal_division(self):
        siblings = [
            {"rfilename": "model-00001-of-00003.safetensors", "size": 1000},
            {"rfilename": "model-00002-of-00003.safetensors", "size": 5000},
            {"rfilename": "model-00003-of-00003.safetensors", "size": 2500},
            {"rfilename": "model.safetensors.index.json", "size": 400},
        ]
        index = {
            "weight_map": {
                "model.embed_tokens.weight": "model-00001-of-00003.safetensors",
                "model.layers.0.self_attn.q_proj.weight": "model-00001-of-00003.safetensors",
                "model.layers.1.self_attn.q_proj.weight": "model-00002-of-00003.safetensors",
                "model.layers.2.self_attn.q_proj.weight": "model-00002-of-00003.safetensors",
                "model.layers.3.self_attn.q_proj.weight": "model-00003-of-00003.safetensors",
                "lm_head.weight": "model-00003-of-00003.safetensors",
            }
        }
        manifest = build_shard_manifest(siblings, index, index_file="model.safetensors.index.json", fmt="safetensors")
        self.assertTrue(manifest["sharded"])
        self.assertEqual(manifest["total_bytes"], 8500)

        stage_a = stage_shard_info(manifest, 0, 1)
        self.assertEqual(stage_a["expected_shards"], ["model-00001-of-00003.safetensors"])
        self.assertEqual(stage_a["expected_bytes"], 1000)

        stage_b = stage_shard_info(manifest, 1, 3)
        self.assertEqual(stage_b["expected_shards"], ["model-00002-of-00003.safetensors"])
        self.assertEqual(stage_b["expected_bytes"], 5000)

        stage_c = stage_shard_info(manifest, 2, 4)
        self.assertEqual(
            stage_c["expected_shards"],
            ["model-00002-of-00003.safetensors", "model-00003-of-00003.safetensors"],
        )
        self.assertEqual(stage_c["expected_bytes"], 7500)

    def test_unsharded_repo_reports_honest_single_file_size(self):
        siblings = [{"rfilename": "model.safetensors", "size": 1_118_000_000}]
        manifest = build_shard_manifest(siblings)
        self.assertFalse(manifest["sharded"])
        info = stage_shard_info(manifest, 0, 6)
        self.assertFalse(info["sharded"])
        self.assertEqual(info["expected_shards"], ["model.safetensors"])
        self.assertEqual(info["expected_bytes"], 1_118_000_000)

    def test_compute_stage_progress_uses_downloaded_and_cached_bytes(self):
        # Fresh partial download on a sharded node (1000 / 4000 = 25%, NOT vs full model 10000)
        p = petals_control.compute_stage_progress(
            phase="loading",
            downloaded_bytes=1000,
            expected_bytes=4000,
            weights_bytes=10000,
            cached_bytes=0,
            speed_bps=500,
            expected_shards=["model-00001-of-00003.safetensors"],
            sharded=True,
        )
        self.assertEqual(p["total_bytes"], 4000)
        self.assertEqual(p["downloaded_bytes"], 1000)
        self.assertEqual(p["percent"], 25)
        self.assertTrue(p["sharded"])
        self.assertNotIn("from_cache", p)

        # Already cached shard
        cached = petals_control.compute_stage_progress(
            phase="serving",
            downloaded_bytes=4000,
            expected_bytes=4000,
            weights_bytes=10000,
            cached_bytes=4000,
            expected_shards=["model-00001-of-00003.safetensors"],
            sharded=True,
        )
        self.assertEqual(cached["percent"], 100)
        self.assertTrue(cached["from_cache"])
        self.assertEqual(cached["cached_bytes"], 4000)

        # Backward-compatible fallback when expected_bytes is absent
        legacy = petals_control.compute_stage_progress(
            phase="loading",
            downloaded_bytes=2500,
            expected_bytes=0,
            weights_bytes=10000,
        )
        self.assertEqual(legacy["total_bytes"], 10000)
        self.assertEqual(legacy["percent"], 25)
        self.assertNotIn("expected_shards", legacy)


class RequestSchedulerTests(unittest.TestCase):
    def _servers(self):
        # 4 layers, block=10, cache=2, memory=64 -> with 4 blocks (40 bytes), 24 bytes free = 3 concurrent 4-block sessions!
        return [
            Server("p1", 64, 10, 2, 0.01, {"coordinator": 0.02}),
            Server("p2", 64, 10, 2, 0.02, {"coordinator": 0.02}),
        ]

    def test_phase1_ephemeral_queues_conflicting_peers_and_allows_disjoint_peers(self):
        sched = RequestScheduler(execution_mode="ephemeral")
        servers = self._servers()
        pool = ("bigscience/bloom-560m", "a" * 40)

        # Request 1 reserves p1
        ok1, _, wait1 = sched.try_reserve(
            request_id="req1",
            pool_key=pool,
            plan=[{"node_id": "p1", "start": 0, "end": 4}],
            servers=[servers[0]],
            layers=4,
            output_tokens=16,
            now=100.0,
        )
        self.assertTrue(ok1)
        self.assertEqual(wait1, 0.0)

        # Request 2 on disjoint peer p2 runs concurrently!
        ok2, _, _ = sched.try_reserve(
            request_id="req2",
            pool_key=pool,
            plan=[{"node_id": "p2", "start": 0, "end": 4}],
            servers=[servers[1]],
            layers=4,
            output_tokens=16,
            now=100.0,
        )
        self.assertTrue(ok2)

        # Request 3 needing busy p1 is rejected from immediate reserve & queued with wait > 0
        ok3, _, wait3 = sched.try_reserve(
            request_id="req3",
            pool_key=pool,
            plan=[{"node_id": "p1", "start": 0, "end": 4}],
            servers=[servers[0]],
            layers=4,
            output_tokens=16,
            now=100.0,
        )
        self.assertFalse(ok3)
        self.assertGreater(wait3, 0.0)
        pos = sched.enqueue({"job": {"id": "req3"}, "extra_catalog": {}})
        self.assertEqual(pos, 1)

        # Duplicate reservation on active request is rejected
        with self.assertRaises(ValueError):
            sched.try_reserve(
                request_id="req1",
                pool_key=pool,
                plan=[{"node_id": "p1", "start": 0, "end": 4}],
            )

        # Release req1 -> req3 can now be popped & reserved
        sched.release("req1")
        popped = sched.pop_queued()
        self.assertEqual(popped["job"]["id"], "req3")
        ok3_retry, _, _ = sched.try_reserve(
            request_id="req3",
            pool_key=pool,
            plan=[{"node_id": "p1", "start": 0, "end": 4}],
            servers=[servers[0]],
            layers=4,
            output_tokens=16,
            now=105.0,
        )
        self.assertTrue(ok3_retry)

    def test_phase2_persistent_shares_kv_cache_up_to_memory_budget_and_enforces_limit(self):
        sched = RequestScheduler(execution_mode="persistent")
        # 4 layers, block=10, cache=2, memory=56 -> 4*10=40 block bytes, 16 bytes free = max 2 concurrent 4-block sessions
        srv = [Server("p1", 56, 10, 2, 0.01, {"coordinator": 0.02})]
        pool = ("bigscience/bloom-560m", "a" * 40)

        ok1, r1, _ = sched.try_reserve(
            request_id="r1", pool_key=pool, plan=[{"node_id": "p1", "start": 0, "end": 4}],
            servers=srv, layers=4, output_tokens=10, target_requests=2, now=0.0,
        )
        ok2, r2, _ = sched.try_reserve(
            request_id="r2", pool_key=pool, plan=[{"node_id": "p1", "start": 0, "end": 4}],
            servers=srv, layers=4, output_tokens=10, target_requests=2, now=0.0,
        )
        self.assertTrue(ok1 and ok2)
        self.assertIsNotNone(r1)
        self.assertIsNotNone(r2)

        # 3rd concurrent request exceeds KV-cache budget -> WS-RR reports wait > 0 and does NOT over-allocate!
        ok3, r3, wait3 = sched.try_reserve(
            request_id="r3", pool_key=pool, plan=[{"node_id": "p1", "start": 0, "end": 4}],
            servers=srv, layers=4, output_tokens=10, target_requests=2, now=0.0,
        )
        self.assertFalse(ok3)
        self.assertGreater(wait3, 0.0)
        self.assertEqual(sched.snapshot()["active_count"], 2)

        # Complete r1 -> r3 is admitted immediately
        sched.release("r1")
        ok3_after, _, _ = sched.try_reserve(
            request_id="r3", pool_key=pool, plan=[{"node_id": "p1", "start": 0, "end": 4}],
            servers=srv, layers=4, output_tokens=10, target_requests=2, now=1.0,
        )
        self.assertTrue(ok3_after)

    def test_cancel_queued_removes_only_target_request(self):
        sched = RequestScheduler(execution_mode="ephemeral")
        sched.enqueue({"job": {"id": "q1"}})
        sched.enqueue({"job": {"id": "q2"}})
        removed = sched.cancel_queued("q1")
        self.assertEqual(removed["job"]["id"], "q1")
        self.assertEqual(sched.snapshot()["queued_request_ids"], ["q2"])


if __name__ == "__main__":
    unittest.main()
