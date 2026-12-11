"""Command-input helpers: incremental parsing, user answers, incremental
gate and review labels. Patched symbols resolve via ``_pr()``."""

import datetime

from pr_agent.algo.utils import is_value_no
from pr_agent.git_providers.git_provider import IncrementalPR


def _pr():
    """Root pr_reviewer namespace: patched symbols resolve at call time."""
    from pr_agent.tools import pr_reviewer as _ns

    return _ns


class InputsMixin:
    def parse_incremental(self, args: list[str]):
        is_incremental = False
        if args and len(args) >= 1:
            arg = args[0]
            if arg == "-i":
                is_incremental = True
        incremental = IncrementalPR(is_incremental)
        return incremental

    def _get_user_answers(self) -> tuple[str, str]:
        """
        Retrieves the newest question and any answer posted after it from pull-request comments.

        Returns:
            A tuple containing the question and answer strings.
        """
        question_str = ""
        answer_str = ""

        if self.is_answer and self.git_provider.is_supported("get_issue_comments"):
            # __init__ already raises when is_answer is True and this is unsupported, so
            # this repeats that check locally rather than relying on the caller for it.
            newest_first = self.git_provider.get_issue_comments_newest_first()

            for message in newest_first:
                if "Questions to better understand the PR:" in message.body:
                    question_str = message.body
                    break
                if not answer_str and '/answer' in message.body:
                    answer_str = message.body

        return question_str, answer_str

    def _can_run_incremental_review(self) -> bool:
        """
        Checks if we can run incremental review according the various configurations and previous review.
        """
        # checking if running is auto mode but there are no new commits
        if self.is_auto and not self.incremental.first_new_commit_sha:
            _pr().get_logger().info(f"Incremental review is enabled for {self.pr_url} but there are no new commits")
            return False

        if not hasattr(self.git_provider, "get_incremental_commits"):
            _pr().get_logger().info(f"Incremental review is not supported for {_pr().get_settings().config.git_provider}")
            return False
        if self.incremental.commits_range is None:
            _pr().get_logger().info(
                f"Incremental review not initialized for {_pr().get_settings().config.git_provider}; "
                f"falling back to full review."
            )
            self.incremental.is_incremental = False
            return False
        # checking if there are enough commits to start the review
        num_new_commits = len(self.incremental.commits_range)
        num_commits_threshold = _pr().get_settings().pr_reviewer.minimal_commits_for_incremental_review
        not_enough_commits = num_new_commits < num_commits_threshold
        # checking if the commits are not too recent to start the review
        recent_commits_threshold = (
            datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
            - datetime.timedelta(minutes=_pr().get_settings().pr_reviewer.minimal_minutes_for_incremental_review)
        )
        last_seen_commit_date = (
            self.incremental.last_seen_commit.commit.author.date if self.incremental.last_seen_commit else None
        )
        # PyGithub returns timezone-aware UTC commit dates; the threshold below is a
        # naive datetime. Normalize to naive UTC so the comparison cannot raise
        # TypeError, matching how the GitLab and Azure providers emit commit dates.
        if last_seen_commit_date is not None and last_seen_commit_date.tzinfo is not None:
            last_seen_commit_date = last_seen_commit_date.astimezone(datetime.UTC).replace(tzinfo=None)
        all_commits_too_recent = (
            last_seen_commit_date > recent_commits_threshold if self.incremental.last_seen_commit else False
        )
        # check all the thresholds or just one to start the review
        condition = any if _pr().get_settings().pr_reviewer.require_all_thresholds_for_incremental_review else all
        if condition((not_enough_commits, all_commits_too_recent)):
            _pr().get_logger().info(
                f"Incremental review is enabled for {self.pr_url} but didn't pass the threshold check to run:"
                f"\n* Number of new commits = {num_new_commits} (threshold is {num_commits_threshold})"
                f"\n* Last seen commit date = {last_seen_commit_date} (threshold is {recent_commits_threshold})"
            )
            return False
        return True

    def set_review_labels(self, data):
        if not _pr().get_settings().config.publish_output:
            return

        if not _pr().get_settings().pr_reviewer.require_estimate_effort_to_review:
            _pr().get_settings().pr_reviewer.enable_review_labels_effort = False # we did not generate this output
        if not _pr().get_settings().pr_reviewer.require_security_review:
            _pr().get_settings().pr_reviewer.enable_review_labels_security = False # we did not generate this output

        if ((_pr().get_settings().pr_reviewer.enable_review_labels_security or
                _pr().get_settings().pr_reviewer.enable_review_labels_effort) and
                self.git_provider.is_supported("get_labels")):
            try:
                review_labels = []
                has_valid_security_verdict = False
                if _pr().get_settings().pr_reviewer.enable_review_labels_effort:
                    estimated_effort = data['review'].get('estimated_effort_to_review_[1-5]')
                    estimated_effort_number = None
                    if estimated_effort is None:
                        _pr().get_logger().warning("Missing estimated_effort_to_review_[1-5] in review data")
                    elif isinstance(estimated_effort, str):
                        try:
                            estimated_effort_number = int(estimated_effort.split(',')[0])
                        except ValueError:
                            _pr().get_logger().warning(f"Invalid estimated_effort value: {estimated_effort}")
                    elif isinstance(estimated_effort, int):
                        estimated_effort_number = estimated_effort
                    else:
                        _pr().get_logger().warning(f"Unexpected type for estimated_effort: {type(estimated_effort)}")
                    if estimated_effort_number is not None:
                        estimated_effort_number = max(1, min(5, int(estimated_effort_number)))
                        review_labels.append(f'Review effort {estimated_effort_number}/5')
                if (
                        _pr().get_settings().pr_reviewer.enable_review_labels_security
                        and _pr().get_settings().pr_reviewer.require_security_review
                    ):
                    security_concerns = data['review'].get('security_concerns')
                    if security_concerns is None:
                        _pr().get_logger().warning("Missing security_concerns in review data")
                    else:
                        has_valid_security_verdict = True
                        if not is_value_no(security_concerns):
                            review_labels.append('Possible security concern')

                current_labels = self.git_provider.get_pr_labels(update=True)
                if current_labels is None:
                    # The read failed with no snapshot to fall back on. publish_labels
                    # replaces the whole set, so publishing would delete human labels.
                    _pr().get_logger().error(
                        "Skipping review label publish: existing labels could not be read, "
                        "and publishing would remove them")
                    return
                if not current_labels:
                    current_labels = []
                _pr().get_logger().debug(f"Current labels:\n{current_labels}")
                if current_labels:
                    current_labels_filtered = [label for label in current_labels if
                                               (not label.lower().startswith('review effort') and
                                                not (label.lower().startswith(
                                                    'possible security concern') and has_valid_security_verdict))]
                else:
                    current_labels_filtered = []
                new_labels = review_labels + current_labels_filtered
                if (current_labels or review_labels) and sorted(new_labels) != sorted(current_labels):
                    _pr().get_logger().info(f"Setting review labels:\n{review_labels + current_labels_filtered}")
                    self.git_provider.publish_labels(new_labels)
                else:
                    _pr().get_logger().info(f"Review labels are already set:\n{review_labels + current_labels_filtered}")
            except Exception as e:
                _pr().get_logger().error(f"Failed to set review labels, error: {e}")
