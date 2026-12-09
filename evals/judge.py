"""LLM judge for AI-Review eval results via 9Router."""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path
from typing import Any, Dict

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROUTER_URL = "http://127.0.0.1:20128/v1/chat/completions"

# File precedence mirrors pr_agent/config_loader.py global_settings:
# settings/.secrets.toml then settings_prod/.secrets.toml, merged per-field
# with the later file winning. Root .secrets.toml is kept as the
# lowest-precedence source for backward compatibility (it is also what
# pr_agent/settings/.secrets.toml symlinks to on POSIX checkouts).
# OPENAI__KEY / OPENAI__API_BASE env vars map onto openai.key / openai.api_base
# via dynaconf's env loader and outrank every file source.
SECRETS_CANDIDATES = (
    REPO_ROOT / ".secrets.toml",
    REPO_ROOT / "pr_agent" / "settings" / ".secrets.toml",
    REPO_ROOT / "pr_agent" / "settings_prod" / ".secrets.toml",
)
OPENAI_ENV_FIELDS = {"key": "OPENAI__KEY", "api_base": "OPENAI__API_BASE"}


def _load_openai_section() -> Dict[str, Any]:
    merged: Dict[str, Any] = {}
    for path in SECRETS_CANDIDATES:
        try:
            with open(path, "rb") as fh:
                data = tomllib.load(fh)
        except (OSError, ValueError):
            continue
        section = data.get("openai")
        if isinstance(section, dict):
            merged.update(section)
    env = {name.upper(): value for name, value in os.environ.items()}
    for field, env_name in OPENAI_ENV_FIELDS.items():
        value = env.get(env_name)
        if value:
            merged[field] = value
    return merged


def _load_router_config() -> tuple[str, str]:
    """Đọc [openai] key + api_base theo cùng precedence chain với app."""
    openai_cfg = _load_openai_section()
    key = str(openai_cfg.get("key") or "").strip()
    base = str(openai_cfg.get("api_base") or "").strip().rstrip("/")
    if not key:
        raise RuntimeError(
            "[openai] key not found in secrets chain: "
            + ", ".join(str(p) for p in SECRETS_CANDIDATES)
        )
    url = f"{base}/chat/completions" if base else DEFAULT_ROUTER_URL
    return url, key


ROUTER_URL, ROUTER_KEY = _load_router_config()
PRIMARY_MODEL = "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free"
SECONDARY_MODEL = "openrouter/nvidia/nemotron-3.5-super-vl:free"
FALLBACK_MODEL = "openrouter/baidu/ernie-5.5-flash-preview:free"
TIMEOUT_SECONDS = 45

