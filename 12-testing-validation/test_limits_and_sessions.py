"""Quotas, body sizes, signing keys, logout, replica verification and credits."""
import base64
import hashlib
import json
import os
import sys
import threading
import time
import unittest
from unittest.mock import patch
import uuid

import test_account_security as accounts
from test_api_authorization import OPERATOR
import auth
from rate_limit import Quota

sys.path.insert(0, str(accounts.ROOT / "06-verification-engine/src"))
from verification import verify_replicas


class Case(accounts.AccountTests):
    """The accounts fixture without its tests."""

    def owned_user(self):
        email, headers = self.user()
        return self.client.get("/api/auth/me", headers=headers).json()["user"]["id"], headers


for name in [n for n in dir(Case) if n.startswith("test_")]:
    setattr(Case, name, None)


class LimitTests(Case):
    def test_registrations_from_one_address_are_limited(self):
        with patch.object(self.main, "register_quota", Quota(2, 3600)):
            self.user(), self.user()
            answer = self.client.post("/api/auth/register", json=dict(
                name="One More", email="one-more@example.com", password="long enough", role="requester"))
            self.assertEqual(answer.status_code, 429)
            self.assertGreater(int(answer.headers["retry-after"]), 3000)

    def test_registrations_are_limited_in_total(self):
        with patch.object(self.main, "register_total", Quota(1, 3600)):
            self.user()
            answer = self.client.post("/api/auth/register", json=dict(
                name="One More", email="one-more@example.com", password="long enough", role="requester"))
            self.assertEqual(answer.status_code, 429)

    def test_providers_of_one_account_are_limited(self):
        _, headers = self.owned_user()
        token = self.client.get("/api/auth/me", headers=headers).json()["node_api_token"]

        def enroll():
            return self.client.post("/api/seeders/enroll", headers={"X-Enrollment-Token": token}, json={}).status_code
        with patch.object(self.main, "MAX_NODES_PER_USER", 2):
            self.assertEqual([enroll() for _ in range(3)], [200, 200, 409])
        with patch.object(self.main, "enroll_quota", Quota(1, 3600)):
            self.assertEqual([enroll(), enroll()], [200, 429])

    def test_runs_of_one_user_are_limited_but_not_the_operators(self):
        user, headers = self.owned_user()
        store = self.main.app.state.distributed_controls["store"]
        ids = [uuid.uuid4().hex for _ in range(5)]
        for job in ids:
            store.save(dict(id=job, owner_user_id=user, status="queued", created_at=time.time(), spec={}))
        recipe = {"content": {"model_id": "not-a-model", "prompt": "hi"}}
        answer = self.client.post("/api/distributed/jobs", headers=headers, json=recipe)
        self.assertEqual(answer.status_code, 429, answer.text)
        self.assertEqual(self.client.post("/api/distributed/jobs", headers=OPERATOR, json=recipe).status_code, 422)
        for job in ids:
            store.save(dict(id=job, owner_user_id=user, status="completed", created_at=time.time(), spec={}))
        self.assertEqual(self.client.post("/api/distributed/jobs", headers=headers, json=recipe).status_code, 422)

    def test_quota_counts_all_keys_or_none(self):
        now = [0.]
        quota = Quota(2, 10, clock=lambda: now[0])
        self.assertEqual([quota.take("a", "b"), quota.take("a", "c"), quota.take("a", "d")], [0, 0, 10])
        self.assertEqual([quota.take("d"), quota.take("d"), quota.take("d")], [0, 0, 10])
        now[0] = 11
        self.assertEqual(quota.take("a"), 0)
        self.assertEqual([Quota(0, 10).take("a") for _ in range(9)], [0] * 9)

    def test_large_bodies_are_refused_with_and_without_a_stated_size(self):
        _, headers = self.owned_user()
        big = b"x" * (2 * 1024 * 1024)
        for path in ("/api/auth/login", "/api/distributed/jobs", "/api/models/x"):
            self.assertEqual(self.client.request("POST" if path != "/api/models/x" else "PATCH", path, headers=headers, content=big).status_code, 413, path)
        sent = []

        def endless():
            for _ in range(200):
                sent.append(1)
                yield b"x" * 65536
        answer = self.client.post("/api/auth/login", headers={"content-type": "application/json"}, content=endless())
        self.assertEqual(answer.status_code, 413)
        image = {"file": ("a.png", accounts.PNG + b"0" * (4 * 1024 * 1024), "image/png")}
        self.assertEqual(self.client.post("/api/auth/avatar", headers=headers, files=image).status_code, 413)
        image = {"file": ("a.png", accounts.PNG + b"0" * (2 * 1024 * 1024), "image/png")}
        self.assertEqual(self.client.post("/api/auth/avatar", headers=headers, files=image).status_code, 200)

    def test_api_description_is_not_public(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(self.client.get(path).status_code, 404)


class SessionTests(Case):
    def admin(self):
        answer = self.client.post("/api/admin/login", json=dict(email="admin@example.com", password="fixture-admin-password"))
        self.assertEqual(answer.status_code, 200, answer.text)
        return {"Authorization": "Bearer " + answer.json()["access_token"]}

    def test_logout_ends_this_session_and_survives_a_restart(self):
        email, first = self.user()
        second = {"Authorization": "Bearer " + self.login(email, "first password 1").json()["access_token"]}
        self.assertEqual(self.client.post("/api/auth/logout", headers=first).status_code, 200)
        self.assertEqual(self.client.get("/api/auth/me", headers=first).status_code, 401)
        self.assertEqual(self.client.get("/api/auth/me", headers=second).status_code, 200)
        # A new process has nothing but the database.
        with patch.object(auth, "revoked_tokens", self.main.DatabaseRevocations()):
            self.assertEqual(self.client.get("/api/auth/me", headers=first).status_code, 401)

    def test_admin_logout_survives_a_restart(self):
        admin, other = self.admin(), self.admin()
        self.assertEqual(self.client.get("/api/admin/me", headers=admin).status_code, 200)
        self.client.post("/api/admin/logout", headers=admin)
        with patch.object(auth, "revoked_tokens", self.main.DatabaseRevocations()):
            self.assertEqual(self.client.get("/api/admin/me", headers=admin).status_code, 401)
            self.assertEqual(self.client.get("/api/admin/me", headers=other).status_code, 200)

    def test_expired_revocations_are_removed(self):
        store = self.main.DatabaseRevocations()
        store.add("old-token", int(time.time()) - 10)
        store.add("new-token", int(time.time()) + 100)
        self.assertEqual(("old-token" in store, "new-token" in store), (False, True))

    def test_user_key_cannot_sign_an_admin_token(self):
        """The web portals know the user key."""
        def forged(secret):
            with patch.object(auth, "_admin_jwt_secret", lambda: secret):
                return {"Authorization": "Bearer " + auth.create_admin_token("admin@example.com")[0]}
        for known in (os.environ["COMPUTETORRENT_JWT_SECRET"], "fixture-api"):
            self.assertEqual(self.client.get("/api/admin/me", headers=forged(known.encode())).status_code, 401)
        self.assertEqual(self.client.get("/api/admin/me", headers=self.admin()).status_code, 200)
        self.assertNotEqual(auth._admin_jwt_secret(), auth._jwt_secret())
        self.assertEqual(self.main._own_admin_secret(), self.main._own_admin_secret())
        with patch.dict(os.environ, COMPUTETORRENT_ADMIN_JWT_SECRET="chosen"):
            self.assertEqual(auth._admin_jwt_secret(), b"chosen")

    def test_old_password_hash_still_works_and_is_strengthened(self):
        email, _ = self.user()
        salt = b"s" * 16
        old = "pbkdf2_sha256$200000$" + salt.hex() + "$" + hashlib.pbkdf2_hmac("sha256", b"first password 1", salt, 200_000).hex()
        with self.main.SessionLocal() as db:
            db.query(self.main.User).filter(self.main.User.email == email).update({"password_hash": old})
            db.commit()
        self.assertEqual(self.login(email, "wrong password").status_code, 401)
        token = self.login(email, "first password 1").json()["access_token"]
        stored = self.main._lookup_user_by_email(email)["password_hash"]
        self.assertEqual(auth.hash_iterations(stored), 600_000)
        self.assertEqual(self.client.get("/api/auth/me", headers={"Authorization": "Bearer " + token}).status_code, 200)
        self.assertEqual(self.login(email, "first password 1").status_code, 200)

    def test_one_time_link_works_once_even_for_simultaneous_requests(self):
        user, _ = self.owned_user()
        token = self.main._create_auth_token(user, "reset_password", 30)
        start, results = threading.Barrier(8), []

        def use():
            start.wait()
            try:
                results.append(self.main._consume_auth_token(token, "reset_password"))
            except Exception:  # SQLite may refuse a parallel writer. That is no success either.
                results.append(None)
        threads = [threading.Thread(target=use) for _ in range(8)]
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual([r for r in results if r], [user])


class CreditTests(Case):
    def setUp(self):
        super().setUp()
        self.model = patch.object(self.main, "load_model_registry", lambda: {
            "fixture": {"file": "m.gguf", "sha256": "a" * 64, "magnet_uri": "magnet:?x"}})
        self.model.start()
        self.addCleanup(self.model.stop)

        async def nothing():
            pass
        self.idle = patch.object(self.main, "allocate_pending_tasks", nothing)
        self.idle.start()
        self.addCleanup(self.idle.stop)

    def balance(self, user):
        with self.main.SessionLocal() as db:
            return self.main._balance(db, user)

    def test_simultaneous_tasks_cannot_overspend(self):
        user, headers = self.owned_user()
        with self.main.SessionLocal() as db:
            db.add(self.main.CreditLedger(account_id=user, entry_type="fixture", amount=3 - self.balance(user), description="leave 3"))
            db.commit()
        start, codes = threading.Barrier(8), []

        def spend():
            start.wait()
            codes.append(self.client.post("/api/tasks", headers=headers, json=dict(model_name="fixture", prompt="hi")).status_code)
        threads = [threading.Thread(target=spend) for _ in range(8)]
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual((sorted(codes), self.balance(user)), ([200] * 3 + [402] * 5, 0))

    def finish(self, owners):
        """Run one task on providers with these owners; returns (task, credits each earned)."""
        main, nodes = self.main, []
        user, headers = self.owned_user()
        live = {}
        with main.SessionLocal() as db:
            for owner in owners:
                node = "node-" + uuid.uuid4().hex[:8]
                db.add(main.Seeder(node_id=node, owner_user_id=owner, tier=1, profile={}, status="online"))
                live[node] = dict(owner_user_id=owner, profile={"RAM": 8})
                nodes.append(node)
            db.commit()
        import asyncio
        with patch.object(main.manager, "active_seeders", dict.fromkeys(nodes)), \
                patch.object(main.manager, "seeder_info", live), patch.object(main, "teardown_chunk_swarm", lambda _: None):
            task = self.client.post("/api/tasks", headers=headers, json=dict(model_name="fixture", prompt="hi")).json()["task_id"]
            for node in nodes:
                with main.SessionLocal() as db:
                    row = db.query(main.Task).filter(main.Task.task_id == task).first()
                    if row.chunks[0]["status"] != "pending":
                        break
                    chunks = json.loads(json.dumps(row.chunks))
                    chunks[0].update(status="assigned", assigned_to=node)
                    row.chunks = chunks
                    db.commit()
                asyncio.run(main.handle_seeder_message(node, dict(
                    type="result_submit", task_id=task, chunk_id=chunks[0]["chunk_id"], output="answer",
                    output_hash=hashlib.sha256(b"answer").hexdigest())))
        with main.SessionLocal() as db:
            earned = [db.query(main.Seeder).filter(main.Seeder.node_id == n).first().credits_earned for n in nodes]
        return self.client.get(f"/api/tasks/{task}", headers=headers).json(), earned

    def test_one_provider_gives_an_unverified_answer_without_credits(self):
        task, earned = self.finish(["u1"])
        self.assertEqual((task["status"], task["chunks"][0]["status"], earned), ("completed", "unverified", [0]))
        self.assertTrue(task["result"]["verification"].startswith("unverified"))
        self.assertEqual((task["result"]["text"], task["progress"]), ("answer", dict(completed=1, total=1)))

    def test_two_providers_of_one_owner_are_not_independent(self):
        task, earned = self.finish(["u1", "u1"])
        self.assertEqual((task["chunks"][0]["status"], earned), ("unverified", [0, 0]))

    def test_two_independent_providers_verify_and_earn(self):
        task, earned = self.finish(["u1", "u2"])
        self.assertEqual((task["status"], task["chunks"][0]["status"], earned), ("completed", "verified", [1, 1]))
        self.assertEqual(task["result"]["verification"], "SERENE-lite replica agreement")

    def test_verdict_counts_owners_not_providers(self):
        def row(node, owner=None, output="a"):
            return dict(seeder_id=node, owner_user_id=owner, output=output, output_sha256=hashlib.sha256(output.encode()).hexdigest())
        self.assertEqual(verify_replicas([row("1")], 1)["status"], "unverified")
        self.assertEqual(verify_replicas([row("1", "o"), row("2", "o")], 2)["status"], "disputed")
        self.assertEqual(verify_replicas([row("1", "o"), row("2", "p")], 2)["status"], "verified")
        self.assertEqual(verify_replicas([row("1"), row("2")], 2)["status"], "verified")
        self.assertEqual(verify_replicas([row("1"), row("2", output="b")], 2)["status"], "disputed")


class JobListTests(Case):
    def test_list_is_short_and_answers_304_when_unchanged(self):
        user, headers = self.owned_user()
        store = self.main.app.state.distributed_controls["store"]
        job = dict(id=uuid.uuid4().hex, owner_user_id=user, status="completed", created_at=1.0, spec=dict(model_id="m"),
                   metrics=dict(generated_tokens=3, stage_rpc_timings=[dict(seconds=1)] * 300), gateway_log_tail=["x" * 200] * 50)
        store.save(job)
        first = self.client.get("/api/distributed/jobs", headers=headers)
        self.assertNotIn("stage_rpc_timings", first.text)
        self.assertNotIn("gateway_log_tail", first.text)
        tag = first.headers["etag"]
        again = self.client.get("/api/distributed/jobs", headers={**headers, "If-None-Match": tag})
        self.assertEqual((again.status_code, again.content, again.headers["etag"]), (304, b"", tag))
        full = self.client.get("/api/distributed/jobs/" + job["id"], headers=headers).json()
        self.assertEqual(len(full["metrics"]["stage_rpc_timings"]), 300)
        store.save({**job, "status": "failed"})
        self.assertEqual(self.client.get("/api/distributed/jobs", headers={**headers, "If-None-Match": tag}).status_code, 200)


del Case

if __name__ == "__main__":
    unittest.main()
