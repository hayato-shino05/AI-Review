# PRODUCT.md — Redesign UI/UX Ops Dashboard (AI-Review / Shino Review)

Version: 1.0 · Date: 2026-12-11 · Status: proposal for design agent
Input: `ux-research.md` workflow · research Cubic + Greptile (team-lead verified) · survey repo read-only ngày 2026-12-11.

---

## 1. Purpose

Redesign toàn bộ giao diện ops dashboard của AI-Review (PR review bot) theo chuẩn UX của hai sản phẩm AI code review hàng đầu: **Cubic** (cubic.dev) và **Greptile** (app.greptile.com).

**Vấn đề hiện tại:** dashboard dùng dark-only đen tuyền `#000` với accent trắng, thiếu màu thương hiệu; 132 inline style rải trong JS render; hardcode màu `#4f7cff` (`web/feature/wiki/wiki.css:73,102`); 1 biến CSS bị dùng nhưng chưa định nghĩa `--bg-2` (`web/feature/reviews/reviews.css:221`); chỉ 2 breakpoint (`web/app.css:396,407`); login.html tự định nghĩa lại token riêng lệch với app (`web/login.html:9-15`). Giao diện đang "terminal-grade monochrome" (`web/app.css:1-3`) — hợp chất nhưng khó phân tầng thông tin, severity và trạng thái khó đọc trong lúc ops.

**Mục tiêu trải nghiệm:**

1. **Inbox định hướng hành động** — PR được nhóm theo "ai cần làm gì" thay vì danh sách phẳng theo thời gian.
2. **Severity trực quan, một nguồn duy nhất** — P0–P3 có màu nhất quán ở mọi màn hình (hiện tại `sevBadge` dùng text-weight monochrome: `web/feature/reviews/review-detail.js:7-11`, `web/feature/reviews/reviews.css:27-33`).
3. **Dark-first professional console** — phân tầng bằng nền sáng dần + border 1px (không shadow), giữ đúng ngôn ngữ "hairline-separated" đã có.
4. **Giữ 100% contract vận hành**: 23 route `/api/dashboard/*` + auth flow + keyboard nav + i18n VI/EN parity + id/DOM contract của `tmp/verify_*.py`.

**Vì sao nó thuộc về sản phẩm hiện tại:** dashboard đã là ops console chính (xem review, chạy eval, quét codebase, sửa settings); đây là thay đổi trình bày, không phải thêm tính năng. Toàn bộ dữ liệu và API giữ nguyên.

---

## 2. Existing Context (hiện trạng thật trong repo)

### 2.1 Kiến trúc frontend

- Vanilla JS SPA, không build step, mount bởi FastAPI tại `/dashboard` (`pr_agent/servers/dashboard.py`), README.md:70-76 xác nhận nginx KHÔNG proxy `/dashboard` + `/api/dashboard` (chỉ truy cập qua host/SSH tunnel), ngoại lệ SSE log `/api/v1/logs/stream`.
- Shell: `web/index.html` — rail nav trái 220px, 9 mục (index.html:20-78), `<main id="view">` là view container, toast container `#toasts` (index.html:83).
- 22 file JS trong `web/feature/**` — test ràng buộc >= 10 file (`tests/web_i18n_parity_test.py:36-38`), redesign không được giảm xuống dưới ngưỡng này.
- CSS: `web/app.css` (424 dòng) + 8 file CSS theo feature, tổng ~1.165 dòng, không có preprocessor/dependency.

### 2.2 Router, prefix, keyboard, i18n

| Hành vi | Hiện trạng | Nguồn |
|---|---|---|
| Prefix-aware ROOT | derive từ `currentScript.src` chứa `/dashboard/`, mặc định `/` | `web/feature/core/boot.js:10-15` |
| API base | `ROOT + "api/dashboard"` | `boot.js:16` |
| Hash router | `#/overview`, `#/reviews`, `#/reviews/:repo/:pr`, `#/stats`, `#/eval`, `#/benchmark`, `#/wiki`, `#/wiki/:repo`, `#/scan`, `#/logs`, `#/settings`; query param giữ sau `?` | `web/feature/core/router.js:5-37` |
| ⌘K / Ctrl+K | toggle command palette | `web/feature/core/chrome.js:12-16` |
| 1–9 | nhảy section | `web/feature/core/keys.js:5-6` |
| G + letter | o r s e b w c l t → section | `keys.js:7-8` |
| j / k / Enter | di chuyển + mở PR trong inbox (chỉ route list) | `chrome.js:40-53`, `reviews.js:275-296` |
| `/` | focus ô filter (rv-filter hoặc log-filter) | `chrome.js:35-39` |
| `?` | help overlay | `chrome.js:34` |
| R | reload view | `chrome.js:61` |
| Esc | đóng overlay trên cùng | `chrome.js:18-23` |
| i18n | VI/EN dict trong `i18n.js`, `t(key)` lookup, `data-i18n`/`-title`/`-aria` attributes, `localStorage.ui_lang` | `web/feature/core/i18n.js:5-796` |
| i18n test | en==vi key parity + mọi literal `t("...")` phải resolve trong en dict | `tests/web_i18n_parity_test.py:41-53` |
| Polling | `pollEvery` — chỉ poll khi tab visible, backoff 1x→4x khi payload không đổi | `i18n.js:819-846` |
| SSE | `/api/dashboard/events` (queue poke) + `/api/v1/logs/stream` (log) | `web/feature/core/events.js:14-21`, `stream.js:25` |
| Auth | cookie `ai_review_session` (`dashboard_auth.py:34`); api() redirect login khi 401 | `util.js:33-39` |

### 2.3 Design tokens hiện tại

`web/app.css:5-31`: `--bg #000000`, `--bg-raise #111111`, `--bg-sunken #0a0a0a`, `--bg-hover #161616`, `--line #222222`, `--line-strong #333333`, `--text #ffffff`, `--text-1/2/3 #c9c9c9/#8c8c8c/#808080`, **`--accent #ffffff` (không có màu thương hiệu)**, `--radius 12px`, system sans/mono, `--dur 130ms`.

Semantic hiệnmạng grey-ramp: `--ok #d9d9d9`, `--warn #8c8c8c`, `--err #ffffff` (app.css:19-22) — nghĩa là "lỗi" không phân biệt được bằng màu, chỉ bằng weight/badge.

### 2.4 API surface (giữ nguyên 100%)

23 route `/api/dashboard/*` + auth: `activity, analytics, benchmarks, circuits, eval, eval/jobs, eval/run, events (SSE), llm, memory, models, overview, paused, pr, queue, runs, scan, settings, settings/schema, wiki, wiki/generate, auth/login, auth/logout, auth/check` (`pr_agent/servers/dashboard*.py`, đối chiếu `tests/dashboard_test.py` — chỉ assert JSON API, không assert HTML/CSS). Retrigger dùng `ROOT + "retrigger"` (`diff.js:241`).

