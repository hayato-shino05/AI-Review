"""Persistent review-finding state: load/validate/reconcile the state
marker, prior-run history, label sync and dismissed-key-issue reads."""

import threading

from pr_agent.algo import ci_feedback, repo_review_config, review_run_store
from pr_agent.algo.comment_identity import (
    PRReviewIdentity,
    get_pr_review_comment_identifiers,
    hidden_marker_forms,
    render_hidden_marker,
)
from pr_agent.algo.inline_comment_dedup import (
    KEY_ISSUE_LOCATION_MARKER_RE,
    strip_markers,
)
from pr_agent.algo.review_fingerprint import (
    compute_review_fingerprint,
    default_config_fields,
    should_skip_review,
    state_review_fingerprint,
)
from pr_agent.algo.review_finding_state import (
    normalize_finding,
    parse_review_state,
    reconcile_review_findings,
    render_previous_findings,
)
from pr_agent.algo.utils import _as_line
from pr_agent.git_providers.git_provider import (
    DISCUSSION_CONTEXT_MAX_MESSAGE_CHARS,
    GitProvider,
)
from pr_agent.tools.review.commit_suggestions import _SUGGESTION_FENCE_RE
from pr_agent.tools.review.findings_ranking import (
    MERGE_RISK_LABEL_PREFIX,
    REVIEW_EFFORT_LABEL_PREFIX,
    _REVIEW_HISTORY_COMMANDS,
    merge_risk_label_for_score,
    review_effort_label_for_preset,
)
from pr_agent.tools.review.status_helpers import _as_bool
from pr_agent.tools.review.thread_matching import _FINDING_THREAD_MARKER_RE


def _pr():
    """Root pr_reviewer namespace: patched symbols resolve at call time."""
    from pr_agent.tools import pr_reviewer as _ns

    return _ns


_STATE_BLOCK_INVALID_MARKER = "invalid_marker"
_STATE_BLOCK_READ_ERROR = "read_error"
_STATE_BLOCK_REVIEW_DATA = "review_data"
_STATE_BLOCK_SIZE = "state_size"


