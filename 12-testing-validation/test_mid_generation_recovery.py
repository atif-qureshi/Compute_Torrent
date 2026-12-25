"""Tests for Mid-Generation Provider Failure Recovery & Checkpointed KV Resume (#7)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "08-provider-node" / "06-petals-runtime"))
sys.path.insert(0, str(ROOT / "orchestrator" / "app"))

import generate_job
from fault_tolerance import FailureDetectionManager, RecoveryPolicy, find_replica_for_stage
from model_pool_manager import ModelPoolManager


class MidGenerationRecoveryTests(unittest.TestCase):
    def test_prepare_resume_state_rebuilds_prefill_without_losing_tokens(self):
        prefill, resumed, remaining = generate_job.prepare_resume_state(
            prompt_ids=[10, 20, 30],
            max_new_tokens=16,
            resume_from_token_ids=[101, 102, 103, 104, 105],
        )
        self.assertEqual(prefill, [10, 20, 30, 101, 102, 103, 104, 105])
        self.assertEqual(resumed, [101, 102, 103, 104, 105])
        self.assertEqual(remaining, 11)

    def test_prepare_resume_state_clamps_if_already_at_limit(self):
        prefill, resumed, remaining = generate_job.prepare_resume_state(
            prompt_ids=[1, 2],
            max_new_tokens=4,
            resume_from_token_ids=[5, 6, 7, 8, 9],
        )
        self.assertEqual(resumed, [5, 6, 7, 8])
        self.assertEqual(prefill, [1, 2, 5, 6, 7, 8])
        self.assertEqual(remaining, 0)

    def test_find_replica_prefers_serving_pool_replica_over_cold_spare(self):
        pm = ModelPoolManager()
        pool, _ = pm.get_or_create_pool(
            model_id="HuggingFaceTB/SmolLM-1.7B",
            revision="a" * 40,
            layers=24,
            plan=[
                {"node_id": "n1", "start": 0, "end": 12, "device": "cpu"},
                {"node_id": "n2", "start": 12, "end": 24, "device": "cpu"},
            ],
        )
        pm.mark_stage_serving(pool.pool_id, "n1", peer_id="peer1")
        pm.mark_stage_serving(pool.pool_id, "n2", peer_id="peer2")
        pm.add_replica_stage(pool.pool_id, "n3-replica", 12, 24, device="cpu", peer_id="peer3")

        health = FailureDetectionManager()
        health.record_heartbeat("n1")
        health.record_disconnect("n2", reason="disconnected_during_inference")
        health.record_heartbeat("n3-replica")
        health.record_heartbeat("n4-spare")

        rep = find_replica_for_stage(
            pool,
            "n2",
            12,
            24,
            peers_info={"n4-spare": {"busy": False, "state": "idle", "profile": {}}},
            health_mgr=health,
            excluded_nodes={"n1"},
        )
        self.assertIsNotNone(rep)
        self.assertEqual(rep["node_id"], "n3-replica")
        self.assertTrue(rep["reused_replica"])
        self.assertEqual(rep["peer_id"], "peer3")

    def test_recovery_policy_excludes_failed_nodes_and_caps_retries(self):
        policy = RecoveryPolicy(max_retries=2, base_backoff_seconds=0.1)
        ok1, b1, _ = policy.begin_attempt("j1", failed_node_id="n2", error_message="Layer provider disconnected")
        ok2, b2, _ = policy.begin_attempt("j1", failed_node_id="n3", error_message="Layer provider disconnected")
        ok3, _, reason3 = policy.begin_attempt("j1", failed_node_id="n4", error_message="Layer provider disconnected")
        self.assertTrue(ok1 and ok2)
        self.assertGreater(b2, b1)
        self.assertFalse(ok3)
        self.assertEqual(reason3, "retry_limit_exceeded")
        self.assertEqual(policy.excluded_nodes("j1"), {"n2", "n3", "n4"})


if __name__ == "__main__":
    unittest.main()
