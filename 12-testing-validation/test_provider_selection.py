"""Step 2 of the Studio: what a model needs, how many providers it gets, and what is missing."""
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
sys.path.insert(0, str(Path(__file__).resolve().parent))
import distributed
import provider_sizing as sizing
import test_sun_multi_route as multi
from sun_optimizer import Server
from sun_runtime import sun_plan

SHA = "a" * 40


def peer(ram=6.8, gpu=0, **extra):
    return {**dict(state="idle", busy=False), **extra, "profile": dict(
        petals_enabled=True, docker_ok=True, petals_protocol_version=1, petals_network_revision=2,
        petals_capacity_protocol=2, free_ram_gb=ram, memory_limit_gb=ram, disk_free_gb=50, gpu_free_mib=gpu,
        petals_cuda_ready=gpu > 0, petals_weight_formats=dict(cuda=["float16"], cpu=["float32"]))}


def cluster(count, ram=6.8):
    return {f"n{i}": peer(ram) for i in range(count)}


def spec(model, **extra):
    return {"model_id": model, **distributed.CATALOG[model], **extra}


BLOOM, LLAMA, BIG = "bigscience/bloom-560m", "example/llama-3b", "bigscience/bloom-7b1"
# A medium model that needs three of these computers; the real catalog has none with safetensors.
distributed.CATALOG[LLAMA] = {"layers": 26, "hidden_size": 3200, "parameters": 3426473600, "label": "Llama 3B"}


class SizingTests(unittest.TestCase):
    def test_eight_equal_computers_give_each_model_what_it_needs(self):
        found = {m: distributed.live_selection(spec(m), cluster(8)) for m in (BLOOM, LLAMA, BIG)}
        self.assertEqual({m: (f["min_providers"], f["max_providers"]) for m, f in found.items()},
                         {BLOOM: (1, 2), LLAMA: (3, 4), BIG: (5, 6)})
        for f in found.values():
            self.assertTrue(f["smooth"])
            self.assertIsNone(f["shortage"])
            self.assertEqual(sum(p["expected"] for p in f["providers"]), f["max_providers"])

    def test_planner_uses_exactly_the_number_shown(self):
        for model in (BLOOM, LLAMA, BIG):
            peers = cluster(8)
            shown = distributed.live_selection(spec(model), peers)
            plan = distributed.placement(distributed.auto_peer_limits(
                spec(model, revision=SHA, auto_peers=True, min_peers=1, max_peers=8), peers), peers)
            self.assertEqual({s["node_id"] for s in plan}, {p["node_id"] for p in shown["providers"] if p["expected"]})

    def test_official_needs_do_not_depend_on_who_is_online(self):
        need = distributed.model_requirements(spec(BLOOM))
        self.assertEqual((need["parameters"], need["layers"], need["weights_gb"]),
                         (559214592, 24, {"float32": 2.1, "float16": 1.0}))
        # One machine with exactly the stated memory really gets the whole model.
        for model in distributed.CATALOG:
            need = distributed.model_requirements(spec(model))
            for one in (peer(need["ram_gb"]), peer(8, gpu=need["vram_gb"] * 1024)):
                self.assertEqual(distributed.provider_capacity(spec(model), one)[0], need["layers"], model)

    def test_reported_shortage_is_what_closes_the_gap(self):
        peers = cluster(2)
        found = distributed.live_selection(spec(BIG), peers)
        need = found["shortage"]
        self.assertFalse(found["can_host"])
        self.assertEqual((need["missing_layers"], need["extra_providers"]), (16, 3))
        self.assertTrue(distributed.live_selection(spec(BIG), cluster(2 + need["extra_providers"]))["can_host"])
        self.assertFalse(distributed.live_selection(spec(BIG), cluster(1 + need["extra_providers"]))["can_host"])
        more_ram = {**peers, "n0": peer(6.8 + need["ram_gb"])}
        self.assertTrue(distributed.live_selection(spec(BIG), more_ram)["can_host"])
        with_gpu = {**peers, "gpu": peer(8, gpu=need["vram_gb"] * 1024)}
        self.assertTrue(distributed.live_selection(spec(BIG), with_gpu)["can_host"])

    def test_nobody_online_and_too_small_computers(self):
        need = distributed.live_selection(spec(LLAMA), {})["shortage"]
        self.assertTrue(distributed.live_selection(
            spec(LLAMA), cluster(need["extra_providers"], need["like_free_ram_gb"]))["can_host"])
        small = distributed.live_selection(spec(BIG), cluster(8, 3))["shortage"]
        self.assertIsNone(small["extra_providers"])  # Only 8 can take part, so a ninth would not help.
        self.assertTrue(distributed.live_selection(spec(BIG), cluster(8, small["free_ram_per_provider_gb"]))["can_host"])
        self.assertIn("at most 8", sizing.shortage_text(small, 30))

    def test_tight_cluster_says_what_would_make_it_smooth(self):
        found = distributed.live_selection(spec(BIG), cluster(5))
        self.assertTrue(found["can_host"] and not found["smooth"])
        self.assertEqual((found["min_providers"], found["max_providers"]), (5, 5))
        self.assertTrue(distributed.live_selection(
            spec(BIG), cluster(5 + found["smooth_shortage"]["extra_providers"]))["smooth"])

    def test_fast_but_small_providers_do_not_make_a_limited_run_fail(self):
        ordered = [dict(capacity=c) for c in (4, 4, 20, 10)]
        self.assertEqual([c["capacity"] for c in sizing.keep_enough_capacity(ordered, 24, 2)], [4, 20])
        self.assertEqual([c["capacity"] for c in sizing.keep_enough_capacity(ordered, 8, 2)], [4, 4])

    def test_measured_capacity_replaces_the_estimate(self):
        from test_native_capacity_allocation import record
        peers = cluster(4)
        for info in peers.values():
            info["profile"]["petals_capacity"] = record(4, 8)
        found = distributed.live_selection(spec(BLOOM), peers)
        self.assertEqual((found["min_providers"], found["max_providers"]), (3, 4))
        self.assertTrue(all(p["measured"] for p in found["providers"]))

    def test_sun_keeps_the_automatic_limit_when_a_spread_placement_needs_more_hops(self):
        # Fast small providers scatter the layers; the two large ones hold the model.
        import random
        rng, used_last_resort = random.Random(1), 0
        for _ in range(300):
            layers = rng.randint(8, 30)
            caps = {f"n{i}": rng.randint(1, layers) for i in range(rng.randint(2, 8))}
            size = sizing.size_selection(layers, caps.values())
            if not size["can_host"]:
                continue
            servers = [Server(n, c * 110, 100, 10, rng.uniform(.01, .2), {"coordinator": rng.uniform(.001, .1)}, c)
                       for n, c in caps.items()]
            fake = (servers, dict.fromkeys(caps, "cpu"), caps, {n: {} for n in caps})
            limits = dict(layers=layers, auto_peers=True, min_peers=size["min_providers"], max_peers=size["max_providers"])
            with patch("sun_runtime.prepare_sun_servers", return_value=fake):
                plan, note = sun_plan(limits, {}, None, None, {}, target_requests=2)
            self.assertLessEqual(size["min_providers"], len(plan))
            self.assertLessEqual(len(plan), size["max_providers"])
            self.assertEqual((plan[0]["start"], plan[-1]["end"]), (0, layers))
            used_last_resort += len(note["reference_placement"]) < len(caps)
        print("placements restricted to the largest providers:", used_last_resort)


