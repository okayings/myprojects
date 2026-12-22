from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from eeg_memory.web_ui import choose_replay_config, create_app


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.app = create_app(self.folder)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.account = {"email": "ui-test@example.invalid", "name": "测试账户", "password": "Synthetic-test-8"}

    def register(self, account):
        response = self.client.post("/api/register", json=account)
        self.assertEqual(response.status_code, 201)
        return response.json()["local_code"]

    def test_registration_and_one_time_verification(self):
        code = self.register(self.account)
        self.assertEqual(self.client.post("/api/login", json=self.account).status_code, 403)
        data = {"email": self.account["email"], "code": code}
        wrong = "000000" if code != "000000" else "000001"
        self.assertEqual(self.client.post("/api/verify", json={**data, "code": wrong}).status_code, 400)
        self.assertEqual(self.client.post("/api/verify", json=data).status_code, 200)
        self.assertEqual(self.client.post("/api/verify", json=data).status_code, 400)
        self.assertEqual(self.client.post("/api/register", json=self.account).status_code, 409)
        login = self.client.post("/api/login", json=self.account)
        self.assertEqual(login.status_code, 200)
        self.assertIn("HttpOnly", login.headers["set-cookie"])
        self.assertEqual(self.client.get("/api/session").json()["account"]["name"], self.account["name"])
        self.assertEqual(self.client.post("/api/logout").status_code, 200)
        self.assertIsNone(self.client.get("/api/session").json()["account"])

    def test_preference_isolation_across_restart_and_accounts(self):
        code = self.register(self.account)
        self.client.post("/api/verify", json={"email": self.account["email"], "code": code}).raise_for_status()
        self.assertEqual(self.client.put("/api/preferences", json={"budget": 11}).status_code, 401)
        self.client.post("/api/login", json=self.account).raise_for_status()
        prefs = {"pet": False, "notifications": True, "memory": False, "model": "deepseek-pro", "budget": 11}
        self.assertEqual(self.client.put("/api/preferences", json=prefs).json(), prefs)
        with TestClient(create_app(self.folder), cookies=self.client.cookies) as reopened:
            self.assertEqual(reopened.get("/api/preferences").json(), prefs)
        self.client.post("/api/logout").raise_for_status()
        second = {**self.account, "email": "ui-other@example.invalid"}
        code = self.register(second)
        self.client.post("/api/verify", json={"email": second["email"], "code": code}).raise_for_status()
        self.client.post("/api/login", json=second).raise_for_status()
        self.assertTrue(self.client.get("/api/preferences").json()["pet"])

    def test_frontend_assets_and_cross_origin_write(self):
        page = self.client.get("/")
        self.assertIn("EEGAgent", page.text)
        self.assertEqual(page.headers["Cache-Control"], "no-store")
        for name in ("workbench.css", "workbench.js"):
            self.assertRegex(page.text, rf'/static/{name.replace(".", "[.]")}\?v=[a-f0-9]{{16}}')
            unversioned = self.client.get(f"/static/{name}")
            self.assertEqual(unversioned.status_code, 200)
            self.assertEqual(unversioned.headers["Cache-Control"], "no-cache")
        response = self.client.post("/api/register", json=self.account, headers={"Origin": "https://other.invalid"})
        self.assertEqual(response.status_code, 403)
        self.register(self.account)

    def test_default_launch_uses_the_existing_local_replay_configuration(self):
        default = self.folder/"replay-workbench.json"
        other = self.folder/"custom.json"
        with patch("eeg_memory.web_ui.DEFAULT_REPLAY_CONFIG", default):
            self.assertIsNone(choose_replay_config(None, False))
            default.write_text("{}", encoding="utf-8")
            self.assertEqual(choose_replay_config(None, False), default)
            self.assertEqual(choose_replay_config(other, False), other)
            self.assertIsNone(choose_replay_config(None, True))


if __name__ == "__main__":
    unittest.main()
