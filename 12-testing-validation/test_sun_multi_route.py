"""Sun Algorithm 2 end to end in the coordinator: every copy loaded, one route per request."""
import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI

from app_routes import all_routes

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator/app"))
import distributed
import load_estimator
from model_pool_manager import ModelPoolManager, pool_hash
from sun_optimizer import Server
from sun_runtime import calibration_key, pool_route

MB = 10 ** 6
REQUEST = SimpleNamespace(state=SimpleNamespace(principal=SimpleNamespace(user_id="web-portal", role="operator", is_operator=True)))
SPEC = dict(model_id="bigscience/bloom-560m", revision="a" * 40, layers=4, hidden_size=1024,
            min_peers=1, max_peers=4, max_new_tokens=8)


def provider(rate, sessions=2, layers=4):
    """Room for `layers` blocks plus the KV cache of `sessions` whole requests."""
    budget = layers * (100 + sessions * 100) * MB
    return dict(state="idle", busy=False, client_ip="10.0.0.2", server_host="10.0.0.1", network_mode="LAN",
        profile=dict(petals_enabled=True, docker_ok=True, petals_protocol_version=1, petals_network_revision=2,
            petals_capacity_protocol=2, free_ram_gb=16, memory_limit_gb=16, disk_free_gb=50, gpu_free_mib=0,
            petals_runtime_digest="v1", petals_capacity=dict(
                model_id=SPEC["model_id"], revision=SPEC["revision"], source="petals-native-v1", dtype="float32",
                quant_type="none", device="cpu", block_bytes=100 * MB, cache_bytes_per_block=100 * MB,
                available_bytes=budget + 1, reserve_bytes=1, capacity_layers=4, inference_rps=rate,
                measured_at=time.time(), architecture_layers=4, architecture_hidden_size=1024, attention_heads=16,
                kv_groups=16, kv_heads=16, head_dim=64)))


class Cluster:
    """Real coordinator, scheduler and pool; only providers and the gateway are fakes."""

    def __init__(self, folder, rates, slow_to_load=(), sessions=2):
        self.peers = {n: provider(r, sessions) for n, r in rates.items()}
        self.manager = SimpleNamespace(active_seeders={n: object() for n in rates}, seeder_info=self.peers)
        self.manager.send_to_seeder = self.send
        self.slow, self.starts, self.stops = set(slow_to_load), [], []
        self.gateway_jobs, self.finished = {}, set()
        # What the gateway answers when asked to replace one stage, and its live report.
        self.replace_answer, self.replacements, self.cancels, self.live = {}, [], [], {}
        self.tokens = None  # A function that says how many tokens exist, to show progress.
        store = distributed.Store(str(Path(folder) / "jobs.sqlite3"))
        store.save_calibrations({calibration_key(SPEC, n, p, "cpu"): dict(
            source="gateway-stage-rpc-residual-v1", estimated_round_trip_seconds=.01,
            measured_at=time.time(), transport="direct") for n, p in self.peers.items()})

    async def send(self, message, node):
        if message["type"] == "petals_start":
            self.starts.append((node, message))
            self.report(node, "loading" if node in self.slow else "serving", message["job_id"])
        elif message["type"] == "petals_stop":
            self.stops.append(node)
            self.peers[node]["profile"]["petals"] = dict(status="stopped")
        return node in self.manager.active_seeders

    def report(self, node, status, job_id):
        self.peers[node]["profile"]["petals"] = dict(job_id=job_id, status=status, peer_id="peer-" + node,
                                                     network_revision=2, transport="direct", persistent=True,
                                                     pool_id=pool_hash(SPEC["model_id"], SPEC["revision"]))

    async def background(self, fn, *args):
        if fn is distributed.resolve_revision:
            return {**args[0], **SPEC}
        path = args[0]
        if path == "/health":
            return dict(status="ready", bootstrap=["fixture"], relay_enabled=False)
        if path == "/jobs":
            self.gateway_jobs.setdefault(args[1]["id"], []).append(args[1])
            return dict(status="running")
        if path == "/jobs/replace":
            self.replacements.append(args[1])
            self.live = {}
            return self.replace_answer
        if path == "/cancel":
            self.cancels.append(args[1]["id"])
        if path.startswith("/jobs/"):
            if self.live and path[6:] not in self.finished:
                return dict(status="recovering", metrics={}, **self.live)
            return dict(status="completed" if path[6:] in self.finished else "running", metrics={},
                        **({"generated_tokens": self.tokens()} if self.tokens else {}))
        return {}


