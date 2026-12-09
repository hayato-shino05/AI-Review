"""Verify Phase-2 charts/KPIs on stats + eval analytics (mocked API)."""
import asyncio, json, time
from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:3100/dashboard/"
NOW = time.time()
TODAY = time.strftime("%Y-%m-%d", time.gmtime())

# 14 days of reviews_per_day ending today
DAYS = []
for i in range(13, -1, -1):
    import datetime
    d = (datetime.date.today() - datetime.timedelta(days=i)).isoformat()
    DAYS.append({"date": d, "count": (i * 3) % 7 + (5 if i > 9 else 1)})

TOK_DAYS = [{"date": x["date"], "prompt_tokens": 1000 + i * 100,
             "completion_tokens": 200 + i * 20, "cache_read_tokens": 400 + i * 40,
             "cache_creation_tokens": 50, "total_tokens": 1200 + i * 120,
             "cost_usd": round(0.01 + i * 0.001, 4)} for i, x in enumerate(DAYS)]

ANALYTICS = {
    "reviews_total": 87, "success_rate": 0.89, "successes": 78, "failures": 9,
    "findings_total": 132, "findings_by_severity": {"p1": 10, "p2": 60, "p3": 62},
    "avg_duration_s": 95.5,
    "reviews_per_day": DAYS,
    "findings_trend": [{"date": x["date"], "count": x["count"] * 2} for x in DAYS],
    "per_repo": [{"repo": "o/r1", "reviews": 40, "success_rate": 0.9,
                  "avg_duration_s": 80, "findings_total": 50, "p0": 0,
                  "p1": 3, "p2": 20, "p3": 27, "last_seen": NOW}],
    "per_model": [{"model": "m1", "calls": 50, "failures": 2,
                   "avg_duration_s": 90, "findings_total": 80}],
    "per_author": [], "per_command": [], "per_outcome": [],
    "top_errors": [], "model_usage": {"m1": 50}, "top_repos": [],
    "outdated": {"runs": 5, "resolved": 3, "total": 8, "rate": 0.375},
    "resolution": {"merged_prs": 4, "closed_prs": 2, "reviews_on_merged": 4,
                   "avg_findings_on_merged": 3.0, "score_on_merged": 4.1,
                   "per_author": []},
    "tokens": {
        "runs": 12,
        "totals": {"prompt_tokens": 16000, "completion_tokens": 3200,
                   "cache_read_tokens": 7000, "cache_creation_tokens": 600,
                   "total_tokens": 19200, "cost_usd": 0.25},
        "per_day": TOK_DAYS,
        "per_model": [
            {"model": "gpt-4o-mini", "runs": 8, "prompt_tokens": 12000,
             "completion_tokens": 2400, "cache_read_tokens": 6000,
             "cache_creation_tokens": 400, "total_tokens": 14400,
             "cost_usd": 0.18},
            {"model": "claude-x", "runs": 4, "prompt_tokens": 4000,
             "completion_tokens": 800, "cache_read_tokens": 1000,
             "cache_creation_tokens": 200, "total_tokens": 4800,
             "cost_usd": 0.07},
        ],
        "cache_hit_rate": 0.4375,
    },
}

EVAL = {"runs": [], "case_files": [], "specs": []}


async def handler(route):
    url = route.request.url
    if "/api/dashboard/runs" in url:
        await route.fulfill(json=[])
    elif url.rstrip("/").endswith("/api/dashboard/eval"):
        await route.fulfill(json=EVAL)
    elif "/api/dashboard/analytics" in url:
        await route.fulfill(json=ANALYTICS)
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
        page = await browser.new_page(viewport={"width": 1280, "height": 1400})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        await page.route("**/api/dashboard/**", handler)

        await page.goto(BASE + "#/stats")
        await page.wait_for_selector(".kpi-grid .kpi", timeout=8000)
        out["kpi_count"] = await page.locator(".kpi-grid .kpi").count()
        out["kpi_labels"] = await page.locator(".kpi-label").all_inner_texts()
        out["kpi_deltas"] = await page.locator(".kpi-d").count()
        out["charts_svg"] = await page.locator("#st-body svg").count()
        out["token_panel"] = await page.locator("#st-body .panel-title", has_text="Token").count()
        out["day_chart_paths"] = await page.locator("#st-body .chart svg path.ch-main").count()
        out["donut_circles"] = await page.locator("#st-body svg.ch-donut circle").count()
        out["hbar_rects"] = await page.locator("#st-body svg rect.ch-bar").count()
        # collapsible day table
        det = page.locator("#st-body details.chart-data")
        out["day_details"] = await det.count()
        await det.locator("summary").click()
        await page.wait_for_timeout(150)
        out["day_table_rows"] = await det.locator("tbody tr").count()
        await page.screenshot(path="tmp/shots/stats_charts.png", full_page=True)

        # VI locale spot check
        await page.evaluate("localStorage.setItem('ui_lang','vi')")
        await page.goto(BASE + "#/stats")
        await page.wait_for_selector(".kpi-grid .kpi", timeout=8000)
        out["vi_kpi0"] = (await page.locator(".kpi-label").first.inner_text()).strip()
        await page.screenshot(path="tmp/shots/stats_charts_vi.png", full_page=True)
        await page.evaluate("localStorage.setItem('ui_lang','en')")

        # eval analytics token panel
        await page.goto(BASE + "#/eval")
        await page.wait_for_selector("#ev-analytics", timeout=8000)
        await page.wait_for_timeout(400)
        out["eval_token_panel"] = await page.locator("#ev-analytics .panel-title", has_text="Token").count()
        out["eval_charts"] = await page.locator("#ev-analytics svg").count()
        out["page_errors"] = errs
        await browser.close()
    print(json.dumps(out, indent=2, ensure_ascii=False))


asyncio.run(main())
