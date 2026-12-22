"""Integration regression with the real Flask engine, isolated SQLite and Redis."""
import hashlib
import hmac
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pyotp
from werkzeug.security import generate_password_hash

from backend import create_app
from backend.config import load_settings, load_secrets
from backend.db import get_db_connection
from backend.infrastructure import make_redis


class GatewayIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(prefix="trustscope-backend-")
        cls.addClassCleanup(temp.cleanup)
        folder = Path(temp.name)
        original = load_settings()
        db = folder / "users.db"
        shutil.copy2(original.db_path, db)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cls.settings = replace(
            original, db_path=db, redis_dir=folder,
            redis_url=f"redis://127.0.0.1:{port}/0",
            secrets_path=folder / "secrets.json",
        )
        log = (folder / "redis.log").open("wb")
        cls.addClassCleanup(log.close)
        process = subprocess.Popen(
            [str(original.redis_executable), "--bind", "127.0.0.1", "--port", str(port),
             "--dir", str(folder), "--save", "", "--appendonly", "no"],
            stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        cls.addClassCleanup(process.wait, timeout=5)
        cls.addClassCleanup(process.terminate)
        cls.cache = make_redis(cls.settings)
        for _ in range(50):
            try:
                cls.cache.ping()
                break
            except Exception:
                if process.poll() is not None:
                    raise RuntimeError("Isolated Redis failed to start")
                time.sleep(0.1)
        else:
            raise RuntimeError("Isolated Redis did not become ready")
        cls.app = create_app(cls.settings, cls.cache)
        cls.app.testing = True
        cls.client = cls.app.test_client()
        cls.password = "IntegrationTest-password!"
        password_hash = generate_password_hash(cls.password)
        with closing(get_db_connection(db)) as conn, conn:
            conn.executemany(
                "INSERT INTO users (id, role, department, base_score, mfa_secret, password_hash) VALUES (?, ?, ?, ?, '', ?)",
                [(uid, role, "IT", score, password_hash) for uid, role, score in [
                    ("__test_admin", "admin", 100),
                    ("__test_employee", "employee", 100),
                    ("__test_vouch", "admin", 70),
                    ("__test_mfa", "employee", 85),
                ]],
            )
        cls.ips = {
            "__test_admin": "192.168.1.10", "__test_employee": "192.168.1.11",
            "__test_vouch": "192.168.1.12", "__test_mfa": "192.168.1.13",
        }

    def login(self, uid, password=None):
        ip = self.ips.get(uid, "192.168.1.99")
        response = self.client.post("/api/login", json={"id": uid, "password": password or self.password},
                                    headers={"X-Simulate-IP": ip})
        self.assertEqual(response.status_code, 200, response.get_json())
        return {"Authorization": "Bearer " + response.get_json()["token"], "X-Simulate-IP": ip}

    def heartbeat(self, uid, firewall="ON", disk="ON"):
        timestamp = str(int(time.time()))
        key = load_secrets(self.settings)["agent"]
        message = f"{uid}:{firewall}:{disk}:{timestamp}"
        signature = hmac.new(key.encode(), message.encode(), hashlib.sha256).hexdigest()
        response = self.client.post("/api/report_status", json={"user_id": uid, "device_info": {
            "firewall": firewall, "disk": disk, "os": "Integration device"
        }}, headers={"X-Agent-Timestamp": timestamp, "X-Agent-Signature": signature})
        self.assertEqual(response.status_code, 200, response.get_json())

    def healthy(self, uid, behavior=100, network=100):
        self.cache.set(f"s_behavior_{uid}", behavior)
        self.cache.set(f"s_network_{uid}", network)
        self.cache.set(f"last_active_{uid}", time.time())
        self.heartbeat(uid)

    def test_actual_gateway(self):
        self.assertEqual(self.client.get("/health").status_code, 200)
        self.assertEqual(self.client.get("/api/admin/users").status_code, 401)
        bad = self.client.post("/api/login", json={"id": "__test_admin", "password": "wrong"},
                               headers={"X-Simulate-IP": "192.168.1.50"})
        self.assertEqual(bad.status_code, 401)
        admin = self.login("__test_admin")
        self.healthy("__test_admin")
        staff = self.login("__test_employee")
        self.healthy("__test_employee")
        self.assertEqual(self.client.get("/api/user_status", headers=staff).get_json()["sub_scores"]["device"], 100)
        self.assertEqual(self.client.get("/api/normal_data", headers=staff).status_code, 200)
        self.assertEqual(self.client.get("/api/admin/users", headers=staff).status_code, 403)
        self.assertEqual(self.client.get("/api/top_secret", headers=staff).status_code, 403)
        summary = self.client.get("/api/admin/dashboard_summary", headers=admin)
        self.assertEqual(summary.status_code, 200)
        metrics = summary.get_json()["data"]
        self.assertEqual(sum(row["count"] for row in metrics["role_counts"]), metrics["total_users"])
        self.assertEqual(sum(row["count"] for row in metrics["department_counts"]), metrics["total_users"])
        self.assertEqual(self.client.get("/api/admin/logs", headers=admin).status_code, 200)
        directory = self.client.get("/api/admin/users", headers=admin)
        self.assertEqual(directory.status_code, 200)
        self.assertIsInstance(directory.get_json(), list)
        first = self.client.get("/api/admin/users?page=1&page_size=5", headers=admin).get_json()
        second = self.client.get("/api/admin/users?page=2&page_size=5", headers=admin).get_json()
        self.assertEqual(first["directory_total"], len(directory.get_json()))
        self.assertEqual(len(first["items"]), 5)
        self.assertFalse({row["id"] for row in first["items"]} & {row["id"] for row in second["items"]})
        filtered = self.client.get("/api/admin/users?page=1&page_size=100&q=__test_&role=employee&department=IT", headers=admin).get_json()
        self.assertEqual({row["id"] for row in filtered["items"]}, {"__test_employee", "__test_mfa"})
        self.assertEqual(self.client.get("/api/admin/users?page_size=101", headers=admin).status_code, 400)
        self.assertEqual(self.client.get("/api/admin/users?page=1", headers=staff).status_code, 403)

        # Registration preserves the real pending-role workflow.
        pending = "__test_pending"
        register = self.client.post("/api/register", json={"id": pending, "password": self.password})
        self.assertEqual(register.status_code, 200, register.get_json())
        pending_headers = self.login(pending)
        self.healthy(pending)
        self.assertEqual(self.client.get("/api/normal_data", headers=pending_headers).status_code, 403)
        beneficiary = {"id": "__test_created", "role": "employee", "department": "IT", "base_score": 82}
        self.heartbeat("__test_admin")
        self.assertEqual(self.client.post("/api/admin/users", headers=admin, json=beneficiary).status_code, 200)
        beneficiary["base_score"] = 88
        self.assertEqual(self.client.put("/api/admin/users/__test_created", headers=admin, json=beneficiary).status_code, 200)
        self.assertEqual(self.client.post("/api/admin/unblock/__test_created", headers=admin).status_code, 200)
        self.assertEqual(self.client.delete("/api/admin/users/__test_created", headers=admin).status_code, 200)

        # Real vouch + TOTP for a second admin in the elevated-risk band.
        challenged = self.login("__test_vouch")
        self.healthy("__test_vouch", behavior=70, network=70)
        challenge = self.client.get("/api/top_secret", headers=challenged)
        self.assertEqual(challenge.status_code, 401)
        self.assertEqual(challenge.get_json()["error"], "Vouch Required")
        vouches = self.client.get("/api/admin/vouches", headers=admin).get_json()
        self.assertTrue(any(row["user_id"] == "__test_vouch" for row in vouches))
        self.assertEqual(self.client.post("/api/admin/vouches/__test_vouch", headers=admin).status_code, 200)
        self.assertEqual(self.client.get("/api/top_secret", headers=challenged).get_json()["error"], "MFA Required")
        setup = self.client.get("/setup_mfa", headers=challenged).get_json()
        self.assertIn("uri", setup)
        code = pyotp.TOTP(setup["secret_key"]).now()
        self.assertEqual(self.client.post("/mfa_verify", headers=challenged, json={"code": code}).status_code, 200)
        self.heartbeat("__test_vouch")
        self.assertEqual(self.client.get("/api/top_secret", headers=challenged).status_code, 200)
        self.assertEqual(self.client.post("/api/report_status", json={"user_id": "__test_employee"}).status_code, 403)

        # Policy write/reload with actual AHP, plus invalid input rollback.
        self.healthy("__test_admin")
        scores = [
            {"attribute_type": "role", "attribute_value": "admin", "score": 100},
            {"attribute_type": "role", "attribute_value": "employee", "score": 90},
            {"attribute_type": "department", "attribute_value": "IT", "score": 100},
        ]
        response = self.client.post("/api/admin/config/attributes", headers=admin, json=scores)
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(len(self.client.get("/api/admin/config/attributes", headers=admin).get_json()), 3)
        ahp = [{"factor_row": "role", "factor_col": "dept", "weight_value": 3},
               {"factor_row": "role", "factor_col": "history", "weight_value": 5},
               {"factor_row": "dept", "factor_col": "history", "weight_value": 2}]
        self.assertEqual(self.client.post("/api/admin/config/ahp", headers=admin, json=ahp).status_code, 200)
        bad_matrix = [{"factor_row": "role", "factor_col": "dept", "weight_value": 0}]
        self.assertEqual(self.client.post("/api/admin/config/ahp", headers=admin, json=bad_matrix).status_code, 400)
        self.assertEqual(len(self.client.get("/api/admin/config/ahp", headers=admin).get_json()), 3)

        # Same-second re-login works after an explicit role/identity revocation.
        self.healthy("__test_admin")
        modified = {"role": "employee", "department": "IT", "base_score": 85}
        self.assertEqual(self.client.put("/api/admin/users/__test_employee", headers=admin, json=modified).status_code, 200)
        self.assertEqual(self.client.get("/api/user_status", headers=staff).status_code, 401)
        staff = self.login("__test_employee")
        self.healthy("__test_employee")
        self.assertEqual(self.client.get("/api/user_status", headers=staff).status_code, 200)
        drift = {**staff, "X-Simulate-IP": "114.114.114.114"}
        updated = self.client.get("/api/user_status", headers=drift).get_json()
        self.assertEqual(updated["sub_scores"]["network"], 30)
        # Network drift alone may still leave the weighted total above 75.
        self.assertGreaterEqual(updated["score"], 75)
        self.assertEqual(self.client.get("/api/normal_data", headers=drift).status_code, 200)
        self.heartbeat("__test_employee", firewall="OFF")
        self.assertEqual(self.client.get("/api/normal_data", headers=drift).status_code, 403)

        mfa = self.login("__test_mfa")
        self.healthy("__test_mfa")
        secret = self.client.get("/setup_mfa", headers=mfa).get_json()["secret_key"]
        current_code = pyotp.TOTP(secret).now()
        wrong = "000000" if current_code != "000000" else "111111"
        for expected in (401, 401, 403):
            response = self.client.post("/mfa_verify", headers=mfa, json={"code": wrong})
            self.assertEqual(response.status_code, expected, response.get_json())
        time.sleep(1.1)
        response = self.client.post("/mfa_verify", headers=mfa, json={"code": pyotp.TOTP(secret).now()})
        self.assertEqual(response.status_code, 403, response.get_json())
        print("Gateway API workflow passed against isolated Redis and recovered SQLite copy.")


if __name__ == "__main__":
    unittest.main(verbosity=2)