### 2.5 DOM contract hiện hữu (không được phá)

Các script verify Playwright (tmp/verify_*.py) neo vào selector sau — redesign phải giữ id/class này hoặc cập nhật verify script đồng loạt (mặc định: giữ nguyên):

- Inbox: `#rv-inbox tbody tr`, `#rv-inbox .vchip`, `#rv-filter`, `#rv-outcome`, `#rv-repo`, `#rv-counts`, `#rv-inbox-note`, `#rv-table`, `#rv-raw-note`
- Overview: `#ov-verdicts .vchip`, `#ov-verdicts tbody tr`, `#ov-queue`, `#ov-breakers`, `#ov-chain`, `#ov-events`, `#ov-stats`, `#ov-state`, `#ov-state-text`, `#ov-sub`
- Stats: `.kpi-grid .kpi`, `.kpi-label`, `.kpi-d`, `#st-body`, `#st-tbl-{day,repo,model,author} .pager [data-pg]`, `#stf-body .pager`, `#stf-body tbody tr`, `#stf-verdicts .vchip`, `#st-memory`, `details.chart-data`
- Eval/Benchmark: `#ev-run`, `#ev-job-status`, `#ev-recall`, `#ev-judge`, `#ev-{runs,cases,specs,compare,analytics}` + `.pager`, `#bm-{stats,trends,ab,compare,research}`
- PR detail: `#rvd-head`, `#rvd-artifact` (+`.panel`), `#rvd-findings`, `#rvd-fnd-note`, `#rvd-triage`, `#rvd-files`, `#rvd-files-{expand,collapse}`, `#rvd-{runs,events}`; artifact: `.art-verdict`, `.art-score`, `.art-sum`, `.art-badge`, `.art-clean`, `.art-outdated-note`, `.art-moved`, `.art-file(-head)`, `.art-file.open .art-finds li`, `.art-ev .diff-{add,del,line}`, `.art-unver-it`, `.art-unanchored`, `#art-json`, `#art-run-sel`
- Diff: `.diff-file`, `.diff-file-head`, `.diff-body`, `.row-focus`
- Scan: `#sc-body .sc-row`, `#sc-sev`, `#sc-rule`, `#sc-rescan`
- Settings: `#set-nav .set-nav-link`, `#set-body`, `#set-*` cards, `#llm-panel`, `.set-row`, `.set-key`, `.set-name`, `.set-input`, `.set-save-card`, `.set-discard`, `.set-msg`, `.set-count`, `.set-ovr`, `.set-sw`, `.set-track`
- Wiki: `.wk-card`, `.wk-toc a`, `#wk-detail .panel`, `#wk-doc .panel`, `#wk-q`, `#wk-back`, `#wk-body`, `.wk-page`
- Stream: `#log-filter`, `#log-autoscroll`, `#log-pause`, `#log-body`, `#log-counts`
- Chrome: `#view`, `#lang`, `#conn`, `#clock`, `.nav a[data-route]`, `.pal-wrap/.pal/.pal-input/.pal-item.sel`, `.kbd-*`, `.skel`, `.stale`, `.vchip`, `.st-*`, `.lvl-*`, `.lv-*`, `.toast(.err)`, `.crumbs`, `.empty .e-action .e-hint`, `.err-box`, `.pager`, `.kpi-grid`

---

## 3. Target UX

**Tầm nhìn:** một ops console tối tǎng mật, chuyên nghiệp kiểu Linear/Cubic — nền tối #09090B (không còn đen tuyền), phân tầng bằng nền sáng dần + border 1px, **một màu thương hiệu mint/xanh lá** duy nhất làm điểm nhấn điều hướng và trạng thái "được accept", severity P0–P3 đọc được ngay bằng màu, mọi danh sách chính đều hành động được bằng phím mà không cần chuột.

**Lựa chọn accent: xanh lá/mint family (đề xuất `#28E99F`, gốc Greptile). Lý do:**
1. Dashboard là công cụ review — "xanh = duyệt/sạch/merge" là ngữ nghĩa nền tảng của sản phẩm; màu thương hiệu trùng ngữ nghĩa thành công khiến trạng thái lành mạnh đọc tích cực, đúng cảm xúc người dùng cần.
2. Trên nền `#09090B`, mint có contrast ~13:1 với text đen bên trong — vượt WCAG 4.5:1 `[measured]` theo tỷ lệ luminance chuẩn WCAG.
3. Xanh tech-blue bị loại: màu xanh dễ va vào semantics "information", xung đột với trạng thái link/đang chạy, và làm bảng màu cộng thêm 1 hue lẻ (xanh lá + đỏ + xanh dương = loãng).
4. Chỉ dùng accent cho: link đang active, focus ring, đường chart chính, nav indicator, milestone "approve/ready". **Không** dùng accent cho semantic success-status trong bảng (dùng `--ok` riêng) để tránh suy diễn ngược "mọi thứ xanh là accent".

**Cảm xúc mục tiêu (thay cho từ "modern/beautiful"):**
- **Clarity:** nhìn inbox 3 giây biết cần xử lý gì tiếp theo.
- **Confidence:** severity + verdict + confidence hiển thị nhất quán, không phải đoán qua weight chữ.
- **Effort:** mọi luồng chính điều hướng được 100% bằng keyboard, giữ nguyên map phím hiện có.
- **Feedback:** loading có nghĩa (skeleton khớp shape + đếm khoảng "1–44"), lỗi có retry visible, data cũ tự mờ kèm timestamp.

---

## 4. User Journey

Toàn bộ nằm sau login (cookie `ai_review_session`, 7 ngày):

```
login (web/login.html)
  → Now (#/overview)         — sức khoẻ dịch vụ, queue, verdict mới nhất
  → Reviews inbox (#/reviews) — PR nhóm theo hành động (sections)
  → PR detail (#/reviews/:repo/:pr) — verdict + findings + diff + lịch sử
  → [nhánh phân tích]  Stats (#/stats) · Eval (#/eval) · Benchmark (#/benchmark)
  → [nhánh tri thức]   Wiki (#/wiki) · Scan (#/scan)
  → [nhánh vận hành]   Stream (#/logs, SSE) · Settings (#/settings)
  → quay lại Inbox qua ⌘K / g+r / 2 bất cứ lúc nào
```

Nhánh chính đáng chú ý:

