"""Stopping a job before it runs, per-user job history, and refusing unsafe weight files."""
import asyncio
import json
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI

from app_routes import all_routes

import test_sun_multi_route as multi
import distributed
from model_architectures import validate_checkpoint_weights

USER = SimpleNamespace(state=SimpleNamespace(principal=SimpleNamespace(user_id="web-portal", role="operator", is_operator=True)))


class CancelTests(unittest.IsolatedAsyncioTestCase):
    async def scenario(self, steps, *, measured, block=None):
        """Run steps(call, cluster, gate) against the real coordinator; `block` waits for the gate."""
        gate = asyncio.Event()
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                os.environ, COMPUTETORRENT_JOB_DATA=folder, COMPUTETORRENT_EXECUTION_MODE="persistent"):
            cluster = multi.Cluster(folder, {"a": 50, "b": 50})
            if not measured:
                for peer in cluster.peers.values():
                    peer["profile"].pop("petals_capacity")

            async def background(fn, *args):
                if block and block(fn, args):
                    self.blocked.set()
                    await gate.wait()
                return await cluster.background(fn, *args)

            self.blocked = asyncio.Event()
            with patch.object(distributed.asyncio, "to_thread", side_effect=background), \
                    patch.object(distributed.asyncio, "sleep", side_effect=multi.short_sleep), \
                    patch.object(distributed, "SUBMIT_WAIT_SECONDS", .2):
                app = FastAPI()
                distributed.install(app, cluster.manager)
                cluster.controls = app.state.distributed_controls
                call = {(m, r.path.removeprefix("/api/distributed")): r.endpoint for r in all_routes(app)
                        for m in getattr(r, "methods", ())}
                await steps(call, cluster, gate)

    async def settled(self, call, cluster, job_id):
        for _ in range(20):
            await multi.REAL_SLEEP(.02)
        job = await call["GET", "/jobs/{id}"](job_id, USER)
        self.assertEqual((job["status"], job["error"]), ("cancelled", "Stopped by operator"))
        self.assertNotIn(job_id, cluster.controls["running"])
        for peer in cluster.peers.values():
            self.assertNotIn("capacity_reservation", peer)
            self.assertFalse(peer["busy"])
        return job

    def submit(self, call):
        return call["POST", "/jobs"](distributed.Upload(content={**multi.SPEC, "prompt": "fixture"}), USER)

    async def test_stop_while_providers_are_measured(self):
        async def steps(call, cluster, gate):
            job = await self.submit(call)  # Answers although the measurement never ends.
            self.assertEqual(job["status"], "profiling_capacity")
            self.assertTrue(any("capacity_reservation" in p for p in cluster.peers.values()))
            answer = await call["DELETE", "/jobs/{id}"](job["id"], USER)
            self.assertEqual(answer["status"], "cancelled")
            await self.settled(call, cluster, job["id"])
            self.assertEqual(cluster.starts, [])
        await self.scenario(steps, measured=False)

    async def test_stop_while_the_plan_is_made_or_started(self):
        async def steps(call, cluster, gate):
            waiting = asyncio.create_task(self.submit(call))
            await asyncio.wait_for(self.blocked.wait(), 5)
            job = (await call["GET", "/jobs"](USER))[0]
            await call["DELETE", "/jobs/{id}"](job["id"], USER)
            gate.set()
            await waiting
            await self.settled(call, cluster, job["id"])
            self.assertNotIn(job["id"], cluster.gateway_jobs)
        await self.scenario(steps, measured=True, block=lambda fn, args: args and args[0] == "/health")

    async def test_a_failed_measurement_still_reports_the_error(self):
        async def steps(call, cluster, gate):
            job = await self.submit(call)
            for peer in cluster.peers.values():
                peer["capacity_response"] = dict(job_id=job["id"], error="probe crashed")
            for _ in range(20):
                await multi.REAL_SLEEP(.02)
            job = await call["GET", "/jobs/{id}"](job["id"], USER)
            self.assertEqual(job["status"], "failed")
            self.assertIn("probe crashed", job["error"])
        await self.scenario(steps, measured=False)


