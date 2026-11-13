import json
import time
from pathlib import Path
from pr_agent.config_loader import get_settings
from pr_agent.git_providers import get_git_provider_with_context
from pr_agent.log import get_logger

class PRFeedback:
    def __init__(self, pr_url: str, args: list = None, ai_handler = None):
        self.pr_url = pr_url
        self.args = args or []
        self.git_provider = get_git_provider_with_context(pr_url)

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

            entry = {
                "timestamp": int(time.time()),
                "pr_url": self.pr_url,
                "raw": feedback_raw,
                "verdict": verdict,
                "finding": finding,
                "evidence": evidence,
                "invariant": invariant,
            }

            with open(feedback_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

            get_logger().info(f"[PRFeedback] Recorded feedback for {repo_name}: {verdict}")

            confirm_msg = (
                f"✅ **Đã ghi nhận phản hồi vào Self-Improving Memory Loop**\n\n"
                f"- **Verdict**: `{verdict}`\n"
                f"- **Mục tiêu**: {finding or 'N/A'}\n"
                f"- **Bằng chứng**: {evidence or 'N/A'}\n"
                f"- **Quy tắc đúc kết**: {invariant or feedback_raw}\n\n"
                f"🧠 *Theo nguyên lý Self-Improving AI Systems (Andrew Ng): Phản hồi này đã được lưu vào tri thức repository `{repo_name}` và sẽ được tự động nạp vào prompt review tiếp theo để tránh lặp lại False Positive.*"
            )
            self.git_provider.publish_comment(confirm_msg)
            return True
        except Exception as e:
            get_logger().error(f"[PRFeedback] Failed to process feedback: {e}")
            self.git_provider.publish_comment(f"❌ **Lỗi khi xử lý feedback**: {e}")
            return False
