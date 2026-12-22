"""Run bounded real-service experiments on disposable copies of the recovered project."""
import argparse
import json
import os
import statistics
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Thread

import requests
from waitress import create_server

from backend.config import PROJECT_ROOT
from tests.test_gateway import GatewayIntegration

RESULT_DIR = PROJECT_ROOT / "docs" / "results"


@contextmanager
def isolated_gateway():
    fixture = GatewayIntegration
    server = None
    try:
        fixture.setUpClass()
        server = create_server(
            fixture.app, host="127.0.0.1", port=0, threads=100, connection_limit=1000
        )
        thread = Thread(target=server.run, daemon=True)
        thread.start()
        yield fixture, f"http://127.0.0.1:{server.effective_port}"
    finally:
        if server is not None:
            server.close()
        fixture.doClassCleanups()


def percentile(values, percentile_value):
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int((len(ordered) - 1) * percentile_value / 100 + 0.5)))
    return round(ordered[index], 3)


def save_result(name, result):
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    target = RESULT_DIR / f"{name}.json"
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved {target}", flush=True)


def login(base, user, password):
    response = requests.post(base + "/api/login", json={"id": user, "password": password}, timeout=5)
    response.raise_for_status()
    return {"Authorization": f"Bearer {response.json()['token']}"}


def agent_environment(fixture, base):
    return {
        **os.environ,
        "TRUSTSCOPE_GATEWAY_URL": base,
        "TRUSTSCOPE_DB_PATH": str(fixture.settings.db_path),
        "TRUSTSCOPE_REDIS_URL": fixture.settings.redis_url,
        "TRUSTSCOPE_SECRETS_PATH": str(fixture.settings.secrets_path),
        "PYTHONUTF8": "1",
    }