async def until(check, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = await check()
        if value:
            return value
        await REAL_SLEEP(.01)
    raise AssertionError("condition was never reached")

REAL_SLEEP = asyncio.sleep


async def short_sleep(seconds):
    await REAL_SLEEP(min(seconds, .02))


class MultiRouteTests(unittest.IsolatedAsyncioTestCase):
    async def run_cluster(self, scenario, rates, **options):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, COMPUTETORRENT_JOB_DATA=folder,
                COMPUTETORRENT_EXECUTION_MODE="persistent", COMPUTETORRENT_PLANNER="auto",
                COMPUTETORRENT_TARGET_REQUESTS="2",
                **{"COMPUTETORRENT_CONTROL_LOSS_GRACE_SECONDS": "0", **options.pop("env", {})}):
            cluster = Cluster(folder, rates, **options)
            with patch.object(distributed.asyncio, "to_thread", side_effect=cluster.background), \
                    patch.object(distributed.asyncio, "sleep", side_effect=short_sleep):
                app = FastAPI()
                distributed.install(app, cluster.manager)
                def endpoint(path, method):
                    return next(r.endpoint for r in all_routes(app) if r.path == path and method in r.methods)
                submit, detail = endpoint("/api/distributed/jobs", "POST"), endpoint("/api/distributed/jobs/{id}", "GET")
                cluster.controls = app.state.distributed_controls
                async def send_request():
                    job = await submit(distributed.Upload(content={**SPEC, "prompt": "fixture"}), REQUEST)
                    return job["id"]
                async def job(jid):
                    return await detail(jid, REQUEST)
                async def running(jid):
                    async def check():
                        found = await job(jid)
                        self.assertNotEqual(found["status"], "failed", found.get("error"))
                        return found if jid in cluster.gateway_jobs else None
                    return await until(check)
                async def done(jid):
                    cluster.finished.add(jid)
                    async def check():
                        found = await job(jid)
                        return found if found["status"] in {"completed", "failed"} else None
                    return await until(check)
                for hook in app.router.on_startup:
                    await hook()
                try:
                    await scenario(cluster, send_request, running, done, job)
                finally:
                    for hook in app.router.on_shutdown:
                        await hook()

    @staticmethod
    def route(job):
        return [(s["node_id"], s["start"], s["end"]) for s in job["plan"]]

    async def test_every_copy_is_loaded_once_and_requests_take_different_routes(self):
        async def scenario(cluster, send, running, done, job):
            first = await running(await send())
            self.assertEqual(self.route(first), [("fast", 0, 4)])
            # The route needs one provider, but both of Sun's copies are loaded.
            await until(lambda: self.is_true(len(cluster.starts) == 2))
            self.assertEqual({n: (m["stage"]["start"], m["stage"]["end"]) for n, m in cluster.starts},
                             {"fast": (0, 4), "slow": (0, 4)})
            second = await running(await send())
            self.assertEqual(self.route(second), [("fast", 0, 4)])
            # "fast" has KV cache for two requests, so waiting-penalised routing moves on.
            third = await running(await send())
            self.assertEqual(self.route(third), [("slow", 0, 4)])
            self.assertEqual(third["optimizer"]["algorithm"], "sun_ws_rr_persistent_pool_reuse")
            self.assertEqual(len(cluster.starts), 2, "a warm pool must not reload layers")
            for j in (first, second, third):
                self.assertEqual((await done(j["id"]))["status"], "completed")
            self.assertEqual(self.route(await running(await send())), [("fast", 0, 4)])
        await self.run_cluster(scenario, dict(fast=20, slow=15))

    @staticmethod
    async def is_true(value):
        return value

    async def test_full_pool_queues_instead_of_overbooking_the_cache(self):
        async def scenario(cluster, send, running, done, job):
            ids = [await send() for _ in range(5)]
            for jid in ids[:4]:
                await running(jid)
            self.assertEqual((await job(ids[4]))["status"], "queued")
            await done(ids[0])
            await running(ids[4])
        await self.run_cluster(scenario, dict(fast=20, slow=15))

    async def test_slow_or_lost_copy_never_delays_or_fails_a_request(self):
        async def scenario(cluster, send, running, done, job):
            first = await running(await send())
            await until(lambda: self.is_true(len(cluster.starts) == 2))
            pool = cluster.controls["pool_manager"].get(first["pool_id"])
            self.assertEqual((pool.state, pool.stages["slow"].status), ("ready", "initializing"))
            cluster.report("slow", "serving", first["id"])
            await until(lambda: self.is_true(pool.stages["slow"].status == "serving"))
            cluster.manager.active_seeders.pop("slow")
            await until(lambda: self.is_true(pool.stages.get("slow") is None or pool.stages["slow"].status == "failed"))
            self.assertEqual(pool.state, "ready")
            self.assertEqual((await done(first["id"]))["status"], "completed")
            self.assertEqual(self.route(await running(await send())), [("fast", 0, 4)])
        await self.run_cluster(scenario, dict(fast=20, slow=15), slow_to_load={"slow"})

    async def test_second_request_shares_layers_that_are_still_loading(self):
        async def scenario(cluster, send, running, done, job):
            a, b = await send(), await send()
            await until(lambda: self.is_true(len(cluster.starts) == 2))
            await REAL_SLEEP(.1)
            starter = dict(cluster.starts)["fast"]["job_id"]
            cluster.report("fast", "serving", starter)
            await running(a)
            await running(b)
            self.assertEqual(len(cluster.starts), 2)
        await self.run_cluster(scenario, dict(fast=20, slow=15), slow_to_load={"fast", "slow"})

    async def test_running_request_moves_to_the_loaded_copy_when_its_provider_leaves(self):
        async def scenario(cluster, send, running, done, job):
            first = await running(await send())
            pool = cluster.controls["pool_manager"].get(first["pool_id"])
            await until(lambda: self.is_true("slow" in pool.stages and pool.stages["slow"].status == "serving"))
            cluster.manager.active_seeders.pop("fast")
            async def moved():
                return len(cluster.gateway_jobs[first["id"]]) == 2
            await until(moved)
            found = await job(first["id"])
            self.assertEqual(self.route(found), [("slow", 0, 4)])
            self.assertTrue(found["recovery_events"][-1]["reused_replica"])
            self.assertEqual((pool.stages["slow"].start, pool.stages["slow"].end), (0, 4))
            self.assertEqual(cluster.controls["scheduler"].snapshot()["active_requests"][0]["nodes"], ["slow"])
            self.assertEqual((await done(first["id"]))["status"], "completed")
        await self.run_cluster(scenario, dict(fast=20, slow=15))

    async def stage_moves(self, answer, lose, calls, mode):
        async def scenario(cluster, send, running, done, job):
            cluster.replace_answer = answer
            first = await running(await send())
            pool = cluster.controls["pool_manager"].get(first["pool_id"])
            await until(lambda: self.is_true("slow" in pool.stages and pool.stages["slow"].status == "serving"))
            lose(cluster)
            await until(lambda: self.is_true(cluster.replacements))
            async def recovered():
                found = await job(first["id"])
                return found if found.get("recovery_events") else None
            found = await until(recovered)
            self.assertEqual(cluster.replacements, [dict(id=first["id"], failed_peer_id="peer-fast", stage=dict(
                node_id="slow", peer_id="peer-slow", device="cpu", transport="direct"))])
            self.assertEqual(found["recovery_events"][-1]["recovery_mode"], mode)
            await until(lambda: self.is_true(len(cluster.gateway_jobs[first["id"]]) == calls))
            self.assertEqual(len(cluster.cancels), calls - 1)
            self.assertEqual(self.route(found), [("fast" if mode.startswith("finished") else "slow", 0, 4)])
            self.assertEqual((await done(first["id"]))["status"], "completed")
        await self.run_cluster(scenario, dict(fast=20, slow=15))

    async def test_only_the_lost_stage_is_replaced_and_the_gateway_job_keeps_running(self):
        await self.stage_moves({"status": "accepted"}, lambda c: c.manager.active_seeders.pop("fast"),
                               1, "failed_stage_only")

    async def test_failure_seen_by_the_gateway_first_is_enough(self):
        def lose(cluster):
            cluster.live = dict(failed_peer_id="peer-fast", last_error="stream reset")
        await self.stage_moves({"status": "accepted"}, lose, 1, "failed_stage_only")

    async def test_answer_that_finished_meanwhile_is_not_started_again(self):
        await self.stage_moves({"status": "finished"}, lambda c: c.manager.active_seeders.pop("fast"),
                               1, "finished_without_replacement")

    async def test_gateway_job_that_died_restarts_from_the_checkpoint(self):
        await self.stage_moves({"status": "not_running"}, lambda c: c.manager.active_seeders.pop("fast"),
                               2, "full_restart_from_prompt")

    async def recovered(self, job, jid, count=1):
        async def check():
            found = await job(jid)
            self.assertNotEqual(found["status"], "failed", found.get("error"))
            return found if len(found.get("recovery_events") or []) >= count else None
        return await until(check, 20)

    async def test_two_small_newcomers_share_the_layers_of_the_lost_provider(self):
        async def scenario(cluster, send, running, done, job):
            cluster.replace_answer = {"status": "accepted"}
            first = await running(await send())
            for node in ("left", "right"):
                cluster.peers[node] = provider(20, layers=2)
                # Room for two of the four layers.
                cluster.peers[node]["profile"]["petals_capacity"]["capacity_layers"] = 2
                cluster.manager.active_seeders[node] = object()
            cluster.manager.active_seeders.pop("only")
            found = await self.recovered(job, first["id"])
            route = self.route(found)
            self.assertEqual(sorted(n for n, _, _ in route), ["left", "right"])
            self.assertEqual([(a, b) for _, a, b in route], [(0, 2), (2, 4)])
            self.assertEqual([(s["start"], s["end"]) for s in cluster.replacements[0]["stages"]], [(0, 2), (2, 4)])
            self.assertEqual(len(cluster.gateway_jobs[first["id"]]), 1, "the gateway job must keep running")
            pool = cluster.controls["pool_manager"].get(first["pool_id"])
            self.assertEqual((pool.state, sorted(pool.stages)), ("ready", ["left", "right"]))
            self.assertEqual(sorted(cluster.controls["scheduler"].snapshot()["active_requests"][0]["nodes"]), ["left", "right"])
            self.assertEqual((await done(first["id"]))["status"], "completed")
        await self.run_cluster(scenario, dict(only=20))

    async def test_answer_survives_more_losses_than_the_retry_limit(self):
        async def scenario(cluster, send, running, done, job):
            cluster.replace_answer = {"status": "accepted"}
            first, host = await running(await send()), "p0"
            for turn in range(1, 6):
                cluster.peers[f"p{turn}"] = provider(20)
                cluster.manager.active_seeders[f"p{turn}"] = object()
                cluster.manager.active_seeders.pop(host)
                host = self.route(await self.recovered(job, first["id"], turn))[0][0]
                self.assertEqual(host, f"p{turn}")
            self.assertEqual((await done(first["id"]))["status"], "completed")
        await self.run_cluster(scenario, dict(p0=20))

    async def test_request_waits_for_a_provider_instead_of_failing(self):
        async def scenario(cluster, send, running, done, job):
            cluster.replace_answer = {"status": "accepted"}
            first = await running(await send())
            cluster.manager.active_seeders.pop("only")
            await REAL_SLEEP(.5)
            self.assertEqual((await job(first["id"]))["status"], "recovering")
            cluster.peers["late"] = provider(20)
            cluster.manager.active_seeders["late"] = object()
            self.assertEqual(self.route(await self.recovered(job, first["id"])), [("late", 0, 4)])
            self.assertEqual((await done(first["id"]))["status"], "completed")
        await self.run_cluster(scenario, dict(only=20))

    async def test_lost_control_connection_alone_does_not_replace_a_working_provider(self):
        async def scenario(cluster, send, running, done, job):
            first = await running(await send())
            count = iter(range(1, 10 ** 6))
            cluster.tokens = lambda: next(count)
            cluster.manager.active_seeders.pop("only")
            await REAL_SLEEP(1.5)
            cluster.manager.active_seeders["only"] = object()  # A new connection, the same Petals server.
            await REAL_SLEEP(.5)
            cluster.tokens = lambda: 7
            await REAL_SLEEP(1)
            found = await job(first["id"])
            self.assertEqual((found["status"], found.get("recovery_events")), ("running", None))
            pool = cluster.controls["pool_manager"].get(first["pool_id"])
            self.assertEqual(pool.stages["only"].status, "serving")
            self.assertEqual((await done(first["id"]))["status"], "completed")
        await self.run_cluster(scenario, dict(only=20), env={"COMPUTETORRENT_CONTROL_LOSS_GRACE_SECONDS": "0.8"})

    async def test_idle_copy_moves_to_close_a_gap(self):
        async def scenario(cluster, send, running, done, job):
            cluster.replace_answer = {"status": "accepted"}
            first = await running(await send())
            pools, pid = cluster.controls["pool_manager"], first["pool_id"]
            # "idle" serves only layers 0-1 and has no free memory for more beside them.
            cluster.peers["idle"] = provider(20)
            cluster.peers["idle"]["profile"]["free_ram_gb"] = .3
            cluster.manager.active_seeders["idle"] = object()
            held = pools.add_replica_stage(pid, "idle", 0, 2, peer_id="peer-idle")
            held.started_by = "background"
            cluster.report("idle", "serving", "background")
            with patch.object(distributed, "provider_capacity", lambda spec, info, **_: (4, "cpu")):
                cluster.manager.active_seeders.pop("only")
                found = await self.recovered(job, first["id"])
            self.assertIn("idle", cluster.stops)
            self.assertEqual(self.route(found), [("idle", 0, 4)])
            self.assertEqual((await done(first["id"]))["status"], "completed")
        await self.run_cluster(scenario, dict(only=20))

    async def test_setup_failure_is_shared_by_two_small_providers(self):
        async def scenario(cluster, send, running, done, job):
            jid = await send()
            await until(lambda: self.is_true(cluster.starts))
            for node in ("left", "right"):
                cluster.peers[node] = provider(20, layers=2)
                cluster.peers[node]["profile"]["petals_capacity"]["capacity_layers"] = 2
                cluster.manager.active_seeders[node] = object()
            cluster.manager.active_seeders.pop("only")
            found = await running(jid)
            self.assertEqual([(a, b) for _, a, b in self.route(found)], [(0, 2), (2, 4)])
            self.assertEqual((await done(jid))["status"], "completed")
        await self.run_cluster(scenario, dict(only=20), slow_to_load={"only"})

    async def test_lost_connection_without_progress_is_a_failure(self):
        async def scenario(cluster, send, running, done, job):
            cluster.replace_answer, cluster.tokens = {"status": "accepted"}, lambda: 5
            first = await running(await send())
            cluster.peers["spare"] = provider(20)
            cluster.manager.active_seeders["spare"] = object()
            cluster.manager.active_seeders.pop("only")
            self.assertEqual(self.route(await self.recovered(job, first["id"])), [("spare", 0, 4)])
        await self.run_cluster(scenario, dict(only=20), env={"COMPUTETORRENT_CONTROL_LOSS_GRACE_SECONDS": "0.5"})

    @staticmethod
    def join(cluster, node, rate, sessions=2):
        """A provider connects; its blocks are measured, its link is not."""
        cluster.peers[node] = provider(rate, sessions)
        cluster.manager.active_seeders[node] = object()

    async def test_provider_joining_a_busy_pool_adds_a_copy_without_disturbing_it(self):
        async def scenario(cluster, send, running, done, job):
            first = await running(await send())
            pool = cluster.controls["pool_manager"].get(first["pool_id"])
            await until(lambda: self.is_true(pool.stages.get("slow") and pool.stages["slow"].status == "serving"))
            self.join(cluster, "new", 40)
            await until(lambda: self.is_true("new" in pool.stages and pool.stages["new"].status == "serving"))
            self.assertEqual([n for n, _ in cluster.starts], ["fast", "slow", "new"])
            self.assertEqual(cluster.stops, [])
            self.assertEqual((await job(first["id"]))["status"], "running")
            # Nobody has seen its link yet, so the slowest known one is assumed.
            second = await running(await send())
            self.assertEqual(self.route(second), [("new", 0, 4)])
            for j in (first, second):
                self.assertEqual((await done(j["id"]))["status"], "completed")
        await self.run_cluster(scenario, dict(fast=20, slow=15))

    async def idle_pool_meets(self, rate, check):
        async def scenario(cluster, send, running, done, job):
            first = await running(await send())
            await until(lambda: self.is_true(len(cluster.starts) == 2))
            await done(first["id"])
            manager = cluster.controls["pool_manager"]
            await until(lambda: self.is_true(not manager.get(first["pool_id"]).active_sessions))
            before = manager.get(first["pool_id"])
            self.join(cluster, "new", rate)
            await until(lambda: self.is_true(manager.get(first["pool_id"]).stages.get("new")))
            pool = manager.get(first["pool_id"])
            await until(lambda: self.is_true(pool.state == "ready" and pool.stages["new"].status == "serving"))
            check(cluster, before, pool)
            await REAL_SLEEP(.2)
            self.assertIs(manager.get(first["pool_id"]), pool, "it must not keep moving")
            self.assertEqual(self.route(await running(await send()))[0][0], "new" if rate > 20 else "fast")
        await self.run_cluster(scenario, dict(fast=20, slow=15))

    async def test_idle_pool_moves_when_a_newcomer_makes_it_20_percent_faster(self):
        def check(cluster, before, pool):
            self.assertIsNot(pool, before)
            self.assertTrue(pool.algorithm.startswith("sun_cg_bp"))
        await self.idle_pool_meets(100, check)

    async def test_idle_pool_stays_and_gains_a_copy_when_the_newcomer_is_not_better(self):
        def check(cluster, before, pool):
            self.assertIs(pool, before)
            self.assertEqual(cluster.stops, [])
        await self.idle_pool_meets(18, check)

    async def test_request_history_sets_how_many_sessions_to_place_for(self):
        async def scenario(cluster, send, running, done, job):
            store, now = cluster.controls["store"], time.time()
            for i in range(120):  # Four arrivals in every 10-second session.
                store.save(dict(id=f"old{i}", status="completed", created_at=now - 1.0 - i * 2.5, spec=dict(SPEC),
                                metrics=dict(distributed_generation_seconds=10.0)))
            decision = (await running(await send()))["optimizer"]
            self.assertEqual(decision["load_estimate"]["source"], "observed_arrivals")
            self.assertGreaterEqual(decision["load_estimate"]["mean_plus_deviation"], 4)
            # Four, plus the deviation this extra request adds to the last window.
            self.assertEqual(decision["requested_target_requests"], 5)
            self.assertEqual(decision["target_requests"], 5)
            # Room for five sessions leaves memory for three layers a host, not
            # four, so Sun splits the model and overlaps the middle layers.
            self.assertEqual([(p["start"], p["end"]) for p in decision["reference_placement"]], [(0, 3), (1, 4)])

        # Writing 120 jobs can take seconds. The estimate must not depend on that, so
        # it sees the new request arrive at a fixed time after the history.
        estimate, clock = load_estimator.estimate_arrivals, {}

        def at_fixed_time(jobs, model_id, revision, now):
            fixed = clock.setdefault("now", max(j["created_at"] for j in jobs if str(j["status"]) == "completed") + 1.1)
            return estimate([{**j, "created_at": min(j["created_at"], fixed)} for j in jobs], model_id, revision, fixed)
        with patch.object(load_estimator, "estimate_arrivals", at_fixed_time):
            await self.run_cluster(scenario, dict(fast=20, slow=15), sessions=4)


