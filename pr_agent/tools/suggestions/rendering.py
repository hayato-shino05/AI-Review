import difflib
import re

from pr_agent.algo.comment_identity import format_pr_code_suggestions_header
from pr_agent.algo.setting_utils import normalize_setting_list
from pr_agent.algo.utils import get_suggestion_fence, replace_code_tags
from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger
from pr_agent.tools.pr_description import insert_br_after_x_chars


def _markdown_code_span(text: str) -> str:
    """Keep repository-controlled filenames inside one Markdown code span."""
    text = text.replace("\r", "\\r").replace("\n", "\\n")
    delimiter = "`" * (max((len(run.group()) for run in re.finditer(r"`+", text)), default=0) + 1)
    if text.startswith(("`", " ")) or text.endswith(("`", " ")):
        text = f" {text} "
    return f"{delimiter}{text}{delimiter}"


def render_suggestions_markdown(data: dict) -> str:
    """Render the suggestions as plain markdown, for a sink that is not a git provider.

    `generate_summarized_suggestions` builds a GFM table wrapped in <table>/<details> HTML and is
    only produced for providers that support gfm_markdown. Slack and Telegram render neither, so
    the sinks get this instead: a flat list that survives being read as plain text.
    """
    suggestions = data.get("code_suggestions") or []
    lines = []
    for suggestion in suggestions:
        if not isinstance(suggestion, dict):
            continue
        location = str(suggestion.get("relevant_file") or "").strip() or "(file not reported)"
        start = suggestion.get("relevant_lines_start")
        end = suggestion.get("relevant_lines_end")
        if start and end:
            location += f":{start}-{end}" if start != end else f":{start}"
        header = f"**{location}**"
        label = str(suggestion.get("label") or "").strip()
        if label:
            header += f" — {label}"
        score = suggestion.get("score")
        if score not in (None, ""):
            header += f" (score {score})"
        lines.append(header)
        summary = str(suggestion.get("one_sentence_summary") or suggestion.get("suggestion_content") or "").strip()
        if summary:
            lines.append(summary)
        score_why = str(suggestion.get("score_why") or "").strip()
        if score_why:
            lines.append(f"Why: {score_why}")
        lines.append("")
    if not lines:
        return "## PR Code Suggestions\n\nNo suggestions to report."
    return "## PR Code Suggestions\n\n" + "\n".join(lines).strip()


