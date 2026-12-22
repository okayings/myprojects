"""Production frontend quality checks with an isolated real gateway and data copies."""
import argparse
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Event, Thread

import requests
from playwright.sync_api import expect, sync_playwright

from backend.db import get_db_connection
from scripts.import_identities import generate_directory, import_identities
from tests.runtime_validation import isolated_gateway, login, percentile
from tests.test_gateway import GatewayIntegration

FRONTEND = Path(os.environ.get("TRUSTSCOPE_FRONTEND_DIR", r"D:\My_project\intern\qinaduan\projects\zero-trust-admin"))
CHROME = os.environ.get("TRUSTSCOPE_CHROME", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
OUTPUT = FRONTEND / "docs" / "quality"


def write_result(name, data):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved {name}.json", flush=True)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_http(url):
    for _ in range(100):
        try:
            if requests.get(url, timeout=1).status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"Service did not start: {url}")


@contextmanager
def production_preview(folder, base, demo=False):
    node = shutil.which("node")
    vite = FRONTEND / "node_modules" / "vite" / "bin" / "vite.js"
    dist = folder / "quality-dist"
    env = {**os.environ, "VITE_DEMO_API_BASE" if demo else "VITE_API_BASE": base}
    mode = ["--mode", "demo"] if demo else []
    build = subprocess.run(
        [node, str(vite), "build", "--outDir", str(dist), *mode], cwd=FRONTEND,
        env=env, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    if build.returncode:
        raise RuntimeError(build.stdout + build.stderr)
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    with (folder / "preview-quality.log").open("wb") as log:
        proc = subprocess.Popen(
            [node, str(vite), "preview", "--host", "127.0.0.1", "--port", str(port),
             "--strictPort", "--outDir", str(dist)], cwd=FRONTEND, env=env,
            stdout=log, stderr=subprocess.STDOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            wait_http(url + "/login")
            yield url
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)


@contextmanager
def keep_test_devices():
    helper = GatewayIntegration("test_actual_gateway")
    users = ("__test_admin", "__test_employee")
    for uid in users:
        helper.healthy(uid)
    stop = Event()

    def beat():
        while not stop.wait(3):
            for uid in users:
                helper.heartbeat(uid)

    thread = Thread(target=beat, daemon=True)
    thread.start()
    try:
        yield helper
    finally:
        stop.set()
        thread.join(timeout=5)


def browser_login(page, url, fixture, user="__test_admin"):
    page.goto(url + "/login")
    page.get_by_placeholder("输入账号 ID").fill(user)
    page.get_by_placeholder("输入访问密码").fill(fixture.password)
    page.get_by_role("button", name="安全登录").click()
    expected = "/admin" if user == "__test_admin" else "/portal"
    expect(page).to_have_url(url + expected, timeout=20000)


def summary(values):
    return {"samples": len(values), "median_ms": round(statistics.median(values), 2),
            "p95_ms": percentile(values, 95), "max_ms": round(max(values), 2)}


def run_scale(fixture, base, url, helper):
    output = []
    token = login(base, "__test_admin", fixture.password)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROME, headless=True)
        for count in (1000, 10000):
            if count == 10000:
                import_identities(fixture.settings.db_path, list(generate_directory(count, 20261221)))
            helper.healthy("__test_admin")
            with closing(get_db_connection(fixture.settings.db_path)) as conn:
                total = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                actual = conn.execute("SELECT COUNT(*) FROM users WHERE id LIKE 'SYN-%'").fetchone()[0]
            assert actual == count
            # Measure the same database query and response size at both scales.
            api = {}
            with requests.Session() as session:
                for size in (20, 100):
                    times = []
                    payload_size = None
                    for index in range(50):
                        start = time.perf_counter()
                        response = session.get(base + "/api/admin/users", headers=token,
                                               params={"page": 1 + index % 10, "page_size": size}, timeout=5)
                        response.raise_for_status()
                        times.append((time.perf_counter() - start) * 1000)
                        payload_size = len(response.content)
                        assert response.json()["directory_total"] == total
                    api[str(size)] = {**summary(times), "response_bytes": payload_size}
            # Browser actions run in a fresh Chromium context with the actual production build.
            context = browser.new_context(viewport={"width":1440,"height":1000})
            page = context.new_page()
            errors, failed = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("requestfailed", lambda request: failed.append(request.url) if "ERR_ABORTED" not in (request.failure or "") else None)
            browser_login(page, url, fixture)
            page.get_by_role("link", name="身份管理").click()
            rows = page.locator(".el-table").first.locator(".el-table__body-wrapper .el-table__row")
            expect(rows).to_have_count(20)
            expect(page.get_by_text(f"共 {total} 个身份 · 匹配 {total} 条记录")).to_be_visible()
            next_button = page.locator(".directory-pagination .btn-next")
            prev_button = page.locator(".directory-pagination .btn-prev")
            times = []
            for index in range(12):
                start = time.perf_counter()
                (next_button if index % 2 == 0 else prev_button).click()
                expected_range = "21–40" if index % 2 == 0 else "1–20"
                expect(page.get_by_text(f"显示 {expected_range} / {total}")).to_be_visible()
                expect(rows.first.locator(".identity-name b")).to_have_text("SYN-000021" if index % 2 == 0 else "SYN-000001")
                times.append((time.perf_counter() - start) * 1000)
            search_times = []
            search = page.get_by_placeholder("搜索账号、角色、部门")
            for index in range(8):
                start = time.perf_counter()
                search.fill("SYN-000999")
                expect(rows).to_have_count(1)
                expect(rows.first).to_contain_text("SYN-000999")
                search_times.append((time.perf_counter() - start) * 1000)
                search.fill("")
                expect(rows).to_have_count(20)
            # The rendered table stays bounded by the requested page size.
            cdp = context.new_cdp_session(page)
            cdp.send("HeapProfiler.collectGarbage")
            dom = cdp.send("Memory.getDOMCounters")
            assert not errors and not failed,(errors,failed)
            output.append({
                "synthetic_count":count,"actual_directory_total":total,
                "api":api,"page_ready":summary(times),"search_ready_including_debounce":summary(search_times),
                "rendered_identity_rows":rows.count(),"dom_nodes":dom["nodes"],"page_errors":errors,"unexpected_failures":failed,
            })
            print(output[-1],flush=True)
            context.close()
        browser.close()
    write_result("scale",output)


