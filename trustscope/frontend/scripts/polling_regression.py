"""Exercise actual polling through the browser with a deliberately slow API."""
import asyncio
import os
from playwright.async_api import async_playwright, expect

URL = os.getenv("TRUSTSCOPE_URL", "http://127.0.0.1:17820")
CHROME = os.getenv("TRUSTSCOPE_CHROME", r"C:\Program Files\Google\Chrome\Application\chrome.exe")

async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(executable_path=CHROME, headless=True)
        page = await browser.new_page()
        states = {"started": 0, "active": 0, "peak": 0, "delay": 2.6, "fail": False}
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        async def route_status(route):
            states["started"] += 1
            states["active"] += 1
            states["peak"] = max(states["peak"], states["active"])
            try:
                if states["fail"]:
                    await route.abort("failed")
                else:
                    await asyncio.sleep(states["delay"])
                    await route.continue_()
            finally:
                states["active"] -= 1

        await page.route("**/api/user_status", route_status)
        await page.goto(URL + "/login")
        await page.get_by_placeholder("输入账号 ID").fill("employee")
        await page.get_by_placeholder("输入访问密码").fill("demo123")
        await page.get_by_role("button", name="安全登录").click()
        await expect(page).to_have_url(URL + "/portal")
        await expect(page.locator(".score-large")).not_to_have_text("—", timeout=15000)
        await page.wait_for_timeout(6500)
        assert states["started"] >= 2 and states["peak"] == 1, states
        print("Slow status polling: peak concurrent requests =", states["peak"], flush=True)
        # Simulate the same browser visibility event used when switching tabs.
        states["delay"] = 0
        await page.wait_for_timeout(3000)
        await page.evaluate("""() => {
          Object.defineProperty(document, 'hidden', { configurable: true, get: () => window.__testHidden });
          window.__testHidden = true;
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        before = states["started"]
        await page.wait_for_timeout(3200)
        assert states["started"] == before, states
        await page.evaluate("""() => {
          window.__testHidden = false;
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        await page.wait_for_timeout(700)
        assert states["started"] > before, states
        print("Visibility pause and resume passed", flush=True)

        states["fail"] = True
        await expect(page.get_by_text("网络连接失败，请检查 API 服务", exact=True)).to_be_visible(timeout=6500)
        states["fail"] = False
        await page.get_by_role("button", name="重试").click()
        await expect(page.get_by_text("网络连接失败，请检查 API 服务", exact=True)).to_have_count(0)
        print("Network failure and manual retry passed", flush=True)
        await page.get_by_role("button", name="退出").click()
        await expect(page).to_have_url(URL + "/login")
        before = states["started"]
        await page.wait_for_timeout(3200)
        assert states["started"] == before
        assert not errors, errors
        print("Unmount stops polling; page errors:", errors, flush=True)
        await browser.close()

asyncio.run(main())
