"""Accounts, sign-in limits, avatars, uploads and the fleet portal, through the real endpoints."""
import http.client
import importlib
import itertools
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "orchestrator/app"), str(ROOT / "tools")]
import rate_limit

FOLDER = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
ENV = {"DATABASE_URL": "sqlite:///" + (Path(FOLDER.name) / "test.db").as_posix(),
       "COMPUTETORRENT_JOB_DATA": FOLDER.name, "COMPUTETORRENT_SWARM_DATA": FOLDER.name,
       "COMPUTETORRENT_API_TOKEN": "fixture-api", "COMPUTETORRENT_JWT_SECRET": "fixture-secret" * 4,
       "COMPUTETORRENT_ADMIN_EMAIL": "admin@example.com", "COMPUTETORRENT_ADMIN_PASSWORD": "fixture-admin-password",
       "COMPUTETORRENT_SEEDER_ENROLLMENT_TOKEN": "local-volunteer-join", "PUBLIC_WEB_URL": "",
       "COMPUTETORRENT_CORS_ORIGINS": "https://site.example", "SMTP_HOST": "", "COMPUTETORRENT_LOG_AUTH_LINKS": ""}
USERS = itertools.count(1)  # One database serves every test class.
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64


class AccountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        environment = patch.dict(os.environ, ENV)
        environment.start()
        cls.addClassCleanup(environment.stop)
        cls.main = importlib.import_module("main_production")
        cls.models = patch.object(cls.main, "USER_MODELS_DIR", Path(FOLDER.name).resolve() / "models")
        cls.avatars = patch.object(cls.main, "USER_AVATARS_DIR", Path(FOLDER.name).resolve() / "avatars")
        for active in (cls.models, cls.avatars):
            active.start()
            cls.addClassCleanup(active.stop)
        cls.main.USER_AVATARS_DIR.mkdir(exist_ok=True)
        cls.client = TestClient(cls.main.app)

    def setUp(self):
        for guard in (self.main.login_guard, sys.modules["admin_routes"].admin_login_guard):
            guard.__init__()
        self.main._EMAIL_RATE_LIMITS.clear()
        for quota in (self.main.register_quota, self.main.register_total, self.main.enroll_quota):
            quota._failures.clear()

    def user(self, password="first password 1"):
        email = f"user{next(USERS)}@example.com"
        answer = self.client.post("/api/auth/register", json={
            "name": "Test User", "email": email, "password": password, "role": "full_node"})
        self.assertIn(answer.status_code, (200, 201), answer.text)
        return email, {"Authorization": "Bearer " + answer.json()["access_token"]}

    def login(self, email, password, **headers):
        return self.client.post("/api/auth/login", json={"email": email, "password": password}, headers=headers)

    def reset_links(self, body, **headers):
        sent = []
        with patch.object(self.main, "send_password_reset_email",
                          side_effect=lambda *args: sent.append(args[2]) or {"mode": "smtp"}):
            answer = self.client.post("/api/auth/forgot-password", json=body, headers=headers)
        return answer, sent

    def test_reset_link_never_goes_to_an_address_the_visitor_chose(self):
        email, _ = self.user()
        evil = "https://evil.example"
        _, links = self.reset_links({"email": email, "origin": evil}, Origin=evil, **{"X-Public-Origin": evil})
        self.assertEqual(len(links), 1)
        self.assertTrue(links[0].startswith("http://localhost:3001/"), links)
        self.main._EMAIL_RATE_LIMITS.clear()
        _, links = self.reset_links({"email": email}, Origin="https://site.example")
        self.assertTrue(links[0].startswith("https://site.example/"), links)
        self.main._EMAIL_RATE_LIMITS.clear()
        with patch.dict(os.environ, PUBLIC_WEB_URL="https://real.example"):
            _, links = self.reset_links({"email": email, "origin": evil}, Origin="https://site.example")
        self.assertTrue(links[0].startswith("https://real.example/"), links)

    def test_forgot_password_does_not_show_who_has_an_account(self):
        email, _ = self.user()
        known, links = self.reset_links({"email": email})
        unknown, none = self.reset_links({"email": "nobody@example.com"})
        self.assertEqual((known.status_code, known.json()), (unknown.status_code, unknown.json()))
        self.assertEqual((len(links), none), (1, []))

    def test_changing_the_password_ends_other_sessions_only(self):
        email, old = self.user()
        self.assertEqual(self.client.get("/api/auth/me", headers=old).status_code, 200)
        answer = self.client.post("/api/auth/change-password", headers=old, json={
            "current_password": "first password 1", "new_password": "second password 2"})
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual(self.client.get("/api/auth/me", headers=old).status_code, 401)
        new = {"Authorization": "Bearer " + answer.json()["access_token"]}
        self.assertEqual(self.client.get("/api/auth/me", headers=new).status_code, 200)
        self.assertEqual(self.login(email, "first password 1").status_code, 401)
        self.assertEqual(self.login(email, "second password 2").status_code, 200)

    def test_resetting_the_password_ends_every_session(self):
        email, old = self.user()
        _, links = self.reset_links({"email": email})
        token = re.search(r"token=([^&]+)", links[0])[1]
        answer = self.client.post("/api/auth/reset-password", json={"token": token, "new_password": "third password 3"})
        self.assertEqual(answer.status_code, 200, answer.text)
        self.assertEqual(self.client.get("/api/auth/me", headers=old).status_code, 401)

    def test_guessing_is_stopped_without_locking_the_owner_out(self):
        email, _ = self.user()
        thief, owner = {"X-CT-Client-Address": "198.51.100.7"}, {"X-CT-Client-Address": "198.51.100.8"}
        with patch.object(self.main, "client_address", side_effect=lambda r: r.headers["x-ct-client-address"]):
            codes = [self.login(email, "wrong", **thief).status_code for _ in range(11)]
            self.assertEqual(codes, [401] * 10 + [429])
            self.assertEqual(self.login(email, "first password 1", **thief).status_code, 429)
            self.assertEqual(self.login(email, "first password 1", **owner).status_code, 200)

    def test_admin_guessing_is_stopped(self):
        def attempt(password):
            return self.client.post("/api/admin/login", json={"email": "admin@example.com", "password": password}).status_code
        self.assertEqual(attempt("fixture-admin-password"), 200)
        self.assertEqual([attempt("wrong") for _ in range(11)], [401] * 10 + [429])

    def test_limit_expires_and_only_local_callers_name_an_address(self):
        now = [0.0]
        guard = rate_limit.LoginGuard(clock=lambda: now[0])
        for _ in range(10):
            guard.fail("a", "x")
        self.assertEqual(guard.retry_after("a", "x"), 900)
        now[0] = 901
        self.assertEqual(guard.retry_after("a", "x"), 0)
        limiter = rate_limit.AttemptLimiter(1, 10, max_keys=5)
        for index in range(50):
            limiter.fail(str(index))
        self.assertLessEqual(len(limiter._failures), 5)
        def seen(peer):
            return rate_limit.client_address(SimpleNamespace(
                client=SimpleNamespace(host=peer), headers={"x-ct-client-address": "198.51.100.7"}))
        self.assertEqual((seen("172.18.0.5"), seen("8.8.8.8")), ("198.51.100.7", "8.8.8.8"))

    def test_avatar_of_another_user_cannot_be_used_or_deleted(self):
        (_, victim), (_, thief) = self.user(), self.user()
        answer = self.client.post("/api/auth/avatar", headers=victim, files={"file": ("a.png", PNG, "image/png")})
        self.assertEqual(answer.status_code, 200, answer.text)
        url = self.client.get("/api/auth/me", headers=victim).json()["user"]["avatar_url"]
        file = self.main.USER_AVATARS_DIR / url.rsplit("/", 1)[1]
        self.assertTrue(file.is_file())
        self.assertEqual(self.client.patch("/api/auth/profile", headers=thief, json={"avatar_url": url}).status_code, 422)
        self.client.delete("/api/auth/avatar", headers=thief)
        self.assertTrue(file.is_file())
        self.assertEqual(self.client.patch("/api/auth/profile", headers=victim, json={"avatar_url": url}).status_code, 200)
        self.client.delete("/api/auth/avatar", headers=victim)
        self.assertFalse(file.exists())

    def test_uploads_are_limited_and_leave_nothing_behind(self):
        _, headers = self.user()
        def upload(size, **fields):
            return self.client.post("/api/models", headers=headers, data={"name": "m", "model_type": "petals_hf", **fields},
                                    files={"file": ("m.safetensors", b"x" * size)}).status_code
        def stored():
            return [p for p in self.main.USER_MODELS_DIR.rglob("*")
                    if p.is_file() or p.name.startswith("mdl-")]
        before = len(stored())
        self.assertEqual(upload(10, layers="many"), 422)
        self.assertEqual(upload(10, model_type="nonsense"), 422)
        with patch.object(self.main, "MAX_MODEL_BYTES", 1000):
            self.assertEqual(upload(5000), 413)
        self.assertEqual(len(stored()), before)
        with patch.object(self.main, "MAX_USER_MODELS_BYTES", 3000):
            self.assertEqual([upload(2000), upload(2000)], [201, 413])
        self.assertEqual(len(stored()), before + 2)  # One folder and its file.

    def test_public_join_code_is_refused(self):
        answer = self.client.post("/api/seeders/enroll", json={"tier": 1, "profile": {}},
                                  headers={"X-Enrollment-Token": "local-volunteer-join"})
        self.assertEqual(answer.status_code, 401)


