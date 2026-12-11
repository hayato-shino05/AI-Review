import math
import re
import textwrap

from pr_agent.algo.git_patch_processing import split_diff_lines
from pr_agent.config_loader import get_settings
from pr_agent.log import get_logger


class ValidationMixin:
    @staticmethod
    def _truncate_if_needed(suggestion):
        suggestion.pop('_is_truncated', None)
        max_code_suggestion_length = get_settings().get("PR_CODE_SUGGESTIONS.MAX_CODE_SUGGESTION_LENGTH", 0)
        suggestion_truncation_message = get_settings().get("PR_CODE_SUGGESTIONS.SUGGESTION_TRUNCATION_MESSAGE", "")
        if max_code_suggestion_length > 0:
            if len(suggestion['improved_code']) > max_code_suggestion_length:
                get_logger().info(f"Truncated suggestion from {len(suggestion['improved_code'])} "
                                  f"characters to {max_code_suggestion_length} characters")
                suggestion['improved_code'] = suggestion['improved_code'][:max_code_suggestion_length]
                suggestion['improved_code'] += f"\n{suggestion_truncation_message}"
                suggestion['_is_truncated'] = True
        return suggestion

    @staticmethod
    def _parse_line_number(value) -> int | None:
        """Convert an anchor value to an int, or None when it cannot be a line number.

        Rejects booleans, fractional floats (int() truncates them), and non-finite
        floats (int() raises OverflowError) instead of silently coercing them.
        """
        if isinstance(value, bool):
            return None
        if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
            return None
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            return None

    def _is_suggestion_line_range_valid(self, suggestion: dict) -> bool:
        relevant_lines_start = self._parse_line_number(suggestion.get('relevant_lines_start'))
        relevant_lines_end = self._parse_line_number(suggestion.get('relevant_lines_end'))
        relevant_file = suggestion.get('relevant_file')
        if relevant_lines_start is None or relevant_lines_end is None:
            get_logger().warning("Skipping a suggestion without a valid line range",
                                 artifact={'relevant_file': relevant_file,
                                           'one_sentence_summary': suggestion.get('one_sentence_summary')})
            return False
        if relevant_lines_start < 1 or relevant_lines_end < relevant_lines_start:
            get_logger().warning("Skipping a suggestion with an invalid line range",
                                 artifact={'relevant_file': relevant_file,
                                           'one_sentence_summary': suggestion.get('one_sentence_summary'),
                                           'relevant_lines_start': relevant_lines_start,
                                           'relevant_lines_end': relevant_lines_end})
            return False
        suggestion['relevant_lines_start'] = relevant_lines_start
        suggestion['relevant_lines_end'] = relevant_lines_end
        if not self._is_suggestion_line_range_in_diff(
                relevant_file, relevant_lines_start, relevant_lines_end):
            return False
        return True

    def _is_suggestion_line_range_in_diff(
            self,
            relevant_file,
            relevant_lines_start: int,
            relevant_lines_end: int) -> bool:
        """Reject suggestions whose range cannot be resolved in the relevant file.

        The model reflects on the extended patch, so accept context outside the
        raw hunk when the complete head file contains it, as in _validate_suggestion.
        Without complete file content, use the raw hunk as the reference.
        """
        if not isinstance(relevant_file, str) or not relevant_file.strip():
            get_logger().warning("Skipping a suggestion whose file is missing",
                                 artifact={'relevant_file': relevant_file,
                                           'one_sentence_summary': None})
            return False
        diff_file = self._get_diff_file(relevant_file.strip())
        if diff_file is None:
            get_logger().warning("Skipping a suggestion whose file is not part of the PR diff",
                                 artifact={'relevant_file': relevant_file.strip(),
                                           'relevant_lines_start': relevant_lines_start,
                                           'relevant_lines_end': relevant_lines_end})
            return False
        if diff_file.head_file and getattr(diff_file, "head_file_is_complete", True):
            range_resolvable = relevant_lines_end <= len(split_diff_lines(diff_file.head_file))
        else:
            range_resolvable = self._get_patch_range_lines(
                diff_file.patch, relevant_lines_start, relevant_lines_end) is not None
        if not range_resolvable:
            get_logger().warning("Skipping a suggestion whose line range is not within the file",
                                 artifact={'relevant_file': relevant_file.strip(),
                                           'relevant_lines_start': relevant_lines_start,
                                           'relevant_lines_end': relevant_lines_end})
            return False
        return True

    def _get_diff_file(self, relevant_file):
        diff_files = getattr(self.git_provider, "diff_files", None)
        if diff_files is None:
            diff_files = self.git_provider.get_diff_files()
        for file in diff_files or []:
            if file.filename and file.filename.strip() == relevant_file:
                return file
        return None

    def _validate_python_replacement_syntax(
        self,
        relevant_file: str,
        relevant_lines_start: int,
        relevant_lines_end: int,
        new_code_snippet: str,
    ) -> bool | None:
        """Return False only when a verified replacement makes valid Python fail compilation."""
        if not relevant_file.lower().endswith((".py", ".pyi", ".pyw")):
            return None

        diff_file = self._get_diff_file(relevant_file)
        if (diff_file is None
                or not diff_file.head_file
                or not getattr(diff_file, "head_file_is_complete", True)):
            return None

        try:
            compile(diff_file.head_file, relevant_file, "exec", dont_inherit=True)
        except (SyntaxError, ValueError):
            return None
        except Exception as e:
            get_logger().warning(f"Could not validate Python suggestion syntax: {e}")
            return None

        file_lines = split_diff_lines(diff_file.head_file)
        if (relevant_lines_start < 1
                or relevant_lines_end < relevant_lines_start
                or relevant_lines_end > len(file_lines)):
            return None
        file_lines[relevant_lines_start - 1:relevant_lines_end] = new_code_snippet.splitlines()

        try:
            compile("\n".join(file_lines), relevant_file, "exec", dont_inherit=True)
        except (SyntaxError, ValueError):
            return False
        except Exception as e:
            get_logger().warning(f"Could not validate Python suggestion syntax: {e}")
            return None
        return True

    @staticmethod
    def _get_patch_range_lines(patch, relevant_lines_start, relevant_lines_end) -> list[str] | None:
        target_lines = {}
        target_line = None
        target_remaining = 0
        for line in split_diff_lines(patch or ""):
            hunk_match = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
            if hunk_match:
                target_line = int(hunk_match.group(1))
                target_remaining = int(hunk_match.group(2) or 1)
                continue
            if target_line is None or target_remaining == 0 or line.startswith(("-", "\\")):
                continue
            if line.startswith((" ", "+")):
                if relevant_lines_start <= target_line <= relevant_lines_end:
                    target_lines[target_line] = line[1:]
                target_line += 1
                target_remaining -= 1

        if len(target_lines) != relevant_lines_end - relevant_lines_start + 1:
            return None
        return [target_lines[line_number]
                for line_number in range(relevant_lines_start, relevant_lines_end + 1)]

    def _validate_suggestion(self, relevant_file, relevant_lines_start, relevant_lines_end,
                             existing_code) -> tuple[bool, str, bool]:
        if relevant_lines_start < 1 or relevant_lines_end < relevant_lines_start:
            return False, "the anchored range is outside the file", False

        diff_file = self._get_diff_file(relevant_file)
        if diff_file is None:
            return False, "the file content is unavailable", False
        if diff_file.head_file and getattr(diff_file, "head_file_is_complete", True):
            file_lines = split_diff_lines(diff_file.head_file)
            if relevant_lines_end > len(file_lines):
                return False, "the anchored range is outside the file", False
            anchored_lines = file_lines[relevant_lines_start - 1:relevant_lines_end]
        else:
            anchored_lines = self._get_patch_range_lines(
                diff_file.patch, relevant_lines_start, relevant_lines_end)
            if anchored_lines is None:
                return False, "the file content is unavailable", False

        if not existing_code:
            return False, "the existing code is unavailable", True
        anchored_lines = [line.rstrip() for line in textwrap.dedent("\n".join(anchored_lines)).split("\n")]
        existing_lines = [line.rstrip() for line in textwrap.dedent(existing_code).splitlines()]
        if existing_lines != anchored_lines:
            return False, "the existing code does not match the anchored range", True
        return True, "", True

    def _suggestion_applyability(self, relevant_file, relevant_lines_start, relevant_lines_end,
                                 existing_code) -> tuple[bool, str]:
        is_applicable, fallback_reason, _ = self._validate_suggestion(
            relevant_file, relevant_lines_start, relevant_lines_end, existing_code)
        return is_applicable, fallback_reason

    def is_applicable_suggestion(self, relevant_file, relevant_lines_start, relevant_lines_end,
                                 existing_code) -> bool:
        return self._suggestion_applyability(relevant_file, relevant_lines_start,
                                             relevant_lines_end, existing_code)[0]

    @staticmethod
    def _shift_code_indentation(code_snippet: str, delta_spaces: int) -> str:
        shifted_lines = []
        for line in code_snippet.splitlines():
            if not line.strip():
                shifted_lines.append("")
                continue
            if delta_spaces > 0:
                shifted_lines.append(" " * delta_spaces + line)
            elif delta_spaces < 0:
                shift = -delta_spaces
                leading_whitespace = len(line) - len(line.lstrip())
                shifted_lines.append(line[min(shift, leading_whitespace):])
            else:
                shifted_lines.append(line)
        return "\n".join(shifted_lines)

    @staticmethod
    def _infer_space_indentation_unit(space_deltas: list[int]) -> int:
        if not space_deltas:
            return 1
        unique_deltas = sorted(set(space_deltas))
        for delta in unique_deltas:
            if delta * 2 in unique_deltas:
                return delta
        return unique_deltas[0]

    @staticmethod
    def _continuation_space_adjustments(
        lines: list[str],
        leading_whitespace: list[str],
    ) -> list[int]:
        openers = []
        adjustments = [0] * len(lines)
        closer_for = {"(": ")", "[": "]"}
        for index, (line, prefix) in enumerate(
            zip(lines, leading_whitespace, strict=True)
        ):
            stripped = line.strip()
            if not stripped:
                continue
            for opener_position in range(len(openers) - 1, -1, -1):
                opener_index, opener_prefix, closer = openers[opener_position]
                if prefix == opener_prefix and stripped.startswith(closer):
                    interior_indexes = [
                        line_index
                        for line_index in range(opener_index + 1, index)
                        if lines[line_index].strip()
                    ]
                    opener_spaces = opener_prefix.count(" ")
                    positive_offsets = [
                        leading_whitespace[line_index].count(" ") - opener_spaces
                        for line_index in interior_indexes
                        if leading_whitespace[line_index].count(" ") > opener_spaces
                    ]
                    if positive_offsets:
                        continuation_offset = min(positive_offsets)
                        for line_index in interior_indexes:
                            if leading_whitespace[line_index].count(" ") > opener_spaces:
                                adjustments[line_index] += continuation_offset
                    del openers[opener_position:]
                    break
            if stripped[-1] in closer_for:
                openers.append((index, prefix, closer_for[stripped[-1]]))
        return adjustments

    @staticmethod
    def _align_code_with_tabs(code_snippet: str, anchor_prefix: str) -> str:
        lines = code_snippet.splitlines()
        if not lines:
            return code_snippet
        leading_whitespace = [line[:len(line) - len(line.lstrip())] for line in lines]
        anchor_depth = len(anchor_prefix) - len(anchor_prefix.lstrip("\t"))
        anchor_alignment = anchor_prefix[anchor_depth:]
        initial_index, initial_prefix = next(
            (
                (index, prefix)
                for index, (line, prefix) in enumerate(
                    zip(lines, leading_whitespace, strict=True)
                )
                if line.strip()
            ),
            (0, ""),
        )
        initial_spaces = initial_prefix.count(" ")
        initial_tabs = initial_prefix.count("\t")
        continuation_adjustments = ValidationMixin._continuation_space_adjustments(
            lines,
            leading_whitespace,
        )
        initial_continuation_adjustment = continuation_adjustments[initial_index]
        adjusted_initial_spaces = initial_spaces - initial_continuation_adjustment
        space_deltas = [
            abs(
                prefix.count(" ")
                - continuation_adjustments[index]
                - adjusted_initial_spaces
            )
            for index, (line, prefix) in enumerate(
                zip(lines, leading_whitespace, strict=True)
            )
            if (
                line.strip()
                and prefix.count(" ") - continuation_adjustments[index]
                != adjusted_initial_spaces
            )
        ]
        space_unit = ValidationMixin._infer_space_indentation_unit(space_deltas)
        aligned_lines = []
        for index, (line, prefix) in enumerate(
            zip(lines, leading_whitespace, strict=True)
        ):
            if not line.strip():
                aligned_lines.append("")
                continue
            continuation_alignment = (
                continuation_adjustments[index] - initial_continuation_adjustment
            )
            relative_space_depth, alignment_spaces = divmod(
                prefix.count(" ")
                - initial_spaces
                - continuation_alignment,
                space_unit,
            )
            relative_depth = (
                prefix.count("\t") - initial_tabs
                + relative_space_depth
            )
            aligned_lines.append(
                "\t" * max(0, anchor_depth + relative_depth)
                + anchor_alignment
                + " " * (alignment_spaces + continuation_alignment)
                + line[len(prefix):]
            )
        return "\n".join(aligned_lines).rstrip("\n")

    def dedent_code(self, relevant_file, relevant_lines_start, new_code_snippet):
        try:  # dedent code snippet
            self.diff_files = getattr(self.git_provider, "diff_files", None)
            if self.diff_files is None:
                self.diff_files = self.git_provider.get_diff_files()
            original_initial_line = None
            for file in self.diff_files:
                if file.filename.strip() == relevant_file:
                    if file.head_file and getattr(file, "head_file_is_complete", True):
                        file_lines = split_diff_lines(file.head_file)
                        if relevant_lines_start > len(file_lines):
                            get_logger().warning(
                                "Could not dedent code snippet, because relevant_lines_start is out of range",
                                artifact={'filename': file.filename,
                                          'file_content': file.head_file,
                                          'relevant_lines_start': relevant_lines_start,
                                          'new_code_snippet': new_code_snippet})
                            return new_code_snippet
                        else:
                            original_initial_line = file_lines[relevant_lines_start - 1]
                    else:
                        patch_lines = self._get_patch_range_lines(
                            file.patch, relevant_lines_start, relevant_lines_start)
                        if patch_lines is None:
                            get_logger().warning(
                                "Could not dedent code snippet, because file content is unavailable",
                                artifact={'filename': file.filename,
                                          'relevant_lines_start': relevant_lines_start,
                                          'new_code_snippet': new_code_snippet})
                            return new_code_snippet
                        original_initial_line = patch_lines[0]
                    break
            if original_initial_line:
                suggested_initial_line = next(
                    (line for line in new_code_snippet.splitlines() if line.strip()),
                    "",
                )
                original_initial_spaces = len(original_initial_line) - len(original_initial_line.lstrip())
                suggested_initial_spaces = len(suggested_initial_line) - len(suggested_initial_line.lstrip())
                if original_initial_line.startswith("\t"):
                    original_prefix = original_initial_line[:original_initial_spaces]
                    new_code_snippet = self._align_code_with_tabs(new_code_snippet, original_prefix)
                else:
                    delta_spaces = original_initial_spaces - suggested_initial_spaces
                    new_code_snippet = self._shift_code_indentation(new_code_snippet, delta_spaces)
        except Exception as e:
            get_logger().error(f"Error when dedenting code snippet for file {relevant_file}, error: {e}")

        return new_code_snippet

    def validate_one_liner_suggestion_not_repeating_code(self, suggestion):
        try:
            existing_code = suggestion.get('existing_code', '').strip()
            if '...' in existing_code:
                return suggestion
            new_code = suggestion.get('improved_code', '').strip()

            relevant_file = suggestion.get('relevant_file', '').strip()
            diff_files = self.git_provider.get_diff_files()
            for file in diff_files:
                if file.filename.strip() == relevant_file:
                    # protections
                    if not file.head_file:
                        get_logger().info("head_file is empty")
                        return suggestion
                    head_file = file.head_file
                    base_file = file.base_file
                    if existing_code in base_file and existing_code not in head_file and new_code in head_file:
                        suggestion["score"] = 0
                        get_logger().warning(
                            "existing_code is in the base file but not in the head file, setting score to 0",
                            artifact={"suggestion": suggestion})
        except Exception as e:
            get_logger().exception("Error validating one-liner suggestion", artifact={"error": e})

        return suggestion
