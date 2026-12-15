"""Comprehensive 15-scenario Fault Tolerance & Failure Recovery test suite."""
import concurrent.futures
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator" / "app"))

from fault_tolerance import FailureDetectionManager, RecoveryPolicy, find_replica_for_stage
from model_pool_manager import ModelPoolManager
from request_scheduler import RequestScheduler
from sun_optimizer import Server


def _cap_fn(spec, info):
    cap = int(info.get("profile", {}).get("capacity_layers", 0))
    return cap, "cpu"


def _peer_info(cap=12, busy=False, state="idle"):
    return {
        "busy": busy,
        "state": state,
        "profile": {"capacity_layers": cap, "petals_cuda_ready": False},
    }


class FaultTolerance15ScenariosTests(unittest.TestCase):
    def test_01_provider_disconnects_before_inference_detected_and_replaced(self):
        fdm = FailureDetectionManager(suspect_timeout_seconds=10.0, unavailable_timeout_seconds=25.0)
        fdm.record_heartbeat("p1", now=100.0)
        fdm.record_heartbeat("p2", now=100.0)
        fdm.record_heartbeat("spare", now=100.0)
        # Single delayed heartbeat -> suspected, NOT unavailable
        self.assertEqual(fdm.evaluate_peer("p1", now=112.0), "suspected")
        self.assertFalse(fdm.is_available("p1", now=112.0))
        # Confirmed disconnect -> unavailable
        fdm.record_disconnect("p1", reason="ws_closed", now=115.0)
        fdm.record_heartbeat("spare", now=114.0)
        self.assertEqual(fdm.evaluate_peer("p1", now=115.0), "unavailable")
        rep = find_replica_for_stage(
            None, "p1", 0, 12,
            peers_info={"p1": _peer_info(), "p2": _peer_info(), "spare": _peer_info()},
            health_mgr=fdm, capacity_fn=_cap_fn, spec={"layers": 24},
            excluded_nodes={"p2"}, now=115.0,
        )
        self.assertIsNotNone(rep)
        self.assertEqual(rep["node_id"], "spare")

    def test_02_provider_disconnects_during_inference_recovers_via_policy(self):
        policy = RecoveryPolicy(max_retries=3, base_backoff_seconds=0.1, max_backoff_seconds=1.0)
        ok, backoff, reason = policy.begin_attempt("req-1", failed_node_id="p1", error_message="disconnected", now=10.0)
        self.assertTrue(ok)
        self.assertEqual(reason, "retry_scheduled")
        self.assertAlmostEqual(backoff, 0.1)
        self.assertIn("p1", policy.excluded_nodes("req-1"))

    def test_03_docker_container_crash_marks_pool_degraded_and_excludes_crashed_node(self):
        mgr = ModelPoolManager()
        pool, _ = mgr.get_or_create_pool(
            model_id="bigscience/bloom-560m", revision="a" * 40, layers=24,
            plan=[{"node_id": "p1", "start": 0, "end": 12, "device": "cpu"},
                  {"node_id": "p2", "start": 12, "end": 24, "device": "cpu"}],
        )
        mgr.mark_stage_serving(pool.pool_id, "p1", peer_id="peer-p1")
        mgr.mark_stage_serving(pool.pool_id, "p2", peer_id="peer-p2")
        mgr.mark_peer_disconnected("p1")
        self.assertEqual(pool.state, "degraded")
        self.assertEqual(pool.stages["p1"].status, "failed")
        self.assertEqual(pool.stages["p2"].status, "serving")

    def test_04_replica_successfully_replaces_failed_provider_without_redeploy(self):
        mgr = ModelPoolManager()
        pool, _ = mgr.get_or_create_pool(
            model_id="m", revision="a" * 40, layers=12,
            plan=[{"node_id": "p1", "start": 0, "end": 12, "device": "cpu"}],
        )
        mgr.mark_stage_serving(pool.pool_id, "p1", peer_id="peer-p1")
        mgr.add_replica_stage(pool.pool_id, "p1_replica", 0, 12, peer_id="peer-rep")
        self.assertEqual(set(mgr.allowed_peer_ids(pool.pool_id)), {"peer-p1", "peer-rep"})

        fdm = FailureDetectionManager()
        fdm.record_heartbeat("p1_replica", now=10.0)
        fdm.record_disconnect("p1", now=10.0)
        rep = find_replica_for_stage(
            pool, "p1", 0, 12, peers_info={}, health_mgr=fdm, now=10.0,
        )
        self.assertIsNotNone(rep)
        self.assertTrue(rep["reused_replica"])
        self.assertEqual(rep["node_id"], "p1_replica")
        mgr.replace_failed_stage(pool.pool_id, "p1", "p1_replica", 0, 12, peer_id="peer-rep")
        self.assertEqual(pool.state, "ready")

    def test_05_no_replica_available_returns_none_explicitly(self):
        fdm = FailureDetectionManager()
        fdm.record_disconnect("p1", now=10.0)
        rep = find_replica_for_stage(
            None, "p1", 0, 12, peers_info={"p1": _peer_info()}, health_mgr=fdm, capacity_fn=_cap_fn, spec={"layers": 12}, now=10.0,
        )
        self.assertIsNone(rep)

    def test_06_07_08_multiple_sessions_share_pool_only_affected_recover_unaffected_continue(self):
        sched = RequestScheduler(execution_mode="persistent")
        mgr = ModelPoolManager()
        pool, _ = mgr.get_or_create_pool(
            model_id="m", revision="a" * 40, layers=8,
            plan=[{"node_id": "p1", "start": 0, "end": 4, "device": "cpu"},
                  {"node_id": "p2", "start": 4, "end": 8, "device": "cpu"}],
        )
        mgr.mark_stage_serving(pool.pool_id, "p1", peer_id="peer-1")
        mgr.mark_stage_serving(pool.pool_id, "p2", peer_id="peer-2")

        s1 = Server("p1", 100, 10, 2, 0.01, {"coordinator": 0.01})
        s2 = Server("p2", 100, 10, 2, 0.01, {"coordinator": 0.01})

        # Session A uses p1 + p2; Session B uses only p2 (e.g. partial/disjoint stage)
        ok_a, _, _ = sched.try_reserve(
            request_id="sess-A", pool_key=("m", "a" * 40),
            plan=[{"node_id": "p1", "start": 0, "end": 4}, {"node_id": "p2", "start": 4, "end": 8}],
            servers=[s1, s2], layers=8, output_tokens=8, now=0.0,
        )
        ok_b, _, _ = sched.try_reserve(
            request_id="sess-B", pool_key=("m", "a" * 40),
            plan=[{"node_id": "p2", "start": 4, "end": 8}],
            servers=[s1, s2], layers=8, output_tokens=8, now=0.0,
        )
        self.assertTrue(ok_a and ok_b)
        mgr.acquire_session(pool.pool_id, "sess-A")
        mgr.acquire_session(pool.pool_id, "sess-B")

        # p1 fails -> ONLY sess-A is affected; sess-B continues unaffected!
        affected = sched.affected_requests_for_node("p1")
        self.assertEqual(affected, ["sess-A"])
        sched.release("sess-A")
        mgr.release_session(pool.pool_id, "sess-A")

        snap = sched.snapshot()
        self.assertEqual(snap["active_count"], 1)
        self.assertEqual(snap["active_requests"][0]["request_id"], "sess-B")
        self.assertEqual(pool.active_sessions, {"sess-B"})

    def test_09_recovery_exceeds_retry_limit_and_stops(self):
        policy = RecoveryPolicy(max_retries=2, base_backoff_seconds=0.1)
        self.assertTrue(policy.begin_attempt("r1", failed_node_id="n1", error_message="disconnect", now=0.0)[0])
        self.assertTrue(policy.begin_attempt("r1", failed_node_id="n2", error_message="disconnect", now=1.0)[0])
        ok, _, reason = policy.begin_attempt("r1", failed_node_id="n3", error_message="disconnect", now=2.0)
        self.assertFalse(ok)
        self.assertEqual(reason, "retry_limit_exceeded")
        self.assertEqual(policy.excluded_nodes("r1"), {"n1", "n2", "n3"})

    def test_10_provider_reconnects_transitions_recovering_to_healthy(self):
        fdm = FailureDetectionManager(suspect_timeout_seconds=5.0, unavailable_timeout_seconds=15.0)
        fdm.record_heartbeat("p1", now=0.0)
        fdm.record_disconnect("p1", now=5.0)
        self.assertEqual(fdm.evaluate_peer("p1", now=5.0), "unavailable")
        rec = fdm.record_heartbeat("p1", now=20.0)
        self.assertEqual(rec.state, "recovering")
        self.assertTrue(fdm.is_available("p1", now=20.0))
        fdm.confirm_recovered("p1", now=25.0)
        self.assertEqual(fdm.evaluate_peer("p1", now=25.0), "healthy")

    def test_11_12_coordinator_restart_reconciles_pools_and_stale_kv_reservations(self):
        mgr = ModelPoolManager()
        pool, _ = mgr.get_or_create_pool(
            model_id="m", revision="a" * 40, layers=4,
            plan=[{"node_id": "p1", "start": 0, "end": 4, "device": "cpu"}],
        )
        mgr.acquire_session(pool.pool_id, "orphan-req")

        sched = RequestScheduler(execution_mode="persistent")
        s1 = Server("p1", 100, 10, 2, 0.01, {"coordinator": 0.01})
        sched.try_reserve(
            request_id="orphan-req", pool_key=("m", "a" * 40),
            plan=[{"node_id": "p1", "start": 0, "end": 4}],
            servers=[s1], layers=4, output_tokens=8, now=0.0,
        )
        # Simulate restart where active_job_ids is empty
        released = sched.reconcile_stale_reservations(set())
        retired = mgr.reconcile_after_restart(set())
        self.assertEqual(released, ["orphan-req"])
        self.assertEqual(retired, [pool.pool_id])
        self.assertEqual(sched.snapshot()["active_count"], 0)

    def test_13_concurrent_recovery_attempts_do_not_duplicate_assignments(self):
        mgr = ModelPoolManager()
        pool, _ = mgr.get_or_create_pool(
            model_id="m", revision="a" * 40, layers=4,
            plan=[{"node_id": "p1", "start": 0, "end": 4, "device": "cpu"}],
        )
        mgr.mark_stage_serving(pool.pool_id, "p1", peer_id="peer-1")
        mgr.mark_peer_disconnected("p1")

        def do_replace():
            return mgr.replace_failed_stage(pool.pool_id, "p1", "p2", 0, 4, peer_id="peer-2")

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            futs = [ex.submit(do_replace) for _ in range(4)]
            for f in futs:
                f.result()
        self.assertEqual(list(pool.stages.keys()), ["p2"])
        self.assertEqual(pool.state, "ready")

    def test_14_request_cancellation_during_recovery_stops_retries(self):
        policy = RecoveryPolicy(max_retries=5)
        self.assertTrue(policy.begin_attempt("req-cancel", failed_node_id="p1", error_message="disconnect", now=0.0)[0])
        ok, _, reason = policy.begin_attempt("req-cancel", error_message="Stopped by operator (cancelled)", now=1.0)
        self.assertFalse(ok)
        self.assertEqual(reason, "unrecoverable_error")

    def test_15_pool_cleanup_after_all_sessions_terminate(self):
        mgr = ModelPoolManager(idle_ttl_seconds=10.0)
        pool, _ = mgr.get_or_create_pool(
            model_id="m", revision="a" * 40, layers=4,
            plan=[{"node_id": "p1", "start": 0, "end": 4, "device": "cpu"}], now=0.0,
        )
        mgr.mark_stage_serving(pool.pool_id, "p1", peer_id="peer-1")
        mgr.acquire_session(pool.pool_id, "r1", now=1.0)
        mgr.release_session(pool.pool_id, "r1", now=2.0)
        self.assertEqual(mgr.expired_idle_pools(now=5.0), [])
        expired = mgr.expired_idle_pools(now=15.0)
        self.assertEqual([p.pool_id for p in expired], [pool.pool_id])
        mgr.remove_pool(pool.pool_id)
        self.assertEqual(mgr.snapshot()["pool_count"], 0)


if __name__ == "__main__":
    unittest.main()
