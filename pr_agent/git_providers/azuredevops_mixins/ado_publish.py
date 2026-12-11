from __future__ import annotations

from pr_agent.algo.comment_identity import PRDescriptionHeader
from pr_agent.algo.utils import find_line_number_of_relevant_line_in_file
from pr_agent.config_loader import get_settings, get_verbosity_level
from pr_agent.log import get_logger

from .ado_shared import MAX_PR_DESCRIPTION_AZURE_LENGTH

try:
    # noinspection PyUnresolvedReferences
    from azure.devops.released.git import Comment, CommentThread, GitPullRequest
except ImportError:
    pass


class PublishMixin:
    def edit_comment(self, comment: Comment, body: str):
        try:
            self.azure_devops_client.update_comment(
                repository_id=self.repo_slug,
                pull_request_id=self.pr_num,
                thread_id=comment.thread_id,
                comment_id=comment.id,
                comment=Comment(content=body),
                project=self.workspace_slug,
            )
            self._threads_cache = None
            return True
        except Exception as e:
            get_logger().exception(f"Failed to edit comment, error: {e}")
            return False

    def remove_comment(self, comment: Comment):
        try:
            self.azure_devops_client.delete_comment(
                repository_id=self.repo_slug,
                pull_request_id=self.pr_num,
                thread_id=comment.thread_id,
                comment_id=comment.id,
                project=self.workspace_slug,
            )
            self._threads_cache = None
        except Exception as e:
            get_logger().exception(f"Failed to remove comment, error: {e}")

    def publish_labels(self, pr_types):
        try:
            for pr_type in pr_types:
                self.azure_devops_client.create_pull_request_label(
                    label={"name": pr_type},
                    project=self.workspace_slug,
                    repository_id=self.repo_slug,
                    pull_request_id=self.pr_num,
                )
        except Exception as e:
            get_logger().warning(f"Failed to publish labels, error: {e}")

    def get_pr_labels(self, update=False):
        try:
            labels = self.azure_devops_client.get_pull_request_labels(
                project=self.workspace_slug,
                repository_id=self.repo_slug,
                pull_request_id=self.pr_num,
            )
            return [label.name for label in labels]
        except Exception as e:
            get_logger().exception(f"Failed to get labels, error: {e}")
            return []

    def publish_comment(self, pr_comment: str, is_temporary: bool = False, thread_context=None) -> Comment:
        if is_temporary and not get_settings().config.publish_output_progress:
            get_logger().debug(f"Skipping publish_comment for temporary comment: {pr_comment}")
            return None
        comment = Comment(content=pr_comment)

        status = get_settings().azure_devops.get("default_comment_status", "closed")
        thread = CommentThread(comments=[comment], thread_context=thread_context, status=status)
        thread_response = self.azure_devops_client.create_thread(
            comment_thread=thread,
            project=self.workspace_slug,
            repository_id=self.repo_slug,
            pull_request_id=self.pr_num,
        )
        self._threads_cache = None
        created_comment = thread_response.comments[0]
        created_comment.thread_id = thread_response.id
        if is_temporary:
            self.temp_comments.append(created_comment)
        return created_comment

    def publish_description(self, pr_title: str, pr_body: str) -> None:
        if len(pr_body) > MAX_PR_DESCRIPTION_AZURE_LENGTH:

            usage_guide_text='<details> <summary><strong>✨ Describe tool usage guide:</strong></summary><hr>'
            ind = pr_body.find(usage_guide_text)
            if ind != -1:
                pr_body = pr_body[:ind]

            if len(pr_body) > MAX_PR_DESCRIPTION_AZURE_LENGTH:
                changes_walkthrough_text = PRDescriptionHeader.FILE_WALKTHROUGH.value
                ind = pr_body.find(changes_walkthrough_text)
                if ind != -1:
                    pr_body = pr_body[:ind]

            if len(pr_body) > MAX_PR_DESCRIPTION_AZURE_LENGTH:
                trunction_message = " ... (description truncated due to length limit)"
                pr_body = pr_body[:MAX_PR_DESCRIPTION_AZURE_LENGTH - len(trunction_message)] + trunction_message
                get_logger().warning("PR description was truncated due to length limit")
        try:
            updated_pr = GitPullRequest()
            if pr_title is not None:
                updated_pr.title = pr_title
            updated_pr.description = pr_body
            self.azure_devops_client.update_pull_request(
                project=self.workspace_slug,
                repository_id=self.repo_slug,
                pull_request_id=self.pr_num,
                git_pull_request_to_update=updated_pr,
            )
        except Exception as e:
            get_logger().exception(
                f"Could not update pull request {self.pr_num} description: {e}"
            )
            raise

    def remove_initial_comment(self):
        try:
            for comment in self.temp_comments:
                self.remove_comment(comment)
        except Exception as e:
            get_logger().exception(f"Failed to remove temp comments, error: {e}")

    def publish_inline_comment(self, body: str, relevant_file: str, relevant_line_in_file: str,
                               original_suggestion=None):
        self.publish_inline_comments([self.create_inline_comment(body, relevant_file, relevant_line_in_file)])

    def create_inline_comment(self, body: str, relevant_file: str, relevant_line_in_file: str,
                              absolute_position: int = None):
        clean_relevant_file = relevant_file.strip().strip("`").strip() if isinstance(relevant_file, str) else ""
        resolved_file = self._resolve_diff_file_path(clean_relevant_file)
        lookup_file = resolved_file or clean_relevant_file
        position, absolute_position = find_line_number_of_relevant_line_in_file(self.get_diff_files(),
                                                                                lookup_file,
                                                                                relevant_line_in_file,
                                                                                absolute_position)
        if position == -1:
            if get_verbosity_level() >= 2:
                get_logger().info(f"Could not find position for {relevant_file} {relevant_line_in_file}")
            subject_type = "FILE"
        else:
            subject_type = "LINE"
        return dict(
            body=body,
            path=resolved_file,
            relevant_file=clean_relevant_file,
            position=position,
            absolute_position=absolute_position,
            subject_type=subject_type,
        )

    def publish_inline_comments(self, comments: list[dict], disable_fallback: bool = False):
            overall_success = True
            for comment in comments:
                if not comment:
                    continue
                # Reset the name for each comment, including failures during lookup.
                relevant_file = "unknown file"
                try:
                    relevant_file = comment.get("path") or comment.get("relevant_file") or "unknown file"
                    comment_body = comment["body"]
                    thread_context = None
                    if comment.get("path"):
                        thread_context = {"filePath": relevant_file}
                        if comment.get("subject_type", "LINE") == "LINE":
                            thread_context["rightFileStart"] = {
                                "line": comment["absolute_position"],
                                "offset": comment["position"],
                            }
                            thread_context["rightFileEnd"] = {
                                "line": comment["absolute_position"],
                                "offset": comment["position"],
                            }
                        body = comment_body
                    else:
                        relevant_file = relevant_file.replace("`", "")
                        get_logger().warning(f"Could not match '{relevant_file}' to a file in the PR diff, "
                                             f"publishing the comment as a PR-level comment")
                        body = (f"`{relevant_file}` - could not be anchored to a file in the PR diff\n\n"
                                f"{comment_body}")
                    self.publish_comment(body, thread_context=thread_context)
                    if get_verbosity_level() >= 2:
                        get_logger().info(
                            f"Published code suggestion on {self.pr_num} at {relevant_file}"
                        )
                except Exception as e:
                    get_logger().error(
                        f"Azure DevOps failed to publish code suggestion on {self.pr_num} at "
                        f"{relevant_file}, error: {e}")
                    overall_success = False
            return overall_success