1. **Review triage**: inbox → row "Cần xử lý" (run failed / P0) → PR detail → đọc finding → copy fix-prompt → mở GitHub.
2. **Merge check**: inbox → section "Sẵn sàng merge" → detail → verdict approve + score ≥ 4 → mở GitHub merge.
3. **Điều tra lỗi**: Now → stat "Lỗi" đỏ → Stream (`/` focus filter, gõ ERROR) → detail run tại PR detail → retrigger.
4. **Tinh chỉnh**: Settings → tab nhóm → sửa → Save per card (hoặc autosave — xem §5.3).
5. **Đo chất lượng**: Eval → Run evals → job polling → Benchmark so sánh delta.

---

## 5. Flow Specification

### 5.1 Flow: Reviews inbox — filter / sections / j-k

**Trigger**: click nav "Reviews" (2), `g r`, ⌘K → "Reviews", hoặc `#/reviews`.

**Steps**:
1. Mount: skeleton trong `#rv-inbox` + `#rv-table` (reviews.js:321-328), data load từ `/activity` + `/runs?limit=200&findings=summary` + `/paused`.
2. **Section grouping mới** (ADAPT từ Cubic, xem §8): nhóm inbox rows theo trạng thái hành động — thứ tự: `Cần xử lý (failed/P0)` → `Đang review` → `Xong (done)` → `Đã merge/đóng` (từ status + verdict hiện có tại reviews.js:171-174, runStatus reviews.js:101-107). Mỗi section: header + count, collapse/expand bằng click header (mặc định: section rỗng ẩn hẳn; `Đã merge/đóng` + `Cần xử lý` là 2 nhóm mở sẵn).
3. Filter giữ nguyên hành vi: `#rv-filter` debounce 300ms (reviews.js:330-334), qualifier `repo:/pr:/level:` (reviews.js:144-155), select outcome + repo (reviews.js:310-317), state sync vào hash `?q=&outcome=&repo=` + localStorage `rv_filter_q` (reviews.js:156-169).
4. j/k di chuyển `row-focus` trên toàn bộ các section (cursor chạy xuyên section, tuần tự theo DOM), Enter mở `#/reviews/:repo/:pr` (reviews.js:275-296).
5. Hover row: hiện visible nút "retrigger" (hiện tại nút luôn hiển thị reviews.js:261 — giữ visible, không cho hover-hide như Cubic, vì action ẩn sau hover là điểm yếu đã ghi nhận ở Cubic).

**Decision points**: outcome filter (`all/success/failure` giữ nguyên; mức section mới chỉ nhóm hiển thị, không đổi filter logic).

**Exit**: click row/Enter → PR detail; `Esc` không thoát inbox (đang ở top-level).

**Failure / recovery**: `/activity` fail → `_rvRuns` vẫn render inbox (reviews.js:359-371); cả hai fail → `errBox` + retry qua `data-err-retry` (util.js:79, chrome.js:63-66).

### 5.2 Flow: PR detail

**Trigger**: `#/reviews/:repo/:pr`, click row inbox, ⌘K gõ "repo #pr" (palette palette.js:16-17).

**Steps**:
1. Layout mới 2 vùng chính (ADAPT từ Cubic 3-cột vì dashboard này không có AI chat): **cột trái = findings rail** (sticky, ~360-420px, sort theo severity — đã sort review-detail.js:282-289) và **cột phải = diff files** (scroll dọc). Header full-width phía trên gồm: title, state chip, verdict chip (`verdictChipHtml` artifact.js:44-48), score X/5, +adds −dels, author, base→head, nút "Open on GitHub" là **primary CTA duy nhất** trên màn.
2. Findings rail: mỗi item = severity badge màu (mới) + title + file:line + confidence; expand để xem Details/Reasoning/Suggestion (giữ `fndRichItem` review-detail.js:220-246, `_openFindings` sống qua 20s re-poll review-detail.js:5). Nút copy/copy-fix-prompt/GitHub giữ nguyên (`findingButtons` review-detail.js:75-80). Trên màn hẹp: rail thành phần block phía trên diff (không drawer — đánh đổi để không thêm JS overlay; xem §11 open question).
3. Diff files: giữ nguyên diff browser lazy-load patch (diff.js:12-29), expand/collapse all (review-detail.js:162-167), cap 400 dòng (diff.js:71), focus arrow-up/down giữa file heads (diff.js:158-166). Thêm màu nền add/del mới (xem §10 tokens diff).
4. Artifact panel giữ nguyên toàn bộ (artifact.js:122+), chỉ re-skin class `.art-*`.
5. Runs + Timeline giữ nguyên dưới `<details class="rvd-history">`, `#rvd-runs`, `#rvd-events`.

**Decision points**: `#art-run-sel` đổi run xem artifact; expand file; expand finding.

**Exit**: crumbs "Reviews" (util.js:83-89), `← rv.back` (review-detail.js:129), g r.

**Failure / recovery**: meta lỗi → fallback author từ runs (review-detail.js:181-189); `/pr` fail → findings từ run records (review-detail.js:262-276).

### 5.3 Flow: Settings — autosave với per-row delay

**Trigger**: nav Settings (9), `g t`.

**Steps** (ADAPT từ Greptile "autosave + All changes saved", khác hiện trạng save-per-card tại settings.js:403-449):
1. Giữ layout tab-strip `.set-nav` + card mỗi nhóm (settings.js:75-101) — đây là điểm Cubic-style đã áp tốt.
2. Thay đổi tương tác: bool → switch ngay (giữ `.set-sw` settings.js:207); số/select/text → **debounce autosave 800ms** cho field đã có giá trị hợp lệ, thay nút Save: mỗi card hiện "Đang lưu…"/"Đã lưu ✓" (i18n key mới `set.saving`, `set.autosaved`) ở `.set-msg`, không còn nút Save/Discard.
3. Lỗi server (unknown/secret key, bad type — dashboard_test.py:1058-1078): toast err + revert row về `data-orig` + message tại card.
4. LLM panel giữ confirm khi clear key (settings.js:331-347) — hành vi huỷ destructive giữ nguyên confirm().

**Decision points**: rời trang khi đang dirty → autosave đã fire trước đó nên rủi ro thấp; nếu autosave đang pending (debounce chưa bắn) flush ngay khi `hashchange`.

**Failure / recovery**: autosave fail → giữ dirty, hiện retry inline tại `.set-msg`.

### 5.4 Flow: Stream — filter / pause / follow

**Trigger**: nav Stream (8), `g l`.