def collect_agent(fixture, base, headers, count, label):
    uid = "__test_employee"
    log_path = fixture.settings.redis_dir / f"{label}.log"
    first_beat = last_beat = None
    ages = []
    gaps = []
    offline_samples = 0
    observations = set()
    deadline = time.monotonic() + count * 16 + 30
    started = time.monotonic()
    previous_beat = fixture.cache.get(f"last_device_beat_{uid}")
    with log_path.open("w", encoding="utf-8") as output:
        process = subprocess.Popen(
            [sys.executable, "-u", "-m", "agents.device_agent",
             "--user", uid, "--reports", str(count)],
            cwd=PROJECT_ROOT, env=agent_environment(fixture, base),
            stdout=output, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            while True:
                if time.monotonic() > deadline:
                    raise TimeoutError("Agent experiment exceeded its bounded run time")
                value = fixture.cache.get(f"last_device_beat_{uid}")
                if value and (first_beat is not None or value != previous_beat):
                    beat = float(value)
                    if first_beat is None:
                        first_beat = beat
                    if last_beat is not None and beat != last_beat:
                        gaps.append(beat - last_beat)
                    last_beat = beat
                    ages.append(time.time() - beat)
                    response = requests.get(base + "/api/user_status", headers=headers, timeout=5)
                    response.raise_for_status()
                    info = response.json()["device_info"]
                    if info:
                        observations.add((info["firewall"], info["disk"], info.get("disk_detail")))
                    elif first_beat is not None:
                        offline_samples += 1
                elif first_beat is not None:
                    offline_samples += 1
                if process.poll() is not None:
                    break
                time.sleep(1)
            assert process.returncode == 0, log_path.read_text(encoding="utf-8")
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
    lines = log_path.read_text(encoding="utf-8").splitlines()
    reports = [line for line in lines if line.startswith("report=")]
    successes = [line for line in reports if "status=200 " in line]
    print(f"{label}: {len(successes)}/{count} reports, {len(gaps)} intervals, elapsed={time.monotonic()-started:.1f}s", flush=True)
    assert len(successes) == count and first_beat is not None, lines
    assert offline_samples == 0, f"Probe dropped offline during active run: {offline_samples} samples"
    return {
        "duration_seconds": round(time.monotonic() - started, 2),
        "successful_reports": len(successes),
        "requested_reports": count,
        "observed_intervals": len(gaps),
        "max_heartbeat_interval_seconds": round(max(gaps), 3) if gaps else None,
        "p95_heartbeat_interval_seconds": percentile(gaps, 95),
        "max_heartbeat_age_seconds": round(max(ages), 3),
        "unexpected_offline_samples": offline_samples,
        "actual_observations": sorted(observations),
        "report_log": reports,
    }


def run_probe(reports):
    with isolated_gateway() as (fixture, base):
        uid = "__test_employee"
        fixture.cache.set(f"s_behavior_{uid}", 100)
        fixture.cache.set(f"s_network_{uid}", 100)
        headers = login(base, uid, fixture.password)
        primary = collect_agent(fixture, base, headers, reports, "soak")
        # Stop the process and check that the real gateway expires device presence.
        deadline = time.monotonic() + 22
        while True:
            status = requests.get(base + "/api/user_status", headers=headers, timeout=5).json()
            if not status.get("device_info"):
                break
            if time.monotonic() >= deadline:
                raise AssertionError("Device did not go offline after heartbeat expiry")
            time.sleep(0.5)
        assert status["sub_scores"]["device"] == 0
        print("Probe offline expiration confirmed", flush=True)
        resumed = collect_agent(fixture, base, headers, 3, "recovery")
        result = {"soak": primary, "disconnect_confirmed": True, "reconnect": resumed}
        save_result("probe", result)


def synthetic_events(seed, normal_count, anomaly_count, prefix):
    """Deterministic independent samples; labels are only used for evaluation."""
    import random
    import pandas as pd

    rng = random.Random(seed)
    rows = []
    labels = {}
    actions = ["身份认证", "ABAC 策略放行", "认证成功", "认证失败", "环境突变"]
    index = 0
    for i in range(normal_count + anomaly_count):
        uid = f"{prefix}_{i:03d}"
        is_anomaly = i >= normal_count
        labels[uid] = is_anomaly
        if not is_anomaly:
            total = rng.randint(15, 100)
            weights = [45, 40, 10, 4, 1]
        elif (i - normal_count) % 3 == 0:
            total = rng.randint(300, 500)
            weights = [45, 40, 8, 5, 2]
        elif (i - normal_count) % 3 == 1:
            total = rng.randint(25, 80)
            weights = [8, 7, 5, 30, 50]
        else:
            total = rng.randint(8, 25)
            weights = [5, 10, 10, 15, 60]
        for action in rng.choices(actions, weights=weights, k=total):
            index += 1
            rows.append((index, uid, action))
    return pd.DataFrame(rows, columns=["id", "user_id", "action"]), labels


def classification_summary(labels, flagged):
    tn = fp = fn = tp = 0
    for uid, actual in labels.items():
        detected = uid in flagged
        if actual and detected:
            tp += 1
        elif actual:
            fn += 1
        elif detected:
            fp += 1
        else:
            tn += 1
    return {
        "true_positive": tp, "true_negative": tn, "false_positive": fp, "false_negative": fn,
        "precision": round(tp / (tp + fp), 4) if tp + fp else None,
        "recall": round(tp / (tp + fn), 4) if tp + fn else None,
        "false_positive_rate": round(fp / (tn + fp), 4) if tn + fp else None,
    }


def run_ueba():
    from contextlib import closing
    from dataclasses import replace
    import joblib
    import pandas as pd
    from agents.ueba_analyzer import build_features, enforcement_candidates, predict, run_ueba_analysis, train_model
    from backend.db import get_db_connection

    with isolated_gateway() as (fixture, _):
        settings = replace(fixture.settings, model_path=fixture.settings.redis_dir / "ueba-test.pkl")
        # Freeze the historical sample, then evaluate using an out-of-time split.
        with closing(get_db_connection(settings.db_path)) as conn:
            historical = pd.read_sql_query(
                """SELECT a.id, a.user_id, a.action, a.timestamp FROM audit_logs a
                   JOIN users u ON u.id=a.user_id WHERE a.action <> 'AI 智能熔断'""", conn
            )
        historical["day"] = pd.to_datetime(historical["timestamp"]).dt.strftime("%Y-%m-%d")
        historical_features = build_features(historical, groups=("day", "user_id"))
        days = sorted(historical_features["day"].unique())
        split = max(1, int(len(days) * 0.8))
        train = historical_features[historical_features["day"].isin(days[:split])]
        held_out = historical_features[historical_features["day"].isin(days[split:])]
        assert len(train) >= 5 and len(held_out) > 0
        historical_predictions = predict(train_model(train), held_out)
        historical_result = {
            "events_for_existing_identities": len(historical),
            "identity_day_windows": len(historical_features),
            "training_windows": len(train), "evaluation_windows": len(held_out),
            "train_through": days[split - 1], "test_from": days[split],
            "flagged_windows": int((historical_predictions["anomaly_label"] == -1).sum()),
            "ground_truth": "unavailable",
        }

        train_events, _ = synthetic_events(71, 160, 0, "train")
        test_events, labels = synthetic_events(83, 80, 30, "holdout")
        model = train_model(build_features(train_events))
        predictions = predict(model, build_features(test_events))
        flagged = set(predictions.loc[predictions["anomaly_label"] == -1, "user_id"])
        synthetic_result = {
            "train_entities": 160, "test_normal": 80, "test_anomalous": 30,
            "anomaly_detection": classification_summary(labels, flagged),
            "risk_eligible_on_one_scan": classification_summary(
                labels, set(enforcement_candidates(predictions)["user_id"])
            ),
        }
        confirmation_events, confirmation_labels = synthetic_events(131, 80, 30, "confirmation")
        confirmation = predict(model, build_features(confirmation_events))
        confirmation_result = {
            "test_normal": 80, "test_anomalous": 30,
            "anomaly_detection": classification_summary(
                confirmation_labels, set(confirmation.loc[confirmation["anomaly_label"] == -1, "user_id"])
            ),
            "risk_eligible_on_one_scan": classification_summary(
                confirmation_labels, set(enforcement_candidates(confirmation)["user_id"])
            ),
        }

        initial = run_ueba_analysis(settings, fixture.cache, cycles=1, enforce=False)
        assert initial[0]["status"] == "insufficient_data", initial
        unavailable = replace(settings, db_path=settings.redis_dir / "missing" / "users.db")
        failed_cycles = run_ueba_analysis(unavailable, fixture.cache, cycles=2, interval=0)
        assert [run["status"] for run in failed_cycles] == ["error", "error"]
        events, seeded_labels = synthetic_events(97, 30, 3, "__ueba")
        with closing(get_db_connection(settings.db_path)) as conn, conn:
            conn.executemany(
                "INSERT INTO users(id, role, department, base_score, mfa_secret, password_hash) VALUES (?, 'employee', 'IT', 80, '', '')",
                [(uid,) for uid in seeded_labels],
            )
            conn.executemany(
                "INSERT INTO audit_logs(user_id, action, detail, ip_address) VALUES (?, ?, 'isolated evaluation', 'test')",
                list(events[["user_id", "action"]].itertuples(index=False, name=None)),
            )
        for uid in seeded_labels:
            fixture.cache.set(f"s_behavior_{uid}", 80)
        observed = run_ueba_analysis(settings, fixture.cache, cycles=1, interval=0, enforce=False)
        assert observed[0]["flagged"] > 0
        assert all(fixture.cache.get(f"s_behavior_{uid}") == "80" for uid in seeded_labels)
        runs = run_ueba_analysis(settings, fixture.cache, cycles=3, interval=1, retrain_interval=1.5, enforce=True)
        changed = {uid for uid in seeded_labels if fixture.cache.get(f"s_behavior_{uid}") == "10"}
        assert changed and all(fixture.cache.get(f"jwt_revoke_{uid}") for uid in changed)
        assert runs[0]["downgraded"] == 0 and runs[1]["downgraded"] == len(changed)
        assert runs[2]["downgraded"] == 0
        assert all(seeded_labels[uid] for uid in changed), "Normal identity was automatically downgraded in the controlled run"
        assert runs[-1]["retrained"]
        saved = joblib.load(settings.model_path)
        assert list(saved.feature_names_in_) == ["total_requests", "avg_risk", "max_risk", "unique_actions"]
        with closing(get_db_connection(settings.db_path)) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM audit_logs WHERE action='AI 智能熔断' AND user_id LIKE '__ueba_%'"
            ).fetchone()[0]
        assert count == len(changed)
        result = {
            "historical_replay": historical_result,
            "synthetic_holdout": synthetic_result,
            "synthetic_confirmation_holdout": confirmation_result,
            "runtime": {
                "empty_recent_window": initial[0]["status"], "observe_only": observed[0],
                "unavailable_database_cycles": len(failed_cycles),
                "cycles": runs, "audit_count": count, "model_reload": True,
                "controlled_mixed_population": classification_summary(seeded_labels, changed),
            },
        }
        save_result("ueba", result)


