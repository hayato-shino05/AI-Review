"""Tạo GitHub issue cảnh báo khi eval vi phạm ngưỡng chất lượng."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone
from typing import List, Optional

import tomllib  # Python 3.11+

SECRETS_PATH = "/opt/AI-Review/.secrets.toml"
if not os.path.exists(SECRETS_PATH):
    SECRETS_PATH = "/opt/devbox/opt/AI-Review/.secrets.toml"
REPO = "hayato-shino05/AI-Review"
DEFAULT_LABELS = ["quality-alert", "bug", "automated-eval"]
ALERT_TITLE_PREFIX = "[AI-Review Eval]"
# Issues search is paginated: per_page=100, up to 3 pages, stopping early on
# the first short page (GitHub returns newest-first; 300 open labeled issues
# is far beyond any realistic alert backlog).
ALERT_SEARCH_PER_PAGE = 100
ALERT_SEARCH_MAX_PAGES = 3


def _load_app_token() -> Optional[str]:
    """Create an installation access token via the GitHub App credentials in .secrets.toml."""
    try:
        with open(SECRETS_PATH, "rb") as fh:
            data = tomllib.load(fh)
        gh = data.get("github", {})
        app_id = gh.get("app_id")
        private_key = gh.get("private_key")
        if not app_id or not private_key:
            return None
        import time as _time
        import jwt
        import requests as _requests

        now = int(_time.time())
        payload = {"iat": now - 60, "exp": now + 540, "iss": str(app_id)}
        encoded = jwt.encode(payload, private_key, algorithm="RS256")
        headers = {
            "Authorization": f"Bearer {encoded}",
            "Accept": "application/vnd.github+json",
        }
        inst_id = gh.get("installation_id")
        if not inst_id:
            resp = _requests.get(
                "https://api.github.com/app/installations",
                headers=headers, timeout=30,
            )
            installations = resp.json() if resp.status_code == 200 else []
            inst_id = next((i.get("id") for i in installations), None)
        if not inst_id:
            return None
        tok_resp = _requests.post(
            f"https://api.github.com/app/installations/{inst_id}/access_tokens",
            headers=headers, timeout=30,
        )
        if tok_resp.status_code == 201:
            return tok_resp.json().get("token")
        return None
    except Exception:  # noqa: BLE001 - fall through to env PAT / gh CLI
        return None


def _load_token() -> Optional[str]:
    """Doc GitHub token: GitHub App JWT -> env PAT -> .secrets.toml user_token."""
    env_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_PAT")
    if env_token:
        return env_token
    app_token = _load_app_token()
    if app_token:
        return app_token
    try:
        with open(SECRETS_PATH, "rb") as fh:
            data = tomllib.load(fh)
        return data.get("user_token") or data.get("app_token")
    except FileNotFoundError:
        return None
    except Exception:  # noqa: BLE001 - .secrets.toml hong thi bo qua, dung gh CLI
        return None
    except Exception:  # noqa: BLE001 - .secrets.toml hỏng thì bỏ qua, dùng gh CLI
        return None


def create_github_issue(
    title: str,
    body: str,
    labels: List[str] | None = None,
    dry_run: bool = False,
) -> str:
    """Tạo issue GitHub qua GitHub App token/PAT, fallback `gh issue create`.

    Trả về thông báo kết quả (issue URL hoặc lý do bỏ qua).
    """
    labels = labels or DEFAULT_LABELS
    token = _load_token()

    if dry_run:
        return (
            f"[DRY-RUN] Sẽ tạo issue '{title}' lên {REPO} "
            f"với nhãn {labels} (token={'có' if token else 'không'}); không gọi GitHub API."
        )

    if token:
        import requests  # import lười để tránh hard dependency khi chỉ dùng gh

        url = f"https://api.github.com/repos/{REPO}/issues"
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
        }
        payload = {"title": title, "body": body, "labels": labels}
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=30)
            resp.raise_for_status()
            issue = resp.json()
            return f"Đã tạo GitHub issue #{issue['number']}: {issue['html_url']}"
        except Exception as exc:  # noqa: BLE001
            return f"Gagal tạo issue qua API ({exc}); fallback gh CLI."

    # Không có PAT -> dùng gh CLI (cần đã auth gh auth login trước)
    label_args = []
    for label in labels:
        label_args.extend(["--label", label])
    try:
        result = subprocess.run(
            ["gh", "issue", "create", "--repo", REPO, "--title", title, "--body", body, *label_args],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        return f"Đã tạo GitHub issue qua gh: {result.stdout.strip()}"
    except FileNotFoundError:
        return "Bỏ qua: không tìm thấy GitHub token và `gh` CLI."
    except subprocess.CalledProcessError as exc:  # noqa: BLE001
        return f"Gagal tạo issue qua gh: {exc.stderr.strip()}"


def _find_open_alert_issue(token: str):
    """Return the most recent open '[AI-Review Eval]' issue number, or None.

    Searches open issues labeled `automated-eval` and matches the title prefix
    client-side. Returns None on any API failure or when nothing matches —
    callers treat None as "create a new issue" (fail-open toward alerting).
    """
    import requests

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    issues = []
    try:
        for page in range(1, ALERT_SEARCH_MAX_PAGES + 1):
            resp = requests.get(
                f"https://api.github.com/repos/{REPO}/issues",
                headers=headers,
                params={
                    "state": "open",
                    "labels": "automated-eval",
                    "per_page": ALERT_SEARCH_PER_PAGE,
                    "page": page,
                },
                timeout=30,
            )
            resp.raise_for_status()
            batch = resp.json()
            if not isinstance(batch, list):
                return None
            issues.extend(batch)
            if len(batch) < ALERT_SEARCH_PER_PAGE:
                break  # last page reached
    except Exception:  # noqa: BLE001 - search failure must not suppress the alert
        return None
    best = None
    for issue in issues:
        if not isinstance(issue, dict) or "pull_request" in issue:
            continue
        title = str(issue.get("title") or "")
        number = issue.get("number")
        if title.startswith(ALERT_TITLE_PREFIX) and isinstance(number, int):
            if best is None or number > best:
                best = number
    return best


def _post_issue_comment(token: str, number: int, body: str) -> bool:
    import requests

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
    }
    try:
        resp = requests.post(
            f"https://api.github.com/repos/{REPO}/issues/{number}/comments",
            headers=headers,
            json={"body": body},
            timeout=30,
        )
        resp.raise_for_status()
        return True
    except Exception:  # noqa: BLE001 - comment failure falls back to create
        return False


def comment_or_create_issue(
    title: str,
    body: str,
    labels: List[str] | None = None,
    dry_run: bool = False,
) -> str:
    """Dedup alerting: comment on the newest open '[AI-Review Eval]' issue when
    one exists, otherwise create a new issue via create_github_issue().

    Search/comment API failures fall back to creating a new issue.
    """
    labels = labels or DEFAULT_LABELS
    token = _load_token()

    if dry_run:
        return (
            f"[DRY-RUN] Sẽ alert '{title}' lên {REPO} "
            f"(comment na issue aberta ou nova issue) com nhãn {labels}; "
            f"không gọi GitHub API."
        )

    if token:
        number = _find_open_alert_issue(token)
        if number is not None:
            stamp = datetime.now(timezone.utc).isoformat()
            comment_body = f"Re-alert: {stamp}\n\n{body}"
            if _post_issue_comment(token, number, comment_body):
                return f"Đã comentar na issue #{number} existente (dedup)."
            return create_github_issue(title, body, labels=labels, dry_run=False)

    return create_github_issue(title, body, labels=labels, dry_run=False)
