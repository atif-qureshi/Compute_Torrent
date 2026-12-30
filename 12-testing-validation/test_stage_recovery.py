"""Only the broken stage is rebuilt; its inputs are replayed, everyone else is left alone.

The providers are fakes with a real attention-like cache (a running sum), so a
wrong replay changes the numbers. smoke_stage_recovery.py does this with real
Petals servers.
"""
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import torch
except ImportError as exc:
    raise unittest.SkipTest(f"needs torch: {exc}")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "08-provider-node" / "06-petals-runtime"))
import generate_job


class Provider:
    def __init__(self, scale):
        self.scale, self.up, self.hang, self.failures, self.seen = scale, True, None, 0, []


class Manager:
    def __init__(self):
        self.config, self.allowed_servers = types.SimpleNamespace(), None
        self._thread_start_lock = threading.Lock()

    @staticmethod
    def _peer_ids_to_set(peers):
        return set(peers)

    def is_alive(self):
        return True

    def update(self, wait):
        pass

    def on_request_success(self, peer):
        pass


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.providers = providers = dict(pa=Provider(2.), pb=Provider(3.), pc=Provider(3.))

        class Session:
            def __init__(self, manager, max_length):
                self.provider, self.position, self.cache = providers[next(iter(manager.allowed_servers))], 0, 0.

            def step(self, hidden):
                p = self.provider
                p.seen.append(hidden.shape[1])
                if p.hang:
                    p.hang.wait(20)
                if p.failures:
                    p.failures -= 1
                    raise ConnectionError("blip")
                if not p.up:
                    raise ConnectionError("gone")
                out = self.cache + torch.cumsum(hidden * p.scale, dim=1)
                self.cache, self.position = out[:, -1:], self.position + hidden.shape[1]
                return out

            def close(self):
                pass
        module = types.ModuleType("petals.client.inference_session")
        module.InferenceSession = Session
        fakes = {name: types.ModuleType(name) for name in ("petals", "petals.client")}
        patcher = patch.dict(sys.modules, {**fakes, "petals.client.inference_session": module})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.offers, self.reports = {}, []

        class Remote:
            def __getitem__(self, _):
                return types.SimpleNamespace(sequence_manager=Manager())
        self.plan = [dict(node_id=n, peer_id="p" + n, start=i, end=i + 1) for i, n in enumerate("ab")]
        self.runner = generate_job.StageRunner(Remote(), self.plan, [], replacements=lambda: self.offers,
                                               report=self.report, wait_seconds=30)
        self.runner.max_length = 100

    def report(self, peer, error):
        self.reports.append(peer)
        self.offers = {peer: dict(node_id="c", peer_id="pc")}

    def answer(self, before_step=lambda n: None):
        outputs = []
        for step, count in enumerate((3, 1, 1, 1)):
            before_step(step)
            hidden = torch.ones(1, count, 2) * (step + 1)
            for index in range(2):
                hidden, _ = self.runner.step(index, hidden)
            outputs.append(hidden)
        return torch.cat(outputs, dim=1)

    def expected(self):
        first = torch.cumsum(torch.tensor([1., 1, 1, 2, 3, 4]) * 2, 0)
        return (torch.cumsum(first * 3, 0))[None, :, None].expand(1, 6, 2)

    def test_dead_provider_is_reported_then_replaced_and_replayed(self):
        def lose(step):
            self.providers["pb"].up = step < 2
        self.assertTrue(torch.equal(self.answer(lose), self.expected()))
        self.assertEqual(self.reports, ["pb"])
        self.assertEqual(self.providers["pa"].seen, [3, 1, 1, 1], "the healthy stage must not repeat work")
        self.assertEqual(self.providers["pc"].seen, [5, 1])
        self.assertEqual([(e["stage_index"], e["to_node"], e["replayed_tokens"], e["same_provider"])
                          for e in self.runner.events], [(1, "c", 5, False)])
        self.assertEqual(self.plan[1], dict(node_id="c", peer_id="pc", start=1, end=2))

    def test_short_interruption_resumes_on_the_same_provider_without_a_report(self):
        def blip(step):
            self.providers["pa"].failures = int(step == 2)
        self.assertTrue(torch.equal(self.answer(blip), self.expected()))
        self.assertEqual(self.reports, [])
        self.assertEqual(self.providers["pa"].seen, [3, 1, 1, 5, 1])
        self.assertTrue(self.runner.events[0]["same_provider"])

    def test_silent_provider_is_left_as_soon_as_a_replacement_is_named(self):
        def silence(step):
            if step == 1:
                self.providers["pb"].hang = event = threading.Event()
                self.addCleanup(event.set)
                threading.Timer(.3, self.report, ("pb", "")).start()
        self.assertTrue(torch.equal(self.answer(silence), self.expected()))
        self.assertLess(self.runner.events[0]["recovery_seconds"], 5)

    def test_replacement_named_between_tokens_takes_over_at_the_next_one(self):
        self.providers["pd"] = Provider(2.)

        def move(step):
            if step == 3:
                self.offers = {"pa": dict(node_id="d", peer_id="pd")}
        self.assertTrue(torch.equal(self.answer(move), self.expected()))
        self.assertEqual(self.providers["pd"].seen, [6])
        self.assertEqual(len(self.providers["pa"].seen), 3)

    def test_our_own_mistake_is_not_blamed_on_a_provider(self):
        self.runner.max_length = 1
        with patch.object(sys.modules["petals.client.inference_session"], "InferenceSession",
                          side_effect=ValueError("Maximum length exceeded")), self.assertRaises(ValueError):
            self.answer()
        self.assertEqual(self.runner.events, [])

    def test_gives_up_after_the_wait_limit(self):
        self.runner.wait_seconds, self.providers["pb"].up = 0, False
        self.runner.report = lambda *_: None
        with self.assertRaisesRegex(RuntimeError, "pb failed and was not replaced"):
            self.answer()


class GatewayTests(unittest.TestCase):
    def test_replacement_reaches_only_a_running_job(self):
        import json
        import os
        import tempfile
        import urllib.error
        import urllib.request
        with tempfile.TemporaryDirectory() as folder, \
                patch.dict(os.environ, PETALS_JOB_DIR=folder, COMPUTETORRENT_API_TOKEN="fixture"):
            sys.modules.pop("gateway", None)
            import gateway
            server = gateway.ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            job = "a" * 32

            def replace(failed="F" * 20, peer="P" * 20):
                body = dict(id=job, failed_peer_id=failed, stage=dict(node_id="n", peer_id=peer, junk="x"))
                return json.load(urllib.request.urlopen(urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/jobs/replace", json.dumps(body).encode(),
                    {"Authorization": "Bearer fixture"}), timeout=5))["status"]
            self.assertEqual(replace(), "not_running")
            gateway.processes[job] = types.SimpleNamespace(poll=lambda: None)
            self.assertEqual((replace(), replace("G" * 20)), ("accepted", "accepted"))
            offers = json.loads((Path(folder) / f"{job}.replacement.json").read_text())
            self.assertEqual(offers, {k * 20: dict(node_id="n", peer_id="P" * 20) for k in "FG"})
            with self.assertRaises(urllib.error.HTTPError):
                replace(peer="../../etc")
            (Path(folder) / f"{job}.result.json").write_text("{}")
            self.assertEqual(replace(), "finished")


if __name__ == "__main__":
    unittest.main()
