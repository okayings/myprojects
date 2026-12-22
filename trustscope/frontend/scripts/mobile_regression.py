"""Verify the development server, mobile navigation and horizontally scrollable forms."""
import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
CAPTURES = Path(os.getenv("TRUSTSCOPE_CAPTURE_DIR", str(ROOT / "docs" / "screenshots")))
CAPTURES.mkdir(parents=True, exist_ok=True)
URL = os.getenv("TRUSTSCOPE_URL", "http://127.0.0.1:17820")
CHROME = os.getenv("TRUSTSCOPE_CHROME", r"C:\Program Files\Google\Chrome\Application\chrome.exe")


def check_layout(page, label):
    width, document = page.evaluate(
        "() => [document.documentElement.clientWidth, document.documentElement.scrollWidth]"
    )
    assert document <= width + 1, f"{label}: {document}px wider than {width}px viewport"
    print(f"{label}: {document}px / {width}px", flush=True)


def capture(page, name):
    page.evaluate("window.scrollTo(0, 0)")
    expect(page.locator(".el-message")).to_have_count(0, timeout=7000)
    page.screenshot(path=str(CAPTURES / (name + ".png")), full_page=True, animations="disabled")


def login(page, user, destination):
    page.goto(URL + "/login")
    page.get_by_placeholder("输入账号 ID").fill(user)
    page.get_by_placeholder("输入访问密码").fill("demo123")
    page.get_by_role("button", name="安全登录").click()
    expect(page).to_have_url(URL + destination, timeout=20000)


def navigate(page, title):
    page.get_by_role("button", name="切换导航").click()
    page.get_by_role("link", name=title).click()
    expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()


def scroll_table(table):
    wrapper = table.locator(".el-scrollbar__wrap").first
    client, scroll = wrapper.evaluate("(element) => [element.clientWidth, element.scrollWidth]")
    assert scroll > client, f"No local table scroll: {scroll}px / {client}px"
    wrapper.evaluate("(element) => { element.scrollLeft = element.scrollWidth }")
    expect(wrapper).to_be_visible()
    assert wrapper.evaluate("(element) => element.scrollLeft") > 0
    print(f"Local table scroll: {scroll}px / {client}px", flush=True)
    return wrapper


def admin_flow(page):
    login(page, "admin", "/admin")
    expect(page.get_by_role("heading", name="安全概览")).to_be_visible()
    expect(page.locator(".score-large")).not_to_have_text("—")
    expect(page.locator("canvas")).to_have_count(1)
    check_layout(page, "mobile overview")

    navigate(page, "身份管理")
    page.get_by_placeholder("搜索账号、角色、部门").fill("lin.chen")
    row = page.get_by_role("row").filter(has_text="lin.chen")
    expect(row).to_be_visible()
    check_layout(page, "mobile identities")
    capture(page, "mobile-identities")

    wrapper = scroll_table(page.locator(".el-table").first)
    row.get_by_role("button", name="编辑").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    original_score = dialog.get_by_role("spinbutton").input_value()
    check_layout(page, "mobile identity editor")
    dialog.get_by_role("spinbutton").fill("84")
    dialog.get_by_role("button", name="保存身份").click()
    expect(row).to_contain_text("84")
    row.get_by_role("button", name="编辑").click()
    dialog.get_by_role("spinbutton").fill(original_score)
    dialog.get_by_role("button", name="保存身份").click()
    expect(row).to_contain_text(original_score)
    wrapper.evaluate("(element) => { element.scrollLeft = 0 }")

    navigate(page, "信任策略")
    expect(page.get_by_role("button", name="保存 AHP 权重")).to_be_enabled()
    check_layout(page, "mobile policies")
    capture(page, "mobile-policies")
    weight = page.get_by_role("spinbutton").first
    original_weight = weight.input_value()
    weight.fill("3.60")
    page.get_by_role("button", name="保存 AHP 权重").click()
    expect(page.get_by_text("AHP 权重已保存（演示）").last).to_be_visible()
    page.get_by_role("button", name="重新加载").click()
    expect(weight).to_have_value("3.60")
    weight.fill(original_weight)
    page.get_by_role("button", name="保存 AHP 权重").click()
    expect(page.get_by_text("AHP 权重已保存（演示）").last).to_be_visible()
    page.get_by_role("button", name="重新加载").click()
    expect(weight).to_have_value(original_weight)

    page.get_by_role("button", name="新增规则").click()
    rule = page.get_by_role("row").last
    rule.get_by_placeholder("role").fill("department")
    rule.get_by_placeholder("employee").fill("mobile-qa")
    rule.get_by_role("spinbutton").fill("81")
    page.get_by_role("button", name="保存全局规则").click()
    expect(page.get_by_text("ABAC 规则已保存（演示）").last).to_be_visible()
    page.get_by_role("button", name="重新加载").click()
    expect(page.get_by_placeholder("employee").last).to_have_value("mobile-qa")
    scroll_table(page.locator(".el-table").first)
    page.get_by_role("row").last.get_by_role("button", name="删除规则").click()
    page.get_by_role("button", name="保存全局规则").click()
    expect(page.get_by_text("ABAC 规则已保存（演示）").last).to_be_visible()
    page.get_by_role("button", name="重新加载").click()
    expect(page.get_by_placeholder("employee").last).not_to_have_value("mobile-qa")
    check_layout(page, "mobile policy edit")


def employee_flow(page):
    login(page, "employee", "/portal")
    expect(page.get_by_role("heading", name="我的安全工作台")).to_be_visible()
    expect(page.locator(".score-large")).not_to_have_text("—")
    expect(page.locator("canvas")).to_have_count(1)
    check_layout(page, "mobile portal")
    page.get_by_role("button", name="普通业务系统").click()
    expect(page.get_by_text("访问放行：演示业务资源内容")).to_be_visible()
    page.get_by_role("button", name="退出").click()
    expect(page).to_have_url(URL + "/login")
    check_layout(page, "mobile login")


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(executable_path=CHROME, headless=True)
    errors = []
    failed = []
    warnings = []
    try:
        for name, flow in (("admin", admin_flow), ("employee", employee_flow)):
            context = browser.new_context(
                viewport={"width": 390, "height": 844}, device_scale_factor=1, has_touch=True
            )
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(f"{name}: {error}"))
            page.on(
                "requestfailed",
                lambda request: failed.append(f"{name}: {request.url}: {request.failure}")
                if "ERR_ABORTED" not in (request.failure or "")
                else None,
            )
            page.on(
                "console",
                lambda message: warnings.append(f"{name}: {message.type}: {message.text}")
                if message.type in ("warning", "error")
                else None,
            )
            flow(page)
            context.close()
    finally:
        browser.close()
        print("Page errors:", errors, flush=True)
        print("Console warnings/errors:", warnings, flush=True)
        print("Unexpected request failures:", failed, flush=True)
    assert not errors and not failed and not warnings, (errors, failed, warnings)
    print("Development server and mobile interactions passed.", flush=True)