class ReviewStateMixin:
    def _review_finding_state_enabled(self) -> bool:
        settings = _pr().get_settings()
        if not settings.config.publish_output:
            return False
        if not settings.pr_reviewer.get("persistent_comment", True):
            return False
        if not settings.pr_reviewer.get("persistent_finding_state", True):
            return False
        provider = getattr(self, "git_provider", None)
        if provider is None:
            return False
        if (
            getattr(getattr(settings, "github", None), "publish_as_check_run", False)
            and callable(getattr(provider, "_publish_check_run", None))
        ):
            return False
        if getattr(getattr(self, "incremental", None), "is_incremental", False):
            return False
        try:
            if provider.supports_review_finding_state() is not True:
                return False
            return bool(provider.is_supported("get_issue_comments"))
        except Exception as e:
            _pr().get_logger().warning(f"Review finding state is not supported by this provider, error: {e}")
            return False

    def _maybe_skip_unchanged_review(self) -> bool:
        """Skip the LLM review when the PR's own diff fingerprint is unchanged.

        Port of owlet-lens ADR-0015: a push that leaves the reviewed diff
        untouched (e.g. a merge from the target branch) must not burn a full
        review pass. Conservative by construction — the fingerprint is computed
        from the provider's raw diff files, the stored fingerprint is read from
        the persistent review-state marker, and manual (non-automation) runs
        never skip. Any error means "review".
        """
        try:
            if getattr(self.incremental, "is_incremental", False):
                return False
            if not _as_bool(self._pr_cfg.get("enable_review_skip", True)):
                return False
            if not self._review_finding_state_enabled():
                return False
            diff_files = self.git_provider.get_diff_files()
            self._review_fingerprint = compute_review_fingerprint(
                diff_files, default_config_fields(_pr().get_settings()))
        except Exception as e:
            self._review_fingerprint = None
            _pr().get_logger().warning(f"Review fingerprint could not be computed; reviewing anyway, error: {e}")
            return False
        try:
            parsed = self._load_review_finding_state()
            previous_state = parsed.state if parsed is not None and parsed.valid else None
            previous_fingerprint = state_review_fingerprint(previous_state)
            # Manual runs (a human asking for a review) never skip; only
            # automation-triggered runs (push, auto_review) are eligible.
            is_manual_run = not (
                self.is_auto or _as_bool(_pr().get_settings().config.get("is_auto_command", False)))
            if should_skip_review(previous_fingerprint, self._review_fingerprint, is_manual_run):
                _pr().get_logger().info(
                    "Skipping review: the PR's own diff is unchanged since the last complete review",
                    artifact={"review_fingerprint": self._review_fingerprint})
                return True
        except Exception as e:
            _pr().get_logger().warning(f"Review fingerprint check failed; reviewing anyway, error: {e}")
        return False

    @staticmethod
    def _persistent_publish_succeeded(result) -> bool:
        return result is not None and result is not False

    @staticmethod
    def _as_non_authoritative_review(pr_review: str) -> str:
        identity_markers = {
            *hidden_marker_forms(PRReviewIdentity.REGULAR.value),
            *hidden_marker_forms(PRReviewIdentity.INCREMENTAL.value),
        }
        markerless_review = "\n".join(
            line
            for line in str(pr_review).splitlines()
            if line.strip() not in identity_markers
        ).strip()
        return (
            "## Standalone PR Review\n\n"
            "_PR-Agent could not safely update the persistent review. "
            "This standalone result will not replace the canonical review._\n\n"
            f"{markerless_review}"
        )

    def _publish_review_check_run(self, pr_review: str) -> bool:
        if not getattr(
            getattr(_pr().get_settings(), "github", None),
            "publish_as_check_run",
            False,
        ):
            return False
        publisher = getattr(self.git_provider, "_publish_check_run", None)
        if not callable(publisher):
            return False
        try:
            return publisher(pr_review, "review") is True
        except Exception as error:
            _pr().get_logger().warning(
                f"Failed to publish review check run, error: {error}"
            )
            return False

    def _review_finding_state_in_play(self) -> bool:
        if not self._pr_cfg.get("persistent_finding_state", True):
            return False
        provider = getattr(self, "git_provider", None)
        if provider is None:
            return False
        capability = getattr(provider, "supports_review_finding_state", None)
        implementation = getattr(capability, "__func__", capability)
        return (
            callable(capability)
            and implementation is not GitProvider.supports_review_finding_state
        )

    def _persistent_review_comment_exists(self) -> bool | None:
        """Whether a comment already carries the full-review identity.

        Returns None when the provider's comments could not be read at all, so a caller
        that must not overwrite an existing review can stay conservative.
        """
        provider = getattr(self, "git_provider", None)
        if provider is None:
            return None
        try:
            for _comment, _body in GitProvider._iter_persistent_comments(
                provider,
                get_pr_review_comment_identifiers(full=True, incremental=False),
                identity_marker=PRReviewIdentity.REGULAR.value,
            ):
                return True
            return False
        except Exception as error:
            _pr().get_logger().warning(f"Could not read the existing review comments: {error}")
            return None

    def _review_comment_authorship_available(self) -> bool:
        provider = getattr(self, "git_provider", None)
        if provider is None:
            return False
        try:
            return (
                provider.supports_review_finding_state() is True
                and provider.is_supported("get_issue_comments") is True
            )
        except Exception as error:
            _pr().get_logger().warning(
                f"Review comment authorship is not available, error: {error}"
            )
            return False

    def _load_review_finding_state(self):
        identifiers = get_pr_review_comment_identifiers(full=True, incremental=False)
        try:
            invalid_marker_found = False
            for _comment, body in GitProvider._iter_persistent_comments(
                self.git_provider,
                identifiers,
                identity_marker=PRReviewIdentity.REGULAR.value,
                require_agent_authorship=True,
            ):
                parsed = parse_review_state(body)
                if parsed.valid and parsed.present:
                    self._review_state_blocked = False
                    self._review_state_block_reason = None
                    return parsed
                if not parsed.valid and parsed.present:
                    invalid_marker_found = True
                    _pr().get_logger().warning(
                        "Review finding state marker is malformed or unsupported; "
                        "trying an older persistent review"
                    )
            if invalid_marker_found:
                self._review_state_blocked = True
                self._review_state_block_reason = _STATE_BLOCK_INVALID_MARKER
                return None
        except Exception as e:
            self._review_state_blocked = True
            self._review_state_block_reason = _STATE_BLOCK_READ_ERROR
            _pr().get_logger().warning(f"Could not read persistent review state; skipping persistent update, error: {e}")
            return None
        self._review_state_blocked = False
        self._review_state_block_reason = None
        return parse_review_state("")

    def _load_previous_findings_context(self) -> str:
        """Return the findings stored by earlier reviews as a JSON block for the prompt, or ""."""
        value = self._pr_cfg.get("max_previous_findings_chars", 8000)
        try:
            max_chars = int(value)
        except (TypeError, ValueError, OverflowError):
            _pr().get_logger().warning(f"Invalid pr_reviewer.max_previous_findings_chars: {value!r}")
            return ""
        if max_chars <= 0 or not self._review_finding_state_enabled():
            return ""
        parsed = self._load_review_finding_state()
        if parsed is None or not parsed.valid:
            return ""
        return render_previous_findings(parsed.state, max_chars, self._load_dismissed_key_issues())

    def _mark_context_source(self, label: str, detail=None) -> None:
        """Record a context feed for the showContextSources footer.

        Lazily creates the dict so attach methods stay safe on reviewers
        built without ``__init__`` (tests, partial constructions).
        """
        sources = getattr(self, "_context_sources", None)
        if sources is None:
            sources = self._context_sources = {}
        sources[label] = detail

    def _repo_context_attach_lock(self):
        """Serialize the ``repo_context`` read-modify-write across attach threads.

        ``_attach_review_contexts`` runs the attach methods on worker threads;
        each computes its block concurrently but must merge it into
        ``self.vars["repo_context"]`` atomically or earlier appends get lost.
        """
        lock = getattr(self, "_context_attach_lock", None)
        if lock is None:
            lock = self._context_attach_lock = threading.Lock()
        return lock

    def _repo_review_config(self) -> dict:
        """This PR's ``.shino-review.json``; ``{}`` on any failure.

        Loaded lazily through the provider (repo-slug keyed cache in
        ``repo_review_config``), so it is per-repo and cannot leak across
        requests. Used for the Qodo-parity display/routing knobs that are not
        flat ``pr_reviewer.*`` settings (commentRouting, showResolvedFindings,
        showContextSources, summary cap).
        """
        cached = getattr(self, "_repo_review_cfg_cache", None)
        if cached is None:
            try:
                cached = repo_review_config.load_repo_review_config(
                    source=self.git_provider) or {}
            except Exception as e:
                _pr().get_logger().warning(
                    f"Repo review config unavailable: {type(e).__name__}: {e}")
                cached = {}
            self._repo_review_cfg_cache = cached
        return cached

    def _prior_review_runs(self, limit: int = 3) -> list[dict]:
        """Newest-first successful review runs recorded for this PR.

        Reads only the local run store (``repo_memory/review_runs.jsonl``) —
        the current run is recorded after this tool returns, so every record
        returned here is genuinely prior. Backs ``notifyOnReReview`` and
        ``showPreviousReviews``; any store problem yields ``[]``. The footer
        asks for it twice per review (marker + history line), so the result
        is cached on the instance — the store cannot change mid-review. The
        cache always holds the max page (3); callers slice as needed.
        """
        cached = getattr(self, "_prior_runs_cache", None)
        if cached is not None:
            return cached[:limit]
        try:
            repo, pr = review_run_store.parse_repo_pr(
                getattr(self, "pr_url", "") or "")
            if not repo or pr is None:
                runs = []
            else:
                runs = review_run_store.recent_runs_for_pr(
                    repo, pr, limit=3, outcome="success",
                    commands=_REVIEW_HISTORY_COMMANDS)
        except Exception as e:
            _pr().get_logger().warning(
                f"Prior review lookup failed: {type(e).__name__}: {e}")
            runs = []
        self._prior_runs_cache = runs
        return runs

    def _re_review_marker(self) -> str:
        """``*Updated for latest commit <sha>*`` line for re-reviews; "" otherwise.

        ``notifyOnReReview`` (default on) gates the caller; this only proves a
        prior successful review exists — no provider API call is made.
        """
        try:
            if not self._prior_review_runs(limit=1):
                return ""
            sha = ""
            try:
                sha = str(self.git_provider.get_pr_head_sha() or "")[:7]
            except Exception:
                sha = ""
            if sha:
                return f"\n\n*Updated for latest commit {sha}*"
            return "\n\n*Updated for latest commit*"
        except Exception:
            return ""

    def _previous_reviews_line(self) -> str:
        """Compact "Previous reviews" footer; "" when history is unprovable.

        Last up-to-3 successful review runs as
        ``commit <sha> — score X.X — N findings`` entries.
        """
        try:
            runs = self._prior_review_runs(limit=3)
            if not runs:
                return ""
            entries = []
            for run in runs:
                sha = str(run.get("head_sha") or "")[:7] or "unknown"
                try:
                    count = int(run.get("findings_count") or 0)
                except (TypeError, ValueError):
                    count = 0
                noun = "finding" if count == 1 else "findings"
                score = run.get("score")
                if isinstance(score, (int, float)) and not isinstance(score, bool):
                    entries.append(
                        f"commit {sha} — score {score:.1f} — {count} {noun}")
                else:
                    entries.append(f"commit {sha} — {count} {noun}")
            return "\n\n<sub>Previous reviews: " + "; ".join(entries) + "</sub>"
        except Exception:
            return ""

    def _maybe_apply_merge_risk_label(self) -> None:
        """Sync the ``merge-risk:*`` PR label to the merge-readiness score.

        Qodo ``pr_risk.publish_labels`` parity, gated by the repo config's
        ``mergeRiskLabels`` (default off). Any previous ``merge-risk:*``
        label is replaced so exactly one band stays on the PR; every failure
        — unreadable label set, unsupported provider, API error — is logged
        and skipped because labels must never break a review.
        """
        try:
            if getattr(self, "is_answer", False) or not _pr().get_settings().config.publish_output:
                return
            if self._repo_review_config().get("mergeRiskLabels") is not True:
                return
            label = merge_risk_label_for_score(self._merge_readiness_score)
            if not label:
                return
            self._sync_pr_label(MERGE_RISK_LABEL_PREFIX, label, "mergeRiskLabels")
        except Exception as e:
            _pr().get_logger().warning(
                f"mergeRiskLabels label update failed: {type(e).__name__}: {e}")

    def _sync_pr_label(self, prefix: str, label: str, log_tag: str) -> None:
        """Replace the single ``<prefix>*`` label on the PR with ``label``.

        Shared by the merge-risk and review-effort label syncs. Any previous
        label carrying ``prefix`` is removed so exactly one band stays; every
        failure — unreadable label set, unsupported provider, API error — is
        logged by the caller's wrapper and skipped because labels must never
        break a review.
        """
        provider = self.git_provider
        if not provider.is_supported("get_labels"):
            return
        current = provider.get_pr_labels(update=True)
        if current is None:
            # Same guard as set_review_labels: publish_labels replaces the
            # whole set, so an unreadable snapshot must skip the publish.
            _pr().get_logger().warning(
                f"{log_tag}: existing labels unreadable; skipping publish")
            return
        kept = [name for name in current
                if not str(name).lower().startswith(prefix)]
        desired = kept + [label]
        if sorted(desired) != sorted(current):
            provider.publish_labels(desired)
            _pr().get_logger().info(f"{log_tag}: published {label}")

    def _pr_size_counts(self) -> tuple:
        """``(changed_lines, num_files)`` for effort routing; None when unknown.

        Reads the PR payload attributes first (additions+deletions,
        changed_files — already fetched, no extra API call), then falls back
        to the diff file list for the count. A fully unknown size returns
        ``(None, None)`` so the preset picker cannot misclassify it.
        """
        lines = None
        files = None
        pr = getattr(self.git_provider, "pr", None)
        try:
            additions = getattr(pr, "additions", None)
            deletions = getattr(pr, "deletions", None)
            if additions is not None and deletions is not None:
                lines = int(additions) + int(deletions)
        except (TypeError, ValueError):
            lines = None
        try:
            changed = getattr(pr, "changed_files", None)
            if changed is not None:
                files = int(changed)
        except (TypeError, ValueError):
            files = None
        if files is None:
            try:
                count = len(self.git_provider.get_diff_files() or [])
                files = count if count > 0 else None
            except Exception:
                files = None
        if lines == 0 and files == 0:
            return None, None
        return lines, files

    def _maybe_apply_review_effort_label(self) -> None:
        """Sync the ``review-effort:*`` PR label to the PR-size effort band.

        Gated by the repo config's ``reviewEffortLabels`` (default off).
        The band comes from ``auto_effort_preset`` on the PR size — the same
        deterministic routing ``autoEffort`` uses — so the label describes
        the review depth actually applied. Unknown sizes fall back to
        ``moderate``. Best-effort like the merge-risk sync.
        """
        try:
            if getattr(self, "is_answer", False) or not _pr().get_settings().config.publish_output:
                return
            if self._repo_review_config().get("reviewEffortLabels") is not True:
                return
            lines, files = self._pr_size_counts()
            preset = repo_review_config.auto_effort_preset(lines, files)
            label = review_effort_label_for_preset(preset)
            self._sync_pr_label(REVIEW_EFFORT_LABEL_PREFIX, label,
                                "reviewEffortLabels")
        except Exception as e:
            _pr().get_logger().warning(
                f"reviewEffortLabels label update failed: {type(e).__name__}: {e}")

    def _maybe_append_pre_merge_checks(self, pr_review: str) -> str:
        """Append the ``preMergeChecks`` warning block to the review summary.

        Repo-config ``preMergeChecks`` names are matched (case-insensitive)
        against the PR's check runs / commit statuses via
        ``ci_feedback.match_pre_merge_checks``; any failing or unreported
        check produces a bounded ``### ⚠️ Pre-merge checks`` block. All-pass,
        unsupported providers and fetch failures return the input unchanged
        (fail-open, debug-logged only). Only runs when the review will be
        published and not in answer mode.
        """
        try:
            if getattr(self, "is_answer", False) or not _pr().get_settings().config.publish_output:
                return pr_review
            names = self._repo_review_config().get("preMergeChecks")
            if not isinstance(names, list) or not names:
                return pr_review
            fetch = getattr(self.git_provider, "get_pr_check_runs", None)
            if not callable(fetch):
                return pr_review
            payload = fetch() or {}
            results = ci_feedback.match_pre_merge_checks(
                names,
                payload.get("check_runs") if isinstance(payload, dict) else None,
                payload.get("statuses") if isinstance(payload, dict) else None)
            block = ci_feedback.format_pre_merge_block(results)
            if not block:
                return pr_review
            return f"{pr_review}\n\n{block}" if pr_review else block
        except Exception as e:
            _pr().get_logger().debug(
                f"preMergeChecks skipped: {type(e).__name__}: {e}")
            return pr_review

    def _load_dismissed_key_issues(self) -> list[dict]:
        """Return inline key issues whose threads indicate an eligible dismissal, newest first.

        Only threads PR-Agent verifiably opened count. Providers determine eligible dismissal statuses;
        Azure infers a decision from an explicit dismissal differing from its configured creation default.
        """
        cached = getattr(self, "_dismissed_key_issues_cache", None)
        if cached is not None:
            return cached
        dismissed = []
        try:
            for thread in self.git_provider._iter_review_threads():
                if (thread.status != "resolved" or thread.authored_by_agent is not True
                        or not KEY_ISSUE_LOCATION_MARKER_RE.search(thread.suggestion)):
                    continue
                finding = {"path": thread.file, "body": strip_markers(thread.suggestion).strip(),
                           "line_start": thread.start_line, "line_end": thread.end_line}
                # Comments published by this version embed the state finding id;
                # keeping it lets the resolved-findings section match the state
                # store exactly instead of relying on a body-fingerprint guess.
                marker = _FINDING_THREAD_MARKER_RE.search(thread.suggestion or "")
                if marker:
                    finding["thread_finding_id"] = marker.group(1).lower()
                replies = thread.text_replies()
                if replies:
                    finding["reply"] = replies[-1][1][:DISCUSSION_CONTEXT_MAX_MESSAGE_CHARS]
                dismissed.append(finding)
        except Exception as e:
            _pr().get_logger().warning(f"Could not read resolved key-issue threads, error: {e}")
            dismissed = []
        # Cached: _load_previous_findings_context and the resolved-findings
        # section both need this within one run, and the threads cannot change
        # mid-review.
        self._dismissed_key_issues_cache = dismissed
        return dismissed

    def _resolved_section_extras(self, state) -> list[dict]:
        """DISMISSED findings for the collapsed resolved-findings section.

        Findings a human resolved on an inline thread without a code fix are
        not in the state store (which only tracks ACTIVE/RESOLVED), so they
        are merged in as extra entries. Anything the new state still tracks
        as ACTIVE is excluded — it is not resolved.
        """
        try:
            active_ids = {
                finding.get("finding_id")
                for finding in ((state or {}).get("findings") or [])
                if isinstance(finding, dict) and finding.get("state") == "ACTIVE"
            }
            extras = []
            for dismissed in self._load_dismissed_key_issues():
                normalized = normalize_finding(dismissed)
                if normalized is None:
                    continue
                marker_id = str(dismissed.get("thread_finding_id") or "").strip().lower()
                if marker_id:
                    normalized["finding_id"] = marker_id
                if normalized["finding_id"] in active_ids:
                    continue
                normalized["state"] = "DISMISSED"
                extras.append(normalized)
            return extras
        except Exception as e:
            _pr().get_logger().warning(
                f"Resolved-findings extras skipped: {type(e).__name__}: {e}")
            return []

    @staticmethod
    def _review_finding_from_issue(issue: dict) -> dict | None:
        if not isinstance(issue, dict):
            return None
        path = str(issue.get("relevant_file") or issue.get("path") or "").strip()
        raw_content = issue.get("issue_content") or issue.get("body") or ""
        content = _SUGGESTION_FENCE_RE.sub("```text", str(raw_content).strip())
        header = str(issue.get("issue_header") or "").strip()
        if header.lower() == "possible bug":
            header = "Possible Issue"
        if not path or not content:
            return None

        finding = {
            "path": path,
            "body": f"**{header}**\n\n{content}" if header else content,
        }
        start = _as_line(issue.get("start_line"))
        if start is not None:
            end = _as_line(issue.get("end_line")) or start
            finding["line_start"] = start
            finding["line_end"] = max(start, end)
        return finding

    @classmethod
    def _review_findings_from_data(cls, data: dict) -> list[dict] | None:
        review = data.get("review")
        if not isinstance(review, dict):
            return None
        if "key_issues_to_review" not in review:
            return None
        issues = review["key_issues_to_review"]
        if not isinstance(issues, list):
            return None
        findings = []
        for issue in issues:
            finding = cls._review_finding_from_issue(issue)
            if finding is None:
                # A key issue without a file or a body cannot be tracked across runs, but the
                # review summary still renders it; dropping the entry keeps the lifecycle state
                # of every other finding instead of discarding the whole review.
                _pr().get_logger().debug("Skipping a key issue that carries no trackable location",
                                   artifact={"issue": issue})
                continue
            findings.append(finding)
        return findings

    def _review_head_sha(self) -> str:
        # Resolve the head commit through the provider's own hook, so the reviewer does not
        # need to know which field each API carries it in.
        get_head_sha = getattr(self.git_provider, "get_pr_head_sha", None)
        if callable(get_head_sha):
            head_sha = get_head_sha()
            if isinstance(head_sha, str) and head_sha:
                return head_sha

        last_commit = getattr(self.git_provider, "last_commit_id", None)
        if isinstance(last_commit, str):
            return last_commit
        for attribute in ("sha", "id"):
            value = getattr(last_commit, attribute, None)
            if isinstance(value, str):
                return value
        return ""

    def _review_run_id(self) -> str:
        try:
            value = self.git_provider.get_latest_commit_url()
        except Exception:
            return ""
        return value if isinstance(value, str) else ""

    def _review_changed_lines(self, previous_state) -> dict | None:
        """Head-side line ranges changed since the previous complete review.

        Backs ADDRESSED detection for findings the new review stopped
        reporting. Providers without ``get_changed_lines_since`` and any
        lookup failure return None, which resolves absent findings exactly
        as before — detection is advisory and never blocks the review.
        """
        try:
            last_run = (previous_state or {}).get("last_run")
            since_sha = last_run.get("head_sha") if isinstance(last_run, dict) else ""
            getter = getattr(self.git_provider, "get_changed_lines_since", None)
            if not since_sha or not callable(getter):
                return None
            lines = getter(str(since_sha))
            return lines if isinstance(lines, dict) else None
        except Exception as e:
            _pr().get_logger().warning(
                f"Addressed-finding detection unavailable; resolving without it: {e}")
            return None

    def _review_comment_max_chars(self) -> int | None:
        for attribute in ("max_comment_chars", "max_comment_length"):
            value = getattr(self.git_provider, attribute, None)
            if isinstance(value, int) and value > 0:
                update_suffix = f"\n\n#### (Review updated until commit {self._review_run_id()})\n"
                # The shared persistent publisher adds the full-review identity
                # before inserting the update suffix. Reserve both pieces so a
                # complete state marker remains inside the provider limit.
                identity_overhead = len(render_hidden_marker(PRReviewIdentity.REGULAR.value, self.git_provider)) + 2
                return value - len(update_suffix) - identity_overhead
        return None

    def _prepare_review_finding_state(self, data: dict) -> None:
        self._review_state_result = None
        self._review_state_blocked = False
        self._review_state_block_reason = None
        self._review_finding_previous_state = None
        self._review_state_preserved = False
        if not self._review_finding_state_enabled():
            return
        if not isinstance(data.get("review"), dict):
            self._review_state_blocked = True
            self._review_state_block_reason = _STATE_BLOCK_REVIEW_DATA
            _pr().get_logger().warning("Review data is invalid; preserving persistent finding state")
            return

        parsed = self._load_review_finding_state()
        if parsed is not None and parsed.valid:
            self._review_finding_previous_state = parsed.state
        if parsed is None and self._review_state_block_reason != _STATE_BLOCK_INVALID_MARKER:
            return
        current_findings = self._review_findings_from_data(data)
        if current_findings is None:
            self._review_state_blocked = True
            self._review_state_block_reason = _STATE_BLOCK_REVIEW_DATA
            _pr().get_logger().warning("Review finding data is invalid; skipping persistent state update")
            return
        incomplete_files = list(dict.fromkeys([*self.remaining_files_list, *self.partial_files_list]))
        if self._review_state_blocked:
            if self._review_state_block_reason == _STATE_BLOCK_INVALID_MARKER:
                self._review_state_result = reconcile_review_findings(
                    None,
                    current_findings,
                    allow_resolution=False,
                    excluded_files=incomplete_files,
                    head_sha=self._review_head_sha(),
                    run_id=self._review_run_id(),
                )
            return
        try:
            max_findings = int(_pr().get_settings().pr_reviewer.num_max_findings)
        except (TypeError, ValueError):
            max_findings = 0
        reported_issues = data["review"].get("key_issues_to_review")
        dropped_findings = (
            isinstance(reported_issues, list)
            and len(current_findings) < len(reported_issues)
        )
        if self.review_all_issues is not None:
            current_findings, dropped_findings = self._chunked_findings_for_state(
                current_findings, parsed.state)
        allow_resolution = (
            bool(self.prediction)
            and not bool(getattr(self.incremental, "is_incremental", False))
            # A merged result with failed chunks is still partial, even when chunking left
            # no additional token-budget files to report.
            and not bool(self.review_failed_chunk_count)
            and not bool(incomplete_files)
            and parsed.valid
            and current_findings is not None
            # a dropped finding is not an absent one, so this run cannot resolve anything
            and not dropped_findings
            and (
                len(current_findings) < max_findings
                # a chunked review that reached the limit is complete unless a chunk stopped at it
                if self.review_chunk_hit_limit is None
                else not self.review_chunk_hit_limit
            )
        )
        result = reconcile_review_findings(
            parsed.state,
            current_findings,
            allow_resolution=allow_resolution,
            excluded_files=incomplete_files,
            head_sha=self._review_head_sha(),
            run_id=self._review_run_id(),
            # The fingerprint feeds the skip-unchanged gate, so it is only
            # recorded after a complete review; partial/blocked updates pass
            # None and the previous fingerprint is preserved.
            review_fingerprint=(
                getattr(self, "_review_fingerprint", None) if allow_resolution else None),
            # Only a complete review may mark findings addressed; the delta
            # lookup is skipped entirely otherwise to bound provider calls.
            changed_lines=(
                self._review_changed_lines(parsed.state) if allow_resolution else None),
        )
        if parsed.state is not None or result.changed:
            self._review_state_result = result
