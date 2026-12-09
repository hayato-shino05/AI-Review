"""Verify wiki repo-picker UI + scan view against local dashboard."""
import asyncio, json
from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:3100/dashboard/"


async def main():
    out = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": 1280, "height": 1400})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))

        await page.goto(BASE + "#/wiki")
        await page.wait_for_selector(".wk-card", timeout=10000)
        await page.wait_for_timeout(300)
        out["wk_cards"] = await page.locator(".wk-card").count()
        out["wk_names"] = await page.locator(".wk-card-name").all_inner_texts()
        out["wk_search"] = await page.locator("#wk-q").count()
        # search filters
        first = out["wk_names"][0] if out["wk_names"] else ""
        if first:
            await page.fill("#wk-q", first[:4])
            await page.wait_for_timeout(200)
            out["wk_filtered"] = await page.locator(".wk-card").count()
        # generate local -> detail renders
        await page.fill("#wk-q", "")
        await page.wait_for_timeout(200)
        await page.locator(".wk-gen").first.click()
        await page.wait_for_selector("#wk-detail .panel", timeout=10000)
        out["wk_detail_panels"] = await page.locator("#wk-detail .panel").count()
        out["wk_detail_badges"] = await page.locator("#wk-detail .st").all_inner_texts()
        await page.screenshot(path="tmp/shots/wiki2.png", full_page=True)

        await page.goto(BASE + "#/scan")
        await page.wait_for_selector("#sc-body .sc-row", timeout=15000)
        await page.wait_for_timeout(300)
        out["sc_rows"] = await page.locator("#sc-body .sc-row").count()
        out["page_errors"] = errs
        await browser.close()
    print(json.dumps(out, indent=2, ensure_ascii=False))


asyncio.run(main())
