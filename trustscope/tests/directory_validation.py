"""Browser integration regression for a large real SQLite identity directory."""
import os
import shutil
import socket
import subprocess
import time
from contextlib import closing
from pathlib import Path
from threading import Event, Thread

import requests
from playwright.sync_api import expect, sync_playwright

from backend.db import get_db_connection
from tests.runtime_validation import RESULT_DIR, isolated_gateway, save_result
from tests.test_gateway import GatewayIntegration

FRONTEND = Path(os.environ.get(
    "TRUSTSCOPE_FRONTEND_DIR", r"D:\My_project\intern\qinaduan\projects\zero-trust-admin"
))
CHROME = os.environ.get(
    "TRUSTSCOPE_CHROME", r"C:\Program Files\Google\Chrome\Application\chrome.exe"
)


def check_browser(fixture, url):
    with closing(get_db_connection(fixture.settings.db_path)) as conn:
        expected = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        synthetic = conn.execute("SELECT COUNT(*) FROM users WHERE id LIKE 'SYN-%'").fetchone()[0]
        contractors = conn.execute(
            "SELECT COUNT(*) FROM users WHERE role='contractor' AND department='Engineering'"
        ).fetchone()[0]
    assert synthetic >= 1000, "Generate and import the directory first"
    test = GatewayIntegration("test_actual_gateway")
    test.healthy("__test_admin")
    stop = Event()

    def maintain_test_heartbeat():
        while not stop.wait(4):
            test.heartbeat("__test_admin")

    heartbeat = Thread(target=maintain_test_heartbeat, daemon=True)
    heartbeat.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=CHROME, headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 1000})
            page = context.new_page()
            errors, failed, directory_requests = [], [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("requestfailed", lambda request: failed.append(request.url) if "ERR_ABORTED" not in (request.failure or "") else None)
            page.on("response", lambda response: directory_requests.append(response.url)
                    if "/api/admin/users?" in response.url and response.status == 200 else None)
            page.goto(url + "/login")
            page.get_by_placeholder("输入账号 ID").fill("__test_admin")
            page.get_by_placeholder("输入访问密码").fill(fixture.password)
            page.get_by_role("button", name="安全登录").click()
            expect(page.get_by_role("heading", name="安全概览")).to_be_visible(timeout=20000)
            expect(page.locator(".metric-card").first.locator("strong")).to_have_text(str(expected))
            expect(page.get_by_role("heading", name="身份目录分布")).to_be_visible()
            expect(page.get_by_text("Engineering", exact=True)).to_be_visible()
            RESULT_DIR.mkdir(parents=True, exist_ok=True)
            expect(page.locator(".el-message")).to_have_count(0, timeout=7000)
            page.screenshot(path=str(RESULT_DIR / "directory-overview.png"), full_page=True)

            page.get_by_role("link", name="身份管理").click()
            directory = page.locator(".el-table").first
            rows = directory.locator(".el-table__body-wrapper .el-table__row")
            expect(rows).to_have_count(20)
            expect(page.get_by_text(f"共 {expected} 个身份 · 匹配 {expected} 条记录")).to_be_visible()
            first_id = rows.first.locator(".identity-name b").inner_text()
            page.locator(".directory-pagination .btn-next").click()
            expect(page.get_by_text(f"显示 21–40 / {expected}")).to_be_visible()
            expect(rows.first.locator(".identity-name b")).not_to_have_text(first_id)
            expect(rows).to_have_count(20)
            search = page.get_by_placeholder("搜索账号、角色、部门")
            search.fill("SYN-000999")
            expect(rows).to_have_count(1)
            expect(rows.first).to_contain_text("SYN-000999")
            search.fill("")
            expect(rows).to_have_count(20)
            page.locator(".toolbar .el-select").first.click()
            page.get_by_role("option", name="承包商", exact=True).click()
            page.locator(".toolbar .el-select").nth(1).click()
            page.get_by_role("option", name="Engineering", exact=True).click()
            expect(page.get_by_text(f"共 {expected} 个身份 · 匹配 {contractors} 条记录")).to_be_visible()
            expect(rows).to_have_count(min(20, contractors))
            assert all("contractor" in row and "Engineering" in row for row in rows.all_text_contents())

            page.goto(url + "/admin/identities")
            expect(rows).to_have_count(20)
            page.locator(".directory-pagination .page-size-select").click()
            page.get_by_role("option", name="50 条/页", exact=True).click()
            expect(rows).to_have_count(50)
            page.locator(".directory-pagination .page-size-select").click()
            page.get_by_role("option", name="20 条/页", exact=True).click()
            expect(rows).to_have_count(20)
            page.screenshot(path=str(RESULT_DIR / "identity-directory.png"), full_page=True)
            page.get_by_role("button", name="新增身份").click()
            dialog = page.get_by_role("dialog")
            dialog.get_by_role("textbox").first.fill("__directory_browser_test")
            dialog.get_by_role("button", name="保存身份").click()
            expect(rows).to_have_count(1)
            expect(rows.first).to_contain_text("__directory_browser_test")
            rows.first.get_by_role("button", name="编辑").click()
            dialog.get_by_role("spinbutton").fill("84")
            dialog.get_by_role("button", name="保存身份").click()
            expect(rows.first).to_contain_text("84")
            rows.first.get_by_role("button", name="删除").click()
            page.get_by_role("button", name="确定").click()
            expect(rows).to_have_count(0)

            search.fill("")
            expect(rows).to_have_count(20)
            page.set_viewport_size({"width": 390, "height": 844})
            expect(page.get_by_text(f"显示 1–20 / {expected}")).to_be_visible()
            size = page.evaluate("() => [document.documentElement.clientWidth, document.documentElement.scrollWidth]")
            assert size[1] <= size[0] + 1, size
            page.locator(".directory-pagination .btn-next").click()
            expect(page.get_by_text(f"显示 21–40 / {expected}")).to_be_visible()
            assert not errors and not failed, (errors, failed)
            context.close()
            browser.close()
            save_result("identity-directory", {
                "fixture_total": expected, "synthetic_records": synthetic,
                "first_page_size": 20, "alternate_page_size": 50,
                "filtered_contractors_in_engineering": contractors,
                "actual_paged_http_responses": len(directory_requests),
                "mobile_document_width": size[1],
                "page_errors": errors, "unexpected_request_failures": failed,
                "large_directory_crud": "passed",
            })
    finally:
        stop.set()
        heartbeat.join(timeout=5)


def main():
    node = shutil.which("node")
    vite = FRONTEND / "node_modules" / "vite" / "bin" / "vite.js"
    if not node or not vite.is_file():
        raise RuntimeError("Frontend dependencies and Node are required")
    with isolated_gateway() as (fixture, base):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        env = {**os.environ, "VITE_API_BASE": base}
        log_path = fixture.settings.redis_dir / "directory-vite.log"
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                [node, str(vite), "--host", "127.0.0.1", "--port", str(port), "--strictPort"],
                cwd=FRONTEND, env=env, stdout=log, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                for _ in range(100):
                    try:
                        if requests.get(url + "/login", timeout=1).status_code == 200:
                            break
                    except requests.RequestException:
                        time.sleep(0.2)
                else:
                    raise RuntimeError("Vite did not start")
                check_browser(fixture, url)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)
    print("Large real-directory browser regression passed.", flush=True)


if __name__ == "__main__":
    main()