class CoordinatorTests(multi.MultiRouteTests):
    """The real endpoints, with fake providers and gateway."""

    def install(self, peers, folder):
        manager = SimpleNamespace(active_seeders=dict.fromkeys(peers, object()), seeder_info=peers)
        app = FastAPI()
        distributed.install(app, manager)
        return manager.active_seeders, {(m, r.path.rsplit("/", 1)[-1]): r.endpoint for r in all_routes(app) for m in getattr(r, "methods", ())}

    async def test_catalog_busy_paused_and_submit_shortage(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(
                os.environ, COMPUTETORRENT_JOB_DATA=folder, COMPUTETORRENT_EXECUTION_MODE="ephemeral"):
            peers = {"a": peer(), "b": peer(busy=True), "c": {**peer(), "state": "paused"}}
            active, call = self.install(peers, folder)
            entries = {m["model_id"]: m["selection"] for m in await call["GET", "catalog"](multi.REQUEST)}
            self.assertEqual((entries[BLOOM]["status"], entries[BLOOM]["max_providers"]), ("tight", 1))
            self.assertEqual(entries[LLAMA]["status"], "short")
            peers["d"] = active["d"] = peer(busy=True)
            entries = {m["model_id"]: m["selection"] for m in await call["GET", "catalog"](multi.REQUEST)}
            self.assertEqual(entries[LLAMA]["status"], "busy")
            with patch.object(distributed, "resolve_revision",
                              side_effect=lambda s, extra=None: {**s, "revision": SHA, **distributed.CATALOG[s["model_id"]]}):
                recipe = dict(prompt="hi", auto_peers=True)
                answer = await call["POST", "preflight"](
                    distributed.Upload(content={**recipe, "model_id": BIG}), multi.REQUEST)
                self.assertIn("cannot hold", answer["reason"])
                answer = await call["POST", "preflight"](
                    distributed.Upload(content={**recipe, "model_id": LLAMA}), multi.REQUEST)
                self.assertEqual((answer["ok"], answer["eligible_providers"]), (True, 3))

    async def test_warm_pool_is_reused_and_copies_are_still_loaded(self):
        async def scenario(cluster, send, job, running, *rest):
            first = await running(await send())
            spec_used = first["spec"]
            self.assertTrue(spec_used["auto_peers"])
            self.assertLessEqual(len(first["plan"]), spec_used["max_peers"])
            # The limit counts the providers of one answer, not Sun's spare copies.
            self.assertEqual(len(cluster.starts), 4)
            second = await running(await send())
            self.assertTrue(second["optimizer"]["pool_reused"])
            self.assertEqual(len(cluster.starts), 4)
        with patch.dict(multi.SPEC, auto_peers=True):
            await self.run_cluster(scenario, dict(a=9, b=8, c=7, d=6))


# Only this file's cases, not the inherited ones.
for _name in [n for n in dir(multi.MultiRouteTests) if n.startswith("test_")]:
    setattr(CoordinatorTests, _name, None)

if __name__ == "__main__":
    unittest.main()