class FleetPortalTests(unittest.TestCase):
    def test_only_the_portal_page_can_send_commands(self):
        import aws_fleet_portal as portal
        server = portal.ThreadingHTTPServer(("127.0.0.1", 0), portal.PortalHandler)
        host = f"127.0.0.1:{server.server_port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def send(method, path, **headers):
            connection = http.client.HTTPConnection(host, timeout=10)
            connection.request(method, path, body="{}" if method == "POST" else None,
                               headers={name.replace("_", "-"): value for name, value in headers.items()})
            answer = connection.getresponse()
            return answer.status, dict(answer.getheaders()), answer.read().decode()

        with patch.object(portal, "ALLOWED_HOSTS", {host}), patch.object(portal, "load_devices", return_value=[]), \
                patch.object(portal, "save_devices") as saved:
            status, headers, page = send("GET", "/")
            self.assertEqual(status, 200)
            self.assertNotIn("Access-Control-Allow-Origin", headers)
            token = re.search(r'FLEET_TOKEN = "([^"]+)"', page)[1]
            good = {"X_Fleet_Token": token}
            for path, extra in (("/api/stop-all", {}), ("/api/stop-all", {"X_Fleet_Token": "wrong"}),
                                ("/api/devices/delete", {**good, "Origin": "https://evil.example"}),
                                ("/api/devices/delete", {**good, "Host": "evil.example:8787"})):
                self.assertEqual(send("POST", path, **extra)[0], 403, extra)
            self.assertEqual(send("GET", "/", Host="evil.example")[0], 403)
            self.assertEqual(send("GET", "/api/status")[0], 403)
            self.assertEqual(send("OPTIONS", "/api/stop-all", Origin="https://evil.example")[0], 501)
            saved.assert_not_called()
            self.assertEqual(send("POST", "/api/stop-all", Origin=f"http://{host}", **good)[0], 200)
            self.assertEqual(send("GET", "/api/status", **good)[0], 200)


if __name__ == "__main__":
    unittest.main()
