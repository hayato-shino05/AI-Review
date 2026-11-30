# Eval Scorecard

- **Timestamp:** 2026-11-30T16:18:11.123Z
- **Duration:** 57ms
- **Suites:** 5 | **Checks:** 14 | **Passed:** 12 | **Failed:** 2
- **Overall:** 85.7% — FAIL

## Bảng Tổng Kết Đánh Giá (Suite Summary Table)

| Suite | Layer | Status | Passed | Failed | Total | Tỷ Lệ | Tiêu Thụ Token (Avg / Total) |
|---|---|---|---:|---:|---:|---:|---:|
| ai-review-structure-fuzzy-dedup | structural | PASS | 5 | 0 | 5 | 100.0% | - |
| ai-review-structure-finding-verifier | structural | FAIL | 0 | 1 | 1 | 0.0% | - |
| ai-review-structure-diff-redaction | structural | FAIL | 0 | 1 | 1 | 0.0% | - |
| ai-review-structure-review-hook | structural | PASS | 3 | 0 | 3 | 100.0% | - |
| ai-review-structure-wiring | structural | PASS | 4 | 0 | 4 | 100.0% | - |


## Suites

| Suite | Layer | Status | Passed | Failed | Total |
|---|---|---|---:|---:|---:|
| ai-review-structure-fuzzy-dedup | structural | PASS | 5 | 0 | 5 |
| ai-review-structure-finding-verifier | structural | FAIL | 0 | 1 | 1 |
| ai-review-structure-diff-redaction | structural | FAIL | 0 | 1 | 1 |
| ai-review-structure-review-hook | structural | PASS | 3 | 0 | 3 |
| ai-review-structure-wiring | structural | PASS | 4 | 0 | 4 |

## Failures

- **ai-review-structure-finding-verifier** → `suite_setup`: invalid-grader-pattern: verifier_fail_open_contract: Invalid regular expression: /(?i)fail[- ]open/: Invalid group (suite ai-review-structure-finding-verifier)
- **ai-review-structure-diff-redaction** → `suite_setup`: invalid-grader-pattern: line_preserving_contract: Invalid regular expression: /(?i)line[- ]count preserving|one output line/: Invalid group (suite ai-review-structure-diff-redaction)


## Bảng Đối Chiếu Xu Hướng Lịch Sử (Historical Trend Diff)

- **Baseline Run (Trước):** `2026-11-30-161807` (2026-11-30T16:18:07.603Z)
- **Target Run (Sau):** `2026-11-30-161811` (2026-11-30T16:18:11.123Z)

### 1. Tổng Thể KPI & Kiểm Thử (Scorecard Totals)

| Chỉ Số (Metric) | Baseline | Target | Chênh Lệch (Delta) | Xu Hướng |
|---|---:|---:|---:|---|
| **Tỷ Lệ Pass** | 100.00% | 85.71% | -14.29% | 🔴 Suy giảm |
| **Tổng Checks** | 8 | 14 | +6.00 | - |
| **Checks Passed** | 8 | 12 | +4.00 | - |
| **Checks Failed** | 0 | 2 | +2.00 | 🔴 Tăng lỗi |
| **Thời Gian (ms)** | 12 ms | 57 ms | +44.581 ms | 🟡 Chậm hơn |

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
| `ai-review-structure-finding-verifier` | `suite_setup` | PASS | **FAIL** | invalid-grader-pattern: verifier_fail_open_contract: Invalid regular expression: /(?i)fail[- ]open/: Invalid group (suite ai-review-structure-finding-verifier) |
| `ai-review-structure-diff-redaction` | `suite_setup` | PASS | **FAIL** | invalid-grader-pattern: line_preserving_contract: Invalid regular expression: /(?i)line[- ]count preserving\|one output line/: Invalid group (suite ai-review-structure-diff-redaction) |
