import json, threading, functools, http.server, socketserver
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

PORT = 8936
Handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory="web")
httpd = socketserver.TCPServer(("127.0.0.1", PORT), Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()

FIX = {
    "/api/dashboard/overview": {"uptime_seconds": 93600, "pid": 4321, "log_size": 2400000},
    "/api/dashboard/queue": {"items": [
        {"active": True, "pending_rerun": False, "api_url": "https://api.github.com/repos/acme/widgets/pulls/42",
         "repo_full": "acme/widgets", "repo": "widgets", "key": "acme/widgets#42"},
        {"active": False, "pending_rerun": True, "api_url": "https://api.github.com/repos/acme/api/pulls/7",
         "repo_full": "acme/api", "repo": "api", "key": "acme/api#7"}]},
    "/api/dashboard/circuits": {"models": [
        {"model": "openai/gpt-5", "open": False, "remaining_seconds": 0, "cooldown_seconds": 60, "kind": "server"},
        {"model": "openai/gpt-5-mini", "open": True, "remaining_seconds": 42, "cooldown_seconds": 120, "kind": "quota"}]},
    "/api/dashboard/models": {"primary": "openai/gpt-5", "fallbacks": ["openai/gpt-5-mini"]},
    "/api/dashboard/activity": {"counts": {"ERROR": 1, "WARNING": 2, "INFO": 40},
        "error_buckets": [{"ts": 1700000000 + i * 60, "count": i % 3} for i in range(60)],
        "events": [
            {"ts": 1700001000, "time": "2026-01-01T10:00:00", "level": "INFO", "message": "review completed for acme/widgets#42", "repo": "acme/widgets", "pr": "42", "command": "/review"},
            {"ts": 1700000900, "time": "2026-01-01T09:59:00", "level": "WARNING", "message": "retrying model openai/gpt-5-mini", "repo": "acme/widgets", "pr": "42", "command": "/review"},
            {"ts": 1700000800, "time": "2026-01-01T09:58:00", "level": "ERROR", "message": "provider timeout after 30s", "repo": "acme/api", "pr": "7", "command": "/review"}]},
    "/api/dashboard/runs": [{"ts": "2026-01-01T10:00:00Z", "repo": "acme/widgets", "pr": "42", "outcome": "success",
        "score": 4.2, "p1_count": 0, "p2_count": 2, "p3_count": 1, "duration_s": 95, "model": "openai/gpt-5",
        "trigger": "webhook", "error": "", "findings": [{"severity": "P2", "title": "Possible null deref", "file": "src/a.py", "line": 12}]}],
    "/api/dashboard/paused": {"items": []},
    "/api/dashboard/analytics": {"reviews_total": 128, "success_rate": 0.91, "avg_duration_s": 88,
        "findings_total": 64, "findings_by_severity": {"p0": 1, "p1": 4, "p2": 20, "p3": 39},
        "reviews_per_day": [{"date": "2026-01-0%d" % d, "count": d * 3} for d in range(1, 8)],
        "findings_trend": [{"date": "2026-01-0%d" % d, "count": d * 2} for d in range(1, 8)],
        "findings_by_file": [{"file": "src/a.py", "count": 9, "worst_severity": "P1"}],
        "per_repo": [{"repo": "acme/widgets", "reviews": 80, "success_rate": 0.95, "avg_duration_s": 80,
                      "findings_total": 40, "p0": 0, "p1": 2, "p2": 10, "p3": 28, "last_seen": "2026-01-01T10:00:00"}],
        "per_model": [{"model": "openai/gpt-5", "calls": 200, "failures": 3, "avg_duration_s": 12, "findings_total": 50}],
        "per_author": [{"author": "alice", "reviews": 40, "successes": 38, "findings_total": 20, "p0": 0, "p1": 1, "p2": 5, "p3": 14, "last_seen": "2026-01-01T09:00:00"}],
        "per_command": [{"command": "/review", "count": 120}],
        "per_outcome": [{"outcome": "success", "count": 116}],
        "top_errors": [{"error": "provider timeout", "count": 4}],
        "top_repos": [{"repo": "acme/widgets", "count": 80}],
        "model_usage": {"openai/gpt-5": 200},
        "resolution": {"merged_prs": 30, "closed_prs": 5, "avg_findings_on_merged": 1.2, "score_on_merged": 4.1},
        "outdated": {"rate": 0.2, "resolved": 10, "total": 50}},
    "/api/dashboard/eval": {"runs": [{"kind": "run", "run_at": "2026-01-01T08:00:00", "mode": "full",
        "total_cases": 40, "recall_rate": 0.95, "caught_p1": 9, "total_p1": 10, "false_positives": 3,
        "judge_score": 4.1, "duration_seconds": 300}],
        "case_files": [{"file": "evals/cases/a.yaml", "stats": {"cases": 10, "kept": 8, "dropped": 2, "confirmed": 7, "refuted": 1}}],
        "specs": [{"name": "core"}]},
    "/api/dashboard/eval/jobs": [],
    "/api/dashboard/benchmarks": {"files": [{"file": "research/benchmark-x.md", "title": "Round 3", "size": 12000}]},
    "/api/dashboard/settings": {"groups": [
        {"section": "model", "fields": [{"key": "model", "value": "openai/gpt-5", "overridden": False},
                                        {"key": "fallback_models", "value": ["openai/gpt-5-mini"], "overridden": True}]},
        {"section": "review", "fields": [{"key": "enable_review_skip", "value": True, "overridden": False}]}]},
    "/api/dashboard/settings/schema": {"groups": [
        {"fields": [{"key": "model", "type": "string", "writable": True},
                    {"key": "fallback_models", "type": "list", "writable": True},
                    {"key": "enable_review_skip", "type": "boolean", "writable": True}]}]},
    "/api/dashboard/llm": {"api_base": "https://gw.example.com/v1", "api_key_set": True,
                           "api_key_hint": "…ab12", "source": "file"},
    "/api/dashboard/memory": {"repos": [{"repo": "acme/widgets", "count": 2,
        "learnings": [{"kind": "bug", "author": "alice", "path": "src/a.py", "ts": "2026-01-01T09:00",
                       "reply_text": "Watch for null derefs in parser"}]}],
        "feedback_tail": [{"verdict": "confirmed", "repo": "acme/widgets", "pr_url": "x", "finding": "null deref"}]},
    "/api/dashboard/pr": {"score": 4.2, "meta": {"state": "open", "title": "Fix parser", "user": {"login": "alice"},
        "additions": 30, "deletions": 5, "changed_files": 3, "base_ref": "main", "head_ref": "fix",
        "head_sha": "abc123"},
        "findings": [{"severity": "P2", "title": "Possible null deref", "file": "src/a.py", "line": 12,
                      "content": "x may be null", "reasoning": "no guard", "suggestion": "add check", "confidence": 0.8}],
        "files": [{"filename": "src/a.py", "status": "modified", "additions": 10, "deletions": 2,
                   "patch": "@@ -1,3 +1,4 @@\n ctx\n-old\n+new\n+extra"}]},
}

def handle(route, request):
    path = urlparse(request.url).path
    if "/api/" not in path:
        return route.continue_()
    if path in FIX:
        return route.fulfill(status=200, content_type="application/json", body=json.dumps(FIX[path]))
    if path.endswith("/runs"):
        return route.fulfill(status=200, content_type="application/json", body="[]")
    if path.endswith(("/events", "/stream")):
        return route.fulfill(status=200, content_type="text/event-stream", body="retry: 60000\n\n")
    return route.fulfill(status=200, content_type="application/json", body="{}")

errors = []
with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 1440, "height": 900})
    pg.on("console", lambda m: errors.append(f"console.error: {m.text}") if m.type == "error" else None)
    pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    pg.route("**/api/**", handle)
    for name, h in [("overview", "#/overview"), ("reviews", "#/reviews"), ("stats", "#/stats"),
                    ("eval", "#/eval"), ("benchmark", "#/benchmark"), ("logs", "#/logs"),
                    ("settings", "#/settings"), ("prdetail", "#/reviews/acme%2Fwidgets/42")]:
        pg.goto(f"http://127.0.0.1:{PORT}/index.html{h}", wait_until="domcontentloaded")
        pg.wait_for_timeout(1800)
        txt = pg.evaluate("document.getElementById('view').innerText.length")
        print(f"{name}: view text len={txt}")
        pg.screenshot(path=f"tmp/shots/after-{name}.png")
    b.close()

print("ERRORS:" if errors else "NO JS ERRORS")
for e in errors[:15]:
    print(" ", e)
httpd.shutdown()
