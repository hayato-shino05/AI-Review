import difflib
from collections.abc import Iterator

from gitlab import GitlabError
from requests.exceptions import RequestException

from pr_agent.algo.inline_comment_dedup import (
    body_fingerprint,
    body_with_markers,
    code_fingerprint,
    get_inline_comment_store,
    is_agent_inline_comment,
)
from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger

from ..git_provider import CodeSuggestionThread

from ._shared import DiffNotFoundError, _suggestion_thread_location


class SuggestionsMixin:
    def _iter_code_suggestion_threads(self) -> Iterator[CodeSuggestionThread]:
        try:
            discussions = self.mr.discussions.list(get_all=True)
        except (GitlabError, RequestException) as e:
            get_logger().warning(f"Failed to list discussions of merge request {self.id_mr}: {e}")
            return
        for discussion in reversed(discussions):
            notes = discussion.attributes.get('notes') or []
            opener = notes[0] if notes and isinstance(notes[0], dict) else {}
            body = opener.get('body')
            position = opener.get('position') if isinstance(opener.get('position'), dict) else {}
            path, start_line, end_line = _suggestion_thread_location(position)
            if not isinstance(body, str) or not is_agent_inline_comment(body) or start_line is None:
                continue
            try:
                authored_by_agent = self.is_comment_authored_by_pr_agent(opener)
            except RuntimeError:
                authored_by_agent = None
            replies = []
            for note in notes[1:]:
                if not isinstance(note, dict) or note.get('system'):
                    continue
                author = note.get('author') or {}
                replies.append((author.get('name') or author.get('username'), note.get('body')))
            yield CodeSuggestionThread(
                thread_id=discussion.id,
                status=self._code_suggestion_thread_status(opener),
                file=path,
                start_line=start_line,
                end_line=end_line,
                suggestion=body,
                replies=replies,
                authored_by_agent=authored_by_agent,
            )

    def _code_suggestion_thread_status(self, opener: dict) -> str:
        """Return `applied` (suggestion applied through the GitLab UI), `auto_resolved` (closed by the verified
        PR-Agent user, e.g. the outdated/fixed thread sweeps), `resolved` (closed by anyone else, or by an
        unverifiable user) or `open`."""
        suggestions = opener.get('suggestions') or []
        if any(isinstance(suggestion, dict) and suggestion.get('applied') for suggestion in suggestions):
            return "applied"
        if opener.get('resolved') is not True:
            return "open"
        resolved_by = opener.get('resolved_by') if isinstance(opener.get('resolved_by'), dict) else {}
        own_user_id = self._get_own_user_id()
        if own_user_id is not None and resolved_by.get('id') is not None \
                and str(resolved_by.get('id')) == str(own_user_id):
            return "auto_resolved"
        return "resolved"

    def is_comment_authored_by_pr_agent(self, comment) -> bool:
        if isinstance(comment, dict):
            author = comment.get("author") or comment.get("user")
        else:
            author = getattr(comment, "author", None) or getattr(comment, "user", None)
        if isinstance(author, dict):
            author_id = author.get("id")
        else:
            author_id = getattr(author, "id", None)
        if author_id is None:
            raise RuntimeError("GitLab comment author cannot be verified")
        own_user_id = self._get_own_user_id()
        if own_user_id is None:
            raise RuntimeError("GitLab authenticated user cannot be verified")
        return str(author_id) == str(own_user_id)

    def publish_inline_comment(self, body: str, relevant_file: str, relevant_line_in_file: str,
                               original_suggestion=None):
        body = self.limit_output_characters(body, self.max_comment_chars)
        edit_type, found, source_line_no, target_file, target_line_no = self.search_line(relevant_file,
                                                                                         relevant_line_in_file)
        self.send_inline_comment(body, edit_type, found, relevant_file, relevant_line_in_file, source_line_no,
                                 target_file, target_line_no, original_suggestion)

    def create_inline_comment(self, body: str, relevant_file: str, relevant_line_in_file: str,
                              absolute_position: int = None):
        raise NotImplementedError("GitLab provider does not support creating inline comments yet")

    def get_recent_inline_comment_bodies(self) -> list[str]:
        """Return inline comment bodies published during this provider run."""
        return list(getattr(self, "_published_inline_comment_bodies", []))

    def get_persistent_comment_bodies(self) -> list[str]:
        """Return existing GitLab MR note bodies for inline deduplication."""
        bodies = list(getattr(self, "_published_inline_comment_bodies", []))
        seen = set(bodies)
        if self.mr is None:
            return bodies
        for discussion in self.mr.discussions.list(get_all=True):
            attrs = getattr(discussion, "attributes", None) or {}
            for note in attrs.get("notes", []) or []:
                if isinstance(note, dict):
                    body = note.get("body", "") or ""
                    if body and body not in seen:
                        bodies.append(body)
                        seen.add(body)
        for note in self.mr.notes.list(get_all=True):
            body = getattr(note, "body", "") or ""
            if body and body not in seen:
                bodies.append(body)
                seen.add(body)
        try:
            for draft in self.mr.draft_notes.list(get_all=True):
                body = getattr(draft, "note", "") or ""
                if body and body not in seen:
                    bodies.append(body)
                    seen.add(body)
        except (GitlabError, RequestException) as e:
            get_logger().warning(f"Could not list pending draft notes for MR {self.id_mr}: {e}")
        return bodies

    def _remember_published_inline_comment_body(self, body: str) -> None:
        recent = getattr(self, "_published_inline_comment_bodies", None)
        if recent is None:
            recent = []
            self._published_inline_comment_bodies = recent
        if body and body not in recent:
            recent.append(body)

    def send_inline_comment(self, body: str, edit_type: str, found: bool, relevant_file: str,
                            relevant_line_in_file: str,
                            source_line_no: int, target_file: str, target_line_no: int,
                            original_suggestion=None, as_draft: bool = False) -> bool | None:
        """Return True for creation, None for deduplication, and False for failure."""
        if not found:
            get_logger().info(f"Could not find position for {relevant_file} {relevant_line_in_file}")
            return False
        else:
            store = None
            body_fp = code_fp = None
            if get_settings().get("config.persistent_inline_comments", False):
                store = get_inline_comment_store(self)
                # Anchor the fingerprint on the line the comment is actually
                # attached to: deletions anchor on the old line (source), all
                # other edits on the new line (target).
                anchor_line = source_line_no if edit_type == "deletion" else target_line_no
                body_fp = body_fingerprint(relevant_file, anchor_line, body)
                code_fp = code_fingerprint(relevant_file, anchor_line, body)
                if store.seen(body_fp) or store.seen(code_fp):
                    get_logger().info(
                        f"Persistent inline comments: skipping duplicate inline "
                        f"comment on {relevant_file}:{anchor_line}")
                    return None
                body = body_with_markers(
                    body, body_fp, code_fp, getattr(self, "max_comment_chars", None))
            # in order to have exact sha's we have to find correct diff for this change
            diff = self.get_relevant_diff(relevant_file, relevant_line_in_file)
            if diff is None:
                get_logger().error(f"Could not get diff for merge request {self.id_mr}")
                raise DiffNotFoundError(f"Could not get diff for merge request {self.id_mr}")
            pos_obj = {"position_type": "text",
                       "new_path": target_file.filename,
                       "old_path": target_file.old_filename or target_file.filename,
                       "base_sha": diff.base_commit_sha, "start_sha": diff.start_commit_sha,
                       "head_sha": diff.head_commit_sha}
            if edit_type == "deletion":
                pos_obj["old_line"] = source_line_no - 1
            elif edit_type == "addition":
                pos_obj["new_line"] = target_line_no - 1
            else:
                pos_obj["new_line"] = target_line_no - 1
                pos_obj["old_line"] = source_line_no - 1
            get_logger().debug(f"Creating comment in MR {self.id_mr} with body {body} and position {pos_obj}")
            created = self._create_suggestion_note(as_draft, body, pos_obj, diff, target_file, relevant_file,
                                                    original_suggestion, store, body_fp, code_fp)
            if not created and as_draft:
                # Draft notes are unavailable/erroring outright for this MR (unsupported GitLab
                # version, insufficient permissions, ...) - degrade to a normal live comment rather
                # than silently dropping the suggestion. It publishes immediately and falls outside
                # the batch, which is an acceptable trade-off against losing it entirely.
                get_logger().warning(
                    f"Draft note creation failed for MR {self.id_mr}; retrying this suggestion as a "
                    f"live comment instead of a draft")
                created = self._create_suggestion_note(False, body, pos_obj, diff, target_file, relevant_file,
                                                        original_suggestion, store, body_fp, code_fp)
            return created

    def _create_suggestion_note(self, as_draft: bool, body: str, pos_obj: dict, diff, target_file,
                                relevant_file: str, original_suggestion, store, body_fp, code_fp) -> bool:
        """Creates the anchored suggestion comment, falling back to a general file note if GitLab
        rejects the position (e.g. the suggestion isn't on a '+' line). Returns True iff either
        attempt succeeded."""
        try:
            if as_draft:
                self.mr.draft_notes.create({'note': body, 'position': pos_obj})
                self._code_suggestion_draft_queued = True
            else:
                self.mr.discussions.create({'body': body, 'position': pos_obj})
                self._remember_published_inline_comment_body(body)
            if store is not None:
                store.add(body_fp)
                store.add(code_fp)
            return True
        except (GitlabError, RequestException):
            try:
                # fallback - create a general note on the file in the MR
                if 'suggestion_orig_location' in original_suggestion:
                    line_start = original_suggestion['suggestion_orig_location']['start_line']
                    line_end = original_suggestion['suggestion_orig_location']['end_line']
                    old_code_snippet = original_suggestion['prev_code_snippet']
                    new_code_snippet = original_suggestion['new_code_snippet']
                    content = original_suggestion['suggestion_summary']
                    label = original_suggestion['category']
                    if 'score' in original_suggestion:
                        score = original_suggestion['score']
                    else:
                        score = 7
                else:
                    line_start = original_suggestion['relevant_lines_start']
                    line_end = original_suggestion['relevant_lines_end']
                    old_code_snippet = original_suggestion['existing_code']
                    new_code_snippet = original_suggestion['improved_code']
                    content = original_suggestion['suggestion_content']
                    label = original_suggestion['label']
                    score = original_suggestion.get('score', 7)

                score_why = str(original_suggestion.get('score_why') or "").strip()
                link = self.get_line_link(relevant_file, line_start, line_end)
                body_fallback =f"**Suggestion:** {content} [{label}, importance: {score}]\n\n"
                if score_why:
                    body_fallback += f"Why: {score_why}\n\n"
                body_fallback += (f"\n\n<details><summary>[{target_file.filename} [{line_start}-{line_end}]]({link}):"
                                  f"</summary>\n\n")
                body_fallback += ("\n\n___\n\n`(Cannot implement directly - GitLab API allows committable "
                                  "suggestions strictly on MR diff lines)`")
                body_fallback+="</details>\n\n"
                diff_patch = difflib.unified_diff(old_code_snippet.split('\n'),
                                            new_code_snippet.split('\n'), n=999)
                patch_orig = "\n".join(diff_patch)
                patch = "\n".join(patch_orig.splitlines()[5:]).strip('\n')
                diff_code = f"\n\n```diff\n{patch.rstrip()}\n```"
                body_fallback += diff_code

                if store is not None:
                    body_fallback = body_with_markers(
                        body_fallback, body_fp, code_fp, getattr(self, "max_comment_chars", None))
                # Create a general note on the file in the MR
                fallback_position = {
                    'base_sha': diff.base_commit_sha,
                    'start_sha': diff.start_commit_sha,
                    'head_sha': diff.head_commit_sha,
                    'position_type': 'text',
                    'file_path': f'{target_file.filename}',
                }
                if as_draft:
                    self.mr.draft_notes.create({'note': body_fallback, 'position': fallback_position})
                    self._code_suggestion_draft_queued = True
                else:
                    self.mr.notes.create({'body': body_fallback, 'position': fallback_position})
                    self._remember_published_inline_comment_body(body_fallback)
                get_logger().debug(f"Created fallback comment in MR {self.id_mr} with position {pos_obj}")
                if store is not None:
                    store.add(body_fp)
                    store.add(code_fp)
                return True

            except (GitlabError, RequestException, KeyError, TypeError):
                get_logger().exception(f"Failed to create comment in MR {self.id_mr}")
                return False

    def _publish_suggestion_drafts(self, pending) -> None:
        if pending:
            self.mr.draft_notes.bulk_publish()
            for draft in pending:
                body = getattr(draft, "note", "") or ""
                if body:
                    self._remember_published_inline_comment_body(body)

    def publish_code_suggestions(self, code_suggestions: list) -> bool:
        # Runs first so the fingerprints it frees are in the store before any dedup lookup.
        self.resolve_outdated_inline_threads()
        self.reconcile_code_suggestion_threads()
        if not code_suggestions:
            return True
        retry = getattr(self, "_failed_draft_batch", None) is not None and all(
                suggestion in self._failed_draft_inputs for suggestion in code_suggestions)
        if retry and all(suggestion in self._failed_draft_settled for suggestion in code_suggestions):
            # Caller retries publish the queued batch without recreating its suggestions.
            if not self._failed_draft_batch:
                try:
                    self._publish_suggestion_drafts(self.mr.draft_notes.list(get_all=True))
                    self._failed_draft_batch = True
                except (GitlabError, RequestException) as e:
                    get_logger().warning(f"Retrying draft publication for MR {self.id_mr} failed: {e}")
            return self._failed_draft_batch
        if not retry:
            self._failed_draft_batch = None
        landed, settled = False, []
        self._code_suggestion_draft_queued = False
        # When true, suggestions are queued as GitLab draft notes and published together in a single
        # batch at the end, instead of each one going out as its own live discussion (and its own
        # notification/email) as soon as it's created.
        as_review = get_settings().get("gitlab.publish_code_suggestions_as_review", False)
        for suggestion in code_suggestions:
            try:
                if suggestion and 'original_suggestion' in suggestion:
                    original_suggestion = suggestion['original_suggestion']
                else:
                    original_suggestion = suggestion
                body = suggestion['body']
                relevant_file = suggestion['relevant_file']
                relevant_lines_start = suggestion['relevant_lines_start']
                relevant_lines_end = suggestion['relevant_lines_end']

                diff_files = self.get_diff_files()
                target_file = None
                for file in diff_files:
                    if file.filename == relevant_file:
                        target_file = file
                        break
                if target_file is None:
                    get_logger().warning(f"Skipping suggestion: file '{relevant_file}' not found in diff")
                    continue
                if relevant_lines_start < 1 or relevant_lines_end < relevant_lines_start:
                    get_logger().warning(
                        f"Skipping suggestion: invalid line range "
                        f"{relevant_lines_start}-{relevant_lines_end} for '{relevant_file}'"
                    )
                    continue
                range = relevant_lines_end - relevant_lines_start # no need to add 1
                body = body.replace('```suggestion', f'```suggestion:-0+{range}')
                lines = target_file.head_file.splitlines() if target_file.head_file else []
                if not 0 < relevant_lines_start <= len(lines):
                    get_logger().warning(
                        f"Skipping suggestion: line {relevant_lines_start} out of range "
                        f"for '{relevant_file}' (head content has {len(lines)} lines)"
                    )
                    continue
                relevant_line_in_file = lines[relevant_lines_start - 1]

                # Classify the anchor positionally from the hunk headers. A content search stops
                # at the first line holding the same text, which moves the anchor when that text
                # repeats earlier in the patch, and the body is a -0+N window that travels with it.
                edit_type, found, source_line_no, target_line_no = 'addition', False, -1, 0
                old_line_no = new_line_no = 0
                for patch_line in (target_file.patch or '').splitlines():
                    if patch_line.startswith('@@'):
                        match = self.RE_HUNK_HEADER.match(patch_line)
                        if match:
                            old_line_no, new_line_no = int(match.group(1)), int(match.group(3))
                        continue
                    if patch_line.startswith('\\'):
                        continue
                    if patch_line.startswith('-'):
                        old_line_no += 1
                        continue
                    if patch_line.startswith('+'):
                        new_line_no += 1
                    else:
                        old_line_no += 1
                        new_line_no += 1
                    if new_line_no - 1 == relevant_lines_start:
                        edit_type = 'addition' if patch_line.startswith('+') else 'context'
                        found, source_line_no, target_line_no = True, old_line_no, new_line_no
                        break

                if not found:
                    # Keep the existing fallback path for anchors outside the diff. GitLab will
                    # reject the optimistic addition position and _create_suggestion_note will
                    # publish the general file note instead.
                    source_line_no = -1
                    target_line_no = relevant_lines_start + 1
                    found = True
                    edit_type = 'addition'

                created = self.send_inline_comment(body, edit_type, found, relevant_file, relevant_line_in_file,
                                                   source_line_no, target_file, target_line_no, original_suggestion,
                                                   as_draft=as_review)
                landed = landed or bool(created)
                if created is not False:
                    settled.append(suggestion)
            except Exception as e:
                # Deliberately broad: suggestions are published one by one, so the loop has to
                # survive a single bad one - whatever went wrong with it - and still land the rest.
                get_logger().exception(f"Could not publish code suggestion:\nsuggestion: {suggestion}\nerror: {e}")

        if as_review:
            try:
                # Dedup-only runs may still refer to pending drafts from an earlier operation.
                try:
                    pending = self.mr.draft_notes.list(get_all=True)
                except (GitlabError, RequestException) as e:
                    if self._code_suggestion_draft_queued:
                        raise
                    # Draft-unsupported instances already fell back to live comments.
                    get_logger().warning(f"Could not list draft notes for MR {self.id_mr}: {e}")
                    pending = []
                if settled:
                    self._publish_suggestion_drafts(pending)
            except (GitlabError, RequestException) as e:
                # Draft notes are only visible to the posting user until published, so a failure here
                # leaves the suggestions invisible to everyone else. They aren't lost: GitLab keeps
                # pending drafts on the MR, so a manual publish from the GitLab UI, or the next
                # successful run of this method (which also ends in a bulk_publish call), will surface
                # them - but that won't happen automatically, so this needs to be visible in logs/alerts.
                get_logger().exception(
                    f"Failed to bulk-publish draft code-suggestion notes for MR {self.id_mr}; they remain "
                    f"as pending drafts, visible only to the posting user, until published manually from "
                    f"the GitLab UI or by a subsequent successful run: {e}")
                self._failed_draft_batch = False
                if not retry:
                    self._failed_draft_inputs, self._failed_draft_settled = code_suggestions, []
                self._failed_draft_settled += settled
                return False

        # note that we publish suggestions one-by-one. so, if one fails, the rest will still be published
        return landed or len(settled) == len(code_suggestions)

    def search_line(self, relevant_file, relevant_line_in_file):
        # A relevant_file that is absent from the diff (filtered out by [ignore]/bad-extension
        # rules, renamed or deleted upstream, or simply hallucinated by the model) leaves the
        # loop body unentered. Seed every return value with find_in_file's "not found" defaults
        # so the caller degrades to a skipped inline comment instead of UnboundLocalError.
        found = False
        source_line_no = 0
        target_line_no = 0
        target_file = None

        edit_type = self.get_edit_type(relevant_line_in_file)
        for file in self.get_diff_files():
            if file.filename == relevant_file:
                edit_type, found, source_line_no, target_file, target_line_no = self.find_in_file(file,
                                                                                                  relevant_line_in_file)
                break
        return edit_type, found, source_line_no, target_file, target_line_no

    def find_in_file(self, file, relevant_line_in_file):
        edit_type = 'context'
        source_line_no = 0
        target_line_no = 0
        found = False
        target_file = file
        patch = file.patch
        patch_lines = patch.splitlines()
        for line in patch_lines:
            if line.startswith('@@'):
                match = self.RE_HUNK_HEADER.match(line)
                if not match:
                    continue
                start_old, size_old, start_new, size_new, _ = match.groups()
                source_line_no = int(start_old)
                target_line_no = int(start_new)
                continue
            if line.startswith('-'):
                source_line_no += 1
            elif line.startswith('+'):
                target_line_no += 1
            elif line.startswith(' '):
                source_line_no += 1
                target_line_no += 1
            if relevant_line_in_file in line:
                found = True
                edit_type = self.get_edit_type(line)
                break
            elif relevant_line_in_file[0] == '+' and relevant_line_in_file[1:].lstrip() in line:
                # The model often adds a '+' to the beginning of the relevant_line_in_file even if originally
                # it's a context line
                found = True
                edit_type = self.get_edit_type(line)
                break
        return edit_type, found, source_line_no, target_file, target_line_no

    def get_edit_type(self, relevant_line_in_file):
        edit_type = 'context'
        if relevant_line_in_file[0] == '-':
            edit_type = 'deletion'
        elif relevant_line_in_file[0] == '+':
            edit_type = 'addition'
        return edit_type