class HistoryTests(unittest.TestCase):
    def test_other_users_jobs_do_not_hide_mine(self):
        with tempfile.TemporaryDirectory() as folder:
            store = distributed.Store(str(Path(folder) / "jobs.sqlite3"))
            for index, owner in enumerate(["me", "me", None, "operator"] + ["busy user"] * 120):
                store.save(dict(id=str(index), owner_user_id=owner, status="queued"))
            self.assertEqual({j["id"] for j in store.all({"me"})}, {"0", "1"})
            self.assertEqual({j["id"] for j in store.all({None, "web-portal", "operator"})}, {"2", "3"})
            self.assertEqual(len(store.all()), 100)
            # A restart also picks up the jobs beyond the newest 100.
            again = distributed.Store(store.path)
            self.assertEqual(len(again.interrupted), 124)
            self.assertEqual({j["restarts"] for j in again.all({"me"})}, {1})
            for _ in range(distributed.MAX_RESTARTS):
                again = distributed.Store(store.path)
            self.assertEqual((again.interrupted, {j["status"] for j in again.all({"me"})}), ([], {"failed"}))
            self.assertEqual(distributed.Store(store.path).interrupted, [])

    def test_short_list_leaves_the_bulk_out(self):
        with tempfile.TemporaryDirectory() as folder:
            store = distributed.Store(str(Path(folder) / "jobs.sqlite3"))
            full = dict(id="a", owner_user_id="me", status="completed", created_at=1.5, result="r" * 9000,
                        spec=dict(model_id="m", prompt="p" * 4000, auto_peers=True, shard_manifest={"x": "y" * 9000}),
                        plan=[dict(node_id="n", start=0, end=4, device="cpu", peer_id="secret-peer")],
                        metrics=dict(generated_tokens=7, total_seconds=2.5, stage_rpc_timings=[{"seconds": 1}] * 500),
                        gateway_log_tail=["line" * 50] * 50, stage_status={"n": {"log_tail": ["x" * 200] * 35}},
                        _checkpoint_token_ids=[1, 2])
            store.save(full)
            store.save(dict(id="b", owner_user_id="other", status="queued"))
            [short] = store.summaries({"me"})
            self.assertLess(len(json.dumps(short)), 700)
            self.assertEqual(short["plan"], [dict(node_id="n", start=0, end=4, device="cpu")])
            self.assertEqual(short["metrics"], dict(generated_tokens=7, total_seconds=2.5))
            self.assertEqual(short["spec"], dict(model_id="m", prompt="p" * 160, auto_peers=True))
            self.assertEqual(store.get("a")["metrics"], full["metrics"])
            self.assertEqual([j["id"] for j in store.summaries()], ["b", "a"])


