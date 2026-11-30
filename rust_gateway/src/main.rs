use axum::{
    body::Bytes,
    extract::{Query, State},
    http::{HeaderMap, StatusCode},
    response::{Html, IntoResponse, Json, Response},
    routing::{get, post},
    Router,
};
use axum::response::sse::{Event, KeepAlive, Sse};
use futures_util::stream::Stream;
use hmac::{Hmac, Mac};
use serde::{Deserialize, Serialize};
use sha2::Sha256;
use std::{
    convert::Infallible,
    net::SocketAddr,
    path::PathBuf,
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::io::{AsyncBufReadExt, AsyncSeekExt, BufReader, SeekFrom};

type HmacSha256 = Hmac<Sha256>;

#[derive(Clone)]
struct AppState {
    webhook_secret: String,
    start_time: Instant,
    log_path: PathBuf,
}

#[derive(Deserialize, Debug)]
struct RetriggerQuery {
    repo: Option<String>,
    #[serde(default)]
    pr: Option<String>,
}

#[derive(Serialize)]
struct StatusResponse {
    status: &'static str,
    service: &'static str,
    runtime: &'static str,
    version: &'static str,
    uptime_secs: u64,
}

#[tokio::main]
async fn main() {
    let port: u16 = std::env::var("PORT")
        .ok()
        .and_then(|p| p.parse().ok())
        .unwrap_or(3000);

    let secret = read_secret();
    let log_path = find_log_path();

    let state = Arc::new(AppState {
        webhook_secret: secret,
        start_time: Instant::now(),
        log_path,
    });

    let app = Router::new()
        .route("/", get(handle_root))
        .route("/panel", get(handle_panel))
        .route("/retrigger", get(handle_retrigger))
        .route("/api/v1/logs/stream", get(handle_logs_stream))
        .route("/api/v1/github_webhooks", post(handle_github_webhooks))
        .route("/api/v1/marketplace_webhooks", post(handle_marketplace_webhooks))
        .with_state(state);

    let addr = SocketAddr::from(([0, 0, 0, 0], port));
    println!("🚀 [Rust-Axum] AI-Review Gateway listening on http://{}", addr);

    let listener = tokio::net::TcpListener::bind(addr)
        .await
        .expect("Failed to bind TCP listener");
    axum::serve(listener, app).await.expect("Server failed");
}

fn read_secret() -> String {
    let candidates = [
        "/opt/devbox/opt/AI-Review/.secrets.toml",
        "/opt/AI-Review/.secrets.toml",
    ];
    for p in &candidates {
        if let Ok(content) = std::fs::read_to_string(p) {
            for line in content.lines() {
                let trimmed = line.trim();
                if trimmed.starts_with("webhook_secret") {
                    if let Some(pos) = trimmed.find('=') {
                        return trimmed[pos + 1..]
                            .trim()
                            .trim_matches('"')
                            .trim_matches('\'')
                            .to_string();
                    }
                }
            }
        }
    }
    std::env::var("WEBHOOK_SECRET").unwrap_or_else(|_| "shino_pr_secret".to_string())
}

fn find_log_path() -> PathBuf {
    let candidates = [
        PathBuf::from("/opt/devbox/opt/AI-Review/pr-agent.log"),
        PathBuf::from("/opt/AI-Review/pr-agent.log"),
    ];
    for c in &candidates {
        if c.exists() {
            return c.clone();
        }
    }
    candidates[0].clone()
}

async fn handle_root(State(state): State<Arc<AppState>>) -> Json<StatusResponse> {
    Json(StatusResponse {
        status: "ok",
        service: "AI-Review-Gateway",
        runtime: "rust-axum",
        version: "0.1.0",
        uptime_secs: state.start_time.elapsed().as_secs(),
    })
}

async fn handle_panel(State(state): State<Arc<AppState>>) -> Html<String> {
    let uptime = state.start_time.elapsed().as_secs();
    let uptime_str = format!("{}h {}m {}s", uptime / 3600, (uptime % 3600) / 60, uptime % 60);

    let html = format!(r#"<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="utf-8">
    <title>AI-Review Control Panel & Live Logs</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        :root {{
            --bg-dark: #090d16;
            --card-bg: #111827;
            --border: #1f2937;
            --primary: #3b82f6;
            --primary-hover: #2563eb;
            --accent: #10b981;
            --text-main: #f3f4f6;
            --text-dim: #9ca3af;
        }}
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
            background: var(--bg-dark);
            color: var(--text-main);
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            padding: 24px;
        }}
        .header {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            margin-bottom: 24px;
            padding-bottom: 16px;
            border-bottom: 1px solid var(--border);
        }}
        .header h1 {{ font-size: 22px; font-weight: 700; color: #60a5fa; }}
        .badge {{
            background: #064e3b;
            color: #34d399;
            padding: 4px 12px;
            border-radius: 9999px;
            font-size: 13px;
            font-weight: 600;
        }}
        .grid {{
            display: grid;
            grid-template-columns: 320px 1fr;
            gap: 20px;
        }}
        @media (max-width: 900px) {{
            .grid {{ grid-template-columns: 1fr; }}
        }}
        .card {{
            background: var(--card-bg);
            border: 1px solid var(--border);
            border-radius: 10px;
            padding: 20px;
            box-shadow: 0 4px 12px rgba(0,0,0,0.4);
        }}
        .card h2 {{ font-size: 16px; color: #93c5fd; margin-bottom: 14px; }}
        .form-group {{ margin-bottom: 14px; }}
        label {{ display: block; font-size: 13px; color: var(--text-dim); margin-bottom: 6px; }}
        input[type="text"], input[type="number"] {{
            width: 100%;
            background: #1f2937;
            border: 1px solid #374151;
            color: #fff;
            padding: 8px 12px;
            border-radius: 6px;
            font-size: 14px;
        }}
        button {{
            width: 100%;
            background: var(--primary);
            color: #fff;
            border: none;
            padding: 10px;
            border-radius: 6px;
            font-weight: 600;
            cursor: pointer;
            transition: background 0.2s;
        }}
        button:hover {{ background: var(--primary-hover); }}
        .terminal-card {{ display: flex; flex-direction: column; height: 600px; }}
        .terminal-header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 10px;
        }}
        .log-box {{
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
        }}
        .stat-item {{
            display: flex;
            justify-content: space-between;
            padding: 8px 0;
            border-bottom: 1px solid #1f2937;
            font-size: 13px;
        }}
        .stat-label {{ color: var(--text-dim); }}
        .stat-val {{ font-weight: 600; color: #e5e7eb; }}
    </style>
</head>
<body>
    <div class="header">
        <div>
            <h1>🛡️ AI-Review Gateway & Herdr Panel</h1>
            <p style="color: #6b7280; font-size: 13px; margin-top: 4px;">High-Performance Rust Axum Engine</p>
        </div>
        <div class="badge">● Online (Rust)</div>
    </div>
    <div class="grid">
        <div>
            <div class="card" style="margin-bottom: 20px;">
                <h2>⚡ System Status</h2>
                <div class="stat-item"><span class="stat-label">Runtime</span><span class="stat-val">Rust (Axum + Tokio)</span></div>
                <div class="stat-item"><span class="stat-label">Gateway Uptime</span><span class="stat-val">{uptime_str}</span></div>
                <div class="stat-item"><span class="stat-label">Target Port</span><span class="stat-val">3000</span></div>
                <div class="stat-item"><span class="stat-label">Memory Footprint</span><span class="stat-val" style="color: #34d399;">&lt; 3 MB RSS</span></div>
            </div>
            <div class="card">
                <h2>🚀 Re-trigger Review</h2>
                <form action="/retrigger" method="GET" target="_blank">
                    <div class="form-group">
                        <label>Repository (owner/repo)</label>
                        <input type="text" name="repo" value="hayato-shino05/library-management" required>
                    </div>
                    <div class="form-group">
                        <label>Pull Request Number</label>
                        <input type="number" name="pr" value="1" required>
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
        
        evtSource.onopen = function() {{
            statusEl.textContent = '● Live Streaming';
            statusEl.style.color = '#34d399';
        }};
        
        evtSource.onmessage = function(e) {{
            if (e.data) {{
                const line = document.createElement('div');
                line.textContent = e.data;
                logBox.appendChild(line);
                logBox.scrollTop = logBox.scrollHeight;
            }}
        }};
        
        evtSource.onerror = function() {{
            statusEl.textContent = 'Reconnecting...';
            statusEl.style.color = '#ef4444';
        }};
    </script>
</body>
</html>"#);

    Html(html)
}

async fn handle_retrigger(
    Query(params): Query<RetriggerQuery>,
    State(_state): State<Arc<AppState>>,
) -> Response {
    let repo = match params.repo {
        Some(r) if !r.trim().is_empty() => r.trim().to_string(),
        _ => return (StatusCode::BAD_REQUEST, "Missing repo parameter").into_response(),
    };
    let pr: u64 = params.pr.as_deref().and_then(|s| s.parse().ok()).unwrap_or(0);
    if pr == 0 {
        return (StatusCode::BAD_REQUEST, "Missing or invalid pr parameter").into_response();
    }

    let repo_clone = repo.clone();
    tokio::spawn(async move {
        println!("🚀 [Retrigger] Spawning review task for {} #{}", repo_clone, pr);
        let pr_url = format!("https://api.github.com/repos/{}/pulls/{}", repo_clone, pr);
        let cmd = format!(
            "cd /opt/AI-Review && source venv/bin/activate && pr-agent --pr_url={} review >> /opt/AI-Review/pr-agent.log 2>&1",
            pr_url
        );
        let output = tokio::process::Command::new("/usr/sbin/chroot")
            .arg("/opt/devbox")
            .arg("/bin/bash")
            .arg("-c")
            .arg(&cmd)
            .output()
            .await;
        match output {
            Ok(o) => {
                println!(
                    "✅ [Retrigger] Task completed for {} #{}. Status: {}",
                    repo_clone, pr, o.status
                );
            }
            Err(e) => {
                eprintln!(
                    "❌ [Retrigger] Failed to run review for {} #{}: {}",
                    repo_clone, pr, e
                );
            }
        }
    });

    let html = format!(r#"<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Re-trigger @shino-review</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
        body {{
            background: #0d1117;
            color: #c9d1d9;
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
            display: flex;
            align-items: center;
            justify-content: center;
            height: 100vh;
            margin: 0;
        }}
        .card {{
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 8px;
            padding: 32px 40px;
            text-align: center;
            max-width: 480px;
            box-shadow: 0 8px 24px rgba(0,0,0,0.5);
        }}
        h2 {{ color: #58a6ff; margin-top: 0; }}
        p {{ line-height: 1.5; color: #8b949e; }}
        .btn {{
            display: inline-block;
            background: #238636;
            color: #ffffff;
            text-decoration: none;
            padding: 10px 20px;
            border-radius: 6px;
            font-weight: 600;
            margin-top: 20px;
        }}
        .btn:hover {{ background: #2ea043; }}
    </style>
</head>
<body>
    <div class="card">
        <h2>🚀 @shino-review Triggered!</h2>
        <p>Tiến trình Review cho <strong>{repo} #{pr}</strong> đã được khởi chạy trong nền.</p>
        <p>Cả <b>PR Body</b> và <b>Code Review Comment</b> sẽ tự động được cập nhật đồng bộ.</p>
        <a href="https://github.com/{repo}/pull/{pr}" class="btn">Quay lại GitHub PR &rarr;</a>
    </div>
</body>
</html>"#);

    Html(html).into_response()
}

async fn handle_logs_stream(
    State(state): State<Arc<AppState>>,
) -> Sse<impl Stream<Item = Result<Event, Infallible>>> {
    let log_path = state.log_path.clone();

    let stream = async_stream::stream! {
        let file = tokio::fs::File::open(&log_path).await;
        if let Ok(file) = file {
            let mut reader = BufReader::new(file);
            let len = reader.seek(SeekFrom::End(0)).await.unwrap_or(0);
            let start_pos = len.saturating_sub(8192);
            let _ = reader.seek(SeekFrom::Start(start_pos)).await;

            let mut line = String::new();
            if start_pos > 0 {
                let _ = reader.read_line(&mut line).await;
                line.clear();
            }

            while let Ok(n) = reader.read_line(&mut line).await {
                if n == 0 {
                    break;
                }
                yield Ok(Event::default().data(line.trim_end()));
                line.clear();
            }

            loop {
                let n = reader.read_line(&mut line).await.unwrap_or(0);
                if n > 0 {
                    yield Ok(Event::default().data(line.trim_end()));
                    line.clear();
                } else {
                    tokio::time::sleep(Duration::from_millis(300)).await;
                }
            }
        } else {
            yield Ok(Event::default().data("[Error] Log file not found"));
        }
    };

    Sse::new(stream).keep_alive(KeepAlive::new().interval(Duration::from_secs(15)))
}

fn verify_signature(secret: &str, body: &[u8], signature_header: Option<&str>) -> bool {
    let header = match signature_header {
        Some(h) if h.starts_with("sha256=") => &h[7..],
        _ => return false,
    };
    let mut mac = match HmacSha256::new_from_slice(secret.as_bytes()) {
        Ok(m) => m,
        Err(_) => return false,
    };
    mac.update(body);
    let expected = mac.finalize().into_bytes();
    let expected_hex = hex::encode(expected);
    header.eq_ignore_ascii_case(&expected_hex)
}

async fn handle_github_webhooks(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    let sig_header = headers.get("x-hub-signature-256").and_then(|v| v.to_str().ok());
    if !verify_signature(&state.webhook_secret, &body, sig_header) {
        eprintln!("⚠️ [Webhook] Invalid or missing signature");
        return (StatusCode::FORBIDDEN, "Invalid signature").into_response();
    }

    let event = headers
        .get("x-github-event")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("unknown")
        .to_string();

    let body_bytes = body.to_vec();
    tokio::spawn(async move {
        if let Ok(v) = serde_json::from_slice::<serde_json::Value>(&body_bytes) {
            println!("📥 [Webhook] Received event: {}", event);
            let action = v.get("action").and_then(|a| a.as_str()).unwrap_or("");
            
            let mut pr_url_to_review: Option<String> = None;
            if event == "pull_request" && (action == "opened" || action == "synchronize" || action == "reopened") {
                if let Some(url) = v.pointer("/pull_request/url").and_then(|u| u.as_str()) {
                    pr_url_to_review = Some(url.to_string());
                }
            } else if event == "issue_comment" && action == "created" {
                if let Some(comment_body) = v.pointer("/comment/body").and_then(|b| b.as_str()) {
                    if comment_body.contains("@shino-review") || comment_body.trim().starts_with("/review") {
                        if let Some(url) = v.pointer("/issue/pull_request/url").and_then(|u| u.as_str()) {
                            pr_url_to_review = Some(url.to_string());
                        }
                    }
                }
            }

            if let Some(url) = pr_url_to_review {
                println!("🚀 [Webhook] Triggering review for PR: {}", url);
                let cmd = format!(
                    "cd /opt/AI-Review && source venv/bin/activate && pr-agent --pr_url={} review >> /opt/AI-Review/pr-agent.log 2>&1",
                    url
                );
                let _ = tokio::process::Command::new("/usr/sbin/chroot")
                    .arg("/opt/devbox")
                    .arg("/bin/bash")
                    .arg("-c")
                    .arg(&cmd)
                    .spawn();
            }
        }
    });

    (StatusCode::OK, Json(serde_json::json!({}))).into_response()
}

async fn handle_marketplace_webhooks() -> StatusCode {
    StatusCode::OK
}
