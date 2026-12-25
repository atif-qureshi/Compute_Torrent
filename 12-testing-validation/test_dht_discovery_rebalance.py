"""Tests for DHT Layer Discovery & Rebalancing Diagnostics (#6)."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "08-provider-node" / "06-petals-runtime"))
os.environ.setdefault("COMPUTETORRENT_API_TOKEN", "test-token")

import gateway


class DhtDiscoveryTests(unittest.TestCase):
    def test_summarize_dht_module_infos_detects_full_coverage_and_ranges(self):
        now = 1000.0
        infos = []
        for i in range(6):
            if i < 3:
                servers = {"peerA": SimpleNamespace(state="ONLINE", throughput=4.5, last_seen_at=now - 10)}
            else:
                servers = {"peerB": SimpleNamespace(state="ONLINE", throughput=3.2, last_seen_at=now - 5)}
            infos.append(SimpleNamespace(servers=servers))

        res = gateway.summarize_dht_module_infos(infos, 6, stale_after_seconds=120.0, now=now)
        self.assertTrue(res["coverage_complete"])
        self.assertEqual(res["missing_layers"], [])
        self.assertEqual(res["advertiser_count"], 2)
        self.assertEqual(res["stale_advertiser_count"], 0)
        self.assertEqual(res["advertisers"][0]["peer_id"], "peerA")
        self.assertEqual(res["advertisers"][0]["ranges"], [[0, 3]])
        self.assertEqual(res["advertisers"][1]["peer_id"], "peerB")
        self.assertEqual(res["advertisers"][1]["ranges"], [[3, 6]])

    def test_summarize_dht_module_infos_flags_stale_and_missing_layers(self):
        now = 2000.0
        infos = [
            SimpleNamespace(servers={"peerA": {"state": "ONLINE", "throughput": 5.0, "last_seen_at": now - 10}}),
            SimpleNamespace(servers={"peerStale": {"state": "ONLINE", "throughput": 2.0, "last_seen_at": now - 300}}),
            SimpleNamespace(servers={}),
            SimpleNamespace(servers={"peerOff": {"state": "OFFLINE", "throughput": 1.0, "last_seen_at": now - 1}}),
        ]
        res = gateway.summarize_dht_module_infos(infos, 4, stale_after_seconds=120.0, now=now)
        self.assertFalse(res["coverage_complete"])
        self.assertEqual(res["missing_layers"], [1, 2, 3])
        self.assertEqual(res["stale_advertiser_count"], 2)
        self.assertEqual(res["layers"][0]["healthy_advertiser_count"], 1)
        self.assertEqual(res["layers"][1]["healthy_advertiser_count"], 0)


if __name__ == "__main__":
    unittest.main()