**Steps** (giữ stream.js toàn bộ logic):
1. SSE `/api/v1/logs/stream`, buffer 500 dòng JS + 1.500 dòng DOM (stream.js:22-35, 46-58).
2. Filter `/` focus `#log-filter`, apply client-side substring (stream.js:59-64) — giữ nguyên.
3. Bar: filter + follow checkbox + pause button + counts — **ADAPT**: đổi pause/mute thành segmented control 2 trạng thái (Follow / Paused) cho khớp pattern Greptile segmented (§8), giữ id + hành vi.
4. **ADAPT Cubic "log stream gộp tool-call"**: gộp các dòng lặp liên tiếp có cùng level+prefix (ví dụ progress loop) thành 1 dòng có counter `×N`, click expand — chỉ áp trên class log-line có pattern lặp, cap gộp 20.

**Failure / recovery**: SSE onerror → `setConn("err")`, polling fallback tự hoạt (main.js:7).

### 5.5 Flow: Command palette ⌘K

**Trigger**: ⌘K/Ctrl+K, nút palette-btn (chrome.js:12-16, palette.js:85).

**Steps**:
1. Items giữ nguyên nguồn (palette.js:7-19): 9 section + reload + lang + retrigger-all + kbd help + top-30 PR inbox.
2. **ADAPT**: palette theo ngữ cảnh trang — khi đang ở route detail, thêm 2 action "Copy PR link", "Open on GitHub"; khi ở settings, thêm "Go to <group>" cho mỗi tab (nội dung mới, không đổi mechanic fuzzyScore palette.js:20-27).
3. ↑↓ Enter Esc giữ nguyên (palette.js:78-84).

**Exit**: chọn item → hash change / action; Esc / click backdrop.

---

## 6. Screen & State Inventory

Mỗi màn hình: layout mới + states + endpoint. Tất cả giữ route/id contract ở §2.5.

### 6.1 Login (`web/login.html`)

- **Purpose**: cổng auth ops console. **Entry**: 401 middleware redirect (`dashboard_auth.py:310-311`), `/login`.
- **Layout mới**: card giữa màn hình, nền `--bg`, card `--bg-raise` + border; dùng cùng token sheet với app (bỏ inline `:root` riêng login.html:9-15 — copy token mới vào 1 lần). Brand mark giữ shield SVG.
- **States**: default / submitting (button disabled) / sai thông tin (`.err` inline, focus về password) / network error.
- **Primary action**: "Sign in" — nút trắng full-width (giữ hành vi, đổi token).

### 6.2 Now — Overview (`#/overview`)

- **Purpose**: tình trạng dịch vụ trong 10 giây đầu. **Entry**: mặc định sau login.
- **Layout mới**: (1) status hero — chữ "Operational/Degraded" 24px + dot (overview.js:166-178 app.css) giữ nguyên nhưng dot dùng `--ok`/`--err` màu; (2) KPI strip 4 stat (in_review, queue, breakers_open, errors — overview.js:119-130); (3) **Verdict mới nhất** lên trước queue (thứ tự panel đổi: verdicts → queue → breakers → chain → events) vì verdict là thông tin quan trọng nhất cho reviewer; (4) error/min bar chart (overview.js:201-219).
- **Data**: `/overview`, `/queue`, `/circuits`, `/models`, `/activity`, `/runs?limit=60&findings=summary` (overview.js:48-50); poll 10s, SSE poke (events.js).
- **States**: loading (skel) / ok / degraded (open breaker hoặc recentErrs>0 — overview.js:104-108) / stale (panel .stale mờ + tooltip last-updated — app.css:310, overview.js:26-31) / error (errBox + retry).

### 6.3 Reviews — Inbox (`#/reviews`)

- **Purpose**: tất cả PR đang review, nhóm theo hành động. **Entry**: nav 2, `g r`.
- **Layout mới**: toolbar (search + outcome segmented + repo select) → **sections mới** (Cần xử lý / Đang review / Xong / Đã merge-đóng — xem §5.1) → raw feed `<details>` cuối trang.
- **Row spec (1 dòng ~52-56px)**: `repo (mono) · #pr (link GitHub) · status chip màu · findings P1/P2/P3 · verdict chip (nếu done) · paused badge · last seen · [retrigger]`. Kết hợp cả meta vào 1 dòng, bỏ 2 cột tách riêng repo/pr như hiện tại (reviews.js:242-263) — tiết kiệm ngang, giữ cell text/mono.
- **Data**: `/activity`, `/runs?limit=200&findings=summary`, `/paused`; poll 20s.
- **States**: loading skel / data / filtered-empty (`empty.inbox_filter` + CTA mở Stream) / empty lần đầu (`empty.inbox`) / partial-error.

### 6.4 PR Detail (`#/reviews/:repo/:pr`)

- **Purpose**: đọc kết quả review 1 PR và diff. **Entry**: từ inbox, palette, hash.
- **Layout mới**: header full-width (verdict + score + state + meta + GitHub CTA trắng duy nhất) → 2 cột (findings rail ~380px | diff files) → artifact → history `<details>`.
- **Data**: `/activity`, `/runs?repo&pr&limit=100`, `/pr?repo&pr&patches=summary` (lazy patch — diff.js:12-29), `/paused`; poll 20s.
- **States**: loading / meta-err fallback / findings clean (✓ xanh — review-detail.js:303) / findings list / artifact: pass·fail·skipped·outdated·moved·no-run (artifact.js) / runs-empty / events-empty.

### 6.5 Stats (`#/stats`)

- **Purpose**: tổng hợp review analytics. **Entry**: nav 3.
- **Layout mới**: KPI grid `.kpi-grid` giữ nguyên (đã khớp pattern Greptile stat-card lớn — stats.js:340-356); sau đó nhóm lại thành: Trends (findings per-day + reviews per-day cạnh nhau) → All findings table (filter + sev chips + CSV) → Per repo/model/author → Acceptance + Quality gate → Memory (learnings) → Commands/Outcomes/Errors nhỏ. Giữ nguyên toàn bộ id table + pager (stats.js:117-137).
- **Data**: `/analytics?compact=true`, `/analytics`, `/memory`; poll 30s + full refresh 120s (stats.js:16-18).
- **States**: empty (`stats.empty`) / loading / error (`err.stats`) / sev-empty fallback (`an.findings_none`).

### 6.6 Eval (`#/eval`)

- **Layout mới**: thanh action "Run evals" (nút **trắng primary duy nhất** — giữ `#ev-run`) + job status → recall/judge bars → run ledger (pager) → verifier cases (pager) → specs → token usage.
- **Data**: `/eval`, `/eval/jobs` poll 5s khi đang chạy (eval.js:40-58), POST `/eval/run`, `/analytics?compact=true`.
- **States**: idle / running (btn disabled + status `ev.job`) / busy 409/429 (`ev.busy`) / empty (`empty.no_runs`, `empty.eval_runs`) / error.

### 6.7 Benchmark (`#/benchmark`)

