"""Authorized local gateway load test; provide a valid test-account token."""
import os
from locust import HttpUser, task, between


class ZeroTrustTester(HttpUser):
    host = "http://127.0.0.1:5000"
    wait_time = between(0.1, 0.5)

    def on_start(self):
        token = os.environ.get("TRUSTSCOPE_TEST_TOKEN")
        if not token:
            raise RuntimeError("Set TRUSTSCOPE_TEST_TOKEN for the test account")
        self.client.headers.update({"Authorization": "Bearer " + token})

    @task(3)
    def normal_data(self):
        self.check("/api/normal_data")

    @task(1)
    def top_secret(self):
        self.check("/api/top_secret")

    @task(2)
    def dashboard_polling(self):
        self.check("/api/user_status")

    def check(self, path):
        with self.client.get(path, catch_response=True) as response:
            if response.status_code in (200, 401, 403, 429):
                response.success()
            else:
                response.failure(f"Unexpected status {response.status_code}")
