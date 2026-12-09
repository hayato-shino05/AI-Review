"""Verify the review-artifact panel on PR detail with mocked dashboard API."""
import asyncio, json, time
from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:3100/dashboard/"
NOW = time.time()

PATCH = """@@ -1,4 +1,5 @@
 line one
-old line
+new line one
+new line two
 line four"""

RUN = {
    "id": "r1", "repo": "o/r", "pr": "1", "command": "review",
    "outcome": "success", "score": 2.8, "verdict": "changes_suggested",
    "head_sha": "abc1234def5678",
    "model": "gpt-5", "duration_s": 95, "ts": NOW - 600,
    "p0_count": 0, "p1_count": 1, "p2_count": 1, "trigger": "push",
    "findings": [
        {"severity": "P2", "file": "src/old.py", "line": 5,
         "title": "Old run finding", "confidence": 0.7},
    ],
}

RUN_OLD = {
    "id": "r0", "repo": "o/r", "pr": "1", "command": "review",
    "outcome": "success", "score": 4.6, "verdict": "approve",
    "head_sha": "old9999sha", "model": "gpt-4",
    "duration_s": 60, "ts": NOW - 5000,
    "p0_count": 0, "p1_count": 0, "p2_count": 0, "trigger": "command",
    "findings": [],
}

PRD = {
    "meta": {"repo": "o/r", "pr": "1", "head_sha": "abc1234def5678",
             "head_ref": "main", "state": "open", "title": "t", "author": "a"},
    "files": [{"filename": "src/auth.py", "patch": PATCH}],
    "findings": [
        {"severity": "P1", "file": "src/auth.py", "line": 3, "end_line": 3,
         "title": "SQL injection via f-string", "content": "query built unsafely",
         "reasoning": "user input reaches execute()", "suggestion": "use params",
         "confidence": 0.91, "finding_id": "f1"},
        {"severity": "P2", "file": "src/util.py", "line": 10,
         "title": "No timeout on request", "confidence": 0.6},
    ],
    "score": 2.8,
    "stale": None,
}

PRD_STALE = dict(PRD)
PRD_STALE["meta"] = dict(PRD["meta"], head_sha="zzz9999aaa")
PRD_STALE["stale"] = {"scope": "findings", "overlap": ["src/auth.py"], "touched": 3}

PRD_MOVED = dict(PRD)
PRD_MOVED["meta"] = dict(PRD["meta"], head_sha="zzz9999aaa")
PRD_MOVED["stale"] = {"scope": "none", "overlap": [], "touched": 2}


def fixture(prd, log):
    async def handler(route):
        url = route.request.url
        log.append(url)
        if url.endswith("/api/dashboard/pr") or "/api/dashboard/pr?" in url:
            await route.fulfill(json=prd)
        elif "/api/dashboard/runs" in url:
            await route.fulfill(json=[RUN, RUN_OLD])
        elif "/api/dashboard/activity" in url:
            await route.fulfill(json={"events": [], "counts": {}, "error_buckets": []})
        elif "/api/dashboard/paused" in url:
            await route.fulfill(json=[])
        elif "/api/dashboard/overview" in url:
            await route.fulfill(json={"uptime_seconds": 1, "pid": 1, "log_size": 0})
        elif "/api/dashboard/queue" in url:
            await route.fulfill(json={"items": []})
        elif "/api/dashboard/circuits" in url:
            await route.fulfill(json={"models": []})
        elif "/api/dashboard/models" in url:
            await route.fulfill(json={"primary": "m", "fallbacks": []})
        else:
            await route.fulfill(json={})
    return handler


