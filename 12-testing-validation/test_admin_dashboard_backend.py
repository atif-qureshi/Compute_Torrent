import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator" / "app"))


class AdminDashboardBackendTests(unittest.TestCase):
    def test_admin_auth_rbac_controls_ws_and_logout_revocation(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(
            os.environ,
            {
                "COMPUTETORRENT_API_TOKEN": "fixture-operator-token",
                "COMPUTETORRENT_SESSION_SECRET": "fixture-session-secret-0123456789abcdef0123456789abcdef",
                "COMPUTETORRENT_SEEDER_ENROLLMENT_TOKEN": "fixture-join",
                "COMPUTETORRENT_JOB_DATA": root,
                "COMPUTETORRENT_ADMIN_EMAIL": "admin@computetorrent.com",
                "COMPUTETORRENT_ADMIN_PASSWORD": "test-admin-password-fixture",
            },
        ), patch("sqlalchemy.create_engine", side_effect=RuntimeError("isolated fixture")):
            import main_production as coordinator

            with TestClient(coordinator.app) as client:
                # 1. Protected routes reject unauthenticated access
                for ep in ("/api/admin/overview", "/api/admin/nodes", "/api/admin/tasks", "/api/admin/analytics", "/api/admin/logs"):
                    self.assertEqual(client.get(ep).status_code, 401, ep)

                # 2. Regular requester account cannot access admin routes (403)
                reg = client.post(
                    "/api/auth/register",
                    json={"email": "user@example.com", "name": "Normal User", "password": "password123", "role": "requester"},
                )
                self.assertEqual(reg.status_code, 200)
                user_jwt = reg.json()["access_token"]
                self.assertEqual(
                    client.get("/api/admin/overview", headers={"Authorization": f"Bearer {user_jwt}"}).status_code,
                    403,
                )

                # 3. Wrong admin credentials fail
                bad = client.post(
                    "/api/admin/login",
                    json={"email": "admin@computetorrent.com", "password": "wrong-password"},
                )
                self.assertEqual(bad.status_code, 401)

                # 4. Valid admin login succeeds
                ok = client.post(
                    "/api/admin/login",
                    json={"email": "admin@computetorrent.com", "password": "test-admin-password-fixture"},
                )
                self.assertEqual(ok.status_code, 200)
                body = ok.json()
                admin_jwt = body["access_token"]
                self.assertEqual(body["user"]["role"], "admin")
                hdrs = {"Authorization": f"Bearer {admin_jwt}"}

                # 5. Overview, nodes, tasks, analytics, logs return real structures
                self.assertEqual(client.get("/api/admin/me", headers=hdrs).json()["user"]["role"], "admin")
                ov = client.get("/api/admin/overview", headers=hdrs)
                self.assertEqual(ov.status_code, 200)
                self.assertIn("devices", ov.json())
                self.assertIn("tasks", ov.json())
                self.assertIn("system", ov.json())

                self.assertEqual(client.get("/api/admin/nodes", headers=hdrs).status_code, 200)
                self.assertEqual(client.get("/api/admin/tasks", headers=hdrs).status_code, 200)
                self.assertEqual(client.get("/api/admin/analytics", headers=hdrs).status_code, 200)
                logs_res = client.get("/api/admin/logs", headers=hdrs)
                self.assertEqual(logs_res.status_code, 200)
                self.assertTrue(len(logs_res.json()["items"]) >= 1)

                # 6. WS ticket works on /ws/admin and CANNOT execute REST mutations
                ticket_res = client.post("/api/admin/ws-ticket", headers=hdrs)
                self.assertEqual(ticket_res.status_code, 200)
                ticket = ticket_res.json()["ticket"]
                self.assertEqual(
                    client.post("/api/admin/scheduler/pause", headers={"Authorization": f"Bearer {ticket}"}).status_code,
                    401,
                )

                with client.websocket_connect(f"/ws/admin?token={ticket}") as ws:
                    init_msg = ws.receive_json()
                    self.assertEqual(init_msg["type"], "init")
                    self.assertIn("overview", init_msg)
                    ws.send_json({"type": "ping"})
                    pong = ws.receive_json()
                    while pong.get("type") != "pong":
                        pong = ws.receive_json()
                    self.assertEqual(pong["type"], "pong")

                # 7. Global scheduler pause/resume & ping-all
                p_res = client.post("/api/admin/scheduler/pause", headers=hdrs)
                self.assertEqual(p_res.status_code, 200)
                self.assertTrue(p_res.json()["scheduler_paused"])
                r_res = client.post("/api/admin/scheduler/resume", headers=hdrs)
                self.assertEqual(r_res.status_code, 200)
                self.assertFalse(r_res.json()["scheduler_paused"])
                ping_all = client.post("/api/admin/ping-all", headers=hdrs)
                self.assertEqual(ping_all.status_code, 200)
                self.assertEqual(ping_all.json()["total_connected"], 0)

                # 8. Simulated node control + failed task retry
                coordinator.manager.seeder_info["node-test-1"] = {
                    "state": "idle",
                    "busy": False,
                    "network_mode": "LAN",
                    "client_ip": "192.168.1.50",
                    "profile": {"cpu_model": "Test CPU", "RAM": 16, "free_ram_gb": 8.0},
                }
                nodes_res = client.get("/api/admin/nodes", headers=hdrs).json()["items"]
                found = next(n for n in nodes_res if n["node_id"] == "node-test-1")
                self.assertEqual(found["geo"]["label"], "Private LAN")
                self.assertIsNone(found["download_bps"])

                pause_node = client.post("/api/admin/nodes/node-test-1/pause", headers=hdrs)
                self.assertEqual(pause_node.status_code, 200)
                self.assertTrue(coordinator.manager.seeder_info["node-test-1"]["admin_paused"])
                resume_node = client.post("/api/admin/nodes/node-test-1/resume", headers=hdrs)
                self.assertEqual(resume_node.status_code, 200)
                self.assertFalse(coordinator.manager.seeder_info["node-test-1"]["admin_paused"])

                coordinator.MOCK_TASKS["task-fail-1"] = {
                    "task_id": "task-fail-1",
                    "model_name": "qwen-small",
                    "status": "failed",
                    "chunks": [{"chunk_id": "c1", "status": "failed", "attempts": 3, "providers": ["node-test-1"]}],
                    "result": {"error": "fixture failure"},
                }
                retry_res = client.post("/api/admin/tasks/task-fail-1/retry", headers=hdrs)
                self.assertEqual(retry_res.status_code, 200)
                self.assertEqual(coordinator.MOCK_TASKS["task-fail-1"]["status"], "pending")

                # 9. Logout revokes active admin JWT
                out = client.post("/api/admin/logout", headers=hdrs)
                self.assertEqual(out.status_code, 200)
                self.assertEqual(client.get("/api/admin/me", headers=hdrs).status_code, 401)


if __name__ == "__main__":
    unittest.main()
