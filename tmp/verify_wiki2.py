"""Verify wiki repo cards navigate to #/wiki/<repo> detail route (mocked API)."""
import asyncio, json
from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:3100/dashboard/"
NOW = "2026-12-08T19:00:00+00:00"

REPOS = {"repos": [
    {"name": "AI-Review", "local": True, "reviews": 0, "last_seen": "",
     "path": "/opt/AI-Review", "has_wiki": True,
     "wiki_updated_at": NOW, "wiki_pages": 3, "wiki_generator": "llm"},
    {"name": "owner/Omoide", "local": False, "reviews": 12,
     "last_seen": "2026-12-08T10:00:00Z", "has_wiki": False},
], "generated_at": NOW}

DOC = {
    "repo": "AI-Review", "available": True, "generated": True, "ok": True,
    "generator": "llm", "model": "m", "updated_at": NOW,
    "gitnexus_indexed": False, "codegraph_indexed": True,
    "stats": {"file_count": 500, "dir_count": 15,
              "top_langs": [[".py", 300]], "top_dirs": [["pr_agent", 200]]},
    "pages": [
        {"id": "overview", "title": "Overview",
         "content": "# AI-Review\n\nIntro paragraph with **bold** and `code`.\n\n"
                    "| A | B |\n|---|---|\n| 1 | 2 |\n\n- item one\n- item two"},
        {"id": "architecture", "title": "Architecture",
         "content": "## Details\n\n```python\nprint('hi')\n```\n\nText after."},
        {"id": "security", "title": "Security", "content": "Short page."},
    ],
}

CTA = {"repo": "AI-Review", "available": True, "generated": False,
       "stats": {"file_count": 342, "dir_count": 15, "top_langs": [], "top_dirs": []}}


async def main():
    out = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": 1280, "height": 1200})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))

        async def wiki_route(route):
            url = route.request.url
            if "/wiki/generate" in url:
                await route.fulfill(json={**DOC, "ok": True})
            elif "repo=" in url:
                repo = url.split("repo=")[-1]
                if "Omoide" in repo:
                    await route.fulfill(json={"repo": repo, "available": False,
                                              "reason": "gitnexus_required"})
                elif "AI-Review" in repo or repo == "local":
                    await route.fulfill(json=DOC)
                else:
                    await route.fulfill(json=CTA)
            else:
                await route.fulfill(json=REPOS)

        await page.route("**/api/dashboard/**", lambda r: r.fulfill(json={}))
        await page.route("**/api/dashboard/wiki**", wiki_route)

        # 1. list view
        await page.goto(BASE + "#/wiki")
        await page.wait_for_selector(".wk-card", timeout=10000)
        await page.wait_for_timeout(300)
        out["hash_list"] = page.url.split("#")[-1]
        out["cards"] = await page.locator(".wk-card").count()
        out["card_when"] = await page.locator(".wk-card-when").all_inner_texts()
        out["card_btns"] = await page.locator(".wk-card-actions .btn").all_inner_texts()

        # 2. click card -> detail route
        await page.locator(".wk-card").first.click()
        await page.wait_for_selector(".wk-toc a", timeout=8000)
        out["hash_detail"] = page.url.split("#")[-1]
        out["toc_pages"] = await page.locator(".wk-toc a").all_inner_texts()
        out["page_table"] = await page.locator(".wk-page table").count()
        out["page_code"] = await page.locator(".wk-page code").count()
        out["doc_sub"] = await page.locator(".wk-doc-sub").inner_text()
        # switch page via TOC
        await page.locator(".wk-toc a").nth(1).click()
        await page.wait_for_timeout(150)
        out["page2_pre"] = await page.locator(".wk-page pre").count()
        await page.screenshot(path="tmp/shots/wiki_detail.png", full_page=False)

        # 3. back -> list route
        await page.locator("#wk-back").click()
        await page.wait_for_selector(".wk-card", timeout=5000)
        out["hash_back"] = page.url.split("#")[-1]

        # 4. remote repo card -> detail route with unavailable panel
        await page.locator(".wk-card").nth(1).click()
        await page.wait_for_selector("#wk-doc .panel", timeout=8000)
        out["hash_remote"] = page.url.split("#")[-1]
        out["remote_msg"] = await page.locator("#wk-doc .e-hint").inner_text()

        # 5. deep link: goto detail URL directly
        await page.goto(BASE + "#/wiki/AI-Review")
        await page.wait_for_selector(".wk-toc a", timeout=8000)
        out["deeplink_toc"] = await page.locator(".wk-toc a").count()

        out["page_errors"] = errs
        await browser.close()
    print(json.dumps(out, indent=2, ensure_ascii=False))


asyncio.run(main())
