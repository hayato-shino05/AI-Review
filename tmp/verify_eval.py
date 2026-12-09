"""Verify eval/benchmark upgrades: A/B compare panel, trend charts, token cols."""
import asyncio, json, time
from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:3100/dashboard/"
NOW = time.time()

RUNS = []
for i in range(6):
    RUNS.append({
        "kind": "run", "run_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - (5 - i) * 3600)),
        "mode": "full", "total_cases": 10, "caught_p1": 8 + i % 2,
        "total_p1": 9, "false_positives": 3 - (i % 2),
        "recall_rate": 0.8 + i * 0.03, "judge_score": 3.5 + i * 0.2,
        "duration_seconds": 300 + i * 30,
        "tokens": {"prompt_tokens": 5000 + i * 500, "completion_tokens": 1000 + i * 100,
                   "total_tokens": 6000 + i * 600},
    })

EVAL = {"runs": RUNS, "case_files": [], "specs": []}


async def handler(route):
    url = route.request.url
    if "/api/dashboard/runs" in url:
        await route.fulfill(json=[])
    elif url.rstrip("/").endswith("/api/dashboard/eval"):
        await route.fulfill(json=EVAL)
    elif "/api/dashboard/benchmarks" in url:
        await route.fulfill(json={})
    elif "/api/dashboard/memory" in url:
        await route.fulfill(json={})
    elif "/api/dashboard/overview" in url:
        await route.fulfill(json={"uptime_seconds": 1})
    elif "/api/dashboard/eval/jobs" in url:
        await route.fulfill(json=[])
    else:
        await route.fulfill(json={})


async def main():
    out = {}
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page(viewport={"width": 1280, "height": 1600})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        await page.route("**/api/dashboard/**", handler)

        await page.goto(BASE + "#/eval")
        await page.wait_for_selector("#ev-compare", timeout=8000)
        await page.wait_for_timeout(400)
        out["cmp_selects"] = await page.locator("#ev-compare select").count()
        out["ev_svg"] = await page.locator("#ev-recall svg, #ev-judge svg").count()
        out["ev_tok_col"] = await page.locator("#ev-runs th", has_text="Token").count()
        out["ev_rows"] = await page.locator("#ev-runs tbody tr").count()
        await page.screenshot(path="tmp/shots/eval_ab.png", full_page=True)

        await page.goto(BASE + "#/benchmark")
        await page.wait_for_selector("#bm-ab", timeout=8000)
        await page.wait_for_timeout(400)
        out["bm_cmp_selects"] = await page.locator("#bm-ab select").count()
        out["bm_trends_svg"] = await page.locator("#bm-trends svg").count()
        out["bm_tok_stats"] = await page.locator("#bm-stats .stat").count()
        out["bm_tok_col"] = await page.locator("#bm-compare th", has_text="Token").count()
        await page.screenshot(path="tmp/shots/benchmark_ab.png", full_page=True)
        out["page_errors"] = errs
        await browser.close()
    print(json.dumps(out, indent=2, ensure_ascii=False))


asyncio.run(main())