async def scenario(page, prd, label, stale):
    await page.unroute_all()
    reqlog = []
    await page.route("**/api/dashboard/**", fixture(prd, reqlog))
    await page.goto("about:blank")
    await page.goto(BASE + "#/reviews/o/r/1")
    await page.wait_for_selector("#rvd-artifact .panel", timeout=8000)
    art = page.locator("#rvd-artifact")
    out = {"scenario": label}
    out["title"] = (await art.locator(".panel-title").inner_text()).strip()
    out["score"] = (await art.locator(".art-score").inner_text()).strip()
    out["verdict"] = (await art.locator(".art-verdict").first.inner_text()).strip()
    out["sum"] = (await art.locator(".art-sum").first.inner_text()).strip()
    out["badge"] = await art.locator(".art-badge").count()
    out["outdated_note"] = await art.locator(".art-outdated-note").count()
    out["moved_note"] = await art.locator(".art-moved").count()
    out["file_groups"] = await art.locator(".art-file").count()
    out["unver_items"] = await art.locator(".art-unver-it").count()
    # expand the file group only if not already open (state persists across loads)
    if await art.locator(".art-file.open").count() == 0:
        await art.locator(".art-file-head").first.click()
    await page.wait_for_timeout(150)
    out["finds_visible"] = await art.locator(".art-file.open .art-finds li").count()
    await art.locator(".fndx summary").first.click()
    await page.wait_for_timeout(150)
    out["evidence_rows"] = await art.locator(".art-ev .diff-line").count()
    out["has_add"] = await art.locator(".art-ev .diff-add").count()
    out["has_del"] = await art.locator(".art-ev .diff-del").count()
    out["unanchored_chip"] = await art.locator(".art-unanchored").count()
    out["html_lang"] = await page.get_attribute("html", "lang")
    out["reqs"] = [u.split("?")[0].rsplit("/", 1)[-1] for u in reqlog]
    # run selector + JSON export (fresh scenario has 2 done runs)
    if label == "fresh":
        sel = art.locator("#art-run-sel")
        out["run_sel_options"] = await sel.locator("option").count()
        out["json_btn"] = await art.locator("#art-json").count()
        await sel.select_option(index=1)  # older run -> approve / clean
        await page.wait_for_timeout(200)
        out["sel_score"] = (await art.locator(".art-score").inner_text()).strip()
        out["sel_verdict"] = (await art.locator(".art-verdict").first.inner_text()).strip()
        out["sel_clean"] = await art.locator(".art-clean").count()
        out["sel_badge"] = await art.locator(".art-badge").count()
        await sel.select_option(index=0)  # restore latest so later scenarios see it
        await page.wait_for_timeout(150)
    return out, []


async def main():
    results = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        console_errs = []
        page.on("pageerror", lambda e: console_errs.append(str(e)))
        page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)

        out1, _ = await scenario(page, PRD, "fresh", False)
        results["fresh"] = out1
        out2, _ = await scenario(page, PRD_STALE, "stale_head", True)
        results["stale_head"] = out2
        out3, _ = await scenario(page, PRD_MOVED, "moved_clean", True)
        results["moved_clean"] = out3

        # verdict chip on the reviews inbox + overview verdicts panel
        await page.unroute_all()
        await page.route("**/api/dashboard/**", fixture(PRD, []))
        await page.goto("about:blank")
        await page.goto(BASE + "#/reviews")
        await page.wait_for_selector("#rv-inbox .vchip", timeout=8000)
        results["inbox"] = {
            "vchip": (await page.locator("#rv-inbox .vchip").first.inner_text()).strip(),
            "rows": await page.locator("#rv-inbox tbody tr").count(),
        }
        await page.goto("about:blank")
        await page.goto(BASE + "#/")
        await page.wait_for_selector("#ov-verdicts .vchip", timeout=8000)
        results["overview"] = {
            "vchip": (await page.locator("#ov-verdicts .vchip").first.inner_text()).strip(),
            "rows": await page.locator("#ov-verdicts tbody tr").count(),
        }
        # stats verdict distribution strip
        await page.goto("about:blank")
        await page.goto(BASE + "#/stats")
        await page.wait_for_selector("#stf-verdicts .vchip", timeout=8000)
        results["stats"] = {
            "chips": [c.strip() for c in await page.locator("#stf-verdicts .vchip").all_inner_texts()],
        }
        await browser.close()
    results["page_errors"] = console_errs
    print(json.dumps(results, indent=2, ensure_ascii=False))

asyncio.run(main())
