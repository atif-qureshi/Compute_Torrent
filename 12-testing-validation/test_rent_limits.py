"""The provider confirms what is rented out, and a job must get exactly that."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import customtkinter as ctk

ROOT = Path(__file__).resolve().parents[1]
for folder in ("08-provider-node/05-desktop-app-shell", "08-provider-node/06-petals-runtime", "orchestrator/app"):
    sys.path.insert(0, str(ROOT / folder))
import model_adapter  # noqa: E402
import petals_control  # noqa: E402
import provider_views as ui  # noqa: E402
import rent_limits as rent  # noqa: E402
from production_seeder import ComputeTorrentSeeder, websocket_profile  # noqa: E402

GIB = 2**30
GPU = {"name": "RTX 3060", "vram_mib": 8192, "free_mib": 7600, "vendor": "NVIDIA"}


def computer(**changes):
    return {"cpu_cores": 8, "physical_cores": 4, "RAM": 16, "free_ram_gb": 11.0, "GPU": "RTX 3060", "VRAM": 8192,
            "CUDA": True, "gpu_count": 1, "gpu_devices": [GPU], "gpu_telemetry": [GPU], "gpu_free_mib": 7600,
            "petals_cuda_ready": True, "petals_image_ready": True, "docker_ok": True, "tier": 1,
            "docker_cpus": 8, "docker_memory_gb": 15.5, "disk_free_gb": 80, "cpu_model": "Test CPU", **changes}


class ChoiceTests(unittest.TestCase):
    def test_choice_that_fits_is_kept_exactly(self):
        limits = rent.choose(computer(), "4", "8", True, "6")
        self.assertEqual((limits.cpu, limits.ram_gb, limits.gpu_mib, limits.notes), (4, 8, 6144, ()))
        self.assertEqual(limits.text, "4 CPU cores, 8 GB RAM, 6 GB GPU memory")

    def test_every_change_is_explained(self):
        limits = rent.choose(computer(docker_memory_gb=7.6, docker_cpus=6), 32, 12, True, "20")
        self.assertEqual((limits.cpu, limits.ram_gb, limits.gpu_mib), (6, 7, 8192))
        self.assertEqual(len(limits.notes), 3)
        self.assertIn("Docker on this computer can use 7 GB", limits.notes[1])
        self.assertIn("at least 2 GB", rent.choose(computer(), 1, 1).notes[0])
        self.assertEqual(rent.choose(computer(), 1, 2, True, "1").gpu_mib, rent.MIN_GPU_MIB)

    def test_bad_numbers_are_refused(self):
        for values in (("x", 8), (4, ""), (4, 8, True, "all"), (4, 8, True, "nan"), (4, 8, True, "-1")):
            with self.assertRaises(ValueError):
                rent.choose(computer(), *values)

    def test_gpu_is_only_rented_when_chosen_and_usable(self):
        self.assertEqual(rent.choose(computer(), 4, 8, False, "6").gpu_mib, 0)
        self.assertEqual(rent.choose(computer(CUDA=False), 4, 8, True, "6").gpu_mib, 0)

    def test_number_shown_for_the_whole_gpu_means_all_of_it(self):
        gpu = {**GPU, "vram_mib": 8200}
        profile = computer(gpu_telemetry=[gpu])
        self.assertEqual(rent.choose(profile, 4, 8, True, rent.gb(8200)).gpu_mib, 8200)
        self.assertTrue(rent.whole_gpu(profile, 8200))

    def test_coordinator_is_told_only_what_is_rented(self):
        part = rent.shared_profile(computer(), 6144)
        self.assertEqual((part["gpu_free_mib"], part["petals_cuda_ready"], part["CUDA"]), (5632, True, False))
        off = rent.shared_profile(computer(), 0)
        self.assertEqual((off["gpu_free_mib"], off["petals_cuda_ready"], off["CUDA"]), (0, False, False))
        self.assertTrue(rent.shared_profile(computer(), 8192)["CUDA"])
        self.assertEqual(rent.shared_profile(computer(), None), computer())

    def test_moving_a_pool_does_not_plan_beyond_the_rented_gpu_memory(self):
        from pool_rebalancer import unloaded_peers
        profile = {**rent.shared_profile(computer(), 4096), "petals_capacity": {"block_bytes": GIB}}
        pool = SimpleNamespace(stages={"a": SimpleNamespace(start=0, end=2, device="cuda")})
        peers = unloaded_peers(pool, {"a": {"profile": profile, "state": "busy"}})
        self.assertEqual(peers["a"]["profile"]["gpu_free_mib"], 4096 - rent.CUDA_OVERHEAD_MIB)


def docker(cpus=4, ram=8, gpus=(), inside=None, total=15.5):
    """A stand-in for the docker command line."""
    def run(args, timeout=0):
        if args[1] == "inspect" and "HostConfig" in args[-1]:
            return json.dumps({"NanoCpus": int(cpus * 1e9), "Memory": int(ram * GIB),
                               "DeviceRequests": [{"DeviceIDs": list(gpus)}] if gpus else None})
        if args[1] == "inspect":
            return "true"
        if args[1] == "info":
            return f"8 {int(total * GIB)}"
        if args[1] == "exec":
            if inside is None:
                raise RuntimeError("no shell")
            return inside
        if args[1] == "stats":
            return '{"CPUPerc":"153.20%","MemUsage":"5.2GiB / 8GiB"}'
        return ""
    return Mock(side_effect=run)


class VerificationTests(unittest.TestCase):
    def check(self, command, cpu=4, ram=8, gpu=False):
        return rent.check_container(command, "job", cpu, ram, gpu)

    def test_exact_limits_pass_for_both_cgroup_versions(self):
        for inside in (f"400000 100000\n{8 * GIB}", f"400000\n100000\n{8 * GIB}"):
            self.assertTrue(self.check(docker(inside=inside))["checked_inside"])
        self.assertFalse(self.check(docker())["checked_inside"])
        self.check(docker(gpus=["0"]), gpu=True)

    def test_any_difference_is_refused(self):
        for command, message in (
                (docker(cpus=2), "rented 4 CPU cores, but Docker reports 2"),
                (docker(cpus=0), "no limit"), (docker(ram=4), "rented 8 GB RAM, but Docker reports 4.0 GB"),
                (docker(inside=f"max 100000\n{8 * GIB}"), "CPU cores, but The job's container reports no limit"),
                (docker(inside="400000 100000\nmax"), "RAM, but The job's container reports no limit"),
                (docker(inside="400000\n100000\n9223372036854771712"), "no limit"),
                (docker(total=7.6), "can only use 7.6 GB"), (docker(gpus=["0"]), "different GPU")):
            with self.subTest(message), self.assertRaisesRegex(rent.RentMismatch, message):
                self.check(command)
        with self.assertRaisesRegex(rent.RentMismatch, "different GPU"):
            self.check(docker(gpus=["all"]), gpu=True)
        with self.assertRaisesRegex(rent.RentMismatch, "Could not read"):
            self.check(Mock(side_effect=RuntimeError("daemon is gone")))

    def controller(self, folder, gpu_mib=0):
        control = petals_control.PetalsControl(folder)
        control.container, control.job_id, control.phase = "job", "a" * 32, "loading_model"
        control.gpu_limit_mib = gpu_mib
        (control.root / control.job_id).mkdir()
        return control, control.root / control.job_id

    def test_mismatch_removes_the_container_and_stays_visible(self):
        with tempfile.TemporaryDirectory() as folder:
            control, _ = self.controller(folder)
            command = docker(cpus=8)
            with patch.object(petals_control, "command", command):
                with self.assertRaises(rent.RentMismatch):
                    control._verify_rent(4, 8, "cpu")
                self.assertIn(["docker", "rm", "-f", "job"], [c.args[0] for c in command.call_args_list])
                self.assertIsNone(control.usage())
                control.stop(force=True)
            self.assertFalse(control.rent["ok"])

    def test_gpu_memory_is_verified_only_after_the_runtime_proved_its_cap(self):
        with tempfile.TemporaryDirectory() as folder:
            control, state = self.controller(folder, 6144)
            with patch.object(petals_control, "command", docker(gpus=["0"])):
                control._verify_rent(4, 8, "cuda")
                self.assertIn("checked while the model loads", control.rent["text"])
                (state / "status.json").write_text(json.dumps({"job_id": control.job_id, "status": "loading"}))
                self.assertEqual(control.status()["status"], "loading")
                self.assertFalse(control.rent["gpu_checked"])
                (state / "vram.json").write_text(json.dumps({"limit_mib": 6144, "enforced": True, "used_mib": 3000}))
                control.status()
                self.assertEqual(control.rent["text"], "Verified: 4 CPU cores, 8 GB RAM, 6 GB GPU memory")
                self.assertEqual(control.usage(), {"cpu_cores": 1.53, "ram_gb": 5.2, "gpu_mib": 3000})
                control.stop(force=True)
            self.assertIsNone(control.rent)

    def test_serving_without_a_gpu_cap_stops_the_job(self):
        with tempfile.TemporaryDirectory() as folder:
            control, state = self.controller(folder, 6144)
            command = docker(gpus=["0"])
            with patch.object(petals_control, "command", command):
                control._verify_rent(4, 8, "cuda")
                (state / "status.json").write_text(json.dumps({"job_id": control.job_id, "status": "serving"}))
                self.assertEqual(control.status()["status"], "failed")
            self.assertIn(["docker", "rm", "-f", "job"], [c.args[0] for c in command.call_args_list])
            self.assertFalse(control.rent["ok"])

    def test_gpu_that_is_not_rented_is_never_used(self):
        with tempfile.TemporaryDirectory() as folder:
            control = petals_control.PetalsControl(folder)
            control.gpu_limit_mib = 0
            with self.assertRaisesRegex(RuntimeError, "not rented"):
                control.measure_capacity({"job_id": "a" * 32, "device": "cuda", "spec": {}}, 4, 8)
            with self.assertRaisesRegex(RuntimeError, "not rented"):
                control._start({"job_id": "a" * 32, "spec": {"model_id": "m"},
                                "stage": {"device": "cuda", "start": 0, "end": 1}}, "ws://x", 4, 8)


class GpuCapTests(unittest.TestCase):
    def torch(self, enforced=True, total=8 * GIB):
        class OutOfMemoryError(RuntimeError):
            pass
        cuda = SimpleNamespace(OutOfMemoryError=OutOfMemoryError, set_per_process_memory_fraction=Mock(),
                               get_device_properties=lambda _i: SimpleNamespace(total_memory=total))
        return SimpleNamespace(cuda=cuda, uint8="uint8", empty=Mock(
            side_effect=OutOfMemoryError("over the limit") if enforced else None))

    def test_cap_leaves_room_for_cuda_and_is_tested(self):
        self.assertEqual(model_adapter.CUDA_OVERHEAD_MIB, rent.CUDA_OVERHEAD_MIB)
        torch = self.torch()
        with patch.dict(sys.modules, torch=torch):
            self.assertEqual(model_adapter.limit_vram(4096), 3584 * 2**20)
        self.assertEqual(torch.cuda.set_per_process_memory_fraction.call_args.args, (3584 / 8192, 0))
        self.assertGreater(torch.empty.call_args.args[0], 3584 * 2**20)

    def test_cap_that_does_not_hold_is_an_error(self):
        with patch.dict(sys.modules, torch=self.torch(enforced=False)):
            with self.assertRaisesRegex(RuntimeError, "not enforced"):
                model_adapter.limit_vram(4096)


class LayerServerTests(unittest.TestCase):
    def serve(self, request):
        """Run the real serve() with stand-ins for Petals, and return the order of events."""
        import layer_server
        events, written = [], []

        class DHT:
            peer_id = "peer"

            def __init__(self, **_kwargs):
                events.append("dht started")

        class Server:
            def __init__(self, **_kwargs):
                self.dht, self.module_container = hivemind.DHT(), None
                self.stop = Mock(is_set=Mock(return_value=True))
                events.append("server created")

            run = shutdown = Mock()

        hivemind = SimpleNamespace(DHT=DHT)
        server = SimpleNamespace(Server=Server, ModuleAnnouncerThread=type("T", (), {"run": None}))
        package = SimpleNamespace(server=server, block_functions=SimpleNamespace())
        modules = {
            "torch": SimpleNamespace(cuda=SimpleNamespace(memory_reserved=lambda _i: 2048 * 2**20)),
            "hivemind": hivemind, "hivemind.proto": Mock(), "hivemind.proto.runtime_pb2": Mock(),
            "petals": SimpleNamespace(server=package), "petals.server": package, "petals.server.server": server,
            "petals.server.block_functions": package.block_functions, "petals.utils": Mock(),
            "petals.utils.convert_block": SimpleNamespace(QuantType={"NONE": 0}), "model_adapter": model_adapter}
        with patch.dict(sys.modules, modules), patch.object(model_adapter, "TransferCodec"), \
                patch.object(model_adapter, "limit_vram", side_effect=lambda mib: events.append(f"cap {mib}")), \
                patch.object(layer_server, "prefetch_safetensors_layers", return_value=None), \
                patch.object(layer_server, "_write_progress", side_effect=lambda *a: written.append(a)), \
                patch("signal.signal"):
            layer_server.serve(request)
        return events, written

    def request(self, device, **extra):
        return {"spec": {"model_id": "m", "revision": "r"}, "stage": {"device": device, "start": 0, "end": 1},
                "bootstrap": [], "prefix": "p", "advertise_maddrs": [], **extra}

    def test_gpu_is_capped_after_the_dht_forks_and_before_layers_load(self):
        events, written = self.serve(self.request("cuda", vram_limit_mib=6144))
        self.assertEqual(events, ["dht started", "cap 6144", "server created"])
        self.assertEqual(written[0], ("/state/vram.json", {"limit_mib": 6144, "enforced": True, "used_mib": 2560}))

    def test_nothing_changes_without_a_gpu_limit(self):
        for request in (self.request("cuda"), self.request("cpu", vram_limit_mib=6144)):
            self.assertEqual(self.serve(request), (["dht started", "server created"], []))


class App(ctk.CTk):
    """The real screens and the real connect flow, without a network."""
    for name in ("render_resources", "render_connection_state", "render_rent", "update_work_history",
                 "show_onboarding", "start_connection", "connect_with_limits", "_apply_profile_update"):
        locals()[name] = getattr(ComputeTorrentSeeder, name)

    def __init__(self):
        super().__init__()
        self.geometry("1120x850")
        self.reset()

    def reset(self, **profile):
        self.profile, self.settings = computer(**profile), {}
        self.cpu_limit, self.memory_limit_gb, self.gpu_limit_mib = 2, 8, None
        self.petals = SimpleNamespace(gpu_limit_mib=None, rent=None)
        self.petals_enabled, self.orchestrator_url = True, "ws://127.0.0.1:8001/ws/seeder"
        self.enrollment_token, self.connection_note = "fixture", ""
        self.node_id = self.access_token = "fixture"
        self.connection_state, self.is_connected, self.paused = "Registered", True, False
        self.tasks_completed = self.credits_earned = 0
        self.recent_work, self.shutting_down = [], False
        self.connection_thread = self._confirm_dialog = None
        self.disconnect_requested = Mock()
        self.run_websocket = Mock()
        self.show_dashboard = Mock()
        self.save_settings = Mock()

    def clear_screen(self):
        for child in self.winfo_children():
            child.destroy()

    def __getattr__(self, name):
        if name in {"disconnect_provider", "install_petals_runtime", "refresh_hardware_profile", "toggle_pause"}:
            return lambda *args: None
        return super().__getattr__(name)


def widgets(parent):
    for child in parent.winfo_children():
        yield child
        yield from widgets(child)


def texts(parent):
    return [w.cget("text") for w in widgets(parent) if isinstance(w, ctk.CTkLabel)]


def press(parent, text):
    next(w for w in widgets(parent) if isinstance(w, ctk.CTkButton) and w.cget("text") == text).invoke()


def fill(entry, value):
    entry.delete(0, "end")
    entry.insert(0, value)


class ConfirmationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = App()

    @classmethod
    def tearDownClass(cls):
        cls.app.destroy()

    def open(self, cpu="4", ram="8", gpu="6", **profile):
        app = self.app
        app.reset(**profile)
        app.show_onboarding()
        fill(app.cpu_entry, cpu)
        fill(app.memory_entry, ram)
        if app.gpu_entry is not None:
            fill(app.gpu_entry, gpu)
        app.start_connection()
        app.update()
        return app

    def test_nothing_is_shared_before_confirm(self):
        app = self.open()
        shown = texts(app._confirm_dialog)
        for value in ("4", "8 GB", "6 GB", "2 GB"):
            self.assertIn(value, shown)
        self.assertIsNone(app.connection_thread)
        app.start_connection()  # A second click must not open a second window.
        press(app._confirm_dialog, "Go back")
        self.assertIsNone(app.connection_thread)
        self.assertEqual((app.cpu_entry.get(), app.memory_entry.get(), app.gpu_entry.get()), ("4", "8", "6"))
        app.save_settings.assert_not_called()

    def test_confirm_applies_exactly_what_was_shown(self):
        app = self.open()
        app.profile["petals_capacity"] = {"old": True}
        press(app._confirm_dialog, "Confirm and connect")
        self.assertEqual((app.cpu_limit, app.memory_limit_gb, app.gpu_limit_mib), (4, 8, 6144))
        self.assertEqual(app.petals.gpu_limit_mib, 6144)
        self.assertEqual((app.settings["gpu_shared"], app.settings["gpu_limit_mib"]), (True, 6144))
        self.assertNotIn("petals_capacity", app.profile)
        app.connection_thread.join(5)
        app.run_websocket.assert_called_once()

    def test_hardware_scan_does_not_close_the_confirmation(self):
        app = self.open()
        app._apply_profile_update()
        self.assertTrue(app._confirm_dialog.winfo_exists())
        press(app._confirm_dialog, "Go back")

    def test_gpu_found_after_the_confirmation_is_not_shared(self):
        app = self.open(CUDA=False)
        press(app._confirm_dialog, "Confirm and connect")
        app.profile["CUDA"] = True
        self.assertEqual(rent.shared_profile(app.profile, app.gpu_limit_mib)["gpu_free_mib"], 0)
        self.assertNotIn("gpu_shared", app.settings)

    def test_wrong_number_shows_an_error_instead_of_the_window(self):
        app = self.open(cpu="many")
        self.assertIsNone(app._confirm_dialog)
        self.assertIn("whole numbers", app.connection_error.cget("text"))

    def test_dashboard_shows_the_check_the_usage_and_a_warning(self):
        app = self.app
        app.reset()
        app.cpu_limit, app.gpu_limit_mib = 4, 6144
        ui.dashboard(app)
        app.petals.rent = {"ok": True, "text": "Verified: 4 CPU cores, 8 GB RAM, 6 GB GPU memory"}
        app.rent_usage = {"cpu_cores": 1.5, "ram_gb": 5.2, "gpu_mib": 3072}
        app.render_rent()
        self.assertTrue(app.rent_status.cget("text").startswith("Verified: 4 CPU cores"))
        self.assertEqual(app.rent_rows["ram"][1].cget("text"), "RAM: using 5.2 of 8 GB")
        self.assertAlmostEqual(app.rent_rows["gpu"][2].get(), 0.5)
        app.petals.rent = {"ok": False, "text": "You rented 8 GB RAM, but Docker reports 4.0 GB."}
        with patch.object(ui, "rent_warning") as warn:
            app.render_rent()
            app.render_rent()
        warn.assert_called_once()
        self.assertEqual(app.rent_rows["ram"][1].cget("text"), "RAM: limit 8 GB")


class ReportingTests(unittest.IsolatedAsyncioTestCase):
    async def test_status_message_reports_the_rented_gpu_only(self):
        app = SimpleNamespace(websocket=SimpleNamespace(send=AsyncMock()), profile=computer(), paused=False,
                              current_task=None, gpu_limit_mib=0)
        await websocket_profile(app)
        self.assertFalse(json.loads(app.websocket.send.call_args.args[0])["profile"]["petals_cuda_ready"])

    async def test_batch_task_cannot_take_more_gpu_than_rented(self):
        app = SimpleNamespace(profile=computer(), gpu_limit_mib=4096, send_status=AsyncMock(),
                              update_task_info=Mock(), current_task="t")
        await ComputeTorrentSeeder.execute_task(app, {"task_id": "t", "require_cuda": True})
        self.assertEqual(app.send_status.call_args.args[0], "failed")


if __name__ == "__main__":
    unittest.main()
