from github import GithubException
from requests.exceptions import RequestException

from pr_agent.log import get_logger

from ._cache import _next_page_url


class CheckRunsApproveMixin:
    @staticmethod
    def _check_run_name(name: str) -> str:
        return f"PR Agent - {name.capitalize()}"

    def _publish_check_run(self, text: str, name: str) -> bool:
        check_run_name = self._check_run_name(name)
        summary = text.split("\n\n")[0] if "\n\n" in text else text[:200]
        summary = summary.strip(" #")
        # GitHub Checks API limits: text 65535 chars, summary 65535 chars
        max_text = 65535
        if len(text) > max_text:
            text = text[:max_text]
        body = {
            "status": "completed",
            "conclusion": "neutral",
            "output": {
                "title": check_run_name,
                "summary": summary[:300],
                "text": text,
            },
        }
        if self._upsert_check_run(name, body):
            self._check_runs_in_progress.discard(name)
            self._check_run_base_summaries.pop(name, None)
            self._check_runs_progress_blocked.discard(name)
            return True
        return False

    def start_check_run(self, name: str, summary: str) -> bool:
        """Open the tool's check run as in_progress before it has any output to publish.

        Automatic commands publish no progress comment, so this is the first sign that the
        pull request was picked up. `_publish_check_run` completes the same run in place.
        """
        body = {
            "status": "in_progress",
            "output": {"title": self._check_run_name(name), "summary": summary[:300]},
        }
        if self._upsert_check_run(name, body):
            self._check_runs_in_progress.add(name)
            self._check_run_base_summaries[name] = summary
            # A reopened run starts fresh: a progress write that failed for the previous
            # run of this name must not block the new one.
            self._check_runs_progress_blocked.discard(name)
            return True
        return False

    def update_check_run_progress(self, line: str) -> bool:
        """Append a progress line to every in-progress check run's output summary.

        The run keeps its ``in_progress`` status; GitHub allows repeated output PATCHes.
        Returns True when at least one run was updated. With no run in progress (manual
        commands, or check runs disabled) this is a no-op returning False.
        """
        updated = False
        for name in list(self._check_runs_in_progress - self._check_runs_progress_blocked):
            base = self._check_run_base_summaries.get(name, "")
            summary = f"{base} {line}".strip() if line else base
            body = {"output": {"title": self._check_run_name(name), "summary": summary[:300]}}
            run_id = self._check_run_ids[name]
            try:
                # PATCH only: the create fallback in _upsert_check_run would open a second run
                # and leave this one in_progress forever.
                self.pr._requester.requestJsonAndCheck(
                    "PATCH", f"{self.base_url}/repos/{self.repo}/check-runs/{run_id}", input=body)
                updated = True
            except (GithubException, RequestException) as e:
                get_logger().warning(f"Failed to update check run {run_id} progress, error: {e}")
                # Stop retrying a run whose progress write keeps failing, but keep it in
                # _check_runs_in_progress: finish_check_run completes runs by that
                # membership, so a failed progress write must not strand the run.
                self._check_runs_progress_blocked.add(name)
        return updated

    def finish_check_run(self, name: str, conclusion: str, summary: str) -> bool:
        """Complete a check run opened by `start_check_run` that no tool completed.

        A no-op when the tool already published its output to the run, so its conclusion
        and text are kept. Otherwise the run would stay in_progress on the commit forever.
        """
        if name not in self._check_runs_in_progress:
            return False
        body = {
            "status": "completed",
            "conclusion": conclusion,
            "output": {"title": self._check_run_name(name), "summary": summary[:300]},
        }
        if self._upsert_check_run(name, body):
            self._check_runs_in_progress.discard(name)
            self._check_run_base_summaries.pop(name, None)
            self._check_runs_progress_blocked.discard(name)
            return True
        return False

    def publish_commit_status(self, state: str, context: str, description: str) -> bool:
        """Create a commit status on the PR head SHA via the Statuses API (P1-4).

        Unlike check runs, each call appends a new status under ``context``;
        GitHub shows the latest one. Returns True when the status was
        accepted; failures are logged and return False so a status write can
        never break the review that triggered it.
        """
        if not self.repo:
            get_logger().warning("Cannot publish commit status without a repository")
            return False
        head_sha = self.get_pr_head_sha()
        if not head_sha:
            last_commit = getattr(self, "last_commit_id", None)
            head_sha = getattr(last_commit, "sha", "") or ""
        if not head_sha:
            get_logger().warning("Cannot publish commit status without a head SHA")
            return False
        body = {
            "state": state,
            "context": context,
            # The Statuses API rejects descriptions longer than 140 characters.
            "description": (description or "")[:140],
        }
        try:
            target_url = self.get_pr_url()
            if isinstance(target_url, str) and target_url:
                body["target_url"] = target_url
        except Exception:
            pass
        try:
            self.pr._requester.requestJsonAndCheck(
                "POST",
                f"{self.base_url}/repos/{self.repo}/statuses/{head_sha}",
                input=body,
            )
            return True
        except (GithubException, RequestException) as e:
            get_logger().warning(
                f"Failed to publish commit status '{context}' on {head_sha}, error: {e}")
            return False

    def _upsert_check_run(self, name: str, body: dict) -> bool:
        """Update the `PR Agent - {Name}` check run on the head commit, creating it if absent."""
        if not getattr(self, 'last_commit_id', None):
            get_logger().error("Cannot publish check run without a commit SHA")
            return False
        check_run_name = self._check_run_name(name)
        create_body = {"name": check_run_name, "head_sha": self.last_commit_id.sha, **body}
        update_body = body
        existing_id = self._check_run_ids.get(name)
        if not existing_id:
            existing_id = self._find_existing_check_run(check_run_name, self.last_commit_id.sha)
        if existing_id:
            try:
                self.pr._requester.requestJsonAndCheck(
                    "PATCH",
                    f"{self.base_url}/repos/{self.repo}/check-runs/{existing_id}",
                    input=update_body,
                )
                self._check_run_ids[name] = existing_id
                return True
            except (GithubException, RequestException) as e:
                get_logger().warning(f"Failed to update check run {existing_id}, creating new one, error: {e}")
        try:
            headers, data = self.pr._requester.requestJsonAndCheck(
                "POST",
                f"{self.base_url}/repos/{self.repo}/check-runs",
                input=create_body,
            )
            self._check_run_ids[name] = data["id"]
            return True
        except (GithubException, RequestException, KeyError, TypeError) as e:
            # TypeError: PyGithub decodes an empty response body to None, so subscripting the
            # created check run is a body problem rather than a failed request.
            get_logger().warning(f"Failed to create check run, error: {e}")
            return False

    def _find_existing_check_run(self, check_run_name: str, head_sha: str) -> int | None:
        pr = getattr(self, 'pr', None)
        if not pr:
            return None
        url = f"{self.base_url}/repos/{self.repo}/commits/{head_sha}/check-runs"
        parameters = {"check_name": check_run_name}
        while url:
            try:
                headers, data = pr._requester.requestJsonAndCheck("GET", url, parameters=parameters)
            except (GithubException, RequestException) as e:
                get_logger().warning(f"Failed to look up existing check runs, error: {e}")
                return None
            try:
                for run in data.get("check_runs", []):
                    if run.get("name") == check_run_name:
                        return run["id"]
            except (KeyError, TypeError, AttributeError) as e:
                get_logger().warning(f"Failed to read the check runs payload, error: {e}")
                return None
            url = _next_page_url(headers)
            parameters = None  # Use the filter embedded in the next-page URL.
        return None

    def auto_approve(self) -> bool:
        try:
            res = self.pr.create_review(event="APPROVE")
            if res.state == "APPROVED":
                return True
            return False
        except (GithubException, RequestException, AttributeError) as e:
            get_logger().exception(f"Failed to auto-approve, error: {e}")
            return False

    def approve_pull_request(self, body: str = "") -> bool:
        """Approve via POST /repos/{owner}/{repo}/pulls/{n}/reviews (event=APPROVE).

        ``body`` becomes the approval review's comment, which is how the
        auto-approve policy explains itself on the PR. Returns False on any
        API failure - including GitHub rejecting an approval on a PR the App
        itself authored.
        """
        try:
            kwargs = {"event": "APPROVE"}
            if body:
                kwargs["body"] = body
            res = self.pr.create_review(**kwargs)
            return getattr(res, "state", None) == "APPROVED"
        except (GithubException, RequestException, AttributeError) as e:
            get_logger().exception(f"Failed to approve pull request, error: {e}")
            return False
