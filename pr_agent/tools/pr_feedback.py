import json
import time
from dataclasses import dataclass, asdict
from enum import Enum
from pathlib import Path
from typing import Optional

from pr_agent.algo.pr_processing import get_pr_diff
from pr_agent.algo.token_budget import AttemptTokenBudget
from pr_agent.algo.token_handler import TokenHandler
from pr_agent.algo.utils import ModelType, route_primary_model
from pr_agent.config_loader import get_settings
from pr_agent.git_providers import get_git_provider_with_context
from pr_agent.log import get_logger


class FeedbackVerdict(str, Enum):
    VALID = "VALID"
    PARTIALLY_VALID = "PARTIALLY_VALID"
    INVALID = "INVALID"


@dataclass
class FeedbackValidation:
    verdict: FeedbackVerdict
    correct_points: list[str]
    incorrect_points: list[str]
    distilled_invariant: Optional[str]
    confidence: float
    reasoning: str

    def to_dict(self) -> dict:
        d = asdict(self)
        d["verdict"] = self.verdict.value
        return d


VALIDATION_SYSTEM_PROMPT = """Bạn là một chuyên gia Code Review Adversarial (Adversarial Code Reviewer).
Nhiệm vụ: Thẩm định phản hồi của developer đối chiếu với PR diff thực tế.

NGUYÊN TẮC BẤT BIỆN (INVARIANT PRINCIPLES):
1. CHỈ chấp nhận feedback có bằng chứng trực tiếp từ diff (line numbers, code snippets)
2. BÁC BỎ feedback dựa trên hiểu lầm ngôn ngữ (ví dụ: volatile != thread-safe cho compound actions)
3. PHÁT HIỆN race condition thực sự vs false positive (volatile snapshot publication vs check-then-act)
4. ĐÚC KẾT invariant: quy tắc tổng quát, KHÔNG phụ thuộc biến/hàm/file cụ thể, có thể áp dụng repo-wide

ĐỊNH DẠNG TRẢ VỀ (JSON only):
{
  "verdict": "VALID|PARTIALLY_VALID|INVALID",
  "correct_points": ["điểm 1 có evidence từ diff", "điểm 2..."],
  "incorrect_points": ["điểm sai 1 với evidence", "điểm sai 2..."],
  "distilled_invariant": "Quy tắc bất biến súc tích, tổng quát cho repo (null nếu INVALID)",
  "confidence": 0.95,
  "reasoning": "Lý giải từng điểm, trích dẫn line numbers từ diff"
}"""


VALIDATION_USER_PROMPT = """=== PR DIFF (đã có line numbers) ===
{diff}

=== PHẢN HỒI CẦN THẨM ĐỊNH ===
Verdict gốc: {verdict}
Mục tiêu: {finding}
Bằng chứng user cung cấp: {evidence}
Quy tắc user đề xuất: {invariant}

=== YÊU CẦU ===
1. Đối chiếu từng claim trong feedback với code thực tế trong diff
2. Xác định điểm đúng/sai với evidence cụ thể (line number, code snippet)
3. Đúc kết invariant REPO-WIDE (không chứa tên biến/hàm/file cụ thể)
4. Trả về JSON theo format yêu cầu
"""


