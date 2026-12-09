"""Verify Phase-3 settings redesign: cards, toggles, selects, dirty-save, VI.

Expects the real dashboard server on http://127.0.0.1:3100 (tmp/dash_server.py).
GETs hit the real API; POST /api/dashboard/settings is intercepted so no
override file is written.
"""
import asyncio, json
from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:3100/dashboard/"


async def main():
    out = {}
    posts = []
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": 1280, "height": 1200})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))

        async def handler(route):
            req = route.request
            if req.method == "POST" and req.url.rstrip("/").endswith("/api/dashboard/settings"):
                posts.append(json.loads(req.post_data or "{}"))
                await route.fulfill(json={"applied": {k: True for k in json.loads(req.post_data or "{}")}})
                return
            await route.continue_()

        await page.route("**/api/dashboard/settings", handler)

        await page.goto(BASE + "#/settings")
        await page.wait_for_selector(".set-nav-link", timeout=10000)
        await page.wait_for_timeout(300)

        out["cards"] = await page.locator(".set-card").count()
        out["card_ids"] = await page.locator(".set-card").evaluate_all(
            "els => els.map(e => e.id)")
        out["toggles"] = await page.locator(".set-sw input[type=checkbox]").count()
        out["selects"] = await page.locator(".set-ctl select").count()
        out["select_keys"] = await page.locator(".set-ctl select").evaluate_all(
            "els => els.map(e => e.dataset.key)")
        out["number_inputs"] = await page.locator('.set-ctl input[type=number]').count()
        out["text_inputs"] = await page.locator('.set-ctl input[type=text]').count()
        out["rows"] = await page.locator(".set-row[data-key]").count()
        out["nav_links"] = await page.locator(".set-nav-link").count()
        out["sub_labels"] = await page.locator(".set-sub").all_inner_texts()
        out["llm_rows"] = await page.locator("#llm-panel .set-row").count()
        out["save_btns_disabled_initially"] = await page.locator(
            ".set-save-card:not([disabled])").count()

        # tabs: only one section visible at a time
        out["visible_cards_initial"] = await page.locator(".set-card:not([hidden]), #llm-panel:not([hidden])").count()
        await page.locator(".set-nav-link").nth(1).click()
        await page.wait_for_timeout(100)
        out["visible_after_tab"] = await page.locator(".set-card:not([hidden]), #llm-panel:not([hidden])").count()
        await page.screenshot(path="tmp/shots/settings_tab.png", full_page=True)

        # toggle a boolean -> dirty -> save fires POST
        sw = page.locator(".set-card:not([hidden]) .set-sw input[type=checkbox]").first
        key = await sw.evaluate("el => el.closest('.set-row').dataset.key")
        card = sw.locator("xpath=ancestor::section[1]")
        before = await sw.is_checked()
        await sw.click()
        await page.wait_for_timeout(150)
        out["dirty_count_text"] = (await card.locator(".set-count").inner_text()).strip()
        out["save_enabled"] = await card.locator(".set-save-card").is_enabled()
        await card.locator(".set-save-card").click()
        await page.wait_for_timeout(400)
        out["post_body"] = posts[-1] if posts else None
        out["post_key"] = key
        out["post_value_type"] = type(posts[-1].get(key)).__name__ if posts else None
        out["after_save_dirty"] = await card.locator(".set-count").inner_text()

        # discard restores the last-saved baseline (which is now !before)
        await sw.click()
        await page.wait_for_timeout(100)
        await card.locator(".set-discard").click()
        await page.wait_for_timeout(100)
        out["discard_restored"] = (await sw.is_checked()) == (not before)
        out["discard_save_disabled"] = await card.locator(".set-save-card").is_disabled()

        # VI locale — full reload so the boot-time lang pick applies
        await page.evaluate("localStorage.setItem('ui_lang','vi')")
        await page.reload()
        await page.wait_for_selector(".set-nav-link", timeout=10000)
        await page.wait_for_timeout(200)
        out["vi_save_label"] = (await page.locator(".set-save-card").first.inner_text()).strip()
        out["vi_group"] = (await page.locator(".set-card .panel-title").nth(1).inner_text()).strip()
        await page.evaluate("localStorage.setItem('ui_lang','en')")
        await page.screenshot(path="tmp/shots/settings_cards.png", full_page=True)
        out["page_errors"] = errs
        await browser.close()
    print(json.dumps(out, indent=2, ensure_ascii=False))


asyncio.run(main())
