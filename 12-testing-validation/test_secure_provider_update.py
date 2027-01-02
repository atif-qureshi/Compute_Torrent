"""An app installs only what the operator signed, whatever the coordinator or network sends."""
import hashlib
import http.server
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parent))
from signed_updates import KEY, signed, trust_key
import provider_update as updater
import release_key
import sign_provider_release

CURRENT = "2026.12.20-old1"
PAYLOAD = b"inert installer fixture"
COORDINATOR = "ws://127.0.0.1:8001/ws/seeder"


class SecureUpdateTests(unittest.TestCase):
    def setUp(self):
        trust_key(self)
        self.plain = {"version": "2026.12.22-new1", "filename": "ComputeTorrent_Seeder.exe",
                      "sha256": hashlib.sha256(PAYLOAD).hexdigest(), "size": len(PAYLOAD)}

    def evaluate(self, manifest):
        return updater.evaluate_manifest(COORDINATOR, manifest, CURRENT)

    def stage(self, folder, manifest, payload=PAYLOAD):
        """Download from a real local server; returns the staged file and the number of downloads."""
        downloads = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                downloads.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with patch.object(updater.time, "sleep"):
                    return updater.stage_update(f"http://127.0.0.1:{server.server_port}", manifest, folder), downloads
            finally:
                server.shutdown()

    def test_signed_update_is_accepted(self):
        clean, _, newer = self.evaluate(signed(self.plain))
        self.assertTrue(newer)
        self.assertEqual(clean["sha256"], self.plain["sha256"])

    def test_unsigned_forged_and_modified_releases_are_refused(self):
        modified = signed(self.plain)
        modified["signed_release"]["release"]["sha256"] = "b" * 64
        broken = signed(self.plain)
        broken["signed_release"]["signature"] = "not base64"
        for name, manifest in {"unsigned": self.plain, "other key": signed(self.plain, Ed25519PrivateKey.generate()),
                               "modified": modified, "broken": broken,
                               "empty": {**self.plain, "signed_release": {}}}.items():
            with self.subTest(name), self.assertRaises(updater.UpdateNotTrusted):
                self.evaluate(manifest)
            with self.subTest(name + " download"), tempfile.TemporaryDirectory() as folder, \
                    self.assertRaises(updater.UpdateNotTrusted):
                self.stage(folder, manifest)

    def test_fields_outside_the_signature_cannot_replace_signed_ones(self):
        clean, _, _ = self.evaluate({**signed(self.plain), "sha256": "b" * 64, "size": 1, "version": "2099.1.1-evil1"})
        self.assertEqual({k: clean[k] for k in self.plain}, self.plain)

    def test_expired_future_and_foreign_releases_are_refused(self):
        now = int(time.time())
        for changes in (dict(expires=now - 1), dict(issued=now + 3 * 86400), dict(platform="linux-x64"),
                        dict(schema=2), dict(sequence=0), dict(sequence=True)):
            with self.subTest(changes), self.assertRaises(updater.UpdateNotTrusted):
                self.evaluate(signed(self.plain, **changes))

    def test_app_without_a_release_key_installs_nothing(self):
        with patch.object(release_key, "RELEASE_PUBLIC_KEY", ""), self.assertRaises(updater.UpdateNotTrusted):
            self.evaluate(signed(self.plain))

    def test_changed_download_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(Exception):
                self.stage(folder, signed(self.plain), PAYLOAD[:-1] + b"X")
            self.assertEqual(list(Path(folder).rglob("*.exe")), [])

    def test_older_release_cannot_be_replayed(self):
        with tempfile.TemporaryDirectory() as folder:
            (path, _), downloads = self.stage(folder, signed(self.plain))
            self.assertEqual((path.read_bytes(), len(downloads)), (PAYLOAD, 1))
            self.stage(folder, signed(self.plain))  # The same release may be installed again.
            other = {**self.plain, "sha256": "c" * 64}
            for manifest in (signed(self.plain, sequence=9), signed(other)):
                with self.assertRaisesRegex(updater.UpdateNotTrusted, "older"):
                    self.stage(folder, manifest)

    def test_install_checks_the_file_and_signature_again(self):
        with tempfile.TemporaryDirectory() as folder:
            staged, _ = self.stage(folder, signed(self.plain))
            with patch.object(updater.sys, "frozen", True, create=True), \
                    patch.object(updater.subprocess, "Popen") as launch:
                updater.restart_with_update(staged, folder)
                self.assertEqual(launch.call_count, 1)
                self.assertIn(self.plain["sha256"], launch.call_args.args[0])
                with self.assertRaises(updater.UpdateNotTrusted):
                    updater.restart_with_update((staged[0], self.plain), folder)
                staged[0].write_bytes(b"X" * len(PAYLOAD))
                with self.assertRaises(ValueError):
                    updater.restart_with_update(staged, folder)
                self.assertEqual(launch.call_count, 1)

    def test_source_checkout_is_not_changed_by_an_update(self):
        before = Path(updater.__file__).with_name("petals_control.py").read_bytes()
        with tempfile.TemporaryDirectory() as folder:
            staged, _ = self.stage(folder, signed(self.plain))
            with self.assertRaisesRegex(RuntimeError, "git pull"):
                updater.restart_with_update(staged, folder)
        self.assertEqual(Path(updater.__file__).with_name("petals_control.py").read_bytes(), before)

    def test_signing_tool_makes_what_the_app_and_coordinator_accept(self):
        with tempfile.TemporaryDirectory() as folder:
            installer = Path(folder) / "ComputeTorrent_Seeder.exe"
            installer.write_bytes(PAYLOAD)
            envelope = sign_provider_release.build_envelope(KEY, installer, self.plain["version"], 11)
        # publish_update.ps1 writes it with a byte order mark and different spacing.
        sent = json.loads(json.dumps({**self.plain, "signed_release": envelope}, indent=4))
        self.assertTrue(self.evaluate(sent)[2])

    def test_new_key_is_encrypted_and_refused_inside_the_repository(self):
        tool = sign_provider_release
        with tempfile.TemporaryDirectory() as folder:
            key_file, source = Path(folder) / "key.pem", Path(folder) / "release_key.py"
            source.write_text('RELEASE_PUBLIC_KEY = ""\n', encoding="utf-8")
            with patch.object(tool, "HERE", Path(folder)), patch.object(release_key, "RELEASE_PUBLIC_KEY", ""), \
                    patch.object(tool.getpass, "getpass", return_value="a test password"), \
                    patch("sys.stdout", io.StringIO()), patch.object(sys, "argv", ["x", "new-key", "--key", str(key_file)]):
                tool.main()
            self.assertIn(b"ENCRYPTED", key_file.read_bytes())
            self.assertRegex(source.read_text(encoding="utf-8"), r'RELEASE_PUBLIC_KEY = "[0-9a-f]{64}"')
        inside = str(tool.REPO / "never-written.pem")
        with patch.object(sys, "argv", ["x", "new-key", "--key", inside]), patch("sys.stderr", io.StringIO()), \
                self.assertRaises(SystemExit):
            tool.main()
        self.assertFalse(Path(inside).exists())


if __name__ == "__main__":
    unittest.main()
