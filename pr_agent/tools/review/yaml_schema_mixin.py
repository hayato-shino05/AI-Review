"""Review YAML schema: repair/parse/validate model output. Kept reachable
as ``PRReviewer.repair_yaml_string`` (business_logic_review.py calls it)."""

import re

from pydantic import ValidationError

from pr_agent.algo.output_models import PRReview
from pr_agent.algo.pr_processing import FallbackEligibleError
from pr_agent.algo.utils import load_yaml


def _pr():
    """Root pr_reviewer namespace: patched symbols resolve at call time."""
    from pr_agent.tools import pr_reviewer as _ns

    return _ns


class YamlSchemaMixin:
    @staticmethod
    def repair_yaml_string(yaml_str: str) -> str:
        """Tiền xử lý và sửa các lỗi cú pháp YAML phổ biến do LLM sinh ra trước khi parse.

        Xử lý: bo các dòng phân cách tài liệu '---'/'...'; bo ngoặc kép cho giá trị chứa
        dấu hai chấm không nháy (url: http://host:8080), dấu '#' bị hiểu nhầm là nhận xét,
        hoặc danh sách gạch ngang (JIRA-123 - JIRA-456); giữ nguyên thụt dang của từng dòng.
        """
        if not yaml_str:
            return yaml_str
        lines = yaml_str.split("\n")
        fixed: list[str] = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                fixed.append(line)
                continue
            # Bỏ dòng phân cách tài liệu YAML ('---', '...') do LLM thường thêm vào đầu/cuối.
            if stripped in ("---", "..."):
                continue
            indent = line[: len(line) - len(line.lstrip())]
            # Bỏ qua các khối literal scalar '|'/'|2' đã được xử lý riêng ở nơi khác.
            if stripped.startswith("|") or stripped.startswith(">"):
                fixed.append(line)
                continue
            if ":" not in stripped:
                fixed.append(line)
                continue
            m = re.search(r"(?<!:):(?!:)", stripped)
            if not m:
                fixed.append(line)
                continue
            key = stripped[: m.start()].rstrip()
            val = stripped[m.end() :].strip()
            # Chi tron quote khi gia tri co nguyen co chac chan gay loi YAML
            # (chua co ngoac nhung chua dau :, # hoac danh sach - ). Truoc do
            # bo qua gia tri da duoc bao ngoac de tranh double-quote.
            # Toan tu scope :: (C++/Rust) bo qua o tren, van con lai trong val.
            need_quote = False
            if val.startswith('"') or val.startswith("'"):
                need_quote = False
            elif ":" in val:
                need_quote = True
            elif "#" in val and not val.lstrip().startswith("#"):
                need_quote = True
            elif re.search(r"(^|\s)-\s+\S", val):
                need_quote = True
            if need_quote:
                fixed.append(f'{indent}{key}: "{val}"')
                continue
            fixed.append(line)
        return "\n".join(fixed)

    @staticmethod
    def _load_review_yaml(prediction: str) -> dict:
        from pr_agent.tools.pr_reviewer import PRReviewer

        repaired = PRReviewer.repair_yaml_string(prediction.strip())
        data = load_yaml(repaired,
                         keys_fix_yaml=["ticket_compliance_check", "estimated_effort_to_review_[1-5]:", "risk_level:",
                                        "merge_recommendation:", "security_concerns:", "key_issues_to_review:",
                                        "relevant_file:", "relevant_line:", "suggestion:"],
                        first_key='review', last_key='security_concerns')
        # Models occasionally omit security_concerns entirely; a None here fails
        # schema validation downstream, so normalize it to the explicit "No".
        if isinstance(data, dict) and isinstance(data.get("review"), dict):
            if data["review"].get("security_concerns") is None:
                data["review"]["security_concerns"] = "No"
        return data

    def _validate_review_schema(self, data: object) -> bool:
        is_valid = True
        try:
            PRReview.model_validate(data)
        except ValidationError as error:
            is_valid = False
            for err in error.errors():
                field_path = ".".join(str(part) for part in err.get("loc", ())) or "$"
                value = None if err.get("type") == "missing" else err.get("input")
                _pr().get_logger().warning(
                    "Review output failed schema validation",
                    artifact={
                        "field": field_path,
                        "value": value,
                    },
                )

        if isinstance(data, dict) and isinstance(data.get("review"), dict):
            review = data["review"]
            required_fields = (
                ("ticket_compliance_check", "related_tickets"),
                ("estimated_effort_to_review_[1-5]", "require_estimate_effort_to_review"),
                ("risk_level", "require_risk_assessment"),
                ("merge_recommendation", "require_merge_recommendation"),
                ("failure_modes", "require_failure_modes"),
                ("review_priority_files", "require_priority_files"),
                ("contribution_time_cost_estimate", "require_estimate_contribution_time_cost"),
                ("score", "require_score"),
                ("relevant_tests", "require_tests"),
                ("insights_from_user_answers", "question_str"),
                ("security_concerns", "require_security_review"),
                ("todo_sections", "require_todo_scan"),
                ("can_be_split", "require_can_be_split_review"),
            )
            vars_ = getattr(self, "vars", {})
            for field_name, setting_name in required_fields:
                if not vars_.get(setting_name) or field_name in review and review[field_name] is not None:
                    continue
                is_valid = False
                _pr().get_logger().warning(
                    "Review output failed schema validation",
                    artifact={"field": f"review.{field_name}", "value": None},
                )
        return is_valid

    @classmethod
    def _load_valid_review_yaml(cls, prediction: str, *, source: str = "model response") -> dict:
        """Parse one prediction and require the minimum publishable review shape."""
        data = cls._load_review_yaml(prediction)
        if not isinstance(data, dict) or not isinstance(data.get("review"), dict) or not data["review"]:
            raise FallbackEligibleError(f"{source} did not contain a non-empty review mapping")
        return data
