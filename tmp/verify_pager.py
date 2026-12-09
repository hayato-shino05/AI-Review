"""Verify 20-row pagers on stats findings + eval tables (mocked API)."""
import asyncio, json, time
from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:3100/dashboard/"
NOW = time.time()

# 45 findings across 3 runs -> stats findings table needs 3 pages
RUNS = [{
    "repo": "o/r", "pr": str(i + 1), "command": "review", "outcome": "success",
    "score": 3.0, "head_sha": "abc", "model": "m", "duration_s": 10,
    "ts": NOW - i * 100,
    "p0_count": 0, "p1_count": 0, "p2_count": 1, "p3_count": 0,
    "findings": [{"severity": "P2", "file": f"f{i}_{j}.py", "line": j,
                  "title": f"finding {i}-{j}", "confidence": 0.8}
                 for j in range(15)],
} for i in range(3)]

EVAL = {
    "runs": [{"kind": "run", "run_at": f"2026-01-{i+1:02d}T10:00:00",
              "mode": "m", "total_cases": 5, "recall_rate": 0.9,
              "caught_p1": 4, "total_p1": 5, "false_positives": 1,
              "judge_score": 4.0, "duration_seconds": 60} for i in range(45)],
    "case_files": [{"file": f"case{i}.json", "stats": {"cases": 3, "kept": 2,
                    "dropped": 1, "confirmed": 1, "refuted": 0}} for i in range(45)],
    "specs": [],
}
ANALYTICS = {
    "reviews_total": 10, "success_rate": 0.9, "avg_duration_s": 50,
    "findings_total": 45, "findings_by_severity": {"p2": 45},
    "reviews_per_day": [{"date": f"2026-01-{i+1:02d}", "count": i} for i in range(45)],
    "per_repo": [{"repo": f"o/r{i}", "reviews": 5, "success_rate": 0.9,
                  "avg_duration_s": 40, "findings_total": 10, "p0": 0,
                  "p1": 0, "p2": 5, "p3": 0, "last_seen": NOW} for i in range(25)],
    "per_model": [], "per_author": [], "per_command": [], "per_outcome": [],
    "top_errors": [], "model_usage": {}, "top_repos": [],
}


async def handler(route):
    url = route.request.url
    if "/api/dashboard/runs" in url:
        await route.fulfill(json=RUNS)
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
        page = await browser.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        await page.route("**/api/dashboard/**", handler)

        # stats: findings pager
        await page.goto(BASE + "#/stats")
        await page.wait_for_selector("#stf-body .pager", timeout=8000)
        out["stf_p1_rows"] = await page.locator("#stf-body tbody tr").count()
        out["stf_p1_info"] = (await page.locator("#stf-body .pager .t-meta").inner_text()).strip()
        reqs_before = []
        page.on("request", lambda r: reqs_before.append(r.url) if "/api/dashboard/" in r.url else None)
        await page.locator("#stf-body .pager [data-pg='1']").click()
        await page.wait_for_timeout(200)
        out["stf_p2_rows"] = await page.locator("#stf-body tbody tr").count()
        out["stf_p2_info"] = (await page.locator("#stf-body .pager .t-meta").inner_text()).strip()
        out["stf_refetch"] = [u for u in reqs_before if "runs" in u]

        # stats: per-day + per-repo pagers
        await page.wait_for_selector("#st-tbl-day .pager", timeout=8000)
        out["day_p1_rows"] = await page.locator("#st-tbl-day tbody tr").count()
        await page.locator("#st-tbl-day .pager [data-pg='1']").click()
        await page.wait_for_timeout(150)
        out["day_p2_first"] = (await page.locator("#st-tbl-day tbody tr td").first.inner_text()).strip()
        await page.locator("#st-tbl-repo .pager [data-pg='1']").click()
        await page.wait_for_timeout(150)
        out["repo_p2_rows"] = await page.locator("#st-tbl-repo tbody tr").count()

        # eval: runs + cases pagers
        await page.goto("about:blank")
        await page.goto(BASE + "#/eval")
        await page.wait_for_selector("#ev-runs .pager", timeout=8000)
        out["ev_runs_p1"] = await page.locator("#ev-runs tbody tr").count()
        await page.locator("#ev-runs .pager [data-pg='1']").click()
        await page.wait_for_timeout(200)
        out["ev_runs_p2"] = await page.locator("#ev-runs tbody tr").count()
        out["ev_runs_p2_first"] = (await page.locator("#ev-runs tbody tr td").first.inner_text()).strip()
        await page.wait_for_selector("#ev-cases .pager", timeout=8000)
        out["ev_cases_p1"] = await page.locator("#ev-cases tbody tr").count()
        await page.locator("#ev-cases .pager [data-pg='1']").click()
        await page.wait_for_timeout(200)
        out["ev_cases_p2_first"] = (await page.locator("#ev-cases tbody tr td").first.inner_text()).strip()
        out["page_errors"] = errs
        await browser.close()
    print(json.dumps(out, indent=2, ensure_ascii=False))

asyncio.run(main())
