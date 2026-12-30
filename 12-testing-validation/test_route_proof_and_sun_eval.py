"""Tests for Planned vs. Actual DHT Route Proof (#8) and Sun Predicted vs. Actual Eval (#4)."""
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator" / "app"))
sys.path.insert(0, str(ROOT / "08-provider-node" / "06-petals-runtime"))

import generate_job
import sun_runtime


class RouteProofTests(unittest.TestCase):
    def test_exact_match_handles_both_relative_and_global_span_indices(self):
        plan = [
            {"node_id": "node-a", "peer_id": "12D3KooWPeerA", "start": 0, "end": 6, "transport": "direct"},
            {"node_id": "node-b", "peer_id": "12D3KooWPeerB", "start": 6, "end": 12, "transport": "direct"},
            {"node_id": "node-c", "peer_id": "12D3KooWPeerC", "start": 12, "end": 24, "transport": "wss"},
        ]
        # Stage 0 & 1 report relative 0-based indices; Stage 2 reports global [12, 24).
        sequences = [
            [SimpleNamespace(peer_id="12D3KooWPeerA", start=0, end=6, server_info=SimpleNamespace(throughput=4.2))],
            [SimpleNamespace(peer_id="12D3KooWPeerB", start=0, end=6, server_info=SimpleNamespace(throughput=3.9))],
            [SimpleNamespace(peer_id="12D3KooWPeerC", start=12, end=24, server_info=SimpleNamespace(throughput=5.1))],
        ]
        proof = generate_job.build_route_proof(plan, sequences)
        self.assertTrue(proof["all_stages_matched"])
        self.assertEqual(proof["mismatched_stages"], [])
        self.assertEqual(proof["stages"][1]["actual_spans"][0]["start"], 6)
        self.assertEqual(proof["stages"][1]["actual_spans"][0]["end"], 12)
        self.assertEqual(proof["stages"][2]["actual_spans"][0]["start"], 12)
        self.assertEqual(proof["stages"][2]["actual_spans"][0]["end"], 24)
        self.assertEqual(proof["stages"][0]["actual_spans"][0]["dht_throughput"], 4.2)

    def test_detects_peer_mismatch_and_layer_gap(self):
        plan = [
            {"node_id": "node-a", "peer_id": "12D3KooWPeerA", "start": 0, "end": 8},
            {"node_id": "node-b", "peer_id": "12D3KooWPeerB", "start": 8, "end": 16},
        ]
        sequences = [
            [SimpleNamespace(peer_id="12D3KooWWrongPeer", start=0, end=8)],
            [SimpleNamespace(peer_id="12D3KooWPeerB", start=0, end=6)],  # Missing layers 14-15
        ]
        proof = generate_job.build_route_proof(plan, sequences)
        self.assertFalse(proof["all_stages_matched"])
        self.assertEqual(len(proof["mismatched_stages"]), 2)
        self.assertFalse(proof["stages"][0]["peer_matched"])
        self.assertTrue(proof["stages"][0]["range_matched"])
        self.assertTrue(proof["stages"][1]["peer_matched"])
        self.assertFalse(proof["stages"][1]["range_matched"])


