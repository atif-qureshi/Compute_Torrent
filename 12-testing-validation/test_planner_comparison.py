"""The three planners that the experiments compare, and the scripts that compare them."""
import contextlib
import importlib.util
import io
import json
import random
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "orchestrator/app"), str(ROOT / "11-evaluation-benchmark"), str(Path(__file__).parent)]
import distributed
import petals_placement as petals
from test_sun_multi_route import MultiRouteTests, SPEC, calibration_key, provider, until


class PetalsPlacementTests(unittest.TestCase):
    def test_first_placement_equals_the_installed_petals(self):
        try:
            import numpy
            from petals.server.block_selection import _choose_best_start
        except ImportError as exc:
            self.skipTest(f"needs the pinned Petals runtime: {exc}")
        rng = random.Random(3)
        for _ in range(200):
            layers = rng.randint(4, 30)
            hosts = [(str(i), rng.randint(1, layers), rng.uniform(1, 50)) for i in range(rng.randint(1, 8))]
            speed, expected = numpy.zeros(layers), {}
            for name, width, rate in hosts:
                start = _choose_best_start(speed, width)
                speed[start:start + width] += rate
                expected[name] = (start, start + width)
            with patch.object(petals, "BALANCE_QUALITY", -1):  # Later moves are random in Petals.
                self.assertEqual(petals.place(layers, hosts), expected)

    def test_servers_move_when_the_first_places_were_poor(self):
        # The strong last server repairs what the join order left unbalanced.
        spans = petals.place(4, [("a", 4, 1), ("b", 2, 10), ("c", 2, 10), ("d", 2, 1)])
        covered = [sum(r for n, r in (("a", 1), ("b", 10), ("c", 10), ("d", 1)) if spans[n][0] <= b < spans[n][1])
                   for b in range(4)]
        self.assertGreaterEqual(min(covered), 11)

    def test_route_uses_servers_to_their_end_and_avoids_full_caches(self):
        spans = {"a": (0, 3), "b": (2, 4), "c": (0, 4)}
        rate = dict(a=.01, b=.01, c=.05)
        self.assertEqual(petals.route(4, spans, rate, dict(a=.01, b=.01, c=.01), server_rtt=lambda a, b: .01),
                         (("a", 0, 3), ("b", 3, 4)))
        self.assertEqual(petals.route(4, spans, rate, {}, lambda name, blocks: name != "b"), (("c", 0, 4),))
        self.assertIsNone(petals.route(5, spans, rate, {}))


class PlannerChoiceTests(MultiRouteTests):
    """Runs only the tests below, on the coordinator harness of the parent."""

    def test_each_request_can_name_its_planner(self):
        peers = {n: provider(r) for n, r in dict(slow=5, fast=20).items()}
        records = {calibration_key(SPEC, n, p, "cpu"): dict(source="gateway-stage-rpc-residual-v1",
                   estimated_round_trip_seconds=.01, measured_at=time.time(), transport="direct") for n, p in peers.items()}
        def plan(planner, past=()):
            note = {}
            stages = distributed.placement({**SPEC, "planner": planner}, peers, calibration=records, diagnostics=note,
                                           past_jobs=list(past))
            return [(s["node_id"], s["start"], s["end"]) for s in stages], note
        sun, note = plan("sun")
        self.assertEqual((sun, note["algorithm"]), ([("fast", 0, 4)], "sun_cg_bp_ws_rr_single_request"))
        stages, note = plan("petals")
        self.assertEqual((stages, note["algorithm"], len(note["hosted_ranges"])), ([("fast", 0, 4)], "petals_original", 2))
        # The baseline must not copy a split that Sun made for the same providers.
        old = dict(spec=SPEC, status="completed", created_at=1, plan=[dict(node_id="fast", start=0, end=1),
                   dict(node_id="slow", start=1, end=4)], optimizer=dict(requested_policy="sun"),
                   stage_status={n: dict(status="serving") for n in peers})
        stages, note = plan("baseline", [old])
        self.assertEqual(note["algorithm"], "baseline")
        self.assertNotEqual(stages, [("fast", 0, 1), ("slow", 1, 4)])
        with self.assertRaises(ValueError):
            distributed.parse_manifest(dict(model_id=SPEC["model_id"], prompt="x", planner="best"))
        self.assertEqual(distributed.parse_manifest(dict(model_id=SPEC["model_id"], prompt="x", planner="petals"))["planner"],
                         "petals")

    async def test_petals_pool_ignores_waiting_and_is_never_rearranged_by_sun(self):
        async def scenario(cluster, send, running, done, job):
            first = await running(await send())
            pool = cluster.controls["pool_manager"].get(first["pool_id"])
            self.assertEqual((pool.policy, first["optimizer"]["algorithm"]), ("petals", "petals_original"))
            await until(lambda: self.is_true(len(cluster.starts) == 2))
            again = await running(await send())
            self.assertEqual(again["optimizer"]["algorithm"], "petals_original_pool_reuse")
            for j in (first, again):
                await done(j["id"])
            self.join(cluster, "new", 100)
            await until(lambda: self.is_true("new" in pool.stages))
            self.assertIs(cluster.controls["pool_manager"].get(first["pool_id"]), pool)
        with patch.dict(SPEC, planner="petals"):
            await self.run_cluster(scenario, dict(fast=20, slow=15))