class PRFeedback:
    def __init__(self, pr_url: str, args: list = None, ai_handler=None):
        self.pr_url = pr_url
        self.args = args or []
        self.git_provider = get_git_provider_with_context(pr_url)
        self.ai_handler = ai_handler

    async def run(self) -> bool:
        try:
            feedback_raw = " ".join(self.args).strip()
            if not feedback_raw:
                msg = (
                    "⚠️ **Cú pháp lệnh feedback chưa đúng**\n\n"
                    "Cú pháp chuẩn:\n"
                    "`@shino-review feedback \"<verdict> | <finding_id> | <bằng chứng> | <invariant>\"`\n\n"
                    "Hoặc phản hồi tự do:\n"
                    "`@shino-review feedback \"Lỗi #1 là false positive do scheduler chạy vô điều kiện\"`"
                )
                self.git_provider.publish_comment(msg)
                return True

            repo_name = getattr(self.git_provider, "repo", None) or "default_repo"
            repo_safe = str(repo_name).replace("/", "_")
            base_path = Path("/opt/AI-Review/repo_memory" if Path("/opt/AI-Review").exists() else "/opt/devbox/opt/AI-Review/repo_memory")
            memory_dir = base_path / repo_safe
            memory_dir.mkdir(parents=True, exist_ok=True)
            feedback_file = memory_dir / "feedback.jsonl"

            parts = [p.strip() for p in feedback_raw.split("|")]
            verdict = parts[0] if len(parts) > 0 else "FEEDBACK"
            finding = parts[1] if len(parts) > 1 else ""
            evidence = parts[2] if len(parts) > 2 else ""
            invariant = parts[3] if len(parts) > 3 else (feedback_raw if len(parts) <= 1 else "")

            # 1. Fetch PR diff with line numbers
            diff = await self._fetch_pr_diff()

            # 2. Validate feedback against diff using AI (Nemotron 120B/550B)
            validation = await self._validate_feedback_with_ai(
                diff=diff,
                verdict=verdict,
                finding=finding,
                evidence=evidence,
                invariant=invariant
            )

            # 3. Prepare entry with validation result
            entry = {
                "timestamp": int(time.time()),
                "pr_url": self.pr_url,
                "raw": feedback_raw,
                "verdict": verdict,
                "finding": finding,
                "evidence": evidence,
                "invariant": invariant,
                "validation": validation.to_dict()
            }

            # 4. Only store distilled invariant if VALID or PARTIALLY_VALID (prevent memory poisoning)
            if validation.verdict in (FeedbackVerdict.VALID, FeedbackVerdict.PARTIALLY_VALID):
                entry["invariant"] = validation.distilled_invariant or invariant
                await self._append_feedback(feedback_file, entry)
                memory_status = "✅ **Invariant đã nạp vào Self-Improving Memory Loop**"
            else:
                # INVALID: don't store invariant, only log raw for audit trail
                entry["invariant"] = None
                await self._append_feedback(feedback_file, entry)
                memory_status = "❌ **Feedback INVALID — Không nạp invariant vào memory (tránh memory poisoning)**"

            # 5. Publish adjudication report to PR comment
            report = self._format_validation_report(validation, memory_status, finding, evidence)
            self.git_provider.publish_comment(report)
            get_logger().info(f"[PRFeedback] Validated feedback for {repo_name}: {validation.verdict.value}")
            return True

        except Exception as e:
            get_logger().error(f"[PRFeedback] Failed to process feedback: {e}")
            self.git_provider.publish_comment(f"❌ **Lỗi khi xử lý feedback**: {e}")
            return False

    async def _fetch_pr_diff(self) -> str:
        """Fetch PR diff using existing token-budget-aware logic with line numbers."""
        try:
            settings = get_settings()
            # Use reviewer prompt config for token budgeting context
            system_prompt = getattr(settings, 'pr_reviewer_prompt', None)
            user_prompt = getattr(settings, 'pr_reviewer_prompt', None)
            if system_prompt and hasattr(system_prompt, 'system'):
                system_prompt = system_prompt.system
            else:
                system_prompt = ""
            if user_prompt and hasattr(user_prompt, 'user'):
                user_prompt = user_prompt.user
            else:
                user_prompt = ""

            token_handler = TokenHandler(
                getattr(self.git_provider, "pr", None),
                {},
                system_prompt,
                user_prompt
            )
            model = route_primary_model(ModelType.WEAK, self.git_provider)
            if model is None:
                model = settings.config.get("model", "gpt-4o-mini")

            diff = get_pr_diff(
                self.git_provider,
                token_handler,
                model,
                add_line_numbers_to_hunks=True,
                disable_extra_lines=True,
            )
            return diff or ""
        except Exception as e:
            get_logger().warning(f"[PRFeedback] Failed to fetch diff: {e}")
            return ""

    async def _validate_feedback_with_ai(
        self,
        diff: str,
        verdict: str,
        finding: str,
        evidence: str,
        invariant: str
    ) -> FeedbackValidation:
        """Call AI handler to validate feedback against actual PR diff."""

        if not diff or not self.ai_handler:
            # Fallback: no diff or no AI handler -> conservative INVALID
            return FeedbackValidation(
                verdict=FeedbackVerdict.INVALID,
                correct_points=[],
                incorrect_points=["Không có diff hoặc AI handler để thẩm định"],
                distilled_invariant=None,
                confidence=0.0,
                reasoning="Thiếu diff hoặc ai_handler, không thể xác thực. Conservative: INVALID."
            )

        # Build user prompt with diff (will be fitted to token budget)
        user_prompt = VALIDATION_USER_PROMPT.format(
            diff=diff,
            verdict=verdict,
            finding=finding,
            evidence=evidence,
            invariant=invariant
        )

        # Token budget fitting
        settings = get_settings()
        model_result = route_primary_model(ModelType.STRONG, self.git_provider)  # Nemotron 120B/550B
        if model_result:
            model, deployment_id = model_result
        else:
            model = settings.config.get("model", "gpt-4o")
            deployment_id = settings.config.get("deployment_id")

        variables = {"diff": diff, "verdict": verdict, "finding": finding,
                     "evidence": evidence, "invariant": invariant}

        token_handler = TokenHandler(
            getattr(self.git_provider, "pr", None),
            variables,
            VALIDATION_SYSTEM_PROMPT,
            user_prompt
        )

        budget = AttemptTokenBudget.for_prompt_attempt(
            model,
            getattr(self.git_provider, "pr", None),
            variables,
            VALIDATION_SYSTEM_PROMPT,
            user_prompt,
            ai_handler=self.ai_handler
        )

        # Fit diff to token budget
        fitted = budget.fit_prompt_variable(
            variables,
            "diff",
            diff,
            ai_handler=self.ai_handler,
            default_output_tokens=2000,
            preserve_minimum=True
        )

        fitted_user_prompt = VALIDATION_USER_PROMPT.format(
            diff=fitted.optional_text,
            verdict=verdict,
            finding=finding,
            evidence=evidence,
            invariant=invariant
        )

        # Call AI
        response = ""
        try:
            response, _ = await self.ai_handler.chat_completion(
                model=model,
                temperature=0.1,
                system=VALIDATION_SYSTEM_PROMPT,
                user=fitted_user_prompt
            )

            # Parse JSON response
            result = json.loads(response.strip())
            return FeedbackValidation(
                verdict=FeedbackVerdict(result["verdict"]),
                correct_points=result.get("correct_points", []),
                incorrect_points=result.get("incorrect_points", []),
                distilled_invariant=result.get("distilled_invariant"),
                confidence=float(result.get("confidence", 0.5)),
                reasoning=result.get("reasoning", "")
            )
        except (json.JSONDecodeError, KeyError, ValueError, Exception) as e:
            get_logger().warning(f"[PRFeedback] Validation parse failed: {e}, response: {response[:200] if 'response' in locals() else 'N/A'}")
            # Conservative fallback: INVALID to prevent memory poisoning
            return FeedbackValidation(
                verdict=FeedbackVerdict.INVALID,
                correct_points=[],
                incorrect_points=[f"AI validation error: {type(e).__name__}"],
                distilled_invariant=None,
                confidence=0.0,
                reasoning=f"Parse/execution error, conservative INVALID: {e}"
            )

    async def _append_feedback(self, feedback_file: Path, entry: dict) -> None:
        """Append feedback entry to JSONL file."""
        with open(feedback_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _format_validation_report(
        self,
        validation: FeedbackValidation,
        memory_status: str,
        finding: str,
        evidence: str
    ) -> str:
        """Format adjudication report for PR comment."""
        verdict_emoji = {
            FeedbackVerdict.VALID: "✅",
            FeedbackVerdict.PARTIALLY_VALID: "⚠️",
            FeedbackVerdict.INVALID: "❌"
        }
        emoji = verdict_emoji.get(validation.verdict, "❓")

        lines = [
            f"## {emoji} **Kết Quả Thẩm Định Phản Hồi**",
            "",
            f"**Verdict**: `{validation.verdict.value}`  (Confidence: {validation.confidence:.0%})",
            f"**Mục tiêu**: {finding or 'N/A'}",
            f"**Bằng chứng user**: {evidence or 'N/A'}",
            "",
            "### 📋 Phân Tích Chi Tiết",
            ""
        ]

        if validation.correct_points:
            lines.append("**✅ Điểm ĐÚNG (có evidence từ diff):**")
            for pt in validation.correct_points:
                lines.append(f"- {pt}")
            lines.append("")

        if validation.incorrect_points:
            lines.append("**❌ Điểm SAI / CẢNH BÁO:**")
            for pt in validation.incorrect_points:
                lines.append(f"- {pt}")
            lines.append("")

        if validation.distilled_invariant:
            lines.append("### 🧠 **Invariant Đúc Kết (Repo-Wide)**")
            lines.append(f"> {validation.distilled_invariant}")
            lines.append("")

        lines.append(f"### 💡 **Lý Giải**")
        lines.append(f"> {validation.reasoning}")
        lines.append("")
        lines.append(f"---\n{memory_status}")

        return "\n".join(lines)