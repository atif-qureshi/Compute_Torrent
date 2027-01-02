"""Regression tests for reliable ComputeTorrent Provider auto-update."""
import hashlib
import http.server
import importlib.util
import json
import socketserver
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from signed_updates import signed, trust_key


def _load(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


provider_update = _load("provider_update", "08-provider-node/05-desktop-app-shell/provider_update.py")


class ProviderAutoUpdateTests(unittest.TestCase):
    def setUp(self):
        trust_key(self)

    def _manifest(self, version="2026.12.22-autoupdate1", payload=b"fake-exe-binary"):
        return signed({
            "version": version,
            "filename": "ComputeTorrent_Seeder.exe",
            "sha256": hashlib.sha256(payload).hexdigest(),
            "size": len(payload),
        })

    def test_version_and_sha_detection_handles_same_day_tags_hotfixes_and_no_loops(self):
        payload = b"new-binary-bytes"
        new_sha = hashlib.sha256(payload).hexdigest()
        old_sha = hashlib.sha256(b"old-binary-bytes").hexdigest()

        # Same day, different feature tag with lower trailing digit MUST still be detected as an update!
        m_range = self._manifest("2026.12.21-safetensors-range1", payload)
        self.assertTrue(
            provider_update.is_update_available(m_range, "2026.12.21-llama-capacity2", current_exe_sha256=old_sha)
        )

        # Newer date is always detected
        m_next = self._manifest("2026.12.22-autoupdate1", payload)
        self.assertTrue(
            provider_update.is_update_available(m_next, "2026.12.21-llama-capacity2", current_exe_sha256=old_sha)
        )

        # Already running the exact binary SHA-256 -> NEVER loops
        self.assertFalse(
            provider_update.is_update_available(m_next, "2026.12.22-autoupdate1", current_exe_sha256=new_sha)
        )
        self.assertFalse(
            provider_update.is_update_available(m_next, "2026.12.21-llama-capacity2", current_exe_sha256=new_sha)
        )

        # Hotfix rebuild with same version string but different binary SHA-256 -> detected!
        self.assertTrue(
            provider_update.is_update_available(m_next, "2026.12.22-autoupdate1", current_exe_sha256=old_sha)
        )

        # Strictly older date -> refuses downgrade
        m_old = self._manifest("2026.11.08-ui4", payload)
        self.assertFalse(
            provider_update.is_update_available(m_old, "2026.12.22-autoupdate1", current_exe_sha256=old_sha)
        )

    def test_stage_update_supports_http_range_resume_and_reuses_verified_cache(self):
        payload = b"ComputeTorrentUpdaterTestPayload!" * 20000  # ~660 KB
        manifest = self._manifest("2026.12.22-autoupdate1", payload)
        requests_seen = []

        class FlakyRangeHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path == "/api/provider-update/manifest":
                    raw = json.dumps(manifest).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                if self.path == "/api/provider-update/download":
                    rng = self.headers.get("Range")
                    requests_seen.append(rng)
                    if len(requests_seen) == 1:
                        # Simulate a dropped connection halfway through the first attempt
                        half = len(payload) // 2
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(payload)))
                        self.end_headers()
                        self.wfile.write(payload[:half])
                        return
                    if rng and rng.startswith("bytes="):
                        start = int(rng[6:].split("-")[0])
                        rest = payload[start:]
                        self.send_response(206)
                        self.send_header("Content-Range", f"bytes {start}-{len(payload)-1}/{len(payload)}")
                        self.send_header("Content-Length", str(len(rest)))
                        self.end_headers()
                        self.wfile.write(rest)
                        return
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self.send_response(404)
                self.end_headers()

        with socketserver.TCPServer(("127.0.0.1", 0), FlakyRangeHandler) as srv:
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base_url = f"ws://127.0.0.1:{port}/ws/seeder"
                fetched, http_base, is_newer = provider_update.check_update(
                    base_url, "2026.12.21-llama-capacity2"
                )
                self.assertTrue(is_newer)
                self.assertEqual(http_base, f"http://127.0.0.1:{port}")

                progress_events = []
                with tempfile.TemporaryDirectory() as tmp:
                    staged_path, staged_manifest = provider_update.stage_update(
                        http_base,
                        fetched,
                        tmp,
                        progress_callback=lambda dl, tot, spd: progress_events.append((dl, tot, spd)),
                    )
                    self.assertTrue(staged_path.is_file())
                    self.assertEqual(staged_path.read_bytes(), payload)
                    self.assertEqual(staged_manifest["version"], "2026.12.22-autoupdate1")
                    # First request dropped halfway, second resumed via Range header
                    self.assertEqual(len(requests_seen), 2)
                    self.assertIsNone(requests_seen[0])
                    self.assertTrue(requests_seen[1].startswith("bytes="))
                    self.assertEqual(progress_events[-1][0], len(payload))

                    # Second call reuses already-verified staged file with ZERO extra HTTP requests
                    staged_again, _ = provider_update.stage_update(http_base, fetched, tmp)
                    self.assertEqual(staged_again, staged_path)
                    self.assertEqual(len(requests_seen), 2)
            finally:
                srv.shutdown()

    def test_evaluate_manifest_and_one_shot_notice(self):
        payload = b"hello-update"
        manifest = self._manifest("2026.12.22-autoupdate1", payload)
        clean, base, newer = provider_update.evaluate_manifest(
            "ws://3.107.53.87:8001/ws/seeder", manifest, "2026.12.21-llama-capacity2"
        )
        self.assertTrue(newer)
        self.assertEqual(base, "http://3.107.53.87:8001")
        self.assertEqual(clean["version"], "2026.12.22-autoupdate1")

        with tempfile.TemporaryDirectory() as tmp:
            upd = Path(tmp) / "updates"
            upd.mkdir(parents=True)
            (upd / "last-update-result.json").write_text(
                json.dumps({"status": "ok", "version": "2026.12.22-autoupdate1"}), encoding="utf-8"
            )
            notice = provider_update.read_last_update_notice(tmp)
            self.assertEqual(notice["status"], "ok")
            self.assertIsNone(provider_update.read_last_update_notice(tmp))


if __name__ == "__main__":
    unittest.main()
