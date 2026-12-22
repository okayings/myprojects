"""Original mixed replay/invalid-token/IP/permission scenarios, scoped to a local test gateway."""
import argparse
import concurrent.futures
import os
import random
from collections import Counter

import requests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or not 1 <= args.requests <= 10000 or not 1 <= args.workers <= 200:
        parser.error("Invalid local experiment parameters")
    token = os.environ.get("TRUSTSCOPE_TEST_TOKEN")
    if not token:
        parser.error("Set TRUSTSCOPE_TEST_TOKEN for a dedicated test account")
    base_url = f"http://127.0.0.1:{args.port}"
    scenarios = random.choices(
        ["ddos", "fake_token", "ueba_drift", "abac_violation", "normal"],
        weights=[60, 20, 10, 5, 5],
        k=args.requests,
    )

    def send_request(scenario):
        path = "/api/top_secret" if scenario == "abac_violation" else "/api/normal_data"
        headers = {"Authorization": "Bearer " + token}
        if scenario == "fake_token":
            headers["Authorization"] = "Bearer fake_token_string"
        if scenario == "ueba_drift":
            headers["X-Simulate-IP"] = f"{random.randint(1, 255)}.8.8.8"
        try:
            response = requests.get(base_url + path, headers=headers, timeout=2)
            return response.status_code
        except requests.RequestException:
            return "network_error"

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
        results = Counter(executor.map(send_request, scenarios))
    print(dict(results))


if __name__ == "__main__":
    main()
