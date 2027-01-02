"""Who may do what through the coordinator's HTTP and WebSocket doors."""
import hashlib
import json
from pathlib import Path
import re
import socket
import threading
import time
from types import SimpleNamespace
import unittest
import uuid

from fastapi import HTTPException
from starlette.websockets import WebSocketDisconnect

import test_account_security as accounts
from app_routes import all_routes

ROOT = Path(__file__).resolve().parents[1]
OPERATOR = {"Authorization": "Bearer fixture-api"}
# Each once made request.url.path look like a public path.
FORGED_HOSTS = ("x/api/health?", "x/api/health#", "x/api/avatars/a.png?", "127.0.0.1:8001/api/public/stats?")


class Case(accounts.AccountTests):
    """The accounts fixture without its tests."""


for name in [n for n in dir(Case) if n.startswith("test_")]:
    setattr(Case, name, None)


class JobAccessTests(Case):
    def setUp(self):
        super().setUp()
        self.controls = self.main.app.state.distributed_controls

    def owned_user(self):
        email, headers = self.user()
        return self.client.get("/api/auth/me", headers=headers).json()["user"]["id"], headers

    def job(self, owner, status="completed"):
        job = dict(id=uuid.uuid4().hex, owner_user_id=owner, status=status, created_at=time.time(),
                   spec=dict(model_id="m", prompt="private prompt"), result="private result")
        self.controls["store"].save(job)
        return job["id"]

    def test_forged_host_header_does_not_open_protected_routes(self):
        job = self.job("usr-victim")
        for host in FORGED_HOSTS:
            for method, path in (("GET", "/api/distributed/jobs"), ("GET", f"/api/distributed/jobs/{job}"),
                                 ("DELETE", f"/api/distributed/jobs/{job}"), ("GET", "/api/distributed/status"),
                                 ("POST", "/api/distributed/pools/rebalance"), ("GET", "/api/seeders"),
                                 ("GET", "/api/network"), ("GET", "/api/tasks"), ("GET", "/api/admin/overview")):
                with self.subTest(host=host, path=path):
                    answer = self.client.request(method, path, headers={"Host": host})
                    self.assertEqual(answer.status_code, 401, answer.text[:200])
                    self.assertNotIn("private", answer.text)

    def test_forged_host_header_through_a_real_server(self):
        import uvicorn
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(self.main.app, host="127.0.0.1", port=port, log_level="error", lifespan="off"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(setattr, server, "should_exit", True)
        deadline = time.monotonic() + 15
        while not server.started and time.monotonic() < deadline:
            time.sleep(.02)
        for host in ("127.0.0.1", *FORGED_HOSTS):
            with socket.create_connection(("127.0.0.1", port), timeout=10) as client:
                client.sendall(f"GET /api/distributed/jobs HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode())
                self.assertRegex(client.recv(64), rb"^HTTP/1\.1 4\d\d ", host)

    def test_every_get_route_answers_everybody_without_a_server_error(self):
        user, headers = self.owned_user()
        job = self.job(user)
        names = dict(id=job, task_id="task-missing", model_id="mdl-missing", filename="missing.png", node_id="missing")
        tried = 0
        for route in all_routes(self.main.app):
            if "GET" not in (getattr(route, "methods", None) or ()):
                continue
            path = re.sub(r"{(\w+)}", lambda m: names[m[1]], route.path)
            for who in (headers, OPERATOR, {}):
                with self.subTest(path=path, who=who and who["Authorization"][:12]):
                    self.assertIn(self.client.get(path, headers=who).status_code, (200, 400, 401, 403, 404))
                    tried += 1
        self.assertGreater(tried, 60)

    def test_public_paths_stay_public(self):
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        self.assertEqual(self.client.get("/api/public/stats").status_code, 200)

    def test_distributed_routes_refuse_a_request_without_a_principal(self):
        """Even if the middleware let one through."""
        import asyncio
        nobody = SimpleNamespace(state=SimpleNamespace())
        calls = {(m, r.path.removeprefix("/api/distributed")): r.endpoint for r in all_routes(self.main.app)
                 if r.path.startswith("/api/distributed") for m in r.methods}
        upload = self.main.sys.modules["distributed"].Upload(content={})
        arguments = {("GET", "/jobs/{id}"): ("a" * 32,), ("DELETE", "/jobs/{id}"): ("a" * 32,),
                     ("POST", "/jobs"): (upload,), ("POST", "/preflight"): (upload,)}
        self.assertGreaterEqual(len(calls), 9)
        for key, endpoint in calls.items():
            with self.subTest(route=key), self.assertRaises(HTTPException) as caught:
                asyncio.run(endpoint(*arguments.get(key, ()), nobody))
            self.assertEqual(caught.exception.status_code, 401)

    def test_users_see_and_cancel_only_their_own_jobs(self):
        (first, first_headers), (second, second_headers) = self.owned_user(), self.owned_user()
        job = self.job(first)
        self.assertEqual([j["id"] for j in self.client.get("/api/distributed/jobs", headers=first_headers).json()], [job])
        self.assertEqual(self.client.get("/api/distributed/jobs", headers=second_headers).json(), [])
        for method in ("GET", "DELETE"):
            self.assertEqual(self.client.request(method, f"/api/distributed/jobs/{job}", headers=second_headers).status_code, 404)
            self.assertEqual(self.client.request(method, f"/api/distributed/jobs/{job}", headers=first_headers).status_code, 200)

    def test_only_the_operator_can_retire_pools(self):
        _, headers = self.owned_user()
        for role in ("requester", "worker", "full_node"):
            changed = self.client.patch("/api/auth/profile", headers=headers, json={"role": role})
            self.assertEqual(changed.status_code, 200)
            answer = self.client.post("/api/distributed/pools/rebalance?force=true", headers=headers)
            self.assertEqual(answer.status_code, 403, role)
        self.assertEqual(self.client.post("/api/distributed/pools/rebalance", headers=OPERATOR).status_code, 200)


class ProviderConnectionTests(Case):
    def enroll(self, token):
        answer = self.client.post("/api/seeders/enroll", headers={"X-Enrollment-Token": token},
                                  json={"tier": 1, "profile": {}})
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    def worker(self):
        _, headers = self.user()
        return self.enroll(self.client.get("/api/auth/me", headers=headers).json()["node_api_token"])

    def operator_node(self):
        self.main.SEEDER_ENROLLMENT_TOKEN = "fixture-operator-join-code"
        self.addCleanup(setattr, self.main, "SEEDER_ENROLLMENT_TOKEN", "")
        return self.enroll("fixture-operator-join-code")

    def connect(self, node, token=None, node_id=None):
        socket_ = self.client.websocket_connect("/ws/seeder", headers={"Authorization": "Bearer " + (token or node["access_token"])})
        ws = socket_.__enter__()
        self.addCleanup(lambda: socket_.__exit__(None, None, None))
        ws.send_json(dict(type="register", node_id=node_id or node["node_id"], tier=1, profile={}))
        return ws

    def reported_lan(self, node, address):
        """What the coordinator hands out after this provider's heartbeat."""
        self.main._RUNTIME_HOST_NETWORK.clear()
        self.main.HOST_NETWORK_FILE.unlink(missing_ok=True)
        ws = self.connect(node)
        self.assertEqual(ws.receive_json()["type"], "register_ack")
        ws.send_json(dict(type="heartbeat", state="idle", local_coordinator=True, host_lan_ip=address))
        ws.send_json(dict(type="heartbeat", state="paused"))
        deadline = time.monotonic() + 5
        while self.main.manager.seeder_info[node["node_id"]].get("state") != "paused":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        return self.main._RUNTIME_HOST_NETWORK.get("lan_ip")

    def test_only_an_operator_provider_can_report_the_coordinator_address(self):
        self.assertIsNone(self.reported_lan(self.worker(), "192.168.1.66"))
        self.assertEqual(self.reported_lan(self.operator_node(), "192.168.1.20"), "192.168.1.20")

    def test_a_public_address_is_never_accepted(self):
        for address in ("8.8.8.8", "54.1.2.3", "169.254.1.1", "127.0.0.1", "0.0.0.0", "not-an-ip"):
            self.assertIsNone(self.reported_lan(self.operator_node(), address), address)

    def test_poisoned_address_file_is_ignored(self):
        self.main._RUNTIME_HOST_NETWORK.clear()
        self.main.HOST_NETWORK_FILE.write_text(json.dumps(dict(lan_ip="8.8.8.8", updated_at=time.time())))
        self.addCleanup(self.main.HOST_NETWORK_FILE.unlink)
        self.assertNotEqual(self.main.current_host_lan_state().get("lan_ip"), "8.8.8.8")

    def test_one_provider_cannot_connect_as_another(self):
        mine, theirs = self.worker(), self.worker()
        with self.assertRaises(WebSocketDisconnect) as caught:
            self.connect(mine, node_id=theirs["node_id"]).receive_json()
        self.assertEqual(caught.exception.code, 1008)

    def test_provider_cannot_answer_work_of_another_tenant(self):
        mine, theirs = self.worker(), self.worker()
        db, main = self.main.get_db(), self.main
        task = "task-" + uuid.uuid4().hex[:8]
        db.add(main.Task(task_id=task, owner_user_id="u", submitter_id="u", model_name="m", prompt="[]", status="allocated",
                         chunks=[dict(chunk_id="c", index=0, status="assigned", assigned_to=theirs["node_id"],
                                      assigned_at=time.time(), replicas_required=1)]))
        db.commit()
        ws = self.connect(mine)
        ws.receive_json()
        ws.send_json(dict(type="result_submit", task_id=task, chunk_id="c", output="forged",
                          output_hash=hashlib.sha256(b"forged").hexdigest()))
        ws.send_json(dict(type="status_update", task_id=task, chunk_id="c", state="failed", reason="forged"))
        ws.send_json(dict(type="heartbeat", state="paused"))
        deadline = time.monotonic() + 5
        while main.manager.seeder_info[mine["node_id"]].get("state") != "paused":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        db.expire_all()
        row = db.query(main.Task).filter(main.Task.task_id == task).first()
        self.assertEqual((row.status, row.chunks[0]["status"], row.result), ("allocated", "assigned", None))
        db.delete(row)
        db.commit()
        db.close()

    def test_admin_stream_refuses_users_providers_and_strangers(self):
        _, headers = self.user()
        for token in (None, headers["Authorization"][7:], self.worker()["access_token"], "fixture-api"):
            with self.assertRaises(WebSocketDisconnect):
                with self.client.websocket_connect("/ws/admin" + (f"?token={token}" if token else "")) as ws:
                    ws.receive_json()


class ComposeTests(unittest.TestCase):
    """docker-compose.local.yml must run code from images, not a mixture of image and checkout."""

    def service(self, name):
        text = (ROOT / "docker-compose.local.yml").read_text(encoding="utf-8")
        return re.search(rf"^  {name}:\n(.*?)(?=^  \S|^\S|\Z)", text, re.M | re.S)[1]

    def test_no_service_mounts_program_files_over_its_image(self):
        text = (ROOT / "docker-compose.local.yml").read_text(encoding="utf-8")
        mounts = re.findall(r"^\s+- (\./\S+?):(/\S+)", text, re.M)
        self.assertTrue(mounts)
        self.assertEqual([m for m in mounts if re.search(r"\.(py|js|ts|tsx|sh)$", m[0])], [])

    def test_gateway_image_contains_every_module_it_starts(self):
        runtime = ROOT / "08-provider-node/06-petals-runtime"
        self.assertIn("build: ./08-provider-node/06-petals-runtime", self.service("petals"))
        for name in ("Dockerfile", "Dockerfile.cuda"):
            copied = set(re.findall(r"\b(\w+\.py)\b", " ".join(
                line for line in (runtime / name).read_text(encoding="utf-8").splitlines() if line.startswith("COPY"))))
            local = {p.stem for p in runtime.glob("*.py")}
            for file in copied:
                used = set(re.findall(r"^\s*(?:from|import) (\w+)", (runtime / file).read_text(encoding="utf-8"), re.M)) & local
                self.assertLessEqual({f"{m}.py" for m in used}, copied, f"{name}: {file}")
            self.assertLessEqual({"gateway.py", "generate_job.py", "relay_transport.py"}, copied)


del Case  # unittest must not collect the base class.

if __name__ == "__main__":
    unittest.main()
