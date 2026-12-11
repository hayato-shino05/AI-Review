import re

from pr_agent.algo.comment_identity import (
    PRCodeSuggestionsIdentity,
    add_comment_identity,
    comment_matches_identity,
    hidden_marker_forms,
)
from pr_agent.algo.run_details import record_command_failure
from pr_agent.algo.utils import get_suggestion_fence
from pr_agent.config_loader import get_settings, get_verbosity_level
from pr_agent.git_providers.git_provider import GitProvider
from pr_agent.log import get_logger
from pr_agent.tools.progress_comment import (
    edit_comment_safely,
    supports_editable_progress_comment,
)


def _supports_code_suggestion_state(git_provider) -> bool:
    supports = getattr(git_provider, "supports_code_suggestion_state", None)
    return callable(supports) and bool(supports())


def _supports_persistent_progress_comment(git_provider) -> bool:
    """Whether a published progress comment can later be edited in place or removed.

    Hosted providers turn the progress note into the final suggestions comment (edit it) or
    delete it on failure or cancellation, so publishing it up front is worthwhile. Output-only
    providers (plain-diff) write every non-temporary comment straight through to their output
    and can do neither; persisting the progress there would leak a stale "Preparing
    suggestions..." document ahead of the final result.
    """
    return supports_editable_progress_comment(git_provider)


def _edit_comment_safely(git_provider, comment, body: str) -> bool:
    return edit_comment_safely(git_provider, comment, body, label="code suggestions")