def benchmark_endpoint(base, headers, path, concurrency, total):
    """Measure localhost HTTP roundtrips with per-worker persistent connections."""
    from concurrent.futures import ThreadPoolExecutor

    def worker(count):
        samples = []
        with requests.Session() as session:
            for _ in range(count):
                start = time.perf_counter()
                try:
                    response = session.get(base + path, headers=headers, timeout=8)
                    status = response.status_code
                except requests.RequestException:
                    status = 0
                samples.append((status, (time.perf_counter() - start) * 1000))
        return samples

    batches = [total // concurrency + (index < total % concurrency) for index in range(concurrency)]
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        samples = [sample for batch in pool.map(worker, batches) for sample in batch]
    elapsed = time.perf_counter() - start
    from collections import Counter
    statuses = Counter(status for status, _ in samples)
    latencies = [duration for status, duration in samples if status == 200]
    result = {
        "path": path, "concurrency": concurrency, "requests": len(samples),
        "statuses": dict(statuses), "duration_seconds": round(elapsed, 3),
        "requests_per_second": round(len(samples) / elapsed, 2),
        "mean_ms": round(statistics.mean(latencies), 3) if latencies else None,
        "p50_ms": percentile(latencies, 50), "p95_ms": percentile(latencies, 95),
        "p99_ms": percentile(latencies, 99),
    }
    print(result, flush=True)
    return result


def run_benchmark():
    with isolated_gateway() as (fixture, base):
        admin = GatewayIntegration("test_actual_gateway")
        headers = login(base, "__test_admin", fixture.password)
        results = []
        for path in ("/api/user_status", "/api/admin/dashboard_summary"):
            for concurrency in (1, 8, 32):
                admin.healthy("__test_admin")
                response = requests.get(base + path, headers=headers, timeout=5)
                response.raise_for_status()
                results.append(benchmark_endpoint(base, headers, path, concurrency, 400))
        save_result("benchmark", {"server": "Waitress, 100 threads, localhost", "results": results})
        assert all(item["statuses"] == {200: item["requests"]} for item in results), results


def run_frontend(frontend_dir):
    """Measure a fresh production build with real API calls in isolated Chromium contexts."""
    import shutil
    import socket
    from playwright.sync_api import sync_playwright, expect

    node = shutil.which("node")
    vite = frontend_dir / "node_modules" / "vite" / "bin" / "vite.js"
    chrome = Path(os.environ.get("TRUSTSCOPE_CHROME", r"C:\Program Files\Google\Chrome\Application\chrome.exe"))
    if not node or not vite.is_file() or not chrome.is_file():
        raise RuntimeError("Node, installed frontend dependencies and Chrome are required")
    with isolated_gateway() as (fixture, base):
        build_dir = fixture.settings.redis_dir / "frontend-dist"
        env = {**os.environ, "VITE_API_BASE": base, "PYTHONUTF8": "1"}
        build_start = time.perf_counter()
        build = subprocess.run(
            [node, str(vite), "build", "--outDir", str(build_dir)],
            cwd=frontend_dir, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if build.returncode:
            raise RuntimeError(build.stdout + build.stderr)
        build_seconds = round(time.perf_counter() - build_start, 3)
        import re
        html = (build_dir / "index.html").read_text(encoding="utf-8")
        entry_js = re.search(r'<script[^>]+src="(/assets/[^"]+\.js)"', html).group(1)
        entry_css = re.search(r'<link[^>]+href="(/assets/[^"]+\.css)"', html).group(1)
        entry_sizes = {
            "entry_js_bytes": (build_dir / entry_js.lstrip("/")).stat().st_size,
            "entry_css_bytes": (build_dir / entry_css.lstrip("/")).stat().st_size,
        }
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        preview_url = f"http://127.0.0.1:{port}"
        logs = (fixture.settings.redis_dir / "preview.log").open("wb")
        preview = subprocess.Popen(
            [node, str(vite), "preview", "--host", "127.0.0.1", "--port", str(port),
             "--strictPort", "--outDir", str(build_dir)],
            cwd=frontend_dir, env=env, stdout=logs, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            for _ in range(50):
                try:
                    if requests.get(preview_url + "/login", timeout=1).status_code == 200:
                        break
                except requests.RequestException:
                    time.sleep(0.2)
            else:
                raise RuntimeError("Production preview could not start")
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=str(chrome), headless=True)
                results = []
                for user, title in (("__test_admin", "安全概览"), ("__test_employee", "我的安全工作台")):
                    for index in range(3):
                        # Refresh the test fixture just before each cold browser context.
                        GatewayIntegration("test_actual_gateway").healthy(user)
                        context = browser.new_context(viewport={"width": 1440, "height": 1000})
                        page = context.new_page()
                        errors = []
                        failed = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.on("requestfailed", lambda req: failed.append(req.url) if "ERR_ABORTED" not in (req.failure or "") else None)
                        start = time.perf_counter()
                        page.goto(preview_url + "/login", wait_until="domcontentloaded")
                        expect(page.get_by_role("button", name="安全登录")).to_be_visible(timeout=15000)
                        login_ready = (time.perf_counter() - start) * 1000
                        expect(page.get_by_text("本地演示账号")).to_have_count(0)
                        page.get_by_placeholder("输入账号 ID").fill(user)
                        page.get_by_placeholder("输入访问密码").fill(fixture.password)
                        start = time.perf_counter()
                        page.get_by_role("button", name="安全登录").click()
                        expect(page.get_by_role("heading", name=title)).to_be_visible(timeout=15000)
                        expect(page.locator(".score-large")).not_to_have_text("—")
                        expect(page.locator("canvas")).to_have_count(1)
                        if user == "__test_admin":
                            expect(page.locator(".metric-card").first.locator("strong")).not_to_have_text("—")
                        data_ready = (time.perf_counter() - start) * 1000
                        timings = page.evaluate("""() => ({
                            firstContentfulPaintMs: performance.getEntriesByName('first-contentful-paint')[0]?.startTime ?? null,
                            jsCssTransferBytes: performance.getEntriesByType('resource')
                              .filter(entry => entry.name.startsWith(location.origin) && /[.](js|css)$/.test(entry.name))
                              .reduce((sum, entry) => sum + entry.transferSize, 0)
                        })""")
                        assert not errors and not failed, (errors, failed)
                        sample = {
                            "role": "admin" if user == "__test_admin" else "employee", "run": index + 1,
                            "login_ready_ms": round(login_ready, 2), "login_to_data_ready_ms": round(data_ready, 2),
                            **timings,
                        }
                        print(sample, flush=True)
                        results.append(sample)
                        context.close()
                        time.sleep(0.5)
                browser.close()
            save_result("frontend", {
                "build_seconds": build_seconds, **entry_sizes,
                "browser": "Chrome headless, fresh contexts, loopback, production preview",
                "samples": results,
            })
        finally:
            if preview.poll() is None:
                preview.terminate()
                preview.wait(timeout=5)
            logs.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["probe", "ueba", "benchmark", "frontend"])
    parser.add_argument("--frontend-dir", type=Path, default=Path(r"D:\My_project\intern\qinaduan\projects\zero-trust-admin"))
    parser.add_argument("--reports", type=int, default=40)
    args = parser.parse_args()
    if args.reports < 3:
        parser.error("at least three reports required")
    if args.mode == "probe":
        run_probe(args.reports)
    elif args.mode == "ueba":
        run_ueba()
    elif args.mode == "benchmark":
        run_benchmark()
    else:
        run_frontend(args.frontend_dir.resolve())


if __name__ == "__main__":
    main()
