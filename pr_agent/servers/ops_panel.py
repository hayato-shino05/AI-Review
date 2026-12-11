"""Ops endpoints ported from the retired Rust gateway: /panel + SSE log stream."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, StreamingResponse

router = APIRouter()
_STARTED_AT = time.monotonic()

_LOG_CANDIDATES = [
    "/opt/devbox/opt/AI-Review/pr-agent.log",
    "/opt/AI-Review/pr-agent.log",
]

# Bound each drain cycle so a log flood cannot buffer unbounded lines in the
# SSE stream between event-loop yields.
_LOG_STREAM_MAX_LINES_PER_CYCLE = 500


def _log_path() -> str:
    env = os.environ.get("AI_REVIEW_LOG_PATH", "").strip()
    if env:
        return env
    for c in _LOG_CANDIDATES:
        if Path(c).exists():
            return c
    return _LOG_CANDIDATES[0]


_PANEL_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="utf-8">
    <title>AI-Review Control Panel & Live Logs</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        :root {
            --bg-dark: #090d16;
            --card-bg: #111827;
            --border: #1f2937;
            --primary: #3b82f6;
            --primary-hover: #2563eb;
            --accent: #10b981;
            --text-main: #f3f4f6;
            --text-dim: #9ca3af;
        }
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body {
            background: var(--bg-dark);
            color: var(--text-main);
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            padding: 24px;
        }
        .header {
            display: flex;
            align-items: center;
            justify-content: space-between;
            margin-bottom: 24px;
            padding-bottom: 16px;
            border-bottom: 1px solid var(--border);
        }
        .header h1 { font-size: 22px; font-weight: 700; color: #60a5fa; }
        .badge {
            background: #064e3b;
            color: #34d399;
            padding: 4px 12px;
            border-radius: 9999px;
            font-size: 13px;
            font-weight: 600;
        }
        .grid {
            display: grid;
            grid-template-columns: 320px 1fr;
            gap: 20px;
        }
        @media (max-width: 900px) {
            .grid { grid-template-columns: 1fr; }
        }
        .card {
            background: var(--card-bg);
            border: 1px solid var(--border);
            border-radius: 10px;
            padding: 20px;
            box-shadow: 0 4px 12px rgba(0,0,0,0.4);
        }
        .card h2 { font-size: 16px; color: #93c5fd; margin-bottom: 14px; }
        .form-group { margin-bottom: 14px; }
        label { display: block; font-size: 13px; color: var(--text-dim); margin-bottom: 6px; }
        input[type="text"], input[type="number"] {
            width: 100%;
            background: #1f2937;
            border: 1px solid #374151;
            color: #fff;
            padding: 8px 12px;
            border-radius: 6px;
            font-size: 14px;
        }
        button {
            width: 100%;
            background: var(--primary);
            color: #fff;
            border: none;
            padding: 10px;
            border-radius: 6px;
            font-weight: 600;
            cursor: pointer;
            transition: background 0.2s;
        }
        button:hover { background: var(--primary-hover); }
        .terminal-card { display: flex; flex-direction: column; height: 600px; }
        .terminal-header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 10px;
        }
        .log-box {
            flex: 1;
            background: #030712;
            border: 1px solid #1f2937;
            border-radius: 8px;
            padding: 14px;
            font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
            font-size: 12px;
            line-height: 1.5;
            color: #d1d5db;
            overflow-y: auto;
            white-space: pre-wrap;
            word-break: break-all;
        }
        .stat-item {
            display: flex;
            justify-content: space-between;
            padding: 8px 0;
            border-bottom: 1px solid #1f2937;
            font-size: 13px;
        }
        .stat-label { color: var(--text-dim); }
        .stat-val { font-weight: 600; color: #e5e7eb; }
    </style>
</head>
<body>
    <div class="header">
        <div>
            <h1>🛡️ AI-Review Control Panel & Live Logs</h1>
            <p style="color: #6b7280; font-size: 13px; margin-top: 4px;">Python FastAPI Engine</p>
        </div>
        <div class="badge">● Online (Python)</div>
    </div>
    <div class="grid">
        <div>
            <div class="card" style="margin-bottom: 20px;">
                <h2>⚡ System Status</h2>
                <div class="stat-item"><span class="stat-label">Runtime</span><span class="stat-val">Python (FastAPI + Uvicorn)</span></div>
                <div class="stat-item"><span class="stat-label">Gateway Uptime</span><span class="stat-val">__UPTIME__</span></div>
                <div class="stat-item"><span class="stat-label">Target Port</span><span class="stat-val">3000</span></div>
                <div class="stat-item"><span class="stat-label">Log File</span><span class="stat-val" style="font-size:11px">__LOGPATH__</span></div>
            </div>
            <div class="card">
                <h2>🚀 Re-trigger Review</h2>
                <form action="/retrigger" method="GET" target="_blank">
                    <div class="form-group">
                        <label>Repository (owner/repo)</label>
                        <input type="text" name="repo" value="hayato-shino05/codegrove" required>
                    </div>
                    <div class="form-group">
                        <label>Pull Request Number</label>
                        <input type="number" name="pr" value="103" required>
                    </div>
                    <button type="submit">Dispatch Review Task &rarr;</button>
                </form>
            </div>
        </div>
        <div class="card terminal-card">
            <div class="terminal-header">
                <h2>🛰️ Live Log Stream (/api/v1/logs/stream)</h2>
                <span id="stream-status" style="font-size: 12px; color: #fbbf24;">Connecting...</span>
            </div>
            <div class="log-box" id="log-box">Connecting to log stream...\n</div>
        </div>
    </div>
    <script>
        const logBox = document.getElementById('log-box');
        const statusEl = document.getElementById('stream-status');
        const evtSource = new EventSource('/api/v1/logs/stream');

        evtSource.onopen = function() {
            statusEl.textContent = '● Live Streaming';
            statusEl.style.color = '#34d399';
        };

        evtSource.onmessage = function(e) {
            if (e.data) {
                const line = document.createElement('div');
                line.textContent = e.data;
                logBox.appendChild(line);
                logBox.scrollTop = logBox.scrollHeight;
            }
        };

        evtSource.onerror = function() {
            statusEl.textContent = 'Reconnecting...';
            statusEl.style.color = '#ef4444';
        };
    </script>
</body>
</html>"""