def install_lifecycle_tracker(page):
    page.add_init_script("""(() => {
      const originalAdd = document.addEventListener;
      const originalRemove = document.removeEventListener;
      const tracked = new Set();
      document.addEventListener = function(type, listener, ...args) {
        if (type === 'visibilitychange') tracked.add(listener);
        return originalAdd.call(this, type, listener, ...args);
      };
      document.removeEventListener = function(type, listener, ...args) {
        if (type === 'visibilitychange') tracked.delete(listener);
        return originalRemove.call(this, type, listener, ...args);
      };
      window.__visibilityListeners = () => tracked.size;
    })()""")


def run_memory(fixture, url, helper, rounds=30):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=CHROME, headless=True)
        context = browser.new_context(viewport={"width":1440,"height":1000})
        page = context.new_page()
        install_lifecycle_tracker(page)
        errors = []
        status_requests = []
        page.on("pageerror",lambda error:errors.append(str(error)))
        page.on("request",lambda req:status_requests.append(time.monotonic()) if req.method=="GET" and "/api/user_status" in req.url else None)
        browser_login(page,url,fixture)
        expect(page.locator(".score-large")).not_to_have_text("—")
        cdp = context.new_cdp_session(page)
        cdp.send("Performance.enable")

        def round_trip():
            page.get_by_role("link",name="身份管理").click()
            expect(page.locator(".el-table").first.locator(".el-table__body-wrapper .el-table__row")).to_have_count(20)
            expect(page.locator("canvas")).to_have_count(0)
            page.get_by_role("link",name="信任策略").click()
            expect(page.get_by_role("button",name="保存 AHP 权重")).to_be_enabled()
            expect(page.locator("canvas")).to_have_count(0)
            page.get_by_role("link",name="用户门户").click()
            expect(page.get_by_role("heading",name="我的安全工作台")).to_be_visible()
            expect(page.locator(".score-large")).not_to_have_text("—")
            expect(page.locator("canvas")).to_have_count(1)
            page.locator('a[href="/admin"]').click()
            expect(page.get_by_role("heading",name="安全概览")).to_be_visible()
            expect(page.locator(".score-large")).not_to_have_text("—")
            expect(page.locator("canvas")).to_have_count(1)

        def sample(cycle):
            page.wait_for_timeout(250)
            cdp.send("HeapProfiler.collectGarbage")
            page.wait_for_timeout(100)
            metrics = {metric["name"]:metric["value"] for metric in cdp.send("Performance.getMetrics")["metrics"]}
            counters = cdp.send("Memory.getDOMCounters")
            record = {
                "cycle":cycle,"heap_used_mib":round(metrics["JSHeapUsedSize"]/(1024*1024),3),
                "dom_nodes":counters["nodes"],"js_event_listeners":counters["jsEventListeners"],
                "documents":counters["documents"],
                "visibility_listeners":page.evaluate("window.__visibilityListeners()"),
                "canvas":page.locator("canvas").count(),
            }
            print(record,flush=True)
            return record

        for _ in range(4):
            round_trip()
        measurements = [sample(0)]
        for i in range(1,rounds+1):
            if i % 4 == 0:
                helper.healthy("__test_admin")
            round_trip()
            if i % 5 == 0 or i == rounds:
                measurements.append(sample(i))
        assert all(item["visibility_listeners"]==measurements[0]["visibility_listeners"] for item in measurements),measurements
        before_logout = len(status_requests)
        page.get_by_role("button",name="退出登录").click()
        expect(page).to_have_url(url+"/login")
        expect(page.locator("canvas")).to_have_count(0)
        page.wait_for_timeout(300)
        after_logout = len(status_requests)
        page.wait_for_timeout(6000)
        assert len(status_requests)==after_logout, "Polling continued after logout"
        assert page.evaluate("window.__visibilityListeners()")==0
        assert not errors,errors
        write_result("memory",{
            "warmup_rounds":4,"measured_rounds":rounds,"route_transitions":rounds*4,
            "same_route_after_gc":measurements,"heap_delta_mib":round(measurements[-1]["heap_used_mib"]-measurements[0]["heap_used_mib"],3),
            "status_requests_before_logout":before_logout,
            "status_requests_in_6_seconds_after_logout":len(status_requests)-after_logout,
            "visibility_listeners_after_logout":0,"page_errors":errors,
        })
        context.close()
        browser.close()