class RenderingMixin:
    def generate_summarized_suggestions(self, data: dict) -> str:
        try:
            pr_body = f"{format_pr_code_suggestions_header()}\n\n"

            if len(data.get('code_suggestions', [])) == 0:
                pr_body += "No suggestions found to improve this PR."
                return pr_body

            if get_settings().config.is_auto_command:
                pr_body += "Explore these optional code suggestions:\n\n"

            language_extension_map_org = get_settings().language_extension_map_org
            extension_to_language = {}
            for language, extensions in language_extension_map_org.items():
                for ext in normalize_setting_list(extensions):
                    extension_to_language[ext] = language

            pr_body += "<table>"
            header = "Suggestion"
            delta = 66
            header += "&nbsp; " * delta
            pr_body += (
                f"""<thead><tr><td><strong>Category</strong></td><td align=left><strong>{header}</strong>"""
                f"""</td><td align=center><strong>Impact</strong></td></tr>"""
            )
            pr_body += """<tbody>"""
            suggestions_labels = dict()
            # add all suggestions related to each label
            for suggestion in data['code_suggestions']:
                if not self._is_suggestion_line_range_valid(suggestion):
                    # suggestions without resolved line anchors (e.g. when self-reflection
                    # failed or returned a mismatched count) cannot be placed in the diff;
                    # skip them instead of failing the whole table
                    continue
                label = suggestion['label'].strip().strip("'").strip('"')
                if label not in suggestions_labels:
                    suggestions_labels[label] = []
                suggestions_labels[label].append(suggestion)

            if not suggestions_labels:
                pr_body = f"{format_pr_code_suggestions_header()}\n\n"
                pr_body += "No suggestions found to improve this PR."
                return pr_body

            # sort suggestions_labels by the suggestion with the highest score
            suggestions_labels = dict(
                sorted(suggestions_labels.items(), key=lambda x: max(s['score'] for s in x[1]), reverse=True))
            # sort the suggestions inside each label group by score
            for label, suggestions in suggestions_labels.items():
                suggestions_labels[label] = sorted(suggestions, key=lambda x: x['score'], reverse=True)

            for label, suggestions in suggestions_labels.items():
                num_suggestions = len(suggestions)
                pr_body += f"""<tr><td rowspan={num_suggestions}>{label.capitalize()}</td>\n"""
                for i, suggestion in enumerate(suggestions):

                    relevant_file = suggestion['relevant_file'].strip()
                    relevant_lines_start = int(suggestion['relevant_lines_start'])
                    relevant_lines_end = int(suggestion['relevant_lines_end'])
                    if relevant_lines_start == relevant_lines_end:
                        range_str = f"[{relevant_lines_start}]"
                    else:
                        range_str = f"[{relevant_lines_start}-{relevant_lines_end}]"

                    try:
                        code_snippet_link = self.git_provider.get_line_link(relevant_file, relevant_lines_start,
                                                                            relevant_lines_end)
                    except (AttributeError, KeyError, ValueError):
                        code_snippet_link = ""
                    # add html table for each suggestion

                    suggestion_content = suggestion['suggestion_content'].rstrip()
                    CHAR_LIMIT_PER_LINE = 84
                    suggestion_content = insert_br_after_x_chars(suggestion_content, CHAR_LIMIT_PER_LINE)
                    # pr_body += f"<tr><td><details><summary>{suggestion_content}</summary>"
                    existing_code = suggestion["existing_code"].rstrip()
                    if existing_code:
                        existing_code = self.dedent_code(relevant_file, relevant_lines_start, existing_code)
                    existing_code += "\n"
                    improved_code = suggestion["improved_code"].rstrip()
                    if improved_code:
                        improved_code = self.dedent_code(relevant_file, relevant_lines_start, improved_code)
                    improved_code += "\n"

                    diff = difflib.unified_diff(existing_code.split('\n'),
                                                improved_code.split('\n'), n=999)
                    patch_orig = "\n".join(diff)
                    patch = "\n".join(patch_orig.splitlines()[5:]).strip('\n')

                    fence = get_suggestion_fence(patch)
                    example_code = ""
                    example_code += f"{fence}diff\n{patch.rstrip()}\n{fence}\n"
                    if i == 0:
                        pr_body += """<td>\n\n"""
                    else:
                        pr_body += """<tr><td>\n\n"""
                    suggestion_summary = suggestion['one_sentence_summary'].strip().rstrip('.')
                    if "'<" in suggestion_summary and ">'" in suggestion_summary:
                        # escape the '<' and '>' characters, otherwise they are interpreted as html tags
                        get_logger().info(f"Escaped suggestion summary: {suggestion_summary}")
                        suggestion_summary = suggestion_summary.replace("'<", "`<")
                        suggestion_summary = suggestion_summary.replace(">'", ">`")
                    if '`' in suggestion_summary:
                        suggestion_summary = replace_code_tags(suggestion_summary)

                    pr_body += f"""\n\n<details><summary>{suggestion_summary}</summary>\n\n___\n\n"""
                    pr_body += f"""
**{suggestion_content}**

[{relevant_file} {range_str}]({code_snippet_link})

{example_code.rstrip()}
"""
                    if suggestion.get('score_why'):
                        pr_body += f"<details><summary>Suggestion importance[1-10]: {suggestion['score']}</summary>\n\n"
                        pr_body += f"__\n\nWhy: {suggestion['score_why']}\n\n"
                        pr_body += "</details>"

                    pr_body += "</details>"

                    # # add another column for 'score'
                    score_int = int(suggestion.get('score', 0))
                    score_str = f"{score_int}"
                    if get_settings().pr_code_suggestions.new_score_mechanism:
                        score_str = self.get_score_str(score_int)
                    pr_body += f"</td><td align=center>{score_str}\n\n"

                    pr_body += "</td></tr>"

                # pr_body += "</details>"
                # pr_body += """</td></tr>"""
            pr_body += """</tr></tbody></table>"""
            return pr_body
        except Exception as e:
            # Returning "" here is not a safe "no suggestions" answer: the caller appends the
            # coverage footer and then overwrites the persistent review, so a swallowed
            # rendering error would replace the existing suggestion table with a footer-only
            # body and demote the real table into history. Fail loudly instead, the way
            # PRReviewer._prepare_pr_review does, so the run reports a failure.
            get_logger().exception(f"Failed to publish summarized code suggestions, error: {e}")
            raise ValueError("Failed to generate summarized code suggestions") from e

    def get_score_str(self, score: int) -> str:
        th_high = get_settings().pr_code_suggestions.get('new_score_mechanism_th_high', 9)
        th_medium = get_settings().pr_code_suggestions.get('new_score_mechanism_th_medium', 7)
        if score >= th_high:
            return "High"
        elif score >= th_medium:
            return "Medium"
        else:  # score < 7
            return "Low"
