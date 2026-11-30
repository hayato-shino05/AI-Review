# Eval Scorecard

- **Timestamp:** 2026-11-30T17:40:09.589Z
- **Duration:** 11ms
- **Suites:** 6 | **Checks:** 21 | **Passed:** 17 | **Failed:** 4
- **Overall:** 81.0% — FAIL

## Bảng Tổng Kết Đánh Giá (Suite Summary Table)

| Suite | Layer | Status | Passed | Failed | Total | Tỷ Lệ | Tiêu Thụ Token (Avg / Total) |
|---|---|---|---:|---:|---:|---:|---:|
| ai-review-structure | structural | PASS | 8 | 0 | 8 | 100.0% | - |
| ai-review-structure-fuzzy-dedup | structural | FAIL | 4 | 1 | 5 | 80.0% | - |
| ai-review-structure-review-upgrade |  | FAIL | 0 | 1 | 1 | 0.0% | - |
| ai-review-structure-review-state |  | FAIL | 0 | 1 | 1 | 0.0% | - |
| ai-review-structure-verifier |  | FAIL | 0 | 1 | 1 | 0.0% | - |
| ai-review-structure-diff-redaction | structural | PASS | 5 | 0 | 5 | 100.0% | - |


## Suites

| Suite | Layer | Status | Passed | Failed | Total |
|---|---|---|---:|---:|---:|
| ai-review-structure | structural | PASS | 8 | 0 | 8 |
| ai-review-structure-fuzzy-dedup | structural | FAIL | 4 | 1 | 5 |
| ai-review-structure-review-upgrade |  | FAIL | 0 | 1 | 1 |
| ai-review-structure-review-state |  | FAIL | 0 | 1 | 1 |
| ai-review-structure-verifier |  | FAIL | 0 | 1 | 1 |
| ai-review-structure-diff-redaction | structural | PASS | 5 | 0 | 5 |

## Failures

- **ai-review-structure-fuzzy-dedup** → `fuzzy_jaccard_threshold_constant @ pr_agent/algo/fuzzy_dedup.py`: Pattern /FUZZY_JACCARD_THRESHOLD\s*=\s*0\.60/ not found in pr_agent/algo/fuzzy_dedup.py
- **ai-review-structure-review-upgrade** → `spec_loaded`: spec not found: ../../opt/AI-Review/evals/specs/ai-review-structure-review-upgrade.json
- **ai-review-structure-review-state** → `spec_loaded`: spec not found: ../../opt/AI-Review/evals/specs/ai-review-structure-review-state.json
- **ai-review-structure-verifier** → `spec_loaded`: spec not found: ../../opt/AI-Review/evals/specs/ai-review-structure-verifier.json


## Bảng Đối Chiếu Xu Hướng Lịch Sử (Historical Trend Diff)

- **Baseline Run (Trước):** `2026-11-30-170742` (2026-11-30T17:07:42.309Z)
- **Target Run (Sau):** `2026-11-30-174009` (2026-11-30T17:40:09.589Z)

### 1. Tổng Thể KPI & Kiểm Thử (Scorecard Totals)

| Chỉ Số (Metric) | Baseline | Target | Chênh Lệch (Delta) | Xu Hướng |
|---|---:|---:|---:|---|
| **Tỷ Lệ Pass** | 100.00% | 80.95% | -19.05% | 🔴 Suy giảm |
| **Tổng Checks** | 6 | 21 | +15.00 | - |
| **Checks Passed** | 6 | 17 | +11.00 | - |
| **Checks Failed** | 0 | 4 | +4.00 | 🔴 Tăng lỗi |
| **Thời Gian (ms)** | 427775 ms | 11 ms | -427764.052 ms | 🟢 Nhanh hơn |

### 2. Độ Trễ & Hiệu Năng (Performance & Latency Delta)

| Chỉ Số Độ Trễ | Baseline | Target | Chênh Lệch (Delta) | Đánh Giá |
|---|---:|---:|---:|---|
| **Latency P50** | - | - | - | 🟢 Tối ưu |
| **Latency P95** | - | - | - | 🟢 Tối ưu |
| **Latency Avg** | - | - | - | 🟢 Tối ưu |

### 5. Danh Sách Biến Động Trạng Thái (State Transitions)

#### 🔴 CẢNH BÁO HỒI QUY (REGRESSIONS DETECTED)

| Suite | Check ID | Trước (Baseline) | Sau (Target) | Lỗi / Message |
|---|---|---|---|---|
| `ai-review-structure-fuzzy-dedup` | `fuzzy_jaccard_threshold_constant @ pr_agent/algo/fuzzy_dedup.py` | PASS | **FAIL** | Pattern /FUZZY_JACCARD_THRESHOLD\s*=\s*0\.60/ not found in pr_agent/algo/fuzzy_dedup.py |
| `ai-review-structure-review-upgrade` | `spec_loaded` | PASS | **FAIL** | spec not found: ../../opt/AI-Review/evals/specs/ai-review-structure-review-upgrade.json |
| `ai-review-structure-review-state` | `spec_loaded` | PASS | **FAIL** | spec not found: ../../opt/AI-Review/evals/specs/ai-review-structure-review-state.json |
| `ai-review-structure-verifier` | `spec_loaded` | PASS | **FAIL** | spec not found: ../../opt/AI-Review/evals/specs/ai-review-structure-verifier.json |