- **Layout mới**: stat strip latest-run + delta → trends charts → A/B compare (2 select) → run comparison table → research notes. Giữ id `#bm-*`.
- **Data**: `/eval`, `/benchmarks` (benchmark.js:22-25).
- **States**: data / no-eval-data (research panel vẫn render — benchmark.js:37-45) / all-error.

### 6.8 Wiki (`#/wiki`, `#/wiki/:repo`)

- **Layout mới**: search + card grid (`.wk-card` — đã ổn, re-token) → doc reader 3 cột (toc 230px | page | on-page) (wiki.css:52-59). Đổi link màu từ `--accent, #4f7cff` fallback (`wiki.css:73,102`) sang accent mint token.
- **Data**: `/wiki`, `#/wiki/:repo` fetch doc, POST `/wiki/generate` (wiki.js:88-113).
- **States**: repos list empty / doc loading / doc unavailable (`wk.unavailable`) / generating (button disabled + "Đang tạo…").

### 6.9 Scan (`#/scan`)

- **Layout mới**: stat strip (files/findings/high/medium/low) + severity chip row + rule select → findings table (paginated, click row) → detail panel. Giữ `#sc-*` toàn bộ.
- **Data**: `/scan`, `/scan?fresh=1` (scan.js:96-104).
- **States**: loading / data / filtered-empty (`sc.empty`) / rescan busy (btn disabled "Scanning…").

### 6.10 Stream (`#/logs`)

- Xem §5.4. States: connecting / following / paused / filtered / error conn.

### 6.11 Settings (`#/settings`)

- Xem §5.3. States: loading / data (tab groups) / saving-per-row / saved / rejected (unknown/secret) / LLM key states (set/env-locked/unset).

### 6.12 Overlays

- Palette ⌘K (§5.5), Keyboard help `?` (keys.js:15-51), Toasts (util.js:47-53, đổi vị trí mới nếu cần nhưng giữ container `#toasts`).

---

## 7. Interaction Requirements

**Giữ nguyên 100% (hard constraint):**

| Phím | Hành vi | Nguồn giữ |
|---|---|---|
| ⌘K / Ctrl+K | palette toggle | chrome.js:12-16 |
| 1–9 | section nav | keys.js:5-6 |
| G + letter (o r s e b w c l t) | goto | keys.js:7-8, chrome.js:55-60 |
| j / k | row cursor inbox | chrome.js:40-52 |
| Enter | mở PR focus | chrome.js:42-48 |
| `/` | focus filter | chrome.js:35-39 |
| `?` | help overlay | chrome.js:34 |
| R | reload view | chrome.js:61 |
| Esc | close overlay | chrome.js:18-23 |

**Cải thiện cho phép (không phá constraint trên):**

1. **Keyboard map visible**: `?` overlay thêm hàng mới nếu có phím mới; mọi phím mới phải nằm trong overlay.
2. **Focus ring bằng accent mint**: `:focus-visible` outline accent (hiện tại trắng app.css:41) — tăng nhận diện brand.
3. **Hover actions luôn có nút visible** ở row (retrigger, open) — không cho nút biến mất khi không hover (bài học từ Cubic).
4. **Progressive disclosure giữ mức hiện tại**: raw feed, runs/timeline, findings detail, artifact files là `<details>`/collapse — giữ nguyên, không mở rộng thêm tầng.
5. **Reduced motion**: giữ mọi `prefers-reduced-motion` guards (app.css:334-336, 376, 421-423).
6. **Prefix-aware**: mọi fetch/SSE/link giữ ROOT (`boot.js:10-16`) — không hardcode `/api/...`.
7. **i18n**: mọi label mới phải thêm cả en + vi dict, parity test bắt buộc pass (`tests/web_i18n_parity_test.py:41-53`); VI không bỏ dấu là fail.
8. **SSE fail-open**: mất SSE → polling fallback vẫn hoạt (events.js:9-21, main.js:7).
9. **Touch target >= 44×44px** cho control tương tác chính (button, select, switch — `.set-sw` đã đạt settings.css:67-75; chuẩn hoá `.btn` min-height 32-36px desktop, 44px trên breakpoint ≤ 900px).
10. **Toast**: góc dưới-phải giữ nguyên (app.css:362), max 380px, auto-dismiss 3,6s (util.js:52); err toast vẫn dùng `✕` + màu err.

---

## 8. UX Patterns & Research Findings

### Pattern: Inbox chia section theo hành động
- **Finding**: Cubic inbox chia "Needs you / Ready to merge / Waiting on others / Drafts / Team / Snoozed / Recently merged" kèm count trên header; section rỗng ẩn, có thể collapse (cubic docs inbox page, tmp/cubic-ui/inbox-sections.png).
- **Decision**: **ADAPT** — dashboard này không có khái niệm "của tôi/team" (single ops operator), nên map thành 4 section theo trạng thái run: Cần xử lý (failed/P0) → Đang review → Xong → Đã merge/đóng. Bỏ Drafts/Snoozed (không có dữ liệu tương ứng từ API).
- **Evidence**: `https://docs.cubic.dev/code-review-platform/dashboard.md` + ảnh `tmp/cubic-ui/inbox-sections.png` (mintcdn: `https://mintcdn.com/cubic-2/SfuPYnfGfWXArNA3/code-review-platform/images/inbox-sections.png`).