class SunPredictionVsActualTests(unittest.TestCase):
    def test_evaluates_sun_prediction_error_and_route_verification(self):
        job = {
            "id": "job1",
            "status": "completed",
            "plan": [
                {"node_id": "n1", "peer_id": "p1", "start": 0, "end": 12},
                {"node_id": "n2", "peer_id": "p2", "start": 12, "end": 24},
            ],
            "optimizer": {
                "algorithm": "sun_cg_bp_ws_rr_single_request",
                "requested_policy": "sun",
                "predicted_plan_valid": True,
                "estimated_per_token_seconds": 0.45,
                "baseline_estimated_per_token_seconds": 0.60,
            },
            "metrics": {
                "generated_tokens": 20,
                "distributed_generation_seconds": 10.0,  # 0.50 s/tok actual
                "prefill_latency_seconds": 1.0,
                "throughput_tokens_per_sec": 2.0,
                "stage_rpc_timings": [
                    {"node_id": "n1", "phase": "prefill", "blocks": 12, "seconds": 0.5},
                    {"node_id": "n2", "phase": "prefill", "blocks": 12, "seconds": 0.5},
                    {"node_id": "n1", "phase": "decode", "blocks": 12, "seconds": 0.22},
                    {"node_id": "n2", "phase": "decode", "blocks": 12, "seconds": 0.25},
                ],
            },
            "route_proof": {
                "all_stages_matched": True,
                "mismatched_stages": [],
                "stages": [],
            },
        }
        ev = sun_runtime.evaluate_plan_vs_actual(job)
        self.assertTrue(ev["route_verified"])
        self.assertEqual(ev["route_mismatch_count"], 0)
        self.assertAlmostEqual(ev["actual_per_token_seconds"], 0.5)
        self.assertAlmostEqual(ev["actual_decode_per_token_seconds"], 0.47)
        self.assertAlmostEqual(ev["per_token_error_seconds"], 0.05)
        self.assertAlmostEqual(ev["per_token_error_pct"], 10.0)
        self.assertTrue(ev["prediction_within_20pct"])
        self.assertAlmostEqual(ev["sun_vs_baseline_predicted_speedup_pct"], 25.0)
        self.assertAlmostEqual(ev["predicted_generation_seconds_for_actual_tokens"], 9.0)
        self.assertAlmostEqual(ev["generation_error_seconds"], 1.0)

    def test_shadow_comparison_used_when_cached_affinity_runs(self):
        job = {
            "id": "job2",
            "status": "completed",
            "plan": [{"node_id": "n1", "peer_id": "p1", "start": 0, "end": 24}],
            "optimizer": {
                "algorithm": "cached_layer_affinity",
                "requested_policy": "auto",
                "sun_shadow_comparison": {
                    "sun_estimated_per_token_seconds": 0.40,
                    "baseline_estimated_per_token_seconds": 0.50,
                },
            },
            "metrics": {
                "generated_tokens": 10,
                "distributed_generation_seconds": 5.0,
            },
            "route_proof": {
                "all_stages_matched": False,
                "mismatched_stages": [{"stage_index": 0}],
            },
        }
        ev = sun_runtime.evaluate_plan_vs_actual(job)
        self.assertFalse(ev["route_verified"])
        self.assertEqual(ev["route_mismatch_count"], 1)
        self.assertAlmostEqual(ev["executed_predicted_per_token_seconds"], 0.50)
        self.assertAlmostEqual(ev["per_token_error_pct"], 0.0)
        self.assertAlmostEqual(ev["sun_vs_baseline_predicted_speedup_pct"], 20.0)

    def test_prepare_sun_servers_labels_the_links_it_had_to_assume(self):
        now = 1_700_000_000.0
        spec = {"model_id": "HuggingFaceTB/SmolLM-1.7B", "revision": "rev1", "layers": 24, "min_peers": 2}
        peers = {
            f"n{i}": {
                "profile": {
                    "petals_runtime_digest": "sha256:abc",
                    "cpu_limit": 2,
                    "memory_limit_gb": 6.0,
                    "free_ram_gb": 6.0,
                },
                "client_ip": f"10.0.0.{i}",
                "server_host": "3.107.53.87",
                "network_mode": "WAN",
            }
            for i in range(1, 5)
        }
        cap_fn = lambda _s, _i: (8, "cpu")
        native_fn = lambda _s, _i: {
            "available_bytes": 6 * 2**30,
            "reserve_bytes": 512 * 2**20,
            "block_bytes": 200 * 2**20,
            "cache_bytes_per_block": 8 * 2**20,
            "inference_rps": 50.0,
        }
        # Calibrate only n1 & n2; n3 & n4 joined later and were never measured
        cal = {}
        for nid in ("n1", "n2"):
            k = sun_runtime.calibration_key(spec, nid, peers[nid], "cpu")
            cal[k] = {
                "measured_at": now - 10,
                "estimated_round_trip_seconds": 0.02,
                "estimated_block_seconds": 0.02,
                "source": "gateway-stage-rpc-residual-v1",
                "transport": "wss",
            }
        servers, devices, _, evidence = sun_runtime.prepare_sun_servers(spec, peers, cap_fn, native_fn, cal, now=now)
        self.assertEqual(sorted(s.node_id for s in servers), ["n1", "n2", "n3", "n4"])
        self.assertEqual(sorted(n for n, e in evidence.items() if e.get("assumed")), ["n3", "n4"])
        self.assertEqual(devices["n1"], "cpu")

        # When fewer than min_peers are calibrated, CalibrationUnavailable is raised
        only_one = {next(iter(cal)): next(iter(cal.values()))}
        with self.assertRaises(sun_runtime.CalibrationUnavailable):
            sun_runtime.prepare_sun_servers(spec, peers, cap_fn, native_fn, only_one, now=now)


if __name__ == "__main__":
    unittest.main()