class JoinRuleTests(unittest.TestCase):
    def setUp(self):
        manager = ModelPoolManager()
        self.pool, _ = manager.get_or_create_pool(model_id="m", revision="r", layers=6, plan=[
            dict(node_id="a", start=0, end=4), dict(node_id="b", start=2, end=6)])
        self.pool.servers = {n: Server(n, 10_000, 100, 10, t, {"coordinator": .01}) for n, t in (("a", .1), ("b", .4))}

    def native(self, layers):
        return dict(available_bytes=1000 + layers * 110, reserve_bytes=1000, block_bytes=100, cache_bytes_per_block=10,
                    capacity_layers=6)

    def test_newcomer_takes_the_slowest_layers_it_has_room_for(self):
        import pool_rebalancer
        # Blocks per second: a gives 10 to layers 0-3, b gives 2.5 to layers 2-5.
        self.assertEqual(pool_rebalancer.join_range(self.pool, self.native(2)), (4, 6))
        self.assertEqual(pool_rebalancer.join_range(self.pool, self.native(3)), (3, 6))
        self.assertIsNone(pool_rebalancer.join_range(self.pool, self.native(0)))
        self.pool.target_requests = 12  # More cache per layer leaves room for fewer layers.
        self.assertEqual(pool_rebalancer.join_range(self.pool, self.native(2)), (4, 5))

    def test_unmeasured_link_is_assumed_to_be_the_slowest_known_and_labelled(self):
        from sun_runtime import prepare_sun_servers
        peers = {n: provider(r) for n, r in dict(a=20, b=15, new=40).items()}
        records = {calibration_key(SPEC, n, peers[n], "cpu"): dict(
            source="gateway-stage-rpc-residual-v1", estimated_round_trip_seconds=t, measured_at=time.time(),
            transport="direct") for n, t in (("a", .01), ("b", .03))}
        def prepare(spec):
            return prepare_sun_servers(spec, peers, distributed.provider_capacity, distributed.native_capacity, records)
        servers, _, _, evidence = prepare(SPEC)
        new = next(s for s in servers if s.node_id == "new")
        self.assertEqual((new.latency["coordinator"], new.decode_seconds), (.03, 1 / 40))
        self.assertTrue(evidence["new"]["assumed"])
        self.assertNotIn("assumed", evidence["a"])
        # Too few measured providers: an ordinary run has to measure them first.
        from sun_runtime import CalibrationUnavailable
        with self.assertRaises(CalibrationUnavailable):
            prepare({**SPEC, "min_peers": 3})


