"""The scripts in tools/: mirrors, secret scan, fleet, benchmark tables and the deployment."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import collect_benchmark  # noqa: E402
import fleet_manage  # noqa: E402
import secret_scan  # noqa: E402
import sync_mirrors  # noqa: E402

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false"]
# On Windows plain "bash" can be WSL's, which has neither git nor these folders.
BASH = next((str(folder / "bin/bash.exe") for folder in Path(shutil.which("git") or "x").parents
             if (folder / "bin/bash.exe").is_file()), None) if os.name == "nt" else shutil.which("bash")


class Repository(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *arguments, cwd=None):
        done = subprocess.run([*GIT, *arguments], cwd=cwd or self.root, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def write(self, name, text, root=None):
        path = (root or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "x")


class MirrorTests(Repository):
    PAIRS = [("a", "b", ("README.md",))]

    def sync(self, *arguments):
        with redirect_stdout(StringIO()) as out:
            code = sync_mirrors.main(list(arguments), self.PAIRS, self.root)
        return code, out.getvalue()

    def read(self, name):
        return (self.root / name).read_text(encoding="utf-8")

    def test_each_file_is_copied_from_the_edited_side(self):
        for name in ("a/one", "b/one", "a/two", "b/two", "a/gone", "b/gone"):
            self.write(name, "old\n")
        self.write("a/README.md", "A"), self.write("b/README.md", "B")
        self.commit()
        self.assertEqual(self.sync("--check")[0], 0)
        self.write("a/one", "new one\n"), self.write("b/two", "new two\n"), self.write("b/added/x", "added\n")
        (self.root / "a/gone").unlink()
        self.assertEqual(self.sync("--check")[0], 1)
        self.assertEqual(self.read("b/one"), "old\n", "--check must change nothing")
        self.assertEqual(self.sync()[0], 0)
        self.assertEqual((self.read("b/one"), self.read("a/two"), self.read("a/added/x"), self.read("b/README.md")),
                         ("new one\n", "new two\n", "added\n", "B"))
        self.assertFalse((self.root / "b/gone").exists())

    def test_conflict_stops_everything_until_a_side_is_named(self):
        for name in ("a/one", "b/one", "a/two", "b/two"):
            self.write(name, "old\n")
        self.commit()
        self.write("a/one", "A\n"), self.write("b/one", "B\n"), self.write("a/two", "clear\n")
        code, text = self.sync()
        self.assertEqual((code, self.read("b/one"), self.read("b/two")), (2, "B\n", "old\n"))
        self.assertIn("CONFLICT a/one <> b/one", text)
        self.assertEqual(self.sync("--from", "b")[0], 0)
        self.assertEqual((self.read("a/one"), self.read("b/two")), ("B\n", "clear\n"))

    def test_committed_drift_is_a_conflict(self):
        self.write("a/one", "A\n"), self.write("b/one", "B\n")
        self.commit()
        self.assertEqual(self.sync()[0], 2)

    def test_line_endings_and_package_names_are_no_difference(self):
        self.write("a/one", "x\r\ny\r\n"), self.write("b/one", "x\ny\n")
        for side in "ab":
            self.write(f"{side}/package.json", json.dumps(dict(name=side, dependencies={"d": "1"})))
        self.commit()
        self.assertEqual(self.sync("--check")[0], 0)
        self.write("a/package.json", json.dumps(dict(name="a", dependencies={"d": "2"})))
        self.assertEqual(self.sync()[0], 0)
        self.assertEqual(json.loads(self.read("b/package.json")), dict(name="b", dependencies={"d": "2"}))


class SecretScanTests(Repository):
    def test_finds_secrets_and_shows_only_their_place(self):
        value = "0123456789abcdef" * 3
        self.write(".gitignore", ".env\n")
        self.write(".env", f"API_TOKEN={value}\nSMTP_PASS=replace_with_something\n")
        self.write("ok.txt", "TOKEN=${TOKEN}\npassword: see the operator\n")
        self.assertEqual(secret_scan.scan(self.root), [])
        self.write("notes.md", f"first\nuse {value} here\n")
        self.write("key.txt", "-----BEGIN " + "PRIVATE KEY-----\n")
        self.write("deploy/server.pem", "x")
        found = secret_scan.scan(self.root)
        self.assertEqual({(f, line) for f, line, _ in found}, {("notes.md", 2), ("key.txt", 1), ("deploy/server.pem", 0)})
        self.assertNotIn(value, str(found))


class FleetTests(unittest.TestCase):
    DEVICES = [dict(id="d1", name="One", ip="192.0.2.1"), dict(id="d2", name="Two", ip="192.0.2.2")]
    LIMITS = "HOST 2000000000 4294967296 4294967296\nCGROUP 200000 100000 4294967296\n"

    def run_tool(self, *arguments, log="RENT_CHECK Verified: 2 CPU\nSTATUS state=Registered node_id=n note=\n", limits=LIMITS, **status):
        probe = dict(reachable=True, running=True, git_commit="abc", node_id="n", orchestrator_url="wss://c", log_tail=log, **status)
        with patch.object(fleet_manage.portal, "load_devices", return_value=self.DEVICES), \
                patch.object(fleet_manage.portal, "probe_device", return_value=probe) as probed, \
                patch.object(fleet_manage.portal, "run_ssh_script", return_value=(True, limits, "")), \
                patch.object(fleet_manage.portal, "update_device_runtime", return_value=dict(probe)) as updated, \
                patch.object(fleet_manage.time, "sleep"), redirect_stdout(StringIO()) as out:
            return fleet_manage.main(list(arguments)), out.getvalue(), probed.call_count, updated.call_count

    def test_healthy_devices(self):
        code, text, probed, _ = self.run_tool("status")
        self.assertEqual((code, probed, text.count("OK ")), (0, 2, 2))
        self.assertIn("2 CPU, 4 GB", text)

    def test_problems_are_named(self):
        for change, words in ((dict(log="STATUS state=Reconnecting node_id=n note=\n"), "not connected"),
                              (dict(log="RENT_CHECK You rented 2 CPU cores, but\nSTATUS state=Registered"), "You rented"),
                              (dict(limits="HOST 2000000000 4294967296 8589934592\n"), "swap"),
                              (dict(limits="HOST 2000000000 4294967296 4294967296\nCGROUP 400000 100000 4294967296\n"), "kernel"),
                              (dict(limits="HOST 0 0 0\n"), "no CPU or RAM limit")):
            code, text, *_ = self.run_tool("status", **change)
            self.assertEqual(code, 1, words)
            self.assertIn(words, text)

    def test_changes_need_yes(self):
        self.assertEqual(self.run_tool("update")[0::3], (2, 0))
        self.assertEqual(self.run_tool("update", "--yes", "--only", "d2")[0::3], (0, 1))


class BenchmarkTests(unittest.TestCase):
    def entry(self, planner="sun", repeat=0, status="completed", device="cpu", matched=True, experiment="planners"):
        return dict(experiment=experiment, network="n", labels=dict(planner=planner, repeat=repeat), job=dict(
            id=f"{planner}{repeat}", status=status, plan=[dict(node_id="a", start=0, end=4, device=device)],
            metrics=dict(generated_tokens=9), route_proof=dict(all_stages_matched=matched)))

    def problems(self, entries, repeats):
        return list(collect_benchmark.problems([collect_benchmark.row(e) for e in entries], "cpu", repeats))

    def test_only_complete_and_honest_runs_pass(self):
        warm_up = dict(self.entry(experiment="warm-up"), labels={})
        self.assertEqual(self.problems([warm_up, self.entry(), self.entry(repeat=1)], 2), [])
        self.assertIn("1 of 2", self.problems([self.entry()], 2)[0])
        self.assertIn("not cpu", self.problems([self.entry(device="cuda")], 1)[0])
        self.assertIn("does not match", self.problems([self.entry(matched=False)], 1)[0])
        self.assertEqual(self.problems([warm_up], 1), ["no measured runs"])
        row = collect_benchmark.row(self.entry())
        self.assertEqual((row["layers"], row["devices"], row["generated_tokens"], row["repeat"]), ("a:0-3", "cpu", 9, 0))


@unittest.skipUnless(BASH, "needs bash")
class DeployTests(Repository):
    """The real script against a fake docker and a fake curl."""

    def setUp(self):
        super().setUp()
        self.write("docker-compose.local.yml", "services: {}\n"), self.write("Website/a", "1"), self.write("orchestrator/a", "1")
        self.commit()
        self.server = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.server, ignore_errors=True)
        self.git("clone", "-q", str(self.root), str(self.server / "app"))
        self.old = self.git("rev-parse", "HEAD")
        tools = self.server / "bin"
        tools.mkdir()
        self.log = self.server / "docker.log"
        # The new version is broken when a file named "broken" exists in the checkout.
        scripts = {"docker": f'echo "$*" >> "{self.log.as_posix()}"; case "$*" in *" build "*) [ ! -e cannot-build ];; esac',
                   "sleep": "exit 0",
                   "curl": 'case "$*" in *http_code*) echo 401;; *8001*) [ -e broken ] && exit 22; '
                           'echo "{\\"database\\":true,\\"seeders_online\\":3}";; *) echo ok;; esac'}
        for name, body in scripts.items():
            path = tools / name
            path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8", newline="\n")
            path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def deploy(self, action="deploy", seeders=0):
        app = (self.server / "app").as_posix()
        command = f'PATH="$(cygpath -u "{(self.server / "bin").as_posix()}" 2>/dev/null || echo "{(self.server / "bin").as_posix()}"):$PATH"; ' \
                  f'export PATH; cd "{app}"; bash "{(ROOT / "tools/deploy_coordinator.sh").as_posix()}" {action} "{app}" {seeders}'
        done = subprocess.run([BASH, "-c", command], capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout + done.stderr

    def head(self):
        return self.git("rev-parse", "HEAD", cwd=self.server / "app")

    def builds(self):
        return [line.split(" build ")[1] for line in self.log.read_text().splitlines() if " build " in line] if self.log.exists() else []

    def push(self, *names):
        for name in names:
            self.write(name, "2")
        self.commit()
        return self.git("rev-parse", "HEAD")

    def test_deploys_only_changed_services_and_can_go_back(self):
        new = self.push("Website/a", "docs/x")
        code, text = self.deploy(seeders=3)
        self.assertEqual((code, self.head(), self.builds()), (0, new, ["website"]), text)
        code, text = self.deploy("rollback")
        self.assertEqual((code, self.head(), self.builds()), (0, self.old, ["website"] * 2), text)

    def test_unhealthy_version_is_taken_back(self):
        self.push("orchestrator/a", "broken")
        code, text = self.deploy()
        self.assertEqual((code, self.head()), (1, self.old), text)
        self.assertIn("The old version runs again", text)

    def test_failed_build_never_replaces_the_running_version(self):
        self.push("orchestrator/a", "cannot-build")
        code, text = self.deploy()
        self.assertEqual((code, self.head()), (1, self.old), text)
        ups = [line for line in self.log.read_text().splitlines() if " up " in line]
        self.assertEqual(len(ups), 1, "only the old version is started again")

    def test_check_reports_missing_providers_and_changes_nothing(self):
        self.push("Website/a")
        self.assertEqual((self.deploy("check", 3)[0], self.deploy("check", 4)[0], self.head(), self.builds()), (0, 1, self.old, []))

    def test_edits_on_the_server_are_not_overwritten(self):
        self.push("Website/a")
        self.write("Website/a", "edited here", root=self.server / "app")
        code, text = self.deploy()
        self.assertEqual((code, self.head()), (1, self.old))
        self.assertIn("edited on the server", text)


if __name__ == "__main__":
    unittest.main()
