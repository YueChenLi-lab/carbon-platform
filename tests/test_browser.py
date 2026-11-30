"""Optional rendered UI checks. Requires Playwright and reachable static CDN assets."""
import os

import pytest

from tests.conftest import AUTH

pytestmark = pytest.mark.skipif(os.getenv("RUN_BROWSER_E2E") != "1", reason="optional browser run")


def test_rendered_agent_tabs(running):
    from playwright.sync_api import expect, sync_playwright
    origin = running[0]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.getenv("BROWSER_CHANNEL", "msedge") or None)
        page = browser.new_page(ignore_https_errors=os.getenv("BROWSER_ALLOW_LOCAL_TLS_INTERCEPT") == "1")
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route(origin + "/api/agent/**",
                   lambda route: route.continue_(headers={**route.request.headers, "authorization": AUTH["Authorization"]}))
        page.goto(origin + "/#/agent", wait_until="domcontentloaded", timeout=35_000)
        expect(page.get_by_role("heading", name="Agent 助手")).to_be_visible(timeout=25_000)
        page.get_by_role("button", name="综合报告", exact=True).click()
        page.locator("textarea").fill("100吨混凝土如何资源化和碳减排？")
        page.get_by_role("button", name="生成综合报告").click()
        expect(page.get_by_role("button", name="取消")).to_be_visible()
        page.get_by_role("button", name="取消").click()
        expect(page.get_by_text("已取消", exact=True)).to_be_visible()
        page.get_by_role("button", name="生成综合报告").click()
        expect(page.get_by_role("button", name="下载报告")).to_be_visible()
        expect(page.get_by_text("引用片段与来源")).to_be_visible()
        page.get_by_role("button", name="聊天", exact=True).click()
        page.get_by_placeholder("例如：1200吨混凝土如何资源化利用？").fill("混凝土破碎筛分怎么做？")
        page.get_by_role("button", name="发送", exact=True).click()
        expect(page.get_by_text("已完成", exact=True)).to_be_visible()
        page.get_by_role("button", name="历史记录", exact=True).click()
        expect(page.get_by_text("报告请求:", exact=False).first).to_be_visible()
        assert not errors, errors
        browser.close()