@router.get("/panel", response_class=HTMLResponse)
async def handle_panel():
    uptime = int(time.monotonic() - _STARTED_AT)
    uptime_str = f"{uptime // 3600}h {(uptime % 3600) // 60}m {uptime % 60}s"
    html = (_PANEL_HTML
            .replace("__UPTIME__", uptime_str)
            .replace("__LOGPATH__", _log_path()))
    return HTMLResponse(html)


@router.get("/api/v1/logs/stream")
async def handle_logs_stream():
    path = _log_path()

    async def gen():
        try:
            f = open(path, "r", errors="replace")
        except OSError:
            # Keep the SSE connection open with comments so EventSource does
            # not reconnect-loop while the log file is absent (rotation gap
            # or first boot before the first record lands).
            yield "data: log file not found\n\n"
            while True:
                await asyncio.sleep(15)
                yield ": keepalive\n\n"
        else:
            with f:
                try:
                    f.seek(0, os.SEEK_END)
                    pos = max(0, f.tell() - 8192)
                    f.seek(pos)
                    if pos > 0:
                        f.readline()
                except OSError:
                    pos = 0
                while True:
                    lines_read = 0
                    while lines_read < _LOG_STREAM_MAX_LINES_PER_CYCLE:
                        line = f.readline()
                        if not line:
                            break
                        lines_read += 1
                        yield f"data: {line.rstrip()}\n\n"
                    if lines_read == 0:
                        await asyncio.sleep(0.3)
                    elif lines_read >= _LOG_STREAM_MAX_LINES_PER_CYCLE:
                        # Hit the cap mid-flood: yield briefly, then keep draining.
                        await asyncio.sleep(0.05)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache",
                                      "X-Accel-Buffering": "no"})
