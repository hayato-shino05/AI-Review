# VPS resource & quality optimization — research findings + ranked plan

Date: 2026-12-11 | VPS: 134.185.82.60 (2 vCPU AMD EPYC 7742, 952Mi RAM, 45G disk 58% used, swap 3Gi)
Hard constraint (user): **không được làm giảm chất lượng** review/dashboard.

## 1. Baseline đã đo [measured]

| Metric | Value | Source |
|---|---|---|
| RAM | 952Mi total, 663Mi used, 289Mi available | `free -m` |
| Swap | 3Gi total, 377Mi used | `free -m`, `vmstat -s` |
| `vm.swappiness` | **180** | `sysctl vm.swappiness` |
| Memory pressure | some=0.00 (không có áp lực thật) | `/proc/pressure/memory` |
| Load | 0.45 / 0.41 / 0.36 trên 2 vCPU | `uptime` |
| ai-review PID 84588 | RSS 28.8MB, HWM 226MB, memory.peak 285MB, swap.peak 183MB, CPU 16.5s/44min, 5 threads, MemoryMax=infinity | `systemctl show`, `/proc` |
| cliproxyapi PID 102456 | RSS 94MB, HWM 147MB, 18 threads, CPU 3.0s, MemoryMax=infinity | `systemctl show`, `/proc` |
| herdr server / arm.py / postgres / redis | 15MB / 22MB / ~6MB / 6.5MB | `ps aux --sort=-%mem` |
| Scan walk /opt/AI-Review | 533 files seen (505 text), 0.01s; venv(26342 files/436MB) và .git đã bị exclude | script nhân bản `_iter_scan_files` |
| review_runs.jsonl | 48K, 24 runs, 387,975 tokens tổng, cost $0 (free tier) | python parse |
| Tokens by model | super-vl 290,869 (75%), ultra-550b 65,896, super-vl-kilo 31,210 | review_runs.jsonl |
| Log file | `AI_REVIEW_LOG_PATH=/opt/AI-Review/pr-agent.log` **tồn tại nhưng file KHÔNG có trên disk** → Logs page + SSE đọc file rỗng | `ls`, `setup_logger` chỉ ghi stdout (journald) + file khi `CONFIG.ANALYTICS_FOLDER` set |
| LOG_LEVEL | INFO (0 DEBUG trong 2000 dòng journald gần nhất), 65 dòng/10 phút | `get_settings()`, journalctl |
| nginx access (30k lines tail) | dashboard/ 1011, runs 91, activity 64, overview/analytics/queue/models/circuits ~54-56, events 50, logs/stream **8** | access.log |
| SSE open | 1 connection ESTAB :3000 | `ss -tnp` |
| Effective config | ai_timeout=180, num_retries=0, retry_same_model_*=False, business_logic_pass_enabled=True (max_chunks=2, max_chunk_tokens=12000, timeout=240s), finding_verification_enabled=True, enable_review_skip=True, fallback_models=10 entries, model=muse-ember-1.1:free, model_weak=super-vl:free | `get_settings()` |
| uvloop | KHÔNG cài | import test |
| journald | 49.6MB → vacuum 7d → 45.2MB | journalctl |

## 2. Phân tích: tài nguyên đang đi đâu

**CPU: không phải vấn đề.** Load 0.45/2 vCPU, ai-review dùng 16.5s CPU trong 44 phút (~0.6%). Dashboard endpoints đều đã có cache 2 lớp (`_file_cached` theo stat + `_ttl_*` 5s/30s, `_TTL_CACHE_MAX=512`), client poll đã có backoff 4x + pause khi tab ẩn. Scan bound 20000 files + exclude venv/.git → 0.01s. Kết luận [inferred]: server-side compute của dashboard gần như free; không cần tối ưu thêm ở đây.

**RAM: vấn đề thật là swappiness=180, không phải app.** App chỉ ăn ~120MB RSS tổng (29+94). Swap 377MB dùng chủ yếu do kernel swap sớm (swappiness 180 trên VPS 1GB là sai chuẩn; khuyến nghị 10-60). Memory pressure = 0 chứng tỏ chưa OOM, nhưng swap I/O (444MB swap cache) là lãng phí. [measured]

**Rủi ro stabilité:** cả 2 service đều `MemoryMax=infinity` — nếu có leak (HWM 285MB) thì không bị cgroup kill/restart, cứ swap dần. [measured]

**Chất lượng bug tìm được:** trang Logs + SSE `/api/v1/logs/stream` trên VPS đọc file không tồn tại (`ops_panel.py:226-261`: generator `return` ngay sau khi yield "log file not found" → EventSource của client auto-reconnect → vòng lặp request). Hiện 8 hit trong log nên chưa rõ rệt, nhưng mở tab Logs là spam reconnect. [measured + inferred]