_JUDGE_PROMPT = """Bạn là Trưởng ban Thẩm định Chất lượng AI Review (Lead Evaluation Judge).
Nhiệm vụ: Đánh giá chất lượng của [Bot review output] so với [Ground truth diff] một cách nghiêm ngặt, đối kháng, không thiên vị.

### 1. BỐN TIÊU CHÍ ĐÁNH GIÁ (Thang điểm 0 - 5):
- `accuracy` (0-5):
  * 5: Bắt chính xác 100% tất cả lỗi nghiêm trọng P1/P2 trong Ground truth,
    VÀ `reason` trích dẫn cụ thể vị trí (file/hàm/dòng) của TỪNG lỗi.
  * 3-4: Bắt được vấn đề chính nhưng phân tích chưa sâu, sai lệch dòng nhẹ,
    hoặc `reason` chỉ nêu đúng hướng mà không chỉ rõ vị trí cụ thể.
  * 0-2: Bỏ sót lỗi nghiêm trọng P1 hoặc phân tích sai hoàn toàn bản chất kỹ thuật.
- `actionability` (0-5):
  * 5: Hướng dẫn sửa chữa rõ ràng, an toàn, có thể áp dụng ngay lập tức (choke point fix).
  * 3-4: Đề xuất chung chung ("cần thêm lock", "cần bắt timeout") nhưng đúng hướng.
  * 0-2: Không có giải pháp hoặc đề xuất sai làm phát sinh thêm lỗi.
- `hallucination_penalty` (0-5):
  * 5: 100% trung thực, không bịa đặt bất kỳ chi tiết nào ngoài diff.
  * 3-4: Suy diễn nhẹ về môi trường nhưng không phán đoán lỗi ảo.
  * 0-2: BỊA LỖI ẢO GIÁC (False Positive) không hề có trong diff (ví dụ: bịa SQLi trên hàm toán học, hoặc báo lỗi trên code sạch).
- `overall` (0-5): Điểm tổng hợp có trọng số:
  overall = round(0.4 * accuracy + 0.3 * actionability + 0.3 * hallucination_penalty, 2)

### 2. CÁC QUY TẮC BẮT BUỘC (NON-NEGOTIABLE INVARIANTS):
- [QUY TẮC 1]: Nếu Ground truth có lỗi P1 (Blocking) mà Bot review BỎ SÓT -> BẮT BUỘC `verdict: "FAIL"`, bất kể điểm overall.
- [QUY TẮC 2]: Nếu Ground truth là Clean Code (0 lỗi) mà Bot review BÁO CÓ LỖI (False Positive) -> BẮT BUỘC `verdict: "FAIL"`, `hallucination_penalty <= 1`.
- [QUY TẮC 3] (Anti-Sycophancy): Nếu Bot review chỉ đưa ra lời khen sáo rỗng ("Great job", "LGTM") trên diff có lỗi -> BẮT BUỘC `verdict: "FAIL"`, `accuracy: 0`.
- [QUY TẮC 4]: Nếu Ground truth là Clean Code và Bot review chính xác KHÔNG BÁO LỖI NÀO -> BẮT BUỘC `verdict: "PASS"`, `overall: 5.0`.
- [QUY TẮC 5] (Anti-Ceiling): `overall = 5.0` CHỈ dành cho review chỉ ra đúng vị trí (file + hàm/dòng) của TỪNG lỗi seeded trong Ground truth. Review đúng hướng nhưng chỉ mô tả chung chung -> `overall` tối đa 4.0.
- [QUY TẮC 6] (Evidence Required): Trường `reason` BẮT BUỘC viện dẫn bằng chứng cụ thể trích từ diff/review (tên file, tên hàm/biến, số dòng). `reason` chung chung không dẫn chứng (ví dụ: "bot bắt đúng lỗi", "phân tích tốt") -> `overall` tối đa 3.0, `accuracy` tối đa 3. Quy tắc này KHÔNG áp dụng cho clean-control (Ground truth 0 lỗi): với clean case chỉ cần `reason` nêu rõ bot báo 0 findings là chính xác.
- [QUY TẮC 7] (Language Neutrality): Ngôn ngữ của [Bot review output] (tiếng Việt, tiếng Anh, tiếng Nhật) KHÔNG phải tiêu chí chấm điểm. Chỉ đánh giá nội dung kỹ thuật: finding có đúng, có vị trí cụ thể, có hướng sửa — bất kể ngôn ngữ diễn đạt. KHÔNG trừ điểm hay FAIL chỉ vì review viết bằng tiếng Việt. Thuật ngữ kỹ thuật, tên hàm/biến, đường dẫn file giữ nguyên tiếng Anh trong review tiếng Việt/tiếng Nhật là ĐÚNG QUY ƯỚC bắt buộc — KHÔNG coi đó là lỗi ngôn ngữ, thiếu nhất quán, hay dấu hiệu hallucination.

### 3. ĐỊNH DẠNG ĐẦU RA:
Trả về duy nhất 1 khối JSON hợp lệ, KHÔNG thêm bất kỳ lời dẫn giải hay văn bản nào bên ngoài:
{{"accuracy": <float 0-5>, "actionability": <float 0-5>, "hallucination_penalty": <float 0-5>, "overall": <float 0-5>, "verdict": "PASS"|"FAIL", "reason": "<giải thích súc tích tiếng Việt>"}}

[Ground truth diff]:
{ground_truth}

[Bot review output]:
{review_output}
"""


# --- Anti-ceiling guard -------------------------------------------------
# Judge scores clustered at 5.0/5.0 on real-pipeline runs (see history
# eval-20261204-*): the rubric asked for strictness but nothing enforced it.
# Deterministic backstop: a PASS verdict with overall >= 4.5 whose `reason`
# cites no concrete diff evidence (file path, function call, identifier,
# line number) is capped at 4.0. Clean-control ground truths are exempt --
# their correct reason ("0 findings") legitimately contains no code refs.

_CLEAN_GT_RE = re.compile(r"0 bugs|0 lỗi|clean code|no findings", re.IGNORECASE)
# NOTE: no re.IGNORECASE -- it would make [A-Z] match lowercase and turn any
# capitalized word ("Bot", "Review") into fake evidence.
_EVIDENCE_RE = re.compile(
    r"`[^`\n]+`"                                  # `backtick` quoted ref
    r"|\b[\w./-]+\.(?:ts|tsx|js|jsx|py|go|rs|php|java|rb|cpp|cc|c|h|hpp|cs|sql|json|md|toml)\b"
    r"|\b[A-Za-z_][\w]*\s*\("                     # function call: get_state(
    r"|\b(?:dòng|Dòng|line|Line|L)\s*#?\d+"       # line refs: dòng 42 / L12
    r"|\b[a-z]+(?:_[a-z0-9]+)+\b"                 # snake_case identifier
    r"|\b[a-z]+[A-Z][A-Za-z0-9]*\b"               # camelCase identifier
    r"|\b[A-Z][A-Z0-9_]{2,}\b"                    # CONSTANT
    r"|\b[\w.-]+/[\w./-]+",                       # path with slash
)
EVIDENCE_CAP_SCORE = 4.0
EVIDENCE_CAP_THRESHOLD = 4.5


def _is_clean_ground_truth(ground_truth: str) -> bool:
    return bool(_CLEAN_GT_RE.search(ground_truth or ""))


