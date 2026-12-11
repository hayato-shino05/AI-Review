"""Inline key-issue comment publishing (commentRouting policy)."""

import copy
import re

from pr_agent.algo.inline_comment_dedup import (
    InlineCommentStore,
    can_verify_inline_comment_publication,
    get_inline_comment_store,
    key_issue_body_with_markers,
    key_issue_fingerprint,
    key_issue_location_fingerprint,
)
from pr_agent.algo.quality_gate import is_security_hotspot
from pr_agent.algo.review_finding_state import normalize_finding
from pr_agent.algo.severity import classify_issue_severity
from pr_agent.algo.utils import _as_line
from pr_agent.tools.review.commit_suggestions import (
    _SUGGESTION_FENCE_RE,
    _fix_commit_suggestions_enabled,
    _preserve_commit_suggestion_fences,
)
from pr_agent.tools.review.findings_ranking import (
    _finding_section_enabled,
    _issue_meets_inline_floor,
    _strip_fenced_code_blocks,
)


def _pr():
    """Root pr_reviewer namespace: patched symbols resolve at call time."""
    from pr_agent.tools import pr_reviewer as _ns

    return _ns


class InlineCommentsMixin:
    def _build_key_issue_comment(self, issue, diff_files: dict) -> dict | None:
        if not isinstance(issue, dict):
            return None
        relevant_file = (issue.get("relevant_file") or "").strip()
        raw_issue_content = (issue.get("issue_content") or "").strip()
        # findingSections (Qodo render_description/code/recommendation):
        # repo-config toggles strip parts of the rendered inline finding.
        # Severity classification and finding state keep the full content —
        # only the published comment body is affected.
        repo_cfg_fn = getattr(self, "_repo_review_config", None)
        repo_cfg = repo_cfg_fn() if callable(repo_cfg_fn) else {}
        show_description = _finding_section_enabled(repo_cfg, "description")
        show_code = _finding_section_enabled(repo_cfg, "code")
        show_recommendation = _finding_section_enabled(repo_cfg, "recommendation")
        if not show_code:
            raw_issue_content = _strip_fenced_code_blocks(raw_issue_content)
        if _fix_commit_suggestions_enabled(getattr(self, "git_provider", None)):
            issue_content = _preserve_commit_suggestion_fences(raw_issue_content)
        else:
            issue_content = _SUGGESTION_FENCE_RE.sub("```text", raw_issue_content)
        issue_header = (issue.get("issue_header") or "").strip()
        if issue_header.lower() == "possible bug":
            issue_header = "Possible Issue"
        start_line = _as_line(issue.get("start_line")) or 0
        end_line = _as_line(issue.get("end_line")) or start_line

        if not relevant_file or not issue_content or start_line < 1 or end_line < start_line:
            _pr().get_logger().warning("Review finding has no usable location, keeping it in the summary",
                                 artifact={"relevant_file": relevant_file, "start_line": start_line,
                                           "end_line": end_line})
            return None
        # description:false renders a header-only finding; the content check
        # above already ran on the untruncated text.
        display_content = issue_content if show_description else ""

        file = diff_files.get(relevant_file) or diff_files.get(relevant_file.lstrip("/"))
        if file is None:
            _pr().get_logger().warning("Review finding points at a file that is not in the diff, "
                                 "keeping it in the summary", artifact={"relevant_file": relevant_file})
            return None
        if not file.head_file or end_line > len(file.head_file.splitlines()):
            _pr().get_logger().warning("Review finding points past the end of the file, keeping it in the summary",
                                 artifact={"relevant_file": relevant_file, "start_line": start_line,
                                           "end_line": end_line})
            return None

        relevant_file = file.filename.strip()

        # Format inline comment matching Document-Manager #84 discussion comments
        _sev = classify_issue_severity(issue_header, issue_content)
        p_code = _sev.p_code
        is_sec = _sev.is_security

        camo_map = {
            "P0": "https://greptile-static-assets.s3.amazonaws.com/badges/p0.svg?v=9",
            "P1": "https://greptile-static-assets.s3.amazonaws.com/badges/p1.svg?v=9",
            "P2": "https://greptile-static-assets.s3.amazonaws.com/badges/p2.svg?v=9",
            "P3": "http://213.163.202.147/badges/p3.svg",
            "Security": "https://greptile-static-assets.s3.amazonaws.com/badges/Security.svg?v=2",
            "Blocking": "http://213.163.202.147/badges/blocking.svg",
            "Important": "http://213.163.202.147/badges/important.svg",
            "Nit": "http://213.163.202.147/badges/nit.svg",
            "Question": "http://213.163.202.147/badges/question.svg"
        }

        badge_html = f'<a href="#"><img alt="{p_code}" src="{camo_map[p_code]}" align="top"></a>'
        sec_html = f' <a href="#"><img alt="security" src="{camo_map["Security"]}" align="top"></a>' if is_sec else ""
        line_str = f"{start_line}-{end_line}" if start_line != end_line else f"{start_line}"

        from pr_agent.servers.review_upgrade import format_severity_badges
        content_formatted = format_severity_badges(display_content)
        # Model-supplied "why this is a bug" rationale (P3.12). Collapsed to a
        # single line and capped so a runaway value cannot blow the comment
        # budget; absent on older prompts, so the line is simply omitted.
        # Part of the description section: hidden with it.
        reasoning = re.sub(r"\s+", " ", str(issue.get("reasoning") or "")).strip()[:400]
        reasoning_html = f"\n\n**Why:** {reasoning}" if (reasoning and show_description) else ""
        # Optional verified-finding fields: reproduction rides with the
        # description section; the copy-ready fix prompt is fix guidance, so
        # it follows the recommendation toggle like "Prompt To Fix With AI".
        reproduction = re.sub(r"\s+", " ", str(issue.get("reproduction") or "")).strip()[:500]
        reproduction_html = f"\n\n**Reproduction:** {reproduction}" if (reproduction and show_description) else ""
        fix_prompt = re.sub(r"\s+", " ", str(issue.get("fix_prompt") or "")).strip()[:400]
        fix_prompt_html = ""
        if fix_prompt and show_recommendation:
            fix_prompt_html = ("\n\n<details><summary>Fix prompt</summary>\n\n"
                               f"`````text\n{fix_prompt}\n`````\n</details>")
        # Finding category (Graphite parity): a compact muted tag next to the
        # header so reviewers can scan/filter by kind at a glance.
        category = re.sub(r"\s+", " ", str(issue.get("category") or "").strip().lower())[:24]
        category_tag = f" <sub>· {category}</sub>" if category else ""
        # Security hotspot (Sonar parity): security finding the verifier could
        # not confirm — flagged for human review, not counted as a bug.
        hotspot_tag = " <sub>· security hotspot</sub>" \
            if is_security_hotspot(issue) else ""
        # recommendation:false drops the "Prompt To Fix With AI" details block.
        recommendation_html = ""
        if show_recommendation:
            recommendation_html = (
                "\n\n<details><summary>Prompt To Fix With AI</summary>\n\n"
                "`````markdown\nThis is a comment left during a code review.\n"
                f"Path: {relevant_file}\nLine: {line_str}\n\nComment:\n"
                f"**{issue_header}**\n\n{content_formatted}{reasoning_html}{reproduction_html}\n\n---\n\n"
                "For each issue above, determine whether it is valid and should be "
                "fixed. If so, fix it directly.\n`````\n</details>")
        body = (f"{badge_html}{sec_html} **{issue_header}**{category_tag}{hotspot_tag}\n\n"
                f"{content_formatted}{reasoning_html}{reproduction_html}{recommendation_html}{fix_prompt_html}")
        return {"body": body,
                "relevant_file": relevant_file,
                "relevant_lines_start": start_line,
                "relevant_lines_end": end_line,
                "fallback_to_pr_comment": False}

    def _can_verify_inline_key_issue_publication(self) -> bool:
        return can_verify_inline_comment_publication(self.git_provider)

    def _published_inline_key_issue_fingerprints(self, store: InlineCommentStore,
                                                 fingerprints: set[str]) -> set[str]:
        try:
            for body in self.git_provider.get_recent_inline_comment_bodies():
                store.add_body(body)
        except Exception as e:
            _pr().get_logger().warning(
                f"Inline key-issue publishing cannot verify newly published comments, error: {e}; "
                "keeping findings in the review summary")
            return set()
        return {fingerprint for fingerprint in fingerprints if store.seen(fingerprint)}

    def _publish_key_issues_as_inline_comments(self, data: dict,
                                               routing: dict | None = None) -> dict:
        issues = (data.get("review") or {}).get("key_issues_to_review")
        if not isinstance(issues, list) or not issues:
            return data
        # commentRouting knobs (repo config): inlineMinSeverity floors which
        # findings may go inline (the rest stay in the summary); maxInlineFindings
        # caps new inline comments per review — overflow stays summary-only.
        routing = routing if isinstance(routing, dict) else {}
        inline_floor = routing.get("inlineMinSeverity")
        max_inline = routing.get("maxInlineFindings")
        if isinstance(max_inline, bool) or not isinstance(max_inline, int) or max_inline <= 0:
            max_inline = None
        if not self._can_verify_inline_key_issue_publication():
            _pr().get_logger().info("Inline key-issue publishing is not verifiable for this provider; "
                              "keeping findings in the review summary")
            return data

        diff_files = {}
        for file in self.git_provider.get_diff_files() or []:
            if not file.filename:
                continue
            path = file.filename.strip()
            diff_files[path] = file
            diff_files.setdefault(path.lstrip("/"), file)
        store = get_inline_comment_store(self.git_provider)
        store.load()
        if store.load_failed:
            _pr().get_logger().warning("Inline key-issue publishing cannot verify existing provider comments; "
                                 "keeping findings in the review summary")
            return data
        remaining_issues = []
        candidate_comments = {}
        candidate_issues = {}
        candidate_fingerprints = {}
        published = 0
        for issue in issues:
            try:
                if not _issue_meets_inline_floor(issue, inline_floor):
                    remaining_issues.append(issue)
                    continue
                comment = self._build_key_issue_comment(issue, diff_files)
                if comment is None:
                    remaining_issues.append(issue)
                    continue
                fingerprint = key_issue_fingerprint(comment["relevant_file"], comment["body"])
                if store.seen(fingerprint):
                    published += 1
                    continue
                location_fingerprint = key_issue_location_fingerprint(
                    fingerprint, comment["relevant_lines_start"], comment["relevant_lines_end"])
                if location_fingerprint in candidate_comments:
                    candidate_issues[location_fingerprint].append(issue)
                    continue
                # Cap counts distinct inline comments, not findings: extra
                # findings sharing an already-candidate location still join it.
                if max_inline is not None and len(candidate_comments) >= max_inline:
                    remaining_issues.append(issue)
                    continue
                max_chars = next(
                    (getattr(self.git_provider, attr) for attr in
                     ("max_comment_chars", "max_comment_length")
                     if isinstance(getattr(self.git_provider, attr, None), int)),
                    None,
                )
                comment["body"] = key_issue_body_with_markers(
                    comment["body"], fingerprint, location_fingerprint,
                    max_chars, self.git_provider)
                # Embed the persistent-state finding id so a later run that
                # marks this finding RESOLVED can resolve the exact thread.
                # Appended after the dedup fingerprints are computed, so it
                # never changes dedup behaviour; unknown to marker_fingerprints.
                try:
                    finding = self._review_finding_from_issue(issue)
                    normalized = normalize_finding(finding) if finding else None
                    if normalized:
                        comment["body"] += (
                            f"\n<!-- pr-agent-finding: {normalized['finding_id']} -->")
                except Exception as e:
                    _pr().get_logger().debug(f"Could not tag inline comment with finding id: {e}")
                candidate_comments[location_fingerprint] = comment
                candidate_issues[location_fingerprint] = [issue]
                candidate_fingerprints[location_fingerprint] = fingerprint
            except Exception as e:
                _pr().get_logger().warning(f"Failed to prepare a review finding for inline publication, error: {e}",
                                     artifact={"issue": issue})
                remaining_issues.append(issue)

        if candidate_comments:
            try:
                self.git_provider.publish_code_suggestions(list(candidate_comments.values()))
            except Exception as e:
                locations = [{"relevant_file": comment["relevant_file"],
                              "start_line": comment["relevant_lines_start"],
                              "end_line": comment["relevant_lines_end"]}
                             for comment in candidate_comments.values()]
                _pr().get_logger().warning(
                    f"Failed to publish review findings as inline comments, error: {e}",
                    artifact={"locations": locations})
            verified_locations = self._published_inline_key_issue_fingerprints(store, set(candidate_comments))
            for location_fingerprint, comment in candidate_comments.items():
                issues_for_location = candidate_issues[location_fingerprint]
                if location_fingerprint in verified_locations:
                    store.add(candidate_fingerprints[location_fingerprint])
                    store.add(location_fingerprint)
                    published += len(issues_for_location)
                    continue
                _pr().get_logger().warning("Failed to publish a review finding as an inline comment, "
                                     "keeping it in the summary",
                                     artifact={"relevant_file": comment["relevant_file"],
                                               "start_line": comment["relevant_lines_start"],
                                               "end_line": comment["relevant_lines_end"]})
                remaining_issues.extend(issues_for_location)

        if not published:
            return data
        _pr().get_logger().info(f"Published {published} review finding(s) as inline comments")

        data = copy.deepcopy(data)
        if remaining_issues:
            data["review"]["key_issues_to_review"] = remaining_issues
        else:
            data["review"].pop("key_issues_to_review", None)
        data["review"]["inline_findings_published"] = published
        return data