for name in [n for n in dir(MultiRouteTests) if n.startswith("test_")]:
    setattr(PlannerChoiceTests, name, None)


class SimulationTests(unittest.TestCase):
    def test_simulation_is_close_to_the_authors_simulator(self):
        import simulate_planners as simulation
        for planner, close in (("petals", .15), ("sun", .15)):
            run = simulation.simulate(planner, "cluster0", .1, 64, 60, 1, True)
            paper = simulation.PAPER["cluster0", .1, 64][planner][0]
            self.assertLess(abs(run["per_token"] - paper) / paper, close, (planner, run["per_token"], paper))
        self.assertEqual(simulation.simulate("petals", "cluster0", .1, 64, 5, 1, True)["blocks"], dict(A100=53, MIG=4))


class LiveScriptTests(unittest.TestCase):
    def run_script(self, *arguments, fail=()):
        import run_live_experiments as live
        jobs = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self, body):
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                recipe = json.loads(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["content"])
                number = f"j{len(jobs)}"
                jobs[number] = recipe
                self.answer(dict(id=number))

            def do_GET(self):
                number = self.path.rsplit("/", 1)[1]
                if number == "status":
                    return self.answer(dict(status="ready"))
                planner = jobs[number]["planner"]
                if planner in fail:
                    return self.answer(dict(id=number, status="failed", error="no memory", plan=[]))
                total = dict(baseline=20, petals=10, sun=5, auto=5)[planner]
                self.answer(dict(id=number, status="completed", plan=[dict(node_id="n", start=0, end=4)],
                                 spec=dict(prompt="secret question", model_id="m"), optimizer=dict(planner_seconds=.01),
                                 metrics=dict(prefill_latency_seconds=2, distributed_generation_seconds=total, generated_tokens=10)))
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as folder:
            out, raw = io.StringIO(), Path(folder) / "raw.jsonl"
            argv = ["x", *arguments, "--url", f"http://127.0.0.1:{server.server_port}", "--output", str(raw)]
            with patch.object(sys, "argv", argv), patch.dict("os.environ", COMPUTETORRENT_API_TOKEN="t"), \
                    contextlib.redirect_stdout(out):
                live.main()
            return out.getvalue(), raw.read_text(), jobs

    def test_planners_alternate_and_only_completed_runs_are_averaged(self):
        text, raw, jobs = self.run_script("planners", "--repeats", "2", fail={"petals"})
        self.assertEqual([j["planner"] for j in jobs.values()],
                         ["baseline", "baseline", "petals", "sun", "petals", "sun", "baseline"])
        rows = {line.split(" | ")[1]: line for line in text.splitlines() if line.startswith("| not limited")}
        self.assertIn("| sun | 2 | 0.500 ± 0.000 | 2.000 ± 0.000 | 0.333 ± 0.000 | 0.0100 ± 0.0000 | +75% |", rows["sun"])
        self.assertIn("| petals | 0 | not measured |", rows["petals"])
        self.assertNotIn("secret question", raw)
        self.assertEqual(len(raw.splitlines()), 7)

    def test_several_users(self):
        text, _, jobs = self.run_script("users", "--users", "1", "3")
        self.assertEqual(len(jobs), 4)
        self.assertIn("| not limited | 3 | 3/3 | 2.00 ± 0.00 |", text)


if __name__ == "__main__":
    unittest.main()
