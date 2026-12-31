"""Devices without a screen connect with their saved limits; the popup stays for people."""
import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from websockets.legacy.server import serve

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import aws_fleet_portal as portal  # noqa: E402

DEVICE = {"id": "d", "name": "D", "ip": "192.0.2.1"}


def heredoc(text, end):
    return re.search(rf"<< '{end}' > ~/auto_connect_provider.py\n(.*?)\n{end}\n", text, re.S).group(1)


def portal_runner():
    with patch.object(portal, "run_ssh_script", return_value=(True, "", "")) as ssh, \
            patch.object(portal, "probe_device", return_value={}):
        portal.start_device_provider(DEVICE)
    return heredoc(ssh.call_args.args[2], "PYRUNNER")


def guide_runner():
    return heredoc((ROOT / "docs/AWS-PROVIDER-DEVICES-GUIDE.md").read_text(encoding="utf-8"), "EOF")


@unittest.skipIf(os.name == "nt", "The devices run Linux")
class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def connect(self, runner):
        """Run the real app with this runner until it registers; return its profile and log."""
        registered = asyncio.get_running_loop().create_future()

        async def coordinator(ws):
            message = json.loads(await ws.recv())
            if not registered.done():
                registered.set_result(message)
            await ws.wait_closed()

        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "Compute_Torrent").symlink_to(ROOT)
            (home / "bin").mkdir()
            docker = home / "bin/docker"
            docker.write_text('#!/bin/sh\n[ "$1" = info ] && echo "64 68719476736"\n')
            docker.chmod(0o755)
            async with serve(coordinator, "127.0.0.1", 0) as server:
                url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/ws/seeder"
                data = home / ".local/share/ComputeTorrent"
                data.mkdir(parents=True)
                (data / "seeder-settings.json").write_text(json.dumps({
                    "orchestrator_url": url, "node_id": "n", "access_token": "t", "cpu_limit": 1,
                    "memory_limit_gb": 3, "auto_install_updates": False}))
                (home / "run.py").write_text(runner, encoding="utf-8")
                log = (home / "log").open("w+")
                process = subprocess.Popen([sys.executable, "-u", str(home / "run.py")], stdout=log, stderr=log, env={
                    **os.environ, "HOME": folder, "LOCALAPPDATA": str(home / ".local/share"),
                    "CT_COORDINATOR_URL": url, "PATH": f"{home / 'bin'}:{os.environ['PATH']}"})
                try:
                    message = await asyncio.wait_for(registered, 40)
                except asyncio.TimeoutError:
                    message = None
                finally:
                    process.kill()
                    process.wait()
                    log.seek(0)
                    output = log.read()
                    log.close()
        self.assertIsNotNone(message, output)
        return message["profile"], output

    async def test_both_runners_connect_with_the_saved_limits(self):
        for (profile, log) in await asyncio.gather(self.connect(portal_runner()), self.connect(guide_runner())):
            self.assertEqual((profile["cpu_limit"], profile["memory_limit_gb"]), (1, 3))
            self.assertIn("RENT_CONFIRMED | 1 CPU core, 3 GB RAM", log)


class PortalTests(unittest.TestCase):
    def test_update_restarts_a_provider_only_if_it_was_running(self):
        for ok, out, restarts in ((True, "WAS_RUNNING\nRUNTIME_OK", 1), (True, "RUNTIME_OK", 0), (False, "WAS_RUNNING", 0)):
            with patch.object(portal, "run_ssh_script", return_value=(ok, out, "")), \
                    patch.object(portal, "probe_device", return_value={}), \
                    patch.object(portal, "start_device_provider", return_value={}) as start:
                result = portal.update_device_runtime(DEVICE)
            self.assertEqual(start.call_count, restarts)
            self.assertEqual("Provider is stopped" in result.get("action_error", ""), not ok)

    def test_keys_of_several_accounts_are_all_offered(self):
        with tempfile.TemporaryDirectory() as folder:
            ssh = Path(folder) / ".ssh"
            ssh.mkdir()
            for name in ("ct-key-2.pem", "ct-key.pem", "other.pem"):
                (ssh / name).touch()
            with patch.object(Path, "home", return_value=Path(folder)), patch.object(portal.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, b"", b"")
                portal.run_ssh_script("192.0.2.1", "ubuntu", "true")
            command = run.call_args_list[-1].args[0]
            keys = [Path(command[i + 1]).name for i, arg in enumerate(command) if arg == "-i"]
            self.assertEqual(keys, ["ct-key.pem", "ct-key-2.pem"])


if __name__ == "__main__":
    unittest.main()