### Pattern: PR row 1 dòng ~56px
- **Finding**: row Cubic: avatar + title + meta phụ (author · repo#n · checks · bot) + adds/dels + tuổi; hover hiện Merge (từ ảnh review-in-cubic).
- **Decision**: **ADAPT** — một dòng gộp (bỏ cột repo/pr tách), nhưng nút action KHÔNG hover-hide (REJECT phần hover-only).
- **Evidence**: `tmp/cubic-ui/review-in-cubic.png`.

### Pattern: PR detail 3 cột với files-group phải
- **Finding**: Cubic: AI chat 430px | diff giữa | files-group 400px, đánh số nhóm, search, collapse (review-in-cubic.png).
- **Decision**: **ADAPT** — không có chat; findings rail (trái ~380px) + diff files (phải) là 2 cột; files-group search không làm trong redesign đầu (YAGNI — danh sách file đã có expand/collapse + cap 50 files diff.js:123).
- **Evidence**: `tmp/cubic-ui/review-in-cubic.png`.

### Pattern: 1 nút trắng duy nhất / màn hình
- **Finding**: Cubic giữ chỉ 1-2 CTA trắng (Review/Merge) góc phải trên, còn lại ghost/grey.
- **Decision**: **ADOPT** — giữ `.btn-primary` = nền trắng chữ đen (giống hiện trạng app.css:267-268), tối đa 1 per màn hình: login → "Sign in"; Eval → "Run evals"; Settings card save (nếu giữ) ; PR detail → "Open on GitHub". Khác nút accent-mint để màu brand không phá quy tắc 1-primary.
- **Evidence**: Cubic dashboard + review screenshots (tmp/cubic-ui/*).

### Pattern: Accent brand xanh lá + nút primary xanh (Greptile)
- **Finding**: Greptile dùng brand green `#28E99F` làm nút primary nền xanh chữ đen.
- **Decision**: **ADAPT** — lấy mint làm accent (link/focus/chart/verdict-approve), KHÔNG dùng làm nút primary (tránh trùng success-green trong bảng diff/status; giữ nút trắng từ Cubic). Đây là lựa chọn cân bằng có chủ ý giữa 2 nguồn.
- **Evidence**: CSS production Greptile (team-lead verify), `research/greptile-research.md:34`.

### Pattern: Severity chỉ dùng opacity (Greptile)
- **Finding**: Greptile phân tầng severity bằng opacity màu chung.
- **Decision**: **REJECT** cho dashboard này — opacity không phân biệt nổi P1 vs P2 trong bảng dày; dùng **màu riêng mỗi bậc P0-P3** (một nguồn duy nhất, xem §10 badge). Nét Greptile đáng giữ là "đậm hơn = nặng hơn".
- **Evidence**: CSS Greptile (team-lead verify), nghiên cứu `research/greptile-research.md:8,48`.

### Pattern: Muted text #606167 (Cubic)
- **Finding**: text phụ Cubic quá mờ (3.2:1, dưới WCAG 4.5:1).
- **Decision**: **REJECT** giá trị đó; dùng `--text-2 #A1A1AA` (4.6:1 trên #09090B) và `--text-3 #71717A` chỉ cho meta không thiết yếu.
- **Evidence**: CSS Cubic bundle (team-lead verify).

### Pattern: Settings — autosave vs Save-per-card
- **Finding**: Greptile autosave + "All changes saved", không nút Save; Cubic card lớn + Save từng card + search xuyên settings (tmp/cubic-ui/ai-review-settings.png).
- **Decision**: **ADAPT (Greptile)** — autosave debounced vì dashboard này chủ yếu toggle bool + chỉnh số (mỗi thay đổi bắn POST /settings là idempotent — dashboard_test.py:1014). **REJECT** cross-settings search giai đoạn này (YAGNI — số setting lớn nhưng đã chia tab rõ).
- **Evidence**: Greptile CSS (team-lead), `tmp/cubic-ui/ai-review-settings.png`.

### Pattern: Empty state 1 heading + 1 dòng + 1 CTA
- **Finding**: Greptile empty state tối giản 1 dòng + 1 CTA duy nhất.
- **Decision**: **ADOPT** — giữ pattern `.empty` + `.e-action` hiện có (app.css:337-340, util.js:75-77), chuẩn hoá: mọi empty tối đa 1 dòng mô tả + 1 CTA.
- **Evidence**: CSS Greptile (team-lead).

### Pattern: Loading có nghĩa, skeleton khớp shape
- **Finding**: Cubic dùng placeholder có nghĩa ("Files 1–44") thay spinner; Greptile skeleton animate-pulse khớp shape thật.
- **Decision**: **ADAPT** — giữ skeleton shimmer hiện có (app.css:328-336, util.js:72-74) vì đã khớp shape, và thêm note đếm khi có dữ liệu phần ("{n} findings", đã có `rv.findings.count` review-detail.js:299). Không spinner.
- **Evidence**: Cubic docs, Greptile CSS (team-lead).

### Pattern: Command bar theo trang (⌘K)
- **Finding**: Cubic command bar: `#` search PR, theo ngữ cảnh trang (docs.cubic.dev/code-review-platform/command-bar.md).
- **Decision**: **ADAPT** — giữ palette hiện tại + thêm item ngữ cảnh (§5.5); không làm prefix `#` riêng (redundant với search inbox).
- **Evidence**: `https://docs.cubic.dev/code-review-platform/command-bar.md`.

### Pattern: Log stream gộp tool-call
- **Finding**: Cubic gộp tool-call lặp thành 1 dòng, expand xem chi tiết (team-lead note #8).
- **Decision**: **ADAPT** — gộp dòng lặp cùng level+prefix (§5.4, cap gộp 20), expand click.
- **Evidence**: Cubic review docs (team-lead verify).

### Pattern: Merge status gộp 1 cột (CI + conflict + approval)
- **Finding**: Greptile gộp verdict thành cột "Merge status" duy nhất.
- **Decision**: **ADAPT** — trong inbox row mới (§6.3), status + verdict + paused gộp vào vùng "Trạng thái" 1 cụm; KHÔNG đổi logic `runStatus`/`inboxGroupStatus` (reviews.js:101-107,171-174).
- **Evidence**: Greptile inbox (team-lead verify), `research/greptile-research.md:34`.

### Pattern: Analytics filter row toàn cục + stat cards lớn
- **Finding**: Greptile analytics: filter repo/author/time toàn cục + stat cards số lớn + chart nhỏ + leaderboard.
- **Decision**: **ADAPT từng phần** — dashboard đã có KPI grid; KHÔNG thêm filter toàn cục mới (repo filter đã có trong All-findings table; filter toàn cục multi-view là việc backend — non-goal). Leaderboard = giữ per-repo/per-author tables hiện có.
- **Evidence**: Greptile analytics (team-lead verify), `research/greptile-research.md:30-31`.

---

## 9. Reference Board

Cho design agent. Ảnh local đặt tại `tmp/cubic-ui/` (đã verify tồn tại trong session này).

| Our screen/state | Reference | What to study | Usage |
|---|---|---|---|
| Inbox sections + row 1 dòng | `tmp/cubic-ui/inbox-sections.png` (mintcdn `.../code-review-platform/images/inbox-sections.png`) | section header + count, row density, meta phụ +adds−dels + tuổi | Adopt (row), Adapt (sections mapping) |
| PR detail 3-cột / verdict chip "Ready to merge" | `tmp/cubic-ui/review-in-cubic.png` | CTA trắng góc phải, chip pill xanh nền tối, diff giữa màu add/del, files-group collapse | Adapt (2 cột, không chat) |
| Settings cards + tab strip | `tmp/cubic-ui/ai-review-settings.png` (mintcdn `.../ai-review/images/ai-review-settings.png`) | card border-radius, tab underline, section nav | Adopt |
| Inbox right-click/snooze | `tmp/cubic-ui/inbox-snooze.png` (mintcdn `.../inbox-snooze-menu.png`) | context menu pattern | Inspiration (không làm phase này) |
| Analytics page | `tmp/cubic-ui/analytics-ai-review.png` + `https://docs.cubic.dev/analytics/ai-review.md` | stat cards, donut severity, fix-rate % | Adapt |
| Docs: review-in-cubic / dashboard / command-bar / ai-sidebar | `https://docs.cubic.dev/code-review-platform/{overview,dashboard,command-bar,ai-sidebar}.md` | luồng review, keyboard moves | Reference |
| Docs: codebase-scan / wiki | `https://docs.cubic.dev/codebase-scan/codebase-scans.md`, `https://docs.cubic.dev/wiki/ai-wiki.md` | cấu trúc scan + wiki page | Inspiration |
| Tokens Greptile (dark, brand green, radius 4px) | CSS production Greptile — team-lead verify; tổng hợp `research/greptile-research.md` | palette nền + brand + segmented control + skeleton | Adopt (token), Reject (radius 4px — giữ scale riêng, §10) |
| Vision report tổng hợp | `tmp/cubic_vision_report.md` | mô tả cấu trúc từng màn Cubic | Reference |

Không dùng URL ảnh nào không có trong bảng này (không invent URL).

---

## 10. Product Decisions

### 10.1 Design tokens mới (dark-only — light theme là non-goal)

Bảng hex thay toàn bộ `:root` trong `web/app.css:5-31` + token trùng trong `web/login.html:9-15` (dùng 1 nguồn duy nhất).

```css
:root {
  /* nền — sáng dần 3 bậc, không còn #000 */
  --bg:        #09090B;  /* page */
  --bg-raise:  #17181A;  /* panel, card, table row hover target */
  --bg-sunken: #0E0E10;  /* stream inset, code, input bg */
  --bg-hover:  #1E1F23;  /* hover surface */
  --bg-ctrl:   #27272A;  /* control raised (select, switch track on) */

  /* border — 1px, không shadow */
  --line:        #1F1F21;
  --line-strong: #2E2E33;

  /* text — WCAG >= 4.5:1 trên --bg */
  --text:   #FAFAFA;
  --text-1: #D4D4D8;
  --text-2: #A1A1AA;   /* meta chính (contrast ~4.6:1) */
  --text-3: #8A8A93;   /* chỉ label trang trí/placeholder — KHÔNG dùng cho meta mang thông tin (WCAG 4.5:1; #71717A chỉ đạt 4.12:1 [measured từ audit prototype]) */

  /* brand accent — mint */
  --accent:     #28E99F;
  --accent-ink: #052E1C;   /* chữ trên nền accent */
  --focus:      #28E99F;

  /* semantic */
  --ok:   #05DF72;  --ok-bg:   #1A3723;  /* additions, gate pass, done */
  --warn: #F5B942;  /* degraded, paused, outdated */
  --err:  #FF6568;  --err-bg:  #23191C;  /* deletions, failed, P0 */
  --info: #A1A1AA;  /* neutral info */

  /* severity P0-P3 — MỘT nguồn duy nhất, dùng ở mọi màn */
  --sev-p0: #FF6568;  /* bold */
  --sev-p1: #FF9A61;  /* orange */
  --sev-p2: #F5B942;  /* amber */
  --sev-p3: #A1A1AA;  /* muted */

  /* radius scale */
  --radius-lg: 12px;  /* card, pal, stream, wk-card */
  --radius:     8px;  /* control, input, button */
  --radius-sm:  4px;  /* inner chip, code */

  /* typography — giữ system stacks (không thêm font dep) */
  --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  --mono: ui-monospace, "SF Mono", "Cascadia Code", Menlo, Consolas, monospace;

  --dur: 130ms;
  --ease: cubic-bezier(.2, .7, .3, 1);
}
```

Typography: body 14px/1.5; dense table 13px; mono data + tabular-nums; meta 11-12px; page-title 20px → giữ nguyên scale hiện tại (app.css:36, 131, 190-196) vì đã chuẩn density.

Spacing: giới hạn scale 4/8/12/16/24/32px — thay các px hardcode lẻ (7px, 9px, 11px, 13px…) trong app.css khi đụng tới, không rà toàn bộ (YAGNI).

Shadow: **không dùng** — phân tầng chỉ bằng border 1px + nền sáng dần (bỏ box-shadow `wk-card:hover` wiki.css:63).

### 10.2 Component spec

- **Button**: 3 kiểu duy nhất — `.btn` (ghost default), `.btn-primary` (nền `--text` trắng chữ `--accent-ink`-đen, duy nhất/màn hình), `.icon-btn`. Giữ shape hiện tại (app.css:259-271), height 32px desktop / 44px ≤900px.
- **Table row**: 1 dòng, hover `--bg-hover`, selected/focus `--bg-raise` + border-left accent 2px (thay box-shadow inset app.css:300-303 — đơn giản hoá), sticky th giữ.
- **Card / panel**: `.panel` = hairline border-top + head (giữ); panel kiểu "thẻ" (llm, stream, wk-card, kpi) = nền `--bg-raise` + border `--line-strong` + `--radius-lg`.
- **Severity badge**: `<span class="sev sev-p0..p3">` — pill nhỏ nền `--err-bg`/`--ok-bg`-style: chữ màu `--sev-pN` trên nền translucent của chính màu đó (P0 `#FF6568` trên `#23191C`…), thay text-weight monochrome hiện tại (reviews.css:27-33). Áp dụng chung cho findings, triage, scan, stats — xoá các biến thể riêng.
- **Verdict chip `.vchip`**: giữ contract (artifact.js:44-48) — pill `--radius 999px`; `approve/approve_comments` = nền `--ok-bg` chữ `--ok`; `request_changes` = nền `--err-bg` chữ `--err`; `changes_suggested` = nền ám; none = muted.
- **Empty state**: 1 dòng + 1 CTA (`.empty`, giữ util.js:75-77).
- **Skeleton**: giữ shimmer (app.css:328-336), thêm variant 2-3 cột cho layout 2-cột mới của PR detail.
- **Toast**: giữ (app.css:362-375), nền `--bg-raise` + border, icon `✓/✕` màu ok/err.
- **Palette**: nền `--bg-raise`, border `--line-strong`, radius `--radius-lg`, item.sel `--bg-hover` + border-left accent (palette.css:1-31).
- **Switch `.set-sw`**: giữ 44px hit (settings.css:67-92); track ON dùng `--accent` (mới) thay text — đây là 1 điểm brand visible hợp lệ.
- **Search input**: focus border `--accent` (thay `--focus` trắng app.css:283).

### 10.3 Layout decisions

- **Rail**: giữ 220px + collapse 48px ≤900px (app.css:396-405); nav active indicator đổi từ bar trắng (app.css:83-86) sang accent mint; brand mark giữ SVG shield (đổi `#ffffff` fill thành `--accent` trong index.html:16,22).
- **Inbox sections**: thứ tự cố định Cần xử lý → Đang review → Xong → Đã merge/đóng; section rỗng ẩn; count trên header; j/k chạy xuyên section.
- **PR detail 2 cột**: trái findings rail 380px sticky / phải diff; ≤1100px stack dọc findings-trước-diff (breakpoint mới 1100px).
- **Breakpoints mới**: 1100px (2-cột → 1-cột), 900px (rail collapse, giữ), 860px → gộp vào 900px (xoá breakpoint 860px riêng, app.css:407-419).
- **Content max-width**: giữ 1200px (app.css:127).

### 10.4 Contract giữ nguyên

- 23+3 API route — không thêm/sửa (§2.4).
- Toàn bộ id/DOM contract §2.5 — verify scripts phải pass sau redesign.
- Route hash — không đổi tên.
- i18n VI/EN — mọi key mới thêm cả 2 dict; key cũ giữ (đang có ~380 key × 2).
- Keyboard map §7 — giữ nguyên.
- Cookie `ai_review_session`, redirect 401 → login (util.js:35-37).
- JS logic data-flow (buildInbox, statusFromEvents, runStatus, pausing, pollEvery backoff, SSE, lazy patch cache) — chỉ đổi phần render/markup + CSS class, KHÔNG đổi logic.
- Test files — không sửa (`tests/dashboard_test.py`, `dashboard_auth_test.py`, `web_i18n_parity_test.py`).

---

## 11. Assumptions & Open Questions

**Confirmed**:
- 9 views + detail routes như liệt kê (read từ router.js).
- API contract + test chỉ assert JSON (dashboard_test.py không assert HTML/CSS — đoán qua tên test + grep; label `[measured]` cho grep routes + selectors verify script).
- i18n parity + >= 10 file JS là ràng buộc test thật (`tests/web_i18n_parity_test.py:36-53`).
- Nginx không proxy `/dashboard` + `/api/dashboard` (README.md:11-12).

**Evidence-backed recommendation**:
- Accent mint #28E99F + primary button trắng (cân bằng Cubic + Greptile — §8, §10.2).
- Inbox sections theo trạng thái run (không copy đầy đủ section Cubic vì thiếu dữ liệu author/team từ API).
- Settings autosave (an toàn vì POST /settings là apply-batch, không cần save thủ công).

**Assumption**:
- Dashboard là single-operator (không có khái niệm team/role trong API) — mọi pattern multi-user của Cubic được loại. Nếu sau này thêm multi-user, inbox sections cần revise.
- `--bg-2` trong reviews.css:221 là bug tồn tại (undefined) — token mới `--bg-raise` thay thế.

**Open question — ĐÃ CHỐT bởi user ngày 2026-12-11**:
1. Settings: **autosave toàn bộ** (kiểu Greptile, hiện "Đang lưu…/Đã lưu ✓"), NGOẠI TRỪ LLM panel giữ nút Save + confirm như hiện tại (vì ghi secret vào `.secrets.toml` cần xác nhận rõ).
2. Breakpoint: **chỉ còn 1 breakpoint duy nhất 1100px** — dưới 1100px rail thu thành icon bar, mọi view stack 1 cột, PR detail stack findings-trước-diff. Xoá cả breakpoint 900px và 860px hiện có (gộp hết vào 1100px).
3. DOM contract: **giữ nguyên 100% id/class neo bởi `tmp/verify_*.py`** (§2.5) — được thêm class mới song song nhưng không xoá/đổi tên cái cũ.

**Các điểm từ audit prototype (`tmp/dashboard-prototype-audit.md`) — ĐÃ CHỐT ngày 2026-12-11**:
4. Stats KHÔNG có filter row toàn cục (giữ non-goal §8/§12; prototype chỉ minh hoạ tĩnh, khi code thật bỏ phần đó).
5. Inbox section "Cần xử lý": nếu run đã done nhưng có P0 findings thì hiển thị **verdict chip** (approve/request_changes) thay vì chip lỗi — không mâu thuẫn. Không tách nhóm P0 riêng.
6. Contrast: `--text-3` nâng từ `#71717A` (4.12:1, FAIL WCAG) lên **`#8A8A93`** (~5:1); `--text-3` chỉ dùng cho label trang trí/placeholder, mọi meta mang thông tin dùng `--text-2` trở lên. (Audit đo bằng computed style [measured].)
7. Inbox row: gộp status + verdict + paused thành **1 cụm "Trạng thái" duy nhất** (pattern Greptile "Merge status", §8) để đỡ chiếm ngang ở 1100–1200px.
8. Stats/severity: ẩn các ô severity có giá trị 0 trong donut/ô tóm tắt.
9. Rail thu nhỏ (≤1100px): mọi icon nav phải có `title`/tooltip tên view (hiện thiếu).

---

## 12. Non-goals

1. **KHÔNG đổi API backend** — 23 route `/api/dashboard/*` + `/retrigger` giữ nguyên shape (§2.4).
2. **KHÔNG đổi tên route/hash** — `#/overview` … `#/settings`, detail `#/reviews/:repo/:pr`, `#/wiki/:repo`.
3. **KHÔNG thêm dependency** — vẫn vanilla JS + CSS thuần, không build step, không font web mới, không icon-lib mới (giữ SVG inline + morphicons đã có boot.js:21-68).
4. **KHÔNG đổi test** — `tests/dashboard_test.py`, `tests/dashboard_auth_test.py`, `tests/web_i18n_parity_test.py` phải pass nguyên trạng thái.
5. **KHÔNG đổi logic JS data-flow** — chỉ UI/UX + render markup + CSS; giữ buildInbox, runStatus, polling, SSE, caching, i18n, keyboard.
6. **KHÔNG đổi auth flow** — cookie session, login.html redirect, 401 handling.
7. **KHÔNG thêm tính năng mới** — không AI-chat panel (không có API), không snooze/draft (không có dữ liệu), không cross-settings search, không light theme, không real-time multi-user.
8. **KHÔNG đổi i18n key hiện có** — chỉ thêm key mới; parity en==vi bắt buộc.
9. **KHÔNG đổi keyboard map hiện có** (§7) — chỉ thêm, không thay nghĩa phím cũ.

---

*Ghi chú evidence: mọi tham chiếu file:line trong tài liệu này đọc trực tiếp từ repo ngày 2026-12-11 `[measured]`; token Cubic/Greptile lấy từ CSS production do team-lead verify và ghi nguồn ở §8/§9; các URL ảnh chỉ dùng những URL xuất hiện trong docs material đã đọc (mintcdn xác thực trong `tmp/cubic-ui/*.md`).*