class PublishingMixin:
    @staticmethod
    def publish_persistent_comment_with_history(git_provider: GitProvider,
                                                pr_comment: str,
                                                initial_header: str,
                                                update_header: bool = True,
                                                name='review',
                                                final_update_message=True,
                                                max_previous_comments=4,
                                                progress_response=None,
                                                only_fold=False,
                                                identity_marker: str | None = None,
                                                legacy_initial_header: str | None = None,
                                                as_thread: bool = False):
        def _edit_comment(comment, body: str):
            if not _edit_comment_safely(git_provider, comment, body):
                raise RuntimeError("Failed to edit code suggestions comment")
            return True

        def _clean_up_progress_note(
            message: str = "Code suggestions published in the persistent thread above.",
        ) -> bool:
            if not progress_response:
                return True
            _edit_comment_safely(git_provider, progress_response, message)
            try:
                git_provider.remove_comment(progress_response)
            except Exception as remove_error:
                get_logger().warning(f"Failed to remove progress note: {remove_error}")
                return False
            return True

        def _publish_persistent_update_failure():
            record_command_failure()
            failure_message = (
                f"The persistent {name} update could not be confirmed. "
                f"Check the existing {name} before retrying."
            )
            _clean_up_progress_note(failure_message)
            failure_body = f"⚠️ {failure_message}"
            try:
                return git_provider.publish_comment(
                    failure_body,
                    **({"as_thread": True} if as_thread else {}),
                )
            except Exception as error:
                get_logger().exception(
                    f"Failed to publish persistent update failure, error: {error}"
                )
                return None

        def _update_existing_comment(comment, body: str):
            try:
                _edit_comment(comment, body)
            except Exception as error:
                get_logger().exception(
                    f"Failed to update persistent {name} comment, error: {error}"
                )
                return _publish_persistent_update_failure()
            return comment

        if hasattr(git_provider, '_publish_check_run') and get_settings().github.publish_as_check_run:
            if git_provider._publish_check_run(pr_comment, name):
                return progress_response if _clean_up_progress_note() else None

        if _supports_code_suggestion_state(git_provider) and max_previous_comments <= 0:
            result = GitProvider.publish_persistent_comment_full(
                git_provider,
                pr_comment,
                initial_header,
                update_header,
                name,
                final_update_message,
                as_thread=as_thread,
                identity_marker=identity_marker,
                legacy_initial_header=legacy_initial_header,
                fallback_on_error=False,
            )
            if result is not None:
                _clean_up_progress_note("Code suggestions updated in the persistent thread above.")
                return result
            return _publish_persistent_update_failure()

        def _extract_link(comment_text: str):
            match = re.search(r"<!--\s*([0-9a-fA-F]{7,40})\s*-->", comment_text)

            up_to_commit_txt = ""
            if match:
                up_to_commit_txt = f" up to commit {match.group(1)}"
            return up_to_commit_txt

        def _comment_body(comment) -> str:
            body = getattr(comment, "body", None)
            if body is None and isinstance(comment, dict):
                body = comment.get("body")
            return body if isinstance(body, str) else ""

        def _is_legacy_suggestions_comment(comment_text: str) -> bool:
            if not legacy_initial_header or not comment_text.startswith(f"{legacy_initial_header}\n"):
                return False
            table_index = comment_text.find("<table>")
            if table_index == -1:
                return False
            return bool(
                re.search(
                    r"<!--\s*[0-9a-fA-F]{7,40}\s*-->",
                    comment_text[len(legacy_initial_header):table_index],
                )
            )

        def _without_heading(comment_text: str) -> str:
            if comment_text.startswith(initial_header):
                comment_text = comment_text[len(initial_header):].lstrip("\n")
            for marker in hidden_marker_forms(identity_marker) if identity_marker else ():
                if comment_text.startswith(marker):
                    comment_text = comment_text[len(marker):].lstrip("\n")
            return comment_text.strip()

        def _with_identity(comment_text: str) -> str:
            return add_comment_identity(comment_text, identity_marker, git_provider)

        history_header = "#### Previous suggestions\n"
        last_commit_num = git_provider.get_latest_commit_url().split('/')[-1][:7]
        if only_fold: # A user clicked on the 'self-review' checkbox
            text = get_settings().pr_code_suggestions.code_suggestions_self_review_text
            latest_suggestion_header = f"\n\n- [x]  {text}"
        else:
            latest_suggestion_header = f"Latest suggestions up to {last_commit_num}"
        latest_commit_html_comment = f"<!-- {last_commit_num} -->"
        new_suggestion_table = _without_heading(pr_comment)

        if max_previous_comments > 0:
            try:
                comment = None
                legacy_comment = None
                for candidate in git_provider.get_issue_comments_newest_first():
                    body = _comment_body(candidate)
                    if identity_marker:
                        if comment_matches_identity(body, identity_marker):
                            comment = candidate
                            break
                        if legacy_comment is None and _is_legacy_suggestions_comment(body):
                            legacy_comment = candidate
                    elif comment_matches_identity(body, initial_header):
                        comment = candidate
                        break
                if comment is None and identity_marker:
                    comment = legacy_comment
                if comment:
                    prev_suggestions = _comment_body(comment)
                    comment_url = git_provider.get_comment_url(comment)

                    if history_header.strip() not in prev_suggestions:
                        # no history section
                        # extract everything between <table> and </table> in comment.body including <table> and </table>
                        table_index = prev_suggestions.find("<table>")
                        if table_index == -1:
                            pr_comment_updated = _with_identity(
                                f"{initial_header}\n\n{latest_commit_html_comment}\n\n"
                                f"{new_suggestion_table}\n\n"
                            )
                            updated_comment = _update_existing_comment(comment, pr_comment_updated)
                            if updated_comment is not comment:
                                return updated_comment
                            _clean_up_progress_note()
                            return comment
                        # find http link from comment.body[:table_index]
                        up_to_commit_txt = _extract_link(prev_suggestions[:table_index])
                        prev_suggestion_table = prev_suggestions[
                                                table_index:prev_suggestions.rfind("</table>") + len("</table>")]

                        tick = "✅ " if "✅" in prev_suggestion_table else ""
                        # surround with details tag
                        prev_suggestion_table = (
                            f"<details><summary>{tick}{name.capitalize()}{up_to_commit_txt}</summary>\n"
                            f"<br>{prev_suggestion_table}\n\n</details>"
                        )

                        pr_comment_updated = _with_identity(
                            f"{initial_header}\n\n{latest_commit_html_comment}\n\n"
                            f"{latest_suggestion_header}\n\n{new_suggestion_table}\n\n___\n\n"
                            f"{history_header}{prev_suggestion_table}\n"
                        )
                    else:
                        # get the text of the previous suggestions until the latest commit
                        sections = prev_suggestions.split(history_header.strip())
                        latest_table = sections[0].strip()
                        prev_suggestion_table = sections[1].replace(history_header, "").strip()

                        # get text after the latest_suggestion_header in comment.body
                        table_ind = latest_table.find("<table>")
                        up_to_commit_txt = _extract_link(latest_table[:table_ind])

                        latest_table = latest_table[table_ind:latest_table.rfind("</table>") + len("</table>")]
                        # enforce max_previous_comments
                        count = prev_suggestions.count(f"\n<details><summary>{name.capitalize()}")
                        count += prev_suggestions.count(f"\n<details><summary>✅ {name.capitalize()}")
                        if count >= max_previous_comments:
                            # remove the oldest suggestion. Entries gain a "✅ " prefix once they are
                            # applied, so match both forms, the same way the count above does. An
                            # unticked-only rfind() matches no entry when all of them are applied and
                            # returns -1, which chops the closing tag; when a newer unticked entry is
                            # present it matches that one instead and discards the whole history.
                            oldest_entry = max(
                                prev_suggestion_table.rfind(f"<details><summary>{name.capitalize()} up to commit"),
                                prev_suggestion_table.rfind(
                                    f"<details><summary>✅ {name.capitalize()} up to commit"),
                            )
                            if oldest_entry != -1:
                                prev_suggestion_table = prev_suggestion_table[:oldest_entry]

                        tick = "✅ " if "✅" in latest_table else ""
                        # Add to the prev_suggestions section
                        last_prev_table = (
                            f"\n<details><summary>{tick}{name.capitalize()}{up_to_commit_txt}</summary>\n"
                            f"<br>{latest_table}\n\n</details>"
                        )
                        prev_suggestion_table = last_prev_table + "\n" + prev_suggestion_table

                        pr_comment_updated = _with_identity(
                            f"{initial_header}\n\n{latest_commit_html_comment}\n\n"
                            f"{latest_suggestion_header}\n\n{new_suggestion_table}\n\n"
                            f"___\n\n{history_header}\n{prev_suggestion_table}\n"
                        )

                    get_logger().info(f"Persistent mode - updating comment {comment_url} to latest {name} message")
                    updated_comment = _update_existing_comment(comment, pr_comment_updated)
                    if updated_comment is not comment:
                        return updated_comment
                    _clean_up_progress_note()
                    return comment
            except Exception as e:
                get_logger().exception(f"Failed to update persistent review, error: {e}")
                pass

        # if we are here, we did not find a previous comment to update
        pr_comment = _with_identity(
            f"{initial_header}\n\n{latest_commit_html_comment}\n\n"
            f"{new_suggestion_table}\n\n"
        )
        if progress_response:
            if not _edit_comment_safely(git_provider, progress_response, pr_comment):
                new_comment = git_provider.publish_comment(
                    pr_comment,
                    **({"as_thread": True} if as_thread else {}),
                )
                if new_comment is not None:
                    try:
                        git_provider.remove_comment(progress_response)
                    except Exception as remove_error:
                        get_logger().warning(f"Failed to remove progress note: {remove_error}")
            else:
                new_comment = progress_response
        else:
            new_comment = git_provider.publish_comment(pr_comment, **({"as_thread": True} if as_thread else {}))
        return new_comment


    async def push_inline_code_suggestions(self, data, include_coverage_footer: bool = True) -> None:
        code_suggestions = []
        artifact_suggestions = []
        fallback_comments = []
        artifact_batch_published = False
        coverage_footer = self._get_suggestions_coverage_footer() if include_coverage_footer else ""
        supports_suggestions_artifact = self.git_provider.supports_code_suggestions_artifact() is True

        if not data['code_suggestions']:
            get_logger().info('No suggestions found to improve this PR.')
            empty_coverage_footer = (self._get_suggestions_coverage_footer(suggestions_present=False)
                                     if include_coverage_footer else "")
            no_suggestions_message = ("No suggestions found in the successfully analyzed chunks."
                                      if empty_coverage_footer else "No suggestions found to improve this PR.")
            pr_body = no_suggestions_message + empty_coverage_footer
            if self.progress_response:
                if not _edit_comment_safely(self.git_provider, self.progress_response, pr_body):
                    self.git_provider.publish_comment(pr_body)
            else:
                self.git_provider.publish_comment(pr_body)
            return

        for d in data['code_suggestions']:
            try:
                if get_verbosity_level() >= 2:
                    get_logger().info(f"suggestion: {d}")
                relevant_file = d['relevant_file'].strip()
                relevant_lines_start = int(d['relevant_lines_start'])  # absolute position
                relevant_lines_end = int(d['relevant_lines_end'])
                content = d['suggestion_content'].rstrip()
                new_code_snippet = (d.get("improved_code") or "").rstrip()
                existing_code = d.get("existing_code")
                if not isinstance(existing_code, str):
                    raise TypeError("existing_code must be a string")
                label = d['label'].strip()
            except (AttributeError, KeyError, TypeError, ValueError) as e:
                get_logger().warning(f"Could not parse suggestion: {d}, error: {e}")
                continue

            is_applicable, fallback_reason, has_valid_anchor = self._validate_suggestion(
                relevant_file, relevant_lines_start, relevant_lines_end,
                existing_code if new_code_snippet else None)
            if new_code_snippet and has_valid_anchor:
                new_code_snippet = self.dedent_code(relevant_file, relevant_lines_start, new_code_snippet)
                existing_code = self.dedent_code(relevant_file, relevant_lines_start, existing_code)
                d = {**d, "existing_code": existing_code, "improved_code": new_code_snippet}

            requires_pr_fallback = False
            if d.get('_is_truncated'):
                is_applicable = False
                fallback_reason = "the proposed code was truncated"
                requires_pr_fallback = True
            elif new_code_snippet and is_applicable:
                python_syntax_is_valid = self._validate_python_replacement_syntax(
                    relevant_file,
                    relevant_lines_start,
                    relevant_lines_end,
                    new_code_snippet,
                )
                if python_syntax_is_valid is False:
                    is_applicable = False
                    fallback_reason = "the proposed Python code has invalid syntax"
                    requires_pr_fallback = True

            score = d.get("score")
            header = f"**Suggestion:** {content} [{label}, importance: {score}]" if score \
                else f"**Suggestion:** {content} [{label}]"
            fence = get_suggestion_fence(new_code_snippet or "")
            if new_code_snippet and is_applicable:
                body = f"{header}\n{fence}suggestion\n" + new_code_snippet + f"\n{fence}"
            else:
                body = header
                if new_code_snippet:
                    body += (f"\n\nProposed code (not offered as a committable change because {fallback_reason}):\n"
                             f"{fence}\n{new_code_snippet}\n{fence}")
                elif requires_pr_fallback:
                    body += f"\n\nNot offered as a committable change because {fallback_reason}."

            rendered_suggestion = {'body': body, 'relevant_file': relevant_file,
                                   'relevant_lines_start': relevant_lines_start,
                                   'relevant_lines_end': relevant_lines_end,
                                   'original_suggestion': d}
            if supports_suggestions_artifact:
                artifact_suggestions.append(rendered_suggestion)

            # Keep safety-rejected suggestions out of provider patch APIs and retain fallback recovery text.
            if not has_valid_anchor or (requires_pr_fallback and not supports_suggestions_artifact):
                fallback_comments.append(f"{body}\n\nLocation: `{relevant_file}:"
                                         f"{relevant_lines_start}-{relevant_lines_end}`")
            else:
                code_suggestions.append(rendered_suggestion)

        suggestions_to_publish = artifact_suggestions if supports_suggestions_artifact else code_suggestions
        if suggestions_to_publish:
            if supports_suggestions_artifact:
                is_successful = self.git_provider.publish_code_suggestions_artifact(
                    suggestions_to_publish, artifact_footer=coverage_footer)
                artifact_batch_published = is_successful
            else:
                is_successful = self.git_provider.publish_code_suggestions(code_suggestions)
            if is_successful:
                self._output_published = True
            if not is_successful:
                get_logger().info("Failed to publish code suggestions, trying to publish each suggestion separately")
                for code_suggestion in code_suggestions:
                    if self.git_provider.publish_code_suggestions([code_suggestion]):
                        is_successful = True
                        self._output_published = True
        if coverage_footer and not supports_suggestions_artifact:
            fallback_comments.append(coverage_footer.strip())
        if fallback_comments and not artifact_batch_published:
            self.git_provider.publish_comment("\n\n---\n\n".join(fallback_comments))
            self._output_published = True
        if code_suggestions and not is_successful:
            if not getattr(self, "_output_published", False):
                # Inline publication is exhausted but generation itself succeeded. Fall back
                # to the summarized-comment path so the author still receives the
                # already-computed suggestions instead of a misleading failure comment (#3602).
                get_logger().info(
                    "Failed to publish code suggestions after retries, "
                    "falling back to summarized suggestions comment"
                )
                try:
                    pr_body = self.generate_summarized_suggestions(data)
                    if not pr_body:
                        # The summarizer swallows per-suggestion exceptions and renders an
                        # empty summary instead of dropping just the malformed entry, so a
                        # collapsed render must stay a failure and not publish an empty
                        # comment as if the suggestions had been delivered.
                        raise RuntimeError("summarized suggestions rendered empty")
                    pr_body += coverage_footer
                    pr_body = add_comment_identity(
                        pr_body,
                        PRCodeSuggestionsIdentity.SUMMARY.value,
                        self.git_provider,
                    )
                    response = self.git_provider.publish_comment(pr_body)
                    if response is None and self.git_provider.supports_comment_publish_confirmation():
                        # This provider confirms publications with a comment object, so a
                        # `None` return means the summary was not delivered (e.g. Gitea's
                        # silent API failure); do not record the fallback as delivered.
                        raise RuntimeError("publish_comment returned no comment response")
                    self._output_published = True
                except Exception as e:
                    get_logger().error(
                        f"Failed to publish summarized code suggestions after inline retries: {e}"
                    )
                    raise RuntimeError(
                        "Failed to publish code suggestions after individual retries"
                    ) from e
            else:
                # Partial output (e.g. fallback comments) was already published, so keep
                # surfacing the exhausted retries to the operator.
                raise RuntimeError("Failed to publish code suggestions after individual retries")
        return
