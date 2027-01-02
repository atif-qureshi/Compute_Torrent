"""Stopping a job before it runs, per-user job history, and refusing unsafe weight files."""
import asyncio
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI

import test_sun_multi_route as multi
import distributed
from model_architectures import validate_checkpoint_weights

USER = SimpleNamespace(state=SimpleNamespace())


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
                call = {(m, r.path.removeprefix("/api/distributed")): r.endpoint for r in app.routes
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
            # A restart also closes the jobs beyond the newest 100.
            again = distributed.Store(store.path)
            self.assertEqual({j["status"] for j in again.all({"me"})}, {"failed"})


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
