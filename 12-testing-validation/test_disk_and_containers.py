"""Disk cleanup, container hardening, and work that must not repeat on every heartbeat."""
import importlib.util
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "08-provider-node/06-petals-runtime"
SHELLS = [ROOT / folder / "05-desktop-app-shell" for folder in ("08-provider-node", "desktop")]


def load(name, path, **environment):
    with patch.dict(os.environ, environment), patch.object(sys, "path", [str(Path(path).parent), *sys.path]):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


class DiskTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def file(self, name, size, age_hours):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        then = time.time() - age_hours * 3600
        os.utime(path, (then, then))
        return path

    def test_gateway_keeps_recent_and_running_jobs(self):
        gateway = load("gateway_cleanup", RUNTIME / "gateway.py", PETALS_JOB_DIR=str(self.folder), COMPUTETORRENT_API_TOKEN="x")
        old, running, recent = "a" * 32, "b" * 32, "c" * 32
        for job, age in ((old, 100), (running, 100), (recent, 1)):
            for end in ("request.json", "log", "result.json"):
                self.file(f"{job}.{end}", 10, age)
        self.file("unrelated.txt", 10, 1000)
        self.assertEqual(gateway.prune_job_files(self.folder, {running}, max_age=72 * 3600, max_bytes=10 ** 6), [old])
        self.assertEqual({p.name.split(".")[0] for p in self.folder.iterdir()}, {running, recent, "unrelated"})

    def test_gateway_deletes_the_oldest_until_the_rest_fits(self):
        gateway = load("gateway_cleanup", RUNTIME / "gateway.py", PETALS_JOB_DIR=str(self.folder), COMPUTETORRENT_API_TOKEN="x")
        jobs = [c * 32 for c in "abcd"]
        for index, job in enumerate(jobs):
            self.file(f"{job}.log", 100, 10 - index)
        self.assertEqual(gateway.prune_job_files(self.folder, set(), max_age=10 ** 9, max_bytes=250), jobs[:2])

    def test_layer_cache_drops_models_used_longest_ago(self):
        layers = load("layer_cleanup", RUNTIME / "layer_server.py")
        for model, age in (("old--1", 50), ("mid--1", 20), ("busy--1", .2), ("now--1", 90)):
            self.file(f"{model}/blocks/layer.safetensors", 100, age)
            self.file(f"{model}/.last-used", 0, age)
        keep = self.folder / "now--1"
        os.makedirs(keep / "stage-0-1")
        os.link(keep / "blocks/layer.safetensors", keep / "stage-0-1/layer.safetensors")
        self.assertEqual(layers.prune_layer_cache(self.folder, keep, 1000), [])
        self.assertEqual(layers.prune_layer_cache(self.folder, keep, 250), ["old--1"])
        # Another provider on this computer may still be reading the one from 12 minutes ago.
        self.assertEqual(layers.prune_layer_cache(self.folder, keep, 0), ["mid--1"])
        self.assertEqual({p.name for p in self.folder.iterdir()}, {"busy--1", "now--1"})

    def test_layer_cache_forgets_models_after_a_month(self):
        layers = load("layer_cleanup", RUNTIME / "layer_server.py")
        self.file("old--1/blocks/a", 10, 24 * 40)
        self.file("new--1/blocks/a", 10, 24 * 2)
        for name, age in (("old--1", 24 * 40), ("new--1", 24 * 2)):
            self.file(f"{name}/.last-used", 0, age)
        self.assertEqual(layers.prune_layer_cache(self.folder, None, 10 ** 9), ["old--1"])


