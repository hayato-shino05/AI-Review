import asyncio
from starlette_context import context, request_cycle_context
from pr_agent.config_loader import get_settings
from pr_agent.git_providers import get_git_provider_with_context
from pr_agent.algo.token_budget import AttemptTokenBudget
from pr_agent.algo.token_handler import TokenHandler
from pr_agent.algo.pr_processing import get_pr_diff

settings = get_settings(use_context=False)
scope_data = {
    "settings": settings,
    "installation_id": settings.github.installation_id
}
cm = request_cycle_context(scope_data)
cm.__enter__()

try:
    git_provider = get_git_provider_with_context("https://github.com/hayato-shino05/library-management/pull/266")
    diff = get_pr_diff(
        git_provider,
        TokenHandler(
            getattr(git_provider, "pr", None),
            {},
            "",
            ""
        ),
        "openai/openrouter/nvidia/nemotron-3-ultra-550b-a55b:free",
        add_line_numbers_to_hunks=True,
        disable_extra_lines=True,
    )
    
    print("Diff length:", len(diff))
    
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

    variables = {
        "diff": diff,
        "verdict": "FALSE_POSITIVE",
        "finding": "Lỗi múi giờ formatDateTime",
        "evidence": "App này chỉ phục vụ độc giả nội bộ Nhật Bản (JST), không cần hiển thị múi giờ",
        "invariant": "Hệ thống phục vụ thị trường đơn quốc gia JST mặc định không cần badge timezone"
    }
    
    user_prompt = VALIDATION_USER_PROMPT.format(**variables)
    
    print("User prompt (formatted) length:", len(user_prompt))
    print("First 100 chars:", user_prompt[:100])
    print("Last 100 chars:", user_prompt[-100:])
    
    # Now check what gets rendered
    from jinja2 import StrictUndefined
    from jinja2.sandbox import SandboxedEnvironment
    
    env = SandboxedEnvironment(undefined=StrictUndefined)
    
    try:
        system_rendered = env.from_string(VALIDATION_SYSTEM_PROMPT).render(variables)
        print("System rendered OK, length:", len(system_rendered))
    except Exception as e:
        print("System render error:", e)
    
    try:
        user_rendered = env.from_string(user_prompt).render(variables)
        print("User rendered OK, length:", len(user_rendered))
    except Exception as e:
        print("User render error:", e)
        # Check character at 7616
        if len(user_rendered) > 7616:
            ch = user_rendered[7616]
            code = ord(ch)
            hex_code = format(code, "04X")
            print("Char at 7616:  + ch +  (U+" + hex_code + ")")
            print("Context: ..." + user_rendered[7600:7630] + "...")
    
    print("\nVALIDATION_SYSTEM_PROMPT contains {diff}:", "{diff}" in VALIDATION_SYSTEM_PROMPT)
    
finally:
    cm.__exit__(None, None, None)
