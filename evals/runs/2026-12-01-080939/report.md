# Eval Scorecard

- **Timestamp:** 2026-12-01T08:09:39.345Z
- **Duration:** 78ms
- **Suites:** 9 | **Checks:** 50 | **Passed:** 50 | **Failed:** 0
- **Overall:** 100.0% — PASS

## Bảng Tổng Kết Đánh Giá (Suite Summary Table)

| Suite | Layer | Status | Passed | Failed | Total | Tỷ Lệ | Tiêu Thụ Token (Avg / Total) |
|---|---|---|---:|---:|---:|---:|---:|
| ai-review-structure | structural | PASS | 8 | 0 | 8 | 100.0% | - |
| ai-review-structure-fuzzy-dedup | structural | PASS | 5 | 0 | 5 | 100.0% | - |
| ai-review-structure-finding-verifier | structural | PASS | 5 | 0 | 5 | 100.0% | - |
| ai-review-structure-diff-redaction | structural | PASS | 5 | 0 | 5 | 100.0% | - |
| ai-review-structure-review-hook | structural | PASS | 3 | 0 | 3 | 100.0% | - |
| ai-review-structure-wiring | structural | PASS | 4 | 0 | 4 | 100.0% | - |
| ai-review-structure-verifier | structural | PASS | 6 | 0 | 6 | 100.0% | - |
| ai-review-structure-review-state | structural | PASS | 7 | 0 | 7 | 100.0% | - |
| ai-review-structure-review-upgrade | structural | PASS | 7 | 0 | 7 | 100.0% | - |


## Suites

| Suite | Layer | Status | Passed | Failed | Total |
|---|---|---|---:|---:|---:|
| ai-review-structure | structural | PASS | 8 | 0 | 8 |
| ai-review-structure-fuzzy-dedup | structural | PASS | 5 | 0 | 5 |
| ai-review-structure-finding-verifier | structural | PASS | 5 | 0 | 5 |
| ai-review-structure-diff-redaction | structural | PASS | 5 | 0 | 5 |
| ai-review-structure-review-hook | structural | PASS | 3 | 0 | 3 |
| ai-review-structure-wiring | structural | PASS | 4 | 0 | 4 |
| ai-review-structure-verifier | structural | PASS | 6 | 0 | 6 |
| ai-review-structure-review-state | structural | PASS | 7 | 0 | 7 |
| ai-review-structure-review-upgrade | structural | PASS | 7 | 0 | 7 |

## Failures

_No failures._


## Bảng Đối Chiếu Xu Hướng Lịch Sử (Historical Trend Diff)

- **Baseline Run (Trước):** `2026-12-01-080913` (2026-12-01T08:09:13.038Z)
- **Target Run (Sau):** `2026-12-01-080939` (2026-12-01T08:09:39.345Z)

### 1. Tổng Thể KPI & Kiểm Thử (Scorecard Totals)

| Chỉ Số (Metric) | Baseline | Target | Chênh Lệch (Delta) | Xu Hướng |
|---|---:|---:|---:|---|
| **Tỷ Lệ Pass** | 100.00% | 100.00% | 0.00% | ⚪ Ổn định |
| **Tổng Checks** | 6 | 50 | +44.00 | - |
| **Checks Passed** | 6 | 50 | +44.00 | - |
| **Checks Failed** | 0 | 0 | 0.00 | ⚪ Giữ nguyên |
| **Thời Gian (ms)** | 383046 ms | 78 ms | -382968.190 ms | 🟢 Nhanh hơn |

### 2. Độ Trễ & Hiệu Năng (Performance & Latency Delta)

| Chỉ Số Độ Trễ | Baseline | Target | Chênh Lệch (Delta) | Đánh Giá |
|---|---:|---:|---:|---|
| **Latency P50** | - | - | - | 🟢 Tối ưu |
| **Latency P95** | - | - | - | 🟢 Tối ưu |
| **Latency Avg** | - | - | - | 🟢 Tối ưu |

### 5. Danh Sách Biến Động Trạng Thái (State Transitions)

🟢 **Không có biến động trạng thái:** Toàn bộ checks duy trì 100% tính ổn định giữa 2 lần chạy.
