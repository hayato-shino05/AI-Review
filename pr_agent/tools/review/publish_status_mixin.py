"""Review outcome side effects: commit status, outdated-rate log,
fixed-thread resolution, auto-approve and the no-suggestions gate."""

import datetime

from pr_agent.algo.quality_gate import describe_failure
from pr_agent.algo.severity import classify_issue_severity
from pr_agent.algo.setting_utils import normalize_setting_list
from pr_agent.tools.review.auto_approve_state import (
    _AUTO_APPROVE_SEVERITY_RANK,
    _AUTO_APPROVE_VERDICT_CONFIRMED,
    _auto_approve_rate_limited,
    _read_auto_approve_state,
    _record_auto_approve,
)
from pr_agent.tools.review.status_helpers import (
    _REVIEW_STATUS_CONTEXT,
    _as_bool,
    _review_status_description,
    _review_status_findings_summary,
    compute_outdated_rate,
)
from pr_agent.tools.review.thread_matching import _thread_matches_finding


def _pr():
    """Root pr_reviewer namespace: patched symbols resolve at call time."""
    from pr_agent.tools import pr_reviewer as _ns

    return _ns


class PublishStatusMixin:
    def _resolve_fixed_finding_threads(self, state_result) -> None:
        """Resolve GitHub review threads for findings this run marked RESOLVED (P0-5).

        Best-effort and fail-open: threads are matched to resolved findings by
        the embedded ``pr-agent-finding`` marker first, then by file + header +
        line-range heuristic, and only threads PR-Agent itself authored are
        considered (enforced provider-side). Any failure logs a warning and
        never affects the review.
        """
        try:
            resolved_ids = getattr(state_result, "resolved_ids", None) if state_result else None
            if not resolved_ids:
                return
            if not self._pr_cfg.get("resolve_fixed_review_threads", True):
                return
            provider = self.git_provider
            lister = getattr(provider, "iter_agent_review_thread_roots", None)
            resolver = getattr(provider, "resolve_review_threads", None)
            if not callable(lister) or not callable(resolver):
                return
            try:
                max_threads = int(
                    self._pr_cfg.get("resolve_fixed_review_threads_max", 20) or 0)
            except (TypeError, ValueError):
                max_threads = 20
            if max_threads <= 0:
                return
            findings_by_id = {
                finding.get("finding_id"): finding
                for finding in (state_result.state or {}).get("findings", [])
                if isinstance(finding, dict)
            }
            resolved_findings = [
                findings_by_id[finding_id]
                for finding_id in resolved_ids
                if finding_id in findings_by_id
            ]
            if not resolved_findings:
                return
            matched = []
            seen = set()
            for thread in lister():
                thread_id = thread.get("thread_id")
                if not thread_id or thread_id in seen:
                    continue
                if any(_thread_matches_finding(thread, finding) for finding in resolved_findings):
                    seen.add(thread_id)
                    matched.append(thread_id)
                    if len(matched) >= max_threads:
                        break
            if not matched:
                return
            count = resolver(matched, max_threads=max_threads)
            _pr().get_logger().info(
                f"Resolved {count} of {len(matched)} review thread(s) for fixed findings",
                artifact={"thread_ids": matched})
        except Exception as e:
            _pr().get_logger().warning(f"Fixed-finding thread resolution skipped: {type(e).__name__}: {e}")

    def _publish_review_commit_status(self, *, review_failed: bool, review_error) -> None:
        """Post the review outcome as a commit status on the PR head (P1-4).

        Opt-in via ``pr_reviewer.review_status_check_enabled``. Best-effort:
        every failure is logged and swallowed so the status write can never
        break or mask the review itself. Runs that never produced a review
        (skipped PRs, empty diffs) post nothing.
        """
        try:
            if not _as_bool(self._pr_cfg.get("review_status_check_enabled", False)):
                return
            if not _pr().get_settings().config.publish_output:
                return
            if not getattr(self, "prediction", None):
                return
            publisher = getattr(self.git_provider, "publish_commit_status", None)
            if not callable(publisher):
                return
            if review_failed:
                error_name = type(review_error).__name__ if review_error is not None else "UnknownError"
                state, description = "failure", f"Review failed ({error_name})"
            else:
                total, blocking = _review_status_findings_summary(
                    getattr(self, "_review_status_findings", None))
                gate = getattr(self, "_quality_gate", None)
                if isinstance(gate, dict) and gate.get("status") == "failed":
                    # Sonar semantics: a failed quality gate fails the check.
                    state = "failure"
                    description = ("Quality gate failed: "
                                   + describe_failure(gate))[:130]
                else:
                    state = "success"
                    description = _review_status_description(total, blocking)
            if publisher(state=state, context=_REVIEW_STATUS_CONTEXT, description=description) is not True:
                _pr().get_logger().warning(
                    f"Commit status '{_REVIEW_STATUS_CONTEXT}' was not accepted "
                    f"(state={state}, {description})")
        except Exception as e:
            _pr().get_logger().warning(f"Review commit status skipped: {type(e).__name__}: {e}")

    def _log_outdated_rate(self) -> None:
        """Emit the outdated-rate metric as a structured log line (P1-7).

        Dashboard log-parsing picks up ``OUTDATED_RATE repo=.. pr=.. rate=..``;
        the same metric can be appended to the review footer when
        ``pr_reviewer.outdated_rate_footer_enabled`` is on. Best-effort.
        """
        try:
            state_result = getattr(self, "_review_state_result", None)
            metric = compute_outdated_rate(getattr(state_result, "state", None))
            if metric is None:
                return
            rate, resolved, total = metric
            provider = self.git_provider
            repo = getattr(provider, "repo", "") or ""
            pr_num = getattr(provider, "pr_num", "") or ""
            _pr().get_logger().info(
                f"OUTDATED_RATE repo={repo} pr={pr_num} "
                f"rate={rate:.2f} resolved={resolved} total={total}")
        except Exception as e:
            _pr().get_logger().warning(f"Outdated-rate log skipped: {type(e).__name__}: {e}")

    def _auto_approve_repo(self) -> str:
        provider = self.git_provider
        repo = getattr(provider, "repo", None)
        if repo:
            return str(repo)
        try:
            return self._repo_slug_for_settings() or ""
        except Exception:
            return ""

    def _auto_approve_findings_block(self, *, max_rank: int) -> str | None:
        """Return None when the published findings satisfy the auto-approve policy.

        Zero findings always pass. Any finding must classify at or below
        ``max_rank`` (P0/P1 always block) AND carry a verifier CONFIRMED
        verdict - a finding the verifier never confirmed, or one produced
        while verification was off, is unverifiable and blocks approval.
        """
        issues = getattr(self, "_review_status_findings", None)
        if not isinstance(issues, list):
            return "review findings unavailable"
        for issue in issues:
            if not isinstance(issue, dict):
                return "unparseable review finding"
            severity = classify_issue_severity(
                str(issue.get("issue_header") or ""),
                str(issue.get("issue_content") or issue.get("issue_body") or ""))
            if severity.p_code in ("P0", "P1"):
                return f"blocking {severity.p_code} finding present"
            rank = _AUTO_APPROVE_SEVERITY_RANK.get(severity.p_code, 99)
            if rank > max_rank:
                return f"finding severity {severity.p_code} exceeds auto_approve_max_severity"
            verification = issue.get("verification")
            verdict = verification.get("verdict") if isinstance(verification, dict) else None
            if str(verdict or "").upper() != _AUTO_APPROVE_VERDICT_CONFIRMED:
                return "finding is not verifier-confirmed"
        return None

    def _auto_approve_block_reason(self, *, review_failed: bool) -> str | None:
        """Return None when every conservative auto-approve gate holds.

        ``review_failed`` covers review errors, publish failures, and runs
        that never produced a prediction (skipped/empty reviews). The first
        failed gate's reason is returned for logging; "disabled" means the
        feature flag is off and callers should stay silent.
        """
        settings = _pr().get_settings()
        github_app = getattr(settings, "github_app", None)
        if github_app is None or not _as_bool(github_app.get("auto_approve_enabled", False)):
            return "disabled"
        if review_failed:
            return "review failed or was not published"
        if not getattr(self, "prediction", None):
            return "no completed review"
        if not settings.config.publish_output:
            return "publish_output disabled"
        incremental = getattr(self, "incremental", None)
        if incremental is not None and getattr(incremental, "is_incremental", False):
            return "incremental review"
        if getattr(self, "review_failed_chunk_count", 0):
            return "incomplete chunked review"
        if getattr(self, "remaining_files_list", None) or getattr(self, "partial_files_list", None):
            return "incomplete file coverage"
        repo = self._auto_approve_repo()
        if not repo:
            return "repo unknown"
        allowlist = normalize_setting_list(
            github_app.get("auto_approve_repos", []), split_commas=True)
        allowlist = {str(item).strip().lower() for item in allowlist if str(item).strip()}
        if allowlist and repo.lower() not in allowlist:
            return f"repo {repo} not in auto_approve_repos"
        draft_check = getattr(self.git_provider, "is_pr_draft", None)
        try:
            draft = draft_check() if callable(draft_check) else None
        except Exception:
            draft = None
        if draft is not False:
            return "draft PR or unknown draft status"
        try:
            max_severity = str(
                github_app.get("auto_approve_max_severity", "P3") or "P3").strip().upper()
        except Exception:
            max_severity = "P3"
        max_rank = _AUTO_APPROVE_SEVERITY_RANK.get(
            max_severity, _AUTO_APPROVE_SEVERITY_RANK["P3"])
        findings_block = self._auto_approve_findings_block(max_rank=max_rank)
        if findings_block is not None:
            return findings_block
        gate = getattr(self, "_quality_gate", None)
        if isinstance(gate, dict) and gate.get("status") == "failed":
            return "quality gate failed"
        now = datetime.datetime.now(datetime.timezone.utc)
        if _auto_approve_rate_limited(_read_auto_approve_state(), repo, now):
            return f"rate limit: repo {repo} approved within the last hour"
        if not callable(getattr(self.git_provider, "approve_pull_request", None)):
            return "provider cannot approve"
        return None

    def _maybe_auto_approve(self, *, review_failed: bool) -> None:
        """Approve the PR when the conservative auto-approve policy fully holds (P1-3).

        Best-effort like the commit-status hook: every failure is logged and
        swallowed so approval can never break or mask the review. The
        approval review's body carries the policy explanation, which is the
        transparency record on the PR.
        """
        try:
            reason = self._auto_approve_block_reason(review_failed=review_failed)
            if reason == "disabled":
                return
            if reason is not None:
                _pr().get_logger().info(f"Auto-approve skipped: {reason}")
                return
            provider = self.git_provider
            repo = self._auto_approve_repo()
            approve = provider.approve_pull_request
            body = (
                "✅ **Auto-approved by PR-Agent**\n\n"
                "The conservative auto-approve policy (`github_app.auto_approve_enabled`) "
                "approved this PR: the review completed and published successfully, there "
                "are no P0/P1 findings, every reported finding is verifier-confirmed at "
                "or below the configured severity ceiling, the PR is not a draft, and the "
                "repo allowlist and per-repo rate limit passed."
            )
            if approve(body=body) is not True:
                _pr().get_logger().warning(
                    "Auto-approve policy passed but the provider did not accept the approval "
                    "(unsupported provider or self-approval rejected)")
                return
            now = datetime.datetime.now(datetime.timezone.utc)
            if not _record_auto_approve(
                    repo, now, pr_url=getattr(provider, "pr_url", "") or ""):
                _pr().get_logger().warning(
                    "Auto-approve succeeded but the rate-limit state could not be persisted")
            _pr().get_logger().info(
                f"Auto-approved PR {getattr(provider, 'pr_url', repo)} (repo={repo})")
        except Exception as e:
            _pr().get_logger().warning(
                f"Auto-approve skipped after an unexpected error: {type(e).__name__}: {e}")

    def _should_publish_review_no_suggestions(self, pr_review: str) -> bool:
        return (
            self._pr_cfg.get('publish_output_no_suggestions', True)
            or "No major issues detected" not in pr_review
        )