class ContainerTests(unittest.TestCase):
    def test_every_job_container_gets_no_swap_beyond_its_memory(self):
        for shell in SHELLS:
            source = (shell / "petals_control.py").read_text(encoding="utf-8")
            self.assertEqual(source.count('"--memory", f"{memory_gb}g", "--memory-swap", f"{memory_gb}g"'), 2)
            self.assertEqual(source.count('"--memory",'), 2)

    def test_gguf_container_arguments(self):
        for shell in SHELLS:
            runtime, calls = load("gguf_args", shell / "inference_runtime.py"), []
            with tempfile.TemporaryDirectory() as folder:
                model = Path(folder) / "models/m/m.gguf"
                model.parent.mkdir(parents=True)
                model.write_bytes(b"model")

                def run(args, **_):
                    calls.append(args)
                    if args[1] == "run":
                        mount = next(a for a in args if a.endswith(":/task:rw"))
                        (Path(mount[:-len(":/task:rw")]) / "result.txt").write_text("answer")
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                with patch.object(runtime.subprocess, "run", side_effect=run):
                    runtime.run_inference(dict(model_name="m", model_file="m.gguf", model_sha256=runtime.sha256_file(model),
                                               prompt="hi", memory_limit_gb=4), models_dir=str(Path(folder) / "models"), workspace_dir=folder)
            args = next(a for a in calls if a[1] == "run")
            value = lambda flag: args[args.index(flag) + 1]
            self.assertEqual((value("--memory"), value("--memory-swap"), value("--network"), value("--cap-drop"), value("--user")),
                             ("4g", "4g", "none", "ALL", "65534:65534"))
            self.assertRegex(next(a for a in args if "llama.cpp" in a), r"@sha256:[0-9a-f]{64}$")

    def test_images_are_pinned_and_web_apps_do_not_run_as_root(self):
        for file in ("Website", "01-submitter-portal", "admin-dashboard", "07-network-layer", "orchestrator"):
            text = (ROOT / file / "Dockerfile").read_text(encoding="utf-8-sig")
            for base in re.findall(r"^FROM (\S+)", text, re.M):
                self.assertRegex(base, r"@sha256:[0-9a-f]{64}$", file)
            if file in ("Website", "01-submitter-portal", "admin-dashboard"):
                self.assertRegex(text, r"\nUSER node\n")
                self.assertLess(text.index("\nUSER node"), text.index("\nCMD"))
        compose = (ROOT / "docker-compose.local.yml").read_text(encoding="utf-8")
        for image in re.findall(r"llama\.cpp:[^\s}]+|image: postgres\S+", compose):
            self.assertRegex(image, r"@sha256:[0-9a-f]{64}$")

    def test_web_portals_get_neither_the_admin_key_nor_the_data_folder(self):
        compose = (ROOT / "docker-compose.local.yml").read_text(encoding="utf-8")
        for name in ("portal", "website"):
            service = re.search(rf"^  {name}:\n(.*?)(?=^  \S|^\S|\Z)", compose, re.M | re.S)[1]
            self.assertNotIn("ADMIN", service)
            self.assertNotIn("./runtime", service)


class RepeatedWorkTests(unittest.IsolatedAsyncioTestCase):
    async def test_ordinary_heartbeats_do_not_scan_the_open_tasks(self):
        import test_account_security as accounts
        accounts.AccountTests.setUpClass()
        self.addCleanup(accounts.AccountTests.doClassCleanups)
        main, scans = accounts.AccountTests.main, []

        async def scan():
            scans.append(1)
            main._allocated_at = time.monotonic()
        main.manager.seeder_info["hb"] = {"state": "busy"}
        self.addCleanup(main.manager.seeder_info.pop, "hb")
        with patch.object(main, "allocate_pending_tasks", scan):
            main._allocated_at = time.monotonic()
            for state in ("busy", "busy", "idle", "idle", "idle", "paused", "idle"):
                await main.handle_seeder_message("hb", dict(type="heartbeat", state=state))
            self.assertEqual(len(scans), 2, "only when it became free")
            main._allocated_at -= 31
            await main.handle_seeder_message("hb", dict(type="heartbeat", state="idle"))
            self.assertEqual(len(scans), 3, "the slow repeat")

    async def test_admin_tick_looks_at_the_providers_once(self):
        sys.path.insert(0, str(ROOT / "orchestrator/app"))
        from admin_routes import AdminTelemetryHub
        hub = AdminTelemetryHub(dict(manager=SimpleNamespace(active_seeders={}, seeder_info={}), db_available=False, get_db=None,
                                     Seeder=None, Task=None, mock_seeders={}, mock_tasks={}, sanitize_shared=dict, sanitize_profile=dict,
                                     get_distributed_controls=lambda: None))
        sent, looks, real = [], [], hub.build_nodes

        class Browser:
            async def send_text(self, text):
                sent.append(text)
        hub.ws_clients.add(Browser())
        import asyncio
        with patch.object(hub, "build_nodes", side_effect=lambda: looks.append(1) or real()), \
                patch.object(hub, "build_health_checks_sync", return_value={}):
            task = asyncio.create_task(hub._sample_loop())
            while not sent:
                await asyncio.sleep(.01)
            task.cancel()
        self.assertEqual(len(looks), 1)
        self.assertIn('"analytics_point"', sent[0])

    async def test_provider_addresses_are_not_looked_up_unless_asked(self):
        sys.path.insert(0, str(ROOT / "orchestrator/app"))
        import admin_routes
        hub = admin_routes.AdminTelemetryHub({})
        with patch.object(admin_routes.urllib.request, "urlopen") as opened, patch.dict(os.environ, COMPUTETORRENT_GEOIP_LOOKUP=""):
            self.assertEqual(hub._classify_geo_sync("8.8.8.8")["source"], "disabled")
            opened.assert_not_called()


if __name__ == "__main__":
    unittest.main()