**Token/LLM:** 24 runs chỉ tốn 388K tokens, $0 (free). Business-logic pass (đã bật) chỉ tốn thêm khi diff > budget: code đã có `if diff_tokens <= budget: 1 chunk` (`business_logic_review.py:657-660`) nên PR nhỏ chỉ 1 call, PR lớn tối đa 2 call × 12K tokens. Không có retry nhân đôi (`num_retries=0`). Kết luận [inferred]: pipeline LLM hiện tại đã tiết kiệm; tắt pass/verification để giảm cost là **vi phạm hard constraint** nên không đụng.

## 3. Kế hoạch đề xuất (ranked, chưa thực hiện — chờ user duyệt)

### Nhóm A — Hệ thống VPS (không đụng repo, reversible 1 lệnh)
| # | Hành động | Lợi ích | Quality impact |
|---|---|---|---|
| A1 | `sysctl vm.swappiness=10` + persist vào `/etc/sysctl.d/99-vps.conf` | Giảm swap I/O, giải phóng RAM cho app/page cache. [measured] swap 377MB với swappiness 180 trong khi available 289MB | Không đổi (chỉ thay đổi chính sách swap) |
| A2 | cgroup limit: `systemctl set-property ai-review MemoryMax=512M MemoryHigh=400M`; `cliproxyapi MemoryMax=256M MemoryHigh=200M` | [measured] peak 285MB/147MB → headroom 1.8x; khi vượt thì service restart sạch thay vì swap/OOM cả máy | Không đổi ở tải hiện tại; tăng độ ổn định khi có review lớn |
| A3 | journald: `VacuumTime=3d`, `SystemMaxUse=100M` (hiện 45-49MB) | Giảm disk nhỏ | Không đổi |
| A4 | (tùy chọn) dừng `herdr server` nếu không dùng — 15MB RSS + CPU tích lũy | Giải phóng RAM nhỏ | Không liên quan app |

### Nhóm B — Sửa lỗi chất lượng tìm được (code repo, nhỏ)
| # | Hành động | File | Quality impact |
|---|---|---|---|
| B1 | Bật loguru file sink ghi đúng `AI_REVIEW_LOG_PATH` (thêm sink theo env trong `setup_logger`, rotation đã có sẵn 50MB×3 qua `AI_REVIEW_LOG_MAX_BYTES/BACKUPS`) | `pr_agent/log/__init__.py` | **Tăng chất lượng**: trang Logs + SSE của dashboard hoạt động thật trên VPS (hiện file rỗng) |
| B2 | SSE khi file log vắng: giữ kết nối mở bằng `: ping` keepalive thay vì `return` ngay (tránh reconnect loop của EventSource) | `pr_agent/servers/ops_panel.py:230-235` | Không đổi nội dung, hết spam request |

### Nhóm C — Code (quality-neutral, chỉ làm nếu có bằng chứng tốn)
| # | Hành động | Điều kiện | Ghi chú |
|---|---|---|---|
| C1 | Backoff+jitter nhỏ giữa các fallback model call | Chỉ nếu thấy 429 từ fallback trong log | [guess] fallback chain resend full prompt; 10 fallback × prompt lớn trên free-tier có thể gây 429 storm. Chưa có evidence thực tế (8 logs/stream, chưa thấy 429 gần đây) → **để sau**, đo trước |
| C2 | uvloop cho uvicorn | Cài thêm 1 dep | Load CPU đã thấp (0.45), lợi ích nhỏ → **bỏ qua** theo YAGNI |
| C3 | Giảm `_ANALYTICS_TTL_S` hoặc dùng `compact=1` cho overview | Chỉ nếu analytics chiếm >5% CPU | [measured] analytics chỉ 56 hit/30k request → **bỏ qua** |

### Không làm (vì vi phạm hard constraint hoặc đã đủ tốt)
- Tắt `business_logic_pass_enabled` / `finding_verification_enabled` để giảm token — giảm chất lượng review.
- Giảm `fallback_models` từ 10 xuống ít hơn — giảm độ bền khi primary 429.
- Tăng `_DASH_TTL` hoặc tắt client backoff — tăng độ trễ hiển thị, giảm chất lượng UX.
- Bật `semantic_chunking` — đã phân tích trước, giữ OFF trừ khi test PR refactor lớn.

## 4. Verification plan khi được duyệt
- Sau A1-A3: `free -m`, `vmstat -s` (swap used giảm), `systemctl show` có MemoryMax, health check `curl /ai-review/api/dashboard/overview` 200 + pytest subset trên VPS.
- Sau B1-B2: `pytest tests/ -q` (phải giữ 1290 passed), `node --check` nếu đụng JS (không đụng), deploy VPS `git pull --ff-only` + restart, xác nhận `/opt/AI-Review/pr-agent.log` xuất hiện và trang Logs có dữ liệu, SSE không reconnect loop (đếm request `/api/v1/logs/stream` trong access.log không tăng vọt khi mở tab Logs).

## 5. Open questions cho user
1. Duyệt nhóm A (sysctl + cgroup) thực hiện ngay không? — không đụng code repo, reversible.
2. Duyệt B1+B2 (sửa log file + SSE keepalive) để commit không?
3. Có muốn tôi đo thêm C1 (tần suất 429 từ fallback) trong 24-48h trước khi quyết định?
