# Eval Scorecard

- **Timestamp:** 2026-11-30T17:40:22.737Z
- **Duration:** 24ms
- **Suites:** 6 | **Checks:** 30 | **Passed:** 30 | **Failed:** 0
- **Overall:** 100.0% — PASS

## Bảng Tổng Kết Đánh Giá (Suite Summary Table)

| Suite | Layer | Status | Passed | Failed | Total | Tỷ Lệ | Tiêu Thụ Token (Avg / Total) |
|---|---|---|---:|---:|---:|---:|---:|
| ai-review-structure | structural | PASS | 8 | 0 | 8 | 100.0% | - |
| ai-review-structure-diff-redaction | structural | PASS | 5 | 0 | 5 | 100.0% | - |
| ai-review-structure-finding-verifier | structural | PASS | 5 | 0 | 5 | 100.0% | - |
| ai-review-structure-fuzzy-dedup | structural | PASS | 5 | 0 | 5 | 100.0% | - |
| ai-review-structure-review-hook | structural | PASS | 3 | 0 | 3 | 100.0% | - |
| ai-review-structure-wiring | structural | PASS | 4 | 0 | 4 | 100.0% | - |


## Suites

| Suite | Layer | Status | Passed | Failed | Total |
|---|---|---|---:|---:|---:|
| ai-review-structure | structural | PASS | 8 | 0 | 8 |
| ai-review-structure-diff-redaction | structural | PASS | 5 | 0 | 5 |
| ai-review-structure-finding-verifier | structural | PASS | 5 | 0 | 5 |
| ai-review-structure-fuzzy-dedup | structural | PASS | 5 | 0 | 5 |
| ai-review-structure-review-hook | structural | PASS | 3 | 0 | 3 |
| ai-review-structure-wiring | structural | PASS | 4 | 0 | 4 |

## Failures

_No failures._


## Bảng Đối Chiếu Xu Hướng Lịch Sử (Historical Trend Diff)

- **Baseline Run (Trước):** `2026-11-30-174009` (2026-11-30T17:40:09.589Z)
- **Target Run (Sau):** `2026-11-30-174022` (2026-11-30T17:40:22.737Z)

### 1. Tổng Thể KPI & Kiểm Thử (Scorecard Totals)

| Chỉ Số (Metric) | Baseline | Target | Chênh Lệch (Delta) | Xu Hướng |
|---|---:|---:|---:|---|
| **Tỷ Lệ Pass** | 80.95% | 100.00% | +19.05% | 🟢 Cải thiện |
| **Tổng Checks** | 21 | 30 | +9.00 | - |
| **Checks Passed** | 17 | 30 | +13.00 | - |
| **Checks Failed** | 4 | 0 | -4.00 | 🟢 Giảm lỗi |
| **Thời Gian (ms)** | 11 ms | 24 ms | +12.701 ms | 🟡 Chậm hơn |

### 2. Độ Trễ & Hiệu Năng (Performance & Latency Delta)

| Chỉ Số Độ Trễ | Baseline | Target | Chênh Lệch (Delta) | Đánh Giá |
|---|---:|---:|---:|---|
| **Latency P50** | - | - | - | 🟢 Tối ưu |
| **Latency P95** | - | - | - | 🟢 Tối ưu |
| **Latency Avg** | - | - | - | 🟢 Tối ưu |

### 5. Danh Sách Biến Động Trạng Thái (State Transitions)

#### 🟢 CÁC ĐIỂM CẢI THIỆN (IMPROVEMENTS)

| Suite | Check ID | Trước (Baseline) | Sau (Target) | Chi Tiết |
|---|---|---|---|---|
| `ai-review-structure-fuzzy-dedup` | `fuzzy_jaccard_threshold_constant @ pr_agent/algo/fuzzy_dedup.py` | FAIL | **PASS** | Khắc phục thành công |