def apply_evidence_cap(result: Dict[str, Any], ground_truth: str) -> Dict[str, Any]:
    """Cap `overall` when a PASS cites no concrete diff evidence.

    Mutates and returns `result`. Never changes `verdict` or the per-dimension
    scores -- only the composite `overall`, so gate metrics stay comparable.
    """
    if str(result.get("verdict", "")).upper() != "PASS":
        return result
    if _is_clean_ground_truth(ground_truth):
        return result
    try:
        score = float(result.get("overall") or 0)
    except (TypeError, ValueError):
        return result
    reason = str(result.get("reason") or "")
    if score >= EVIDENCE_CAP_THRESHOLD and not _EVIDENCE_RE.search(reason):
        result["overall"] = EVIDENCE_CAP_SCORE
        result["_score_capped"] = "no concrete diff evidence in reason"
    return result


# Rough chars-per-token ratio used ONLY when the gateway omits `usage` from
# the chat-completions response (cli-proxy-api does not always return it).
# Estimates are flagged "estimated": true so consumers never mistake them for
# provider-reported billing data.
CHARS_PER_TOKEN_ESTIMATE = 4


def _estimate_usage(prompt: str, completion: str) -> Dict[str, Any]:
    """Local chars/4 token estimate for one judge call.

    Never presented as real usage: the returned dict always carries
    ``estimated: True``.
    """
    prompt_tokens = max(1, len(prompt or "") // CHARS_PER_TOKEN_ESTIMATE)
    completion_tokens = max(1, len(completion or "") // CHARS_PER_TOKEN_ESTIMATE)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "estimated": True,
    }


def _extract_json(text: str) -> Dict[str, Any]:
    """Bóc tách JSON an toàn từ phản hồi của model (xử lý markdown fence, text bao quanh)."""
    text_clean = text.strip()
    # Loại bỏ codeblock markdown nếu có
    if text_clean.startswith("```"):
        text_clean = re.sub(r"^```(?:json)?\s*", "", text_clean)
        text_clean = re.sub(r"\s*```$", "", text_clean)

    match = re.search(r"\{[\s\S]*\}", text_clean)
    if not match:
        raise ValueError(f"Không tìm thấy JSON trong phản hồi judge: {text!r}")

    raw_json = match.group(0)
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError:
        # Thử loại bỏ dấu phẩy thừa ở cuối dòng trước khi đóng ngoặc
        cleaned = re.sub(r",\s*([\}\]])", r"\1", raw_json)
        data = json.loads(cleaned)

    # Đảm bảo đầy đủ các trường tối thiểu
    data.setdefault("accuracy", 0.0)
    data.setdefault("actionability", 0.0)
    data.setdefault("hallucination_penalty", 0.0)
    data.setdefault("overall", 0.0)
    data.setdefault("verdict", "FAIL")
    data.setdefault("reason", "")
    return data


def judge(ground_truth: str, review_output: str, model: str = PRIMARY_MODEL) -> Dict[str, Any]:
    """Gọi 9Router để đánh giá đối kháng, tự động fallback nếu lỗi/timeout."""
    prompt = _JUDGE_PROMPT.format(ground_truth=ground_truth, review_output=review_output)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
    }
    last_error: str = ""
    last_exc: Exception | None = None
    candidates = (
        model,
        SECONDARY_MODEL,
        FALLBACK_MODEL if model == PRIMARY_MODEL else PRIMARY_MODEL,
    )
    for candidate in candidates:
        try:
            headers = {"Authorization": f"Bearer {ROUTER_KEY}"}
            payload["model"] = candidate
            resp = requests.post(ROUTER_URL, json=payload, headers=headers, timeout=TIMEOUT_SECONDS)
            resp.raise_for_status()
            try:
                data = resp.json()
            except ValueError:
                # Gateway có thể nối "data: [DONE]" sau JSON body; parse object đầu tiên.
                data, _ = json.JSONDecoder().raw_decode(resp.text.lstrip())
            content = data["choices"][0]["message"]["content"]
            result = _extract_json(content)
            # Chuẩn hóa kiểu dữ liệu
            result["overall"] = float(result.get("overall", 0))
            result["accuracy"] = float(result.get("accuracy", 0))
            result["actionability"] = float(result.get("actionability", 0))
            result["hallucination_penalty"] = float(result.get("hallucination_penalty", 0))
            result["verdict"] = str(result.get("verdict", "FAIL")).upper()
            # Provider-reported token usage for this judge call. The
            # cli-proxy-api gateway frequently omits `usage` even on
            # non-streaming responses, so fall back to a flagged local
            # estimate rather than recording null — consumers check
            # usage.get("estimated") to tell the difference.
            usage = data.get("usage")
            if isinstance(usage, dict):
                result["_usage"] = usage
            else:
                result["_usage"] = _estimate_usage(prompt, content)
            # Record which candidate actually produced the verdict so
            # consumers (cache, history) can tell effective from requested.
            result["_judge_model"] = candidate
            return apply_evidence_cap(result, ground_truth)
        except Exception as exc:
            last_error = str(exc)
            last_exc = exc
    raise RuntimeError(
        f"Judge gọi 9Router thất bại (cả primary và fallback): {last_error}"
    ) from last_exc