class RestartTests(unittest.IsolatedAsyncioTestCase):
    """What a new coordinator process does with the runs of the last one."""

    async def restart(self, steps, gateway_has=None, providers=True):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                os.environ, COMPUTETORRENT_JOB_DATA=folder, COMPUTETORRENT_EXECUTION_MODE="persistent"):
            cluster = multi.Cluster(folder, {"a": 50, "b": 50})
            seen = dict(cluster.manager.active_seeders)
            if not providers:
                cluster.manager.active_seeders.clear()
            store = distributed.Store(str(Path(folder) / "jobs.sqlite3"))
            store.save(dict(id="c" * 32, owner_user_id="me", status="running", created_at=5.0, prefix="ct-old", persistent=True,
                            pool_id="old", plan=[dict(node_id="gone", start=0, end=4, peer_id="old")],
                            stage_status={"gone": {"status": "serving"}}, _checkpoint_token_ids=[11, 12, 13],
                            spec={**multi.SPEC, "prompt": "fixture", "layers": 4, "weights_bytes": 5}))

            async def background(fn, *args):
                if args and args[0] == "/jobs/" + "c" * 32 and "c" * 32 not in cluster.gateway_jobs and gateway_has:
                    return gateway_has
                return await cluster.background(fn, *args)
            with patch.object(distributed.asyncio, "to_thread", side_effect=background), \
                    patch.object(distributed.asyncio, "sleep", side_effect=multi.short_sleep):
                app = FastAPI()
                distributed.install(app, cluster.manager)
                call = {(m, r.path.removeprefix("/api/distributed")): r.endpoint for r in all_routes(app) for m in r.methods}
                self.call = call
                for hook in app.router.on_startup:
                    await hook()
                try:
                    await steps(cluster, lambda: call["GET", "/jobs/{id}"]("c" * 32, multi.REQUEST), seen)
                finally:
                    for hook in app.router.on_shutdown:
                        await hook()

    async def test_run_continues_from_its_tokens_once_providers_are_back(self):
        async def steps(cluster, job, seen):
            await multi.REAL_SLEEP(.3)
            self.assertEqual(((await job())["status"], cluster.gateway_jobs), ("queued", {}))
            cluster.manager.active_seeders.update(seen)
            await multi.until(lambda: multi.MultiRouteTests.is_true("c" * 32 in cluster.gateway_jobs))
            [sent] = cluster.gateway_jobs["c" * 32]
            self.assertEqual(sent["resume_from_token_ids"], [11, 12, 13])
            self.assertEqual((sent["owner_user_id"], sent["created_at"], sent["spec"]["prompt"]), ("me", 5.0, "fixture"))
            self.assertNotIn("gone", [s["node_id"] for s in sent["plan"]] + list(sent["stage_status"]))
            self.assertIn("c" * 32, cluster.cancels)
            cluster.finished.add("c" * 32)

            async def completed():
                return (await job())["status"] == "completed"
            await multi.until(completed)
        # Operators see these jobs too.
        with patch.dict(multi.REQUEST.state.principal.__dict__, user_id="me", is_operator=False, role="full_node"):
            await self.restart(steps, providers=False)

    async def test_answer_that_was_finished_meanwhile_is_kept(self):
        async def steps(cluster, job, seen):
            async def completed():
                return (await job())["status"] == "completed"
            await multi.until(completed)
            self.assertEqual(((await job())["result"], cluster.gateway_jobs), ("the answer", {}))
        with patch.dict(multi.REQUEST.state.principal.__dict__, user_id="me", is_operator=False, role="full_node"):
            await self.restart(steps, gateway_has=dict(status="completed", result="the answer", metrics={}))

    async def test_waiting_run_can_be_cancelled(self):
        async def steps(cluster, job, seen):
            await multi.REAL_SLEEP(.1)
            self.assertEqual((await self.call["DELETE", "/jobs/{id}"]("c" * 32, multi.REQUEST))["status"], "cancelled")
            cluster.manager.active_seeders.update(seen)
            await multi.REAL_SLEEP(.4)
            self.assertEqual(((await job())["status"], cluster.gateway_jobs), ("cancelled", {}))
        with patch.dict(multi.REQUEST.state.principal.__dict__, user_id="me", is_operator=False, role="full_node"):
            await self.restart(steps, providers=False)

    async def test_gives_up_when_no_provider_returns(self):
        async def steps(cluster, job, seen):
            async def failed():
                return (await job())["status"] == "failed"
            await multi.until(failed)
            self.assertIn("Coordinator restarted", (await job())["error"])
        with patch.dict(multi.REQUEST.state.principal.__dict__, user_id="me", is_operator=False, role="full_node"), \
                patch.object(distributed, "RESUME_WAIT_SECONDS", .5):
            await self.restart(steps, providers=False)


class SafeWeightTests(unittest.TestCase):
    def test_coordinator_refuses_pickle_only_models(self):
        with self.assertRaisesRegex(ValueError, "pickle"):
            validate_checkpoint_weights([{"rfilename": "pytorch_model.bin", "size": 10 ** 9}], "org/old")
        both = validate_checkpoint_weights([{"rfilename": "pytorch_model.bin", "size": 10 ** 9},
                                            {"rfilename": "model.safetensors", "size": 10 ** 8}], "org/both")
        self.assertEqual((both["weight_format"], both["weights_bytes"]), ("safetensors", 10 ** 8))

    def test_runtime_refuses_to_load_pickle_files(self):
        path = Path(__file__).resolve().parents[1] / "08-provider-node/06-petals-runtime/model_adapter.py"
        spec = importlib.util.spec_from_file_location("ct_safe_adapter", path)
        adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adapter)
        torch = SimpleNamespace(load=lambda *args, **kwargs: self.fail("the file was loaded"))
        with patch.dict(sys.modules, torch=torch):
            adapter.refuse_pickle_weights()
            with self.assertRaisesRegex(RuntimeError, "safetensors"):
                torch.load("pytorch_model.bin", weights_only=True)


if __name__ == "__main__":
    unittest.main()
