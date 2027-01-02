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


class ReplacementChainTests(unittest.TestCase):
    """Petals, algorithm 3: the best chain of servers for the missing layers."""

    def setUp(self):
        from model_pool_manager import ModelPoolManager
        self.pools = ModelPoolManager()
        plan = [dict(node_id="a", start=0, end=4), dict(node_id="lost", start=4, end=12)]
        self.pool, _ = self.pools.get_or_create_pool(model_id="m", revision="r", layers=12, plan=plan)

    def copy(self, node, start, end):
        self.pools.add_replica_stage(self.pool.pool_id, node, start, end, peer_id="peer-" + node)

    def chain(self, spares=None, **options):
        from fault_tolerance import find_replacement_chain
        found = find_replacement_chain(self.pool, "lost", 4, 12, peers_info={n: dict(cap=c) for n, c in (spares or {}).items()},
                                       capacity_fn=lambda _, info: (info["cap"], "cpu"), spec={}, excluded_nodes={"a"}, **options)
        return found and [(p["node_id"], p["start"], p["end"], p["reused_replica"]) for p in found]

    def test_two_loaded_copies_share_the_range(self):
        self.copy("left", 2, 9), self.copy("right", 7, 12)
        found = self.chain({"spare": 12})
        self.assertEqual([(n, loaded) for n, _, _, loaded in found], [("left", True), ("right", True)])
        self.assertEqual((found[0][1], found[1][2]), (4, 12))
        self.assertEqual(found[0][2], found[1][1])

    def test_only_the_uncovered_layers_are_loaded(self):
        self.copy("right", 7, 12)
        self.assertEqual(self.chain({"spare": 12}), [("spare", 4, 7, False), ("right", 7, 12, True)])

    def test_small_spares_join_when_none_has_room_for_everything(self):
        self.assertEqual(self.chain({"x": 5, "y": 4}), [("x", 4, 9, False), ("y", 9, 12, False)])
        self.assertIsNone(self.chain({"x": 4, "y": 3}))

    def test_smallest_sufficient_spare_is_used(self):
        self.assertEqual(self.chain({"big": 12, "fits": 8, "small": 7}), [("fits", 4, 12, False)])

    def test_fastest_copy_wins_and_a_full_one_is_skipped(self):
        for node in ("fast", "full", "slow"):
            self.copy(node, 4, 12)
        seconds = dict(fast=.1, full=float("inf"), slow=.5)
        self.assertEqual(self.chain(cost_fn=lambda n, blocks: seconds[n] * blocks), [("fast", 4, 12, True)])
        seconds["fast"] = .9
        self.assertEqual(self.chain(cost_fn=lambda n, blocks: seconds[n] * blocks), [("slow", 4, 12, True)])

    def test_idle_copy_of_other_layers_moves_only_when_nothing_else_is_left(self):
        self.copy("idle", 0, 4)
        idle = {"idle": dict(cap=8)}
        self.assertEqual(self.chain({"spare": 8}, movable=idle), [("spare", 4, 12, False)])
        self.assertEqual(self.chain(movable=idle), [("idle", 4, 12, False)])


class BanTests(unittest.TestCase):
    def test_ban_is_temporary_and_doubles(self):
        policy = RecoveryPolicy(ban_seconds=60)
        policy.begin_attempt("j", failed_node_id="n", error_message="x", now=0)
        self.assertEqual((policy.excluded_nodes("j", now=59), policy.excluded_nodes("j", now=61)), ({"n"}, set()))
        policy.begin_attempt("j", failed_node_id="n", error_message="x", now=100)
        self.assertEqual((policy.excluded_nodes("j", now=219), policy.excluded_nodes("j", now=221)), ({"n"}, set()))

    def test_survived_losses_do_not_add_up_to_the_limit(self):
        policy = RecoveryPolicy(max_retries=1, max_recovery_duration_seconds=10)
        for turn in range(8):
            self.assertTrue(policy.begin_attempt("j", failed_node_id=f"n{turn}", error_message="x", now=turn * 1000)[0])
            policy.recovered("j")

    def test_provider_out_of_memory_is_replaced_but_ours_is_final(self):
        policy = RecoveryPolicy()
        self.assertTrue(policy.begin_attempt("j", failed_node_id="n", error_message="out of memory")[0])
        self.assertEqual(policy.begin_attempt("j", error_message="out of memory")[2], "unrecoverable_error")


if __name__ == "__main__":
    unittest.main()
