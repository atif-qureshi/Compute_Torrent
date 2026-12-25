"""Tests for Coordinator Release & Runtime Digest Alignment (#10)."""
import importlib.util
import sys
import types
from typing import Optional
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "08-provider-node" / "05-desktop-app-shell"))

import provider_update


def _load_provider_release_alignment():
    """Import provider_release_alignment from distributed.py even without FastAPI installed."""
    src = (ROOT / "orchestrator" / "app" / "distributed.py").read_text(encoding="utf-8")
    ns = {"Optional": Optional}
    start = src.index("def provider_release_alignment(")
    end = src.index("\n\ndef install(", start)
    exec(src[start:end], ns)
    return ns["provider_release_alignment"]


class ReleaseAlignmentTests(unittest.TestCase):
    def test_release_alignment_matches_when_build_and_digest_align(self):
        fn = _load_provider_release_alignment()
        manifest = {
            "version": "2026.12.25-range2",
            "cpu_runtime_digest": "abc123",
            "cuda_runtime_digest": "def456",
            "signed": False,
        }
        profile = {
            "petals_provider_build": "2026.12.25-range2",
            "petals_runtime_digest": "abc123",
        }
        res = fn(profile, manifest)
        self.assertTrue(res["aligned"])
        self.assertFalse(res["stale_build"])
        self.assertFalse(res["stale_runtime_digest"])
        self.assertTrue(res["runtime_digest_matched"])
        self.assertIsNone(res["warning"])

    def test_release_alignment_flags_stale_build_and_mismatched_runtime_digest(self):
        fn = _load_provider_release_alignment()
        manifest = {
            "version": "2026.12.25-range2",
            "cpu_runtime_digest": "new-digest",
        }
        profile = {
            "petals_provider_build": "2026.12.21-old",
            "petals_runtime_digest": "old-digest",
        }
        res = fn(profile, manifest)
        self.assertFalse(res["aligned"])
        self.assertTrue(res["stale_build"])
        self.assertTrue(res["stale_runtime_digest"])
        self.assertFalse(res["runtime_digest_matched"])
        self.assertIn("2026.12.21-old", res["warning"])
        self.assertIn("runtime digest", res["warning"])

    def test_provider_update_refuses_downgrade_and_accepts_newer_same_day_tag(self):
        manifest_old = {
            "version": "2026.12.20-old1",
            "filename": "ComputeTorrent_Seeder.exe",
            "sha256": "a" * 64,
            "size": 1024,
        }
        self.assertFalse(
            provider_update.is_update_available(manifest_old, "2026.12.25-new1", current_exe_sha256="b" * 64)
        )
        manifest_same_day = {
            "version": "2026.12.25-new2",
            "filename": "ComputeTorrent_Seeder.exe",
            "sha256": "c" * 64,
            "size": 1024,
        }
        self.assertTrue(
            provider_update.is_update_available(manifest_same_day, "2026.12.25-new1", current_exe_sha256="b" * 64)
        )
        # Same exact binary SHA-256 -> already up to date
        self.assertFalse(
            provider_update.is_update_available(manifest_same_day, "2026.12.25-new1", current_exe_sha256="c" * 64)
        )


if __name__ == "__main__":
    unittest.main()