def run_lighthouse(fixture, base, url, helper):
    lighthouse = FRONTEND / "node_modules" / "lighthouse" / "cli" / "index.js"
    node = shutil.which("node")
    port = free_port()
    path = OUTPUT / "lighthouse"
    path.mkdir(parents=True,exist_ok=True)
    profile = fixture.settings.redis_dir / "lh-profile"
    chrome_log = (fixture.settings.redis_dir / "chrome-lighthouse.log").open("wb")
    process = subprocess.Popen([
        CHROME, "--headless=new", "--no-first-run", "--no-default-browser-check",
        f"--remote-debugging-port={port}",f"--user-data-dir={profile}","about:blank"
    ],stdout=chrome_log,stderr=subprocess.STDOUT,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    try:
        wait_http(f"http://127.0.0.1:{port}/json/version")
        with sync_playwright() as playwright:
            browser=playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            context=browser.contexts[0]
            results=[]
            audits=[
                ("desktop","login","/login",None),
                ("desktop","overview","/admin","__test_admin"),
                ("desktop","directory","/admin/identities","__test_admin"),
                ("desktop","portal","/portal","__test_employee"),
                ("mobile","login","/login",None),
                ("mobile","directory","/admin/identities","__test_admin"),
                ("mobile","portal","/portal","__test_employee"),
            ]
            for device,name,route,user in audits:
                if user:
                    helper.healthy(user)
                    response=requests.post(base+"/api/login",json={"id":user,"password":fixture.password},timeout=5)
                    response.raise_for_status()
                    session=response.json()
                else:
                    session=None
                setup=context.new_page()
                setup.goto(url+"/login")
                setup.evaluate("""session => {
                    for(const key of ['jwt_token','current_user','user_role']) localStorage.removeItem(key);
                    if(session){
                      localStorage.setItem('jwt_token',session.token);
                      localStorage.setItem('current_user',session.user_id);
                      localStorage.setItem('user_role',session.role);
                    }
                }""",session)
                cdp=context.new_cdp_session(setup)
                cdp.send("Network.clearBrowserCache")
                setup.close()
                prefix=path/f"{device}-{name}"
                command=[
                    node,str(lighthouse),url+route,f"--port={port}",
                    "--disable-storage-reset","--only-categories=performance,accessibility,best-practices",
                    "--output=json","--output=html",f"--output-path={prefix}","--quiet","--no-enable-error-reporting"
                ]
                if device=="desktop":
                    command.append("--preset=desktop")
                audit=subprocess.run(command,cwd=FRONTEND,capture_output=True,text=True,encoding="utf-8",timeout=150)
                if audit.returncode:
                    raise RuntimeError(audit.stdout+audit.stderr)
                report_path=prefix.with_suffix(".report.json")
                report=json.loads(report_path.read_text(encoding="utf-8"))
                assert not report.get("runtimeError"),report.get("runtimeError")
                displayed=report.get("finalDisplayedUrl",report.get("finalUrl",""))
                assert displayed.rstrip("/")== (url+route).rstrip("/"),(name,displayed)
                categories=report["categories"]
                raw=report["audits"]
                failures=[]
                for ref in categories["accessibility"]["auditRefs"]:
                    item=raw[ref["id"]]
                    if item.get("score") is not None and item["score"]<1:
                        failures.append({"id":ref["id"],"title":item["title"],"score":item["score"]})
                results.append({
                    "device":device,"page":name,"route":route,
                    "performance":round(categories["performance"]["score"]*100),
                    "accessibility":round(categories["accessibility"]["score"]*100),
                    "best_practices":round(categories["best-practices"]["score"]*100),
                    "lcp_ms":round(raw["largest-contentful-paint"]["numericValue"],2),
                    "fcp_ms":round(raw["first-contentful-paint"]["numericValue"],2),
                    "cls":round(raw["cumulative-layout-shift"]["numericValue"],4),
                    "tbt_ms":round(raw["total-blocking-time"]["numericValue"],2),
                    "failed_accessibility_audits":failures,
                    "report":str(report_path.relative_to(OUTPUT)).replace("\\","/"),
                })
                print(results[-1],flush=True)
                write_result("lighthouse-summary",results)
            browser.close()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        chrome_log.close()


def run_e2e():
    results = []
    OUTPUT.mkdir(parents=True, exist_ok=True)
    scripts = ["browser_regression.py", "mobile_regression.py", "polling_regression.py"]
    with tempfile.TemporaryDirectory(prefix="trustscope-e2e-") as temporary:
        folder = Path(temporary)
        port = free_port()
        with (folder / "demo.log").open("wb") as log:
            demo = subprocess.Popen(
                [shutil.which("node"), "demo/server.mjs"], cwd=FRONTEND,
                env={**os.environ, "DEMO_PORT": str(port)}, stdout=log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                base = f"http://127.0.0.1:{port}"
                for _ in range(50):
                    try:
                        requests.get(base, timeout=0.5)
                        break
                    except requests.RequestException:
                        time.sleep(0.2)
                else:
                    raise RuntimeError("Demo API did not start")
                with production_preview(folder, base, demo=True) as url:
                    env = {**os.environ, "TRUSTSCOPE_URL": url,
                           "TRUSTSCOPE_CAPTURE_DIR": str(OUTPUT / "e2e-screenshots"),
                           "PYTHONUTF8": "1"}
                    env.pop("TRUSTSCOPE_BASELINE_URL", None)
                    for script in scripts:
                        start = time.monotonic()
                        result = subprocess.run([sys.executable, str(FRONTEND / "scripts" / script)],
                                                cwd=FRONTEND, env=env, capture_output=True,
                                                text=True, encoding="utf-8", timeout=240)
                        log_name = Path(script).stem + ".log"
                        (OUTPUT / log_name).write_text(result.stdout + result.stderr, encoding="utf-8")
                        entry = {"script": script, "passed": result.returncode == 0,
                                 "duration_seconds": round(time.monotonic() - start, 2), "log": log_name}
                        results.append(entry)
                        print(entry, flush=True)
                        write_result("e2e", results)
            finally:
                if demo.poll() is None:
                    demo.terminate()
                    demo.wait(timeout=5)
    assert all(entry["passed"] for entry in results), results


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=["scale","memory","lighthouse","e2e"])
    parser.add_argument("--rounds",type=int,default=30)
    args=parser.parse_args()
    if args.mode == "e2e":
        run_e2e()
        return
    with isolated_gateway() as (fixture,base), production_preview(fixture.settings.redis_dir,base) as url, keep_test_devices() as helper:
        if args.mode=="scale":
            run_scale(fixture,base,url,helper)
        elif args.mode=="memory":
            run_memory(fixture,url,helper,args.rounds)
        else:
            run_lighthouse(fixture,base,url,helper)


if __name__=="__main__":
    main()

