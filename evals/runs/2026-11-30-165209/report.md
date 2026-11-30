# Eval Scorecard

- **Timestamp:** 2026-11-30T16:52:09.745Z
- **Duration:** 245993ms
- **Suites:** 1 | **Checks:** 6 | **Passed:** 6 | **Failed:** 0
- **Overall:** 100.0% — PASS

## Bảng Tổng Kết Đánh Giá (Suite Summary Table)

| Suite | Layer | Status | Passed | Failed | Total | Tỷ Lệ | Tiêu Thụ Token (Avg / Total) |
|---|---|---|---:|---:|---:|---:|---:|
| ai-review-pipeline-smoke | accuracy | PASS | 6 | 0 | 6 | 100.0% | - |


## Suites

| Suite | Layer | Status | Passed | Failed | Total |
|---|---|---|---:|---:|---:|
| ai-review-pipeline-smoke | accuracy | PASS | 6 | 0 | 6 |

## Failures

_No failures._

## Metrics

| Suite | Metric | Value |
|---|---|---:|
| ai-review-pipeline-smoke | total | 6 |
| ai-review-pipeline-smoke | correct | 6 |
| ai-review-pipeline-smoke | tp | 6 |
| ai-review-pipeline-smoke | fp | 0 |
| ai-review-pipeline-smoke | fn | 0 |
| ai-review-pipeline-smoke | precision | 1 |
| ai-review-pipeline-smoke | recall | 1 |
| ai-review-pipeline-smoke | f1 | 1 |
| ai-review-pipeline-smoke | accuracy | 1 |
| ai-review-pipeline-smoke | perLabel | undefined |
| ai-review-pipeline-smoke | failures | [] |
| ai-review-pipeline-smoke | latencyMs | 40995.585 |
| ai-review-pipeline-smoke | sampling | {"trials":1} |
| ai-review-pipeline-smoke | audit | {"defects":[],"defectCount":0,"contaminated":[],"idConflicts":[]} |
| ai-review-pipeline-smoke | ciScope | "per-case" |


## Bảng Đối Chiếu Xu Hướng Lịch Sử (Historical Trend Diff)

- **Baseline Run (Trước):** `2026-11-30-164732` (2026-11-30T16:47:32.532Z)
- **Target Run (Sau):** `2026-11-30-165209` (2026-11-30T16:52:09.745Z)

### 1. Tổng Thể KPI & Kiểm Thử (Scorecard Totals)

| Chỉ Số (Metric) | Baseline | Target | Chênh Lệch (Delta) | Xu Hướng |
|---|---:|---:|---:|---|
| **Tỷ Lệ Pass** | 100.00% | 100.00% | 0.00% | ⚪ Ổn định |
| **Tổng Checks** | 6 | 6 | 0.00 | - |
| **Checks Passed** | 6 | 6 | 0.00 | - |
| **Checks Failed** | 0 | 0 | 0.00 | ⚪ Giữ nguyên |
| **Thời Gian (ms)** | 362492 ms | 245993 ms | -116499.404 ms | 🟢 Nhanh hơn |

### 2. Độ Trễ & Hiệu Năng (Performance & Latency Delta)

| Chỉ Số Độ Trễ | Baseline | Target | Chênh Lệch (Delta) | Đánh Giá |
|---|---:|---:|---:|---|
| **Latency P50** | - | - | - | 🟢 Tối ưu |
| **Latency P95** | - | - | - | 🟢 Tối ưu |
| **Latency Avg** | - | - | - | 🟢 Tối ưu |

### 5. Danh Sách Biến Động Trạng Thái (State Transitions)

🟢 **Không có biến động trạng thái:** Toàn bộ checks duy trì 100% tính ổn định giữa 2 lần chạy.