class PoolRouteTests(unittest.TestCase):
    def test_route_crosses_overlapping_hosts_using_part_of_a_range(self):
        manager = ModelPoolManager()
        pool, _ = manager.get_or_create_pool(model_id="m", revision="r", layers=6, plan=[
            dict(node_id="a", start=0, end=4), dict(node_id="b", start=2, end=6), dict(node_id="c", start=0, end=3)])
        for n in "abc":
            manager.mark_stage_serving(pool.pool_id, n, peer_id="p" + n)
        servers = [Server(n, 10_000, 100, 10, t, {"coordinator": .01}) for n, t in (("a", .1), ("b", .1), ("c", .01))]
        plan, _, hosting, _ = pool_route(dict(layers=6, max_new_tokens=4, min_peers=1, max_peers=3), pool, servers)
        self.assertEqual([(s["node_id"], s["start"], s["end"]) for s in plan], [("c", 0, 3), ("b", 3, 6)])
        self.assertEqual({(h.node_id, h.start, h.end) for h in hosting}, {("a", 0, 4), ("b", 2, 6), ("c", 0, 3)})
        # Memory reported after loading already excludes the blocks: add them back once.
        self.assertEqual(next(s for s in pool_route(dict(layers=6, min_peers=1), pool, servers)[1]
                              if s.node_id == "a").memory_bytes, 10_400)

    def test_pool_is_usable_by_coverage_not_by_every_copy(self):
        manager = ModelPoolManager()
        pool, _ = manager.get_or_create_pool(model_id="m", revision="r", layers=4, plan=[
            dict(node_id="a", start=0, end=4), dict(node_id="b", start=0, end=2)])
        self.assertTrue(manager.mark_stage_serving(pool.pool_id, "a", peer_id="pa"))
        manager.mark_peer_disconnected("b")
        self.assertEqual(pool.state, "ready")
        manager.mark_peer_disconnected("a")
        self.assertEqual(pool.state, "degraded")


if __name__ == "__main__":
    unittest.main()
