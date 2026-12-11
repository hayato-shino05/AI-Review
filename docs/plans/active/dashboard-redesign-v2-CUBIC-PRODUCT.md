# PRODUCT v2 — Redesign UI/UX ops dashboard theo phong cách Cubic

Version: 2.0 · Date: 2026-12-11 · Status: proposal cho agent implement
Thay thế hoàn toàn: `docs/plans/active/dashboard-redesign-PRODUCT.md` (v1 chỉ re-skin, giữ rail trái).
Nguồn phong cách: `tmp/cubic-ui/` (ảnh chụp UI thật + docs Cubic + CSS bundle).
Nguồn contract: `tmp/contract-v2.md` + khảo sát trực tiếp repo tại commit `69fa628`.
Evidence: mọi `file:line` dưới đây đọc từ repo ngày 2026-12-11 `[measured]`; mô tả ảnh là quan sát trực tiếp `[measured from image]`; quyết định thiết kế ghi rõ lý do.

---

## 0. Vì sao v2 (khác gì v1)

v1 đã ship (commit `fe7797b`, `69fa628`) nhưng giữ nguyên **left rail 220px** và chỉ đổi màu/chia section. User yêu cầu một ngôn ngữ giao diện mới hoàn toàn theo Cubic.

| Hạng mục | v1 (đang có trong code) | v2 (bản này) |
|---|---|---|
| Shell | rail trái 220px + content (`web/app.css:72-147`) | **topbar ngang 60px** + content center 1200px, xoá rail |
| Bề mặt | panel hairline `border-top` (`web/app.css:160-189`) | **card nền `--panel` radius 12 + border 1px** (section container Cubic) |
| Inbox | bảng trong section phẳng (`reviews.js:293-339`) | **section card Cubic**, row 56px avatar + title + meta + state |
| PR detail | 2 cột + panel hairline | 2 cột card, header Cubic (verdict pill + CTA trắng), diff file card radius 10 |
| Settings | tab pill + card hairline | **tab gạch chân + card lớn radius 16 padding 32** |
| Scan | bảng + detail inline | **card lớn + drawer phải 70%** |
| Palette | overlay nhỏ 560px | **command bar 640px, chia nhóm, quick-pick 1-9** |
| Typography | label mono/uppercase rải rác | **label sans sentence-case** (Hallmark Floor #9), mono chỉ cho dữ liệu |

Không đổi: route, API, auth, prefix, SSE, keyboard cũ, i18n parity, test.

---

## A. Phong cách Cubic áp dụng (từ ảnh thật trong `tmp/cubic-ui/`)

### A1. Shell mới: TOPBAR NGANG thay cho left rail

**Nguồn:** `tmp/cubic-ui/inbox-sections.png` (topbar Cubic: logo vuông trắng trái, 6 nav text cùng hàng, phải có search icon + avatar; toàn dải cao ~60px nền đen liền mạch với content), `tmp/cubic-ui/inbox-snooze.png`, `tmp/cubic-ui/ph1.png` (hero + screenshot app).

**Xoá:** `.rail`, `.rail-brand`, `.rail-mark`, `.rail-foot`, `.rail-status`, `.rail-actions`, `.nav` dạng cột (`web/app.css:72-147`), media query rail collapse (`web/app.css:447-455`).

**Topbar mới** (giữ nguyên vị trí DOM trong `web/index.html:19-81`):

```
<header class="topbar">                         — height 60px, sticky top 0, z-index 40
  <a class="topbar-brand" href="#/overview">    — logo mark SVG 18px + wordmark 14px 600
  <nav class="nav" aria-label="Sections">       — 9 <a data-route> text 14px, gap 4px
    <a data-route="overview" class="on">Now</a> — active: color --text, weight 500,
    ...                                           nền --panel radius 8 padding 6px 10px
  </nav>
  <div class="topbar-actions">                  — bên phải, margin-left:auto
    <button id="palette-btn">⌘K Search</button> — pill ghost 30px, hiện "Search" + kbd ⌘K
    <span id="conn">            — pill trạng thái kết nối (dot + label)
    <span id="clock">           — mono 12px --text-2
    <select id="lang">          — EN/VI, ghost select 30px
    <button id="kbd-btn">?</button>
    <button id="refresh">↻</button>
  </div>
</header>
```

- **Cấu trúc trang:** `body > .topbar + main#view + #toasts`, bỏ `.shell` flex. `#view` có `max-width: 1200px; margin: 0 auto; padding: 28px 32px 80px`. Lý do 1200px thay vì 1900px inbox Cubic: dashboard có bảng 7 cột (stats), 1200px giữ density; Cubic inbox thưa vì chỉ row 1 dòng.
- **Nav 9 view vẫn hiển thị đủ trên ≥1100px.** Dưới 1100px: nav chuyển thành scroll ngang (`overflow-x: auto`, `scrollbar-width: none`) trong topbar, ẩn wordmark, giữ icon; mọi nav item `min-height: 44px`.
- **Active state:** Cubic dùng text sáng hơn + không nền; ta dùng **pill nền `--panel` + text `--text`** để phân biệt rõ trong dark. Indicator accent 2px dưới đáy pill (điểm nhấn mint duy nhất được phép trên nav).
- `.nav a[data-route]` **giữ nguyên selector** (router.js:25, verify_smoke.py:49) — chỉ đổi cha từ `.rail nav` sang `.topbar nav`.
- `#conn`, `#clock`, `#lang`, `#kbd-btn`, `#palette-btn`, `#refresh` giữ nguyên id (contract §2 `tmp/contract-v2.md`; verify_smoke.py:43-50).

**Nguồn ảnh:** `inbox-sections.png` — topbar 60px, logo và nav cùng baseline, không có rail; `review-in-cubic.png` — topbar phụ breadcrumb bên dưới topbar chính.

### A2. Inbox theo section của Cubic

**Nguồn:** `tmp/cubic-ui/inbox-sections.png` — container là **card tối radius 12** trên nền trang đen hơn, header row ~48px (chevron + label sentence case + count xám), các section xếp dọc với gap ~16px, section rỗng vẫn hiện header + count 0, section đang mở có các row ngăn bằng hairline; row ~56px: avatar tròn 28px, title 14px trắng, meta 12px xám (`pomarie · mrg-test #293 · × 1/1 · ⊙ 1`), phải: `+14` xanh `-0` đỏ, icon checks, tuổi `19m`.

**Áp dụng cho `#/reviews`:**

- **Toolbar** (giữ `#rv-filter`, `#rv-outcome`, `#rv-repo`, `#rv-counts`, `#rv-refresh`): search input dạng Cubic — nền `--sunken`, border 1px `--border`, radius 8, height 36, placeholder sentence case; segmented outcome giữ `.seg/.seg-btn` hiện có nhưng style phẳng hơn (nền `--sunken`, active `--control`); select repo giữ `.fchip-sel`.
- **Section container:** `<section class="rv-sec rv-sec-{needs|running|done|closed}">` **giữ nguyên class + `data-sec`** (reviews.js:308-317, verify không neo class này nhưng JS neo `.rv-sec-body`, `.rv-sec-head`, `_rvSecState`). Style mới:
  - `.rv-sec`: nền `--panel`, border 1px `--border`, radius 12, overflow hidden, margin-bottom 16px.
  - `.rv-sec-head`: row 48px, padding 0 16px, **label 14px sans sentence case** (không uppercase/mono — bỏ font mono hiện tại `reviews.css:63-69`), count pill `--sunken` mono 12px; chevron xoay bằng transform (giữ).
  - `.rv-sec-body` chứa `<table class="tbl rv-inbox-tbl">` **giữ nguyên cấu trúc bảng** vì `j/k` và verify neo `#rv-inbox tbody tr`; chỉ style row giống Cubic:
    - `tr` height 56px, border-bottom 1px `--border` (trừ row cuối).
    - `.rv-av` thành avatar tròn 28px nền `--control` chữ 11px (hiện 16px — `reviews.css:99-104`).
    - `.rv-main-t`: title row — repo mono 13px `--text`, `#pr` mono 12px `--text-2`, findings `P1 2 P2 3` dạng sev text nhỏ (bỏ 4 ô `0/0/0` — đã chốt audit #4: chỉ hiện bậc > 0, bậc 0 ẩn; giữ element `.mono` có text `0/0/0` để không phá `findingsCell`? **Quyết định:** giữ nguyên `findingsCell()` logic (reviews.js:126-132) nhưng render dạng `P1 2 · P2 3`, bỏ các phần tử 0 bằng CSS `:empty`? Không — logic sinh chuỗi `1/2/3`; **đổi tại render**: thêm span từng bậc, bậc 0 ẩn. Verify không neo format nên an toàn.)
    - Cột phải: cụm trạng thái duy nhất `inboxStateHtml` (reviews.js:257-269, giữ) + nút retrigger **luôn hiện** (reviews.css:107 hiện ẩn ở ≤1100px — v2 đổi: hiện dạng icon 32px ở mobile thay vì ẩn hoàn toàn).
    - Hover row: nền `--hover`; `.row-focus`: nền `--panel` sáng hơn + viền trái 2px accent (giữ semantics `reviews.css:107-...`? thực tế `.row-focus` ở `app.css:350-351`).
- **Section rỗng vẫn render header + count 0** (thay đổi hành vi v1 `reviews.js:306` filter bỏ section rỗng). Lý do: Cubic cho thấy count 0 giúp người vận hành biết "không có việc" mà không phải suy luận. Sửa 1 dòng `RV_SEC_ORDER.filter(k => groups[k].length)` → `RV_SEC_ORDER` (chỉ render 4 section). [YAGNI check: 4 section cố định, không cần config.]
- **Nguồn ảnh:** `inbox-sections.png`; `inbox-snooze.png` cho vị trí count/chevron.

### A3. PR detail theo Cubic review page

**Nguồn:** `tmp/cubic-ui/review-in-cubic.png` + `tmp/cubic-ui/ai-chat-tour.png` + `grouped-changes.png`:
- Topbar phụ: breadcrumb `Pull requests › mrg-test #240` trái; phải **Merge (ghost có viền) + Review (trắng primary)**.
- Thân trang: cột chat trái ~430px (nền đen liền), giữa là cột tài liệu ngắn (breadcrumb `01 / 04`, tiêu đề nhóm, mô tả, chip file) + diff card nền `#0d1117`-ish radius 10 với header file, cột số dòng xám, mã có syntax color, dòng có finding hiện icon cảnh báo vàng ở gutter (dòng 12), phải là panel `GROUPED (5)` với nhóm đánh số 1..N, mỗi nhóm có thư mục + file.
- Header PR: tiêu đề lớn `#240 ...`, dòng `coupon-codes → develop`, pill `Ready to merge` nền xanh tối, avatar tác giả, tuổi, `5 files`, `+194 -0`, `2 tests`.

**Áp dụng cho `#/reviews/:repo/:pr` (giữ `#rvd-head`, `#rvd-findings`, `#rvd-triage`, `#rvd-files`, `#rvd-files-expand/collapse`, `#rvd-artifact`, `#rvd-runs`, `#rvd-events` — contract §1):**

- **Topbar phụ của detail** (mới, nằm trong `#rvd-head` render): breadcrumb `Reviews / repo #pr` (giữ `.crumbs` + `util.js:83-89`), nút `← Back` (ghost), **CTA phải: `Open on GitHub` = `.btn-primary` DUY NHẤT trên màn** (review-detail.js:188 hiện là `btn-primary btn-sm` — giữ class, đổi vị trí sang góc phải header, thêm icon ext), kế bên `.btn` ghost `Retrigger` (dùng `retrigger()` diff.js:239).
- **Header card** (`.rvd-head`): card `--panel` radius 12 padding 20 24; tiêu đề PR 20px 600; dòng meta: pill trạng thái (`.vchip` verdict/state), score mono 20px `4.2/5`, tác giả, `base → head` mono, `+x −y`, tuổi; **bỏ dòng score dạng `.sev.score` cũ** (review-detail.js:191) → number hiển thị cạnh verdict như Cubic.
- **Bố cục 2 cột:** quyết định **findings rail 380px trái + diff phải** (giữ như v1 `reviews.css:124-140`), vì dashboard không có AI chat (không có API — xác nhận: chỉ 23 route, không có `/chat` `[measured]` grep `pr_agent/servers/dashboard*.py`). Đảo cột so với Cubic (chat trái) là chấp nhận được: findings là "hội thoại" của bot. **Files-group phải của Cubic không dựng thành cột thứ 3**; thay bằng **file index dạng dropdown/tab trong diff card** (xem dưới) — YAGNI, vì file list đã có expand/collapse + cap 50 (`diff.js:123`).
- **Diff card:** mỗi file `.diff-file` thành **card radius 10 nền `--panel` border 1px** (thay hairline `reviews.css:182-...`), header dạng Cubic: icon ngôn ngữ 16px (suy từ đuôi file bằng map nhỏ `ext→glyph text` không cần lib), path mono 12px (dir `--text-2`, file `--text`), phải `+x` xanh `−y` đỏ, checkbox `Viewed` (thuần CSS/mark, KHÔNG persist — không có API; nếu làm chỉ là state JS trong phiên; **quyết định: bỏ checkbox Viewed** để tránh feature giả, ghi non-goal), `⋯` bỏ. Body: giữ gutter 2 cột số dòng hiện có (`diff.js:62-68`), dòng thêm nền `--add-bg`, xoá `--del-bg` (tokens mới A4), **cột gutter có icon cảnh báo** tại dòng có finding: thêm marker `!` màu `--sev-p1` ở `dl-sign` khi line khớp finding (diff.js đã có `art-ev`; để tránh đụng logic artifact, thêm stub: map `findingFile:line` truyền vào `diffFileRow` — chỉ đánh dấu khi data có; nếu không có thì bỏ qua, không fake).
- **Findings rail:** card `--panel` radius 12 sticky; header `Findings` + count + tổng P0 (chip); list dùng `.findings-list` + `.fndx` hiện có (review-detail.js:233-246); mỗi item: sev badge màu + title 13px + `file:line` mono 11px; expand chi tiết giữ nguyên.
- **Artifact** (`.art-*`) giữ nguyên vị trí dưới 2 cột (`#rvd-artifact`), chỉ re-token card.
- **≤1100px:** 1 cột, findings trước diff (giữ `reviews.css:139-142`); thêm nút "Jump to diff" đầu rail (anchor scroll, không JS phức tạp — giải quyết audit #8].
- **Nguồn ảnh:** `review-in-cubic.png` (header CTA + diff card + grouped right), `ai-chat-tour.png` (diff card header + gutter số dòng + icon finding vàng), `grouped-changes.png` (card header trạng thái + viewed checkbox, ta bỏ checkbox).

### A4. Analytics/Stats theo Cubic

**Nguồn:** `tmp/cubic-ui/analytics-ai-review.png`:
- Tab bar gạch chân trên cùng (`AI review | Delivery & effectiveness | AI coding`, active trắng + underline 2px trắng, còn lại xám), dưới là 3 KPI card trong 1 khung lớn chia bằng hairline dọc: label sentence case + `?` icon, số **40-44px** 600, delta `↓ 40%` xanh + chữ xám; 2 panel cạnh nhau: `Review impact` (line/bar chart với legend dot màu + số lớn từng series) và `Issue severity` (bar chart **trắng** cho P0-P3, trục 0/150/300/450/600, label P0 Critical… dưới trục).
- Nền: trang đen `#0a0a0a`-ish, card `#0f0f10` phẳng, hairline giữa các vùng, không shadow.

**Áp dụng cho `#/stats`:**

- **Tab bar** (mới): 2 tab `Tổng quan` / `Findings` (Cubic có 3 tab nhưng dữ liệu ta chỉ 1 nguồn `/analytics`; tab thứ 2 là anchor cuộn tới `#stf-body`, không phải route mới). **Quyết định:** tab gạch chân là visual anchor, click cuộn mượt; không đổi hash để không đụng router. [YAGNI: không thêm state route.]
- **KPI strip:** giữ `.kpi-grid .kpi` (verify_charts.py:89-92 neo), restyle: `.kpi` nền `--panel`, border 1px, radius 16, padding 20; `.kpi-label` sans 13px sentence case (bỏ uppercase mono `charts.css:13-16`); `.kpi-val` 40px 600; `.kpi-d` giữ mũi tên + màu. 7 KPI hiện có (stats.js:340-356) chia lưới `repeat(auto-fit, minmax(180px,1fr))`.
- **2 panel cạnh nhau** (mới, ≤1100px stack): trái `Findings theo ngày` (chart chính + legend), phải `Phân bố severity` (bar chart P0-P3, dùng `.ch-seg.ch-sev-p*` — hoặc bar trắng như Cubic cho đúng cảm giác: **dùng bar trắng `--text` cho P0-P3** như ảnh, giữ `.ch-bar` selector vì verify `rect.ch-bar` phải tồn tại — verify_charts.py:97).
- **Severity bars P0-P3** trong panel phải: label dưới trục `P0` + chữ phụ (`Critical`), giữ token `--sev-p*` cho dots legend; bar màu trắng theo ảnh (Cubic), nhưng tooltip/legend dùng màu severity.
- Các bảng chi tiết (day/repo/model/author, `.pager`, `details.chart-data`) giữ id + vị trí bên dưới, re-token card.
- **Nguồn ảnh:** `analytics-ai-review.png`, `repository-filter.png` (dropdown filter phải — ta KHÔNG thêm filter toàn cục, non-goal v1 §8 giữ nguyên).

### A5. Settings theo Cubic

**Nguồn:** `tmp/cubic-ui/ai-review-settings.png`:
- Tiêu đề trang lớn 26-28px trái + 2 dropdown repo phải.
- Tab gạch chân (`General review | Custom rules | Descriptions | Learnings | Settings`), active trắng underline.
- Chuỗi card lớn: radius 16, nền gần như trang (`#0f0f10`), border 1px, padding 32, gap 24; mỗi card = title 15-16px 600 + mô tả xám 14px 2 dòng + control (radio list 3 dòng có `Default` badge; textarea lớn; row pattern list với chip `File path`/`Head branch` + input + `+ Add`; nút `Save` trắng góc phải dưới).
- Không có save toàn trang; mỗi card tự lưu (ảnh có `Save` từng card; Greptile autosave — v1 đã chọn autosave, giữ).

**Áp dụng cho `#/settings`:**

- **Tab gạch chân thay pill hiện tại** (`.set-nav-link` — settings.css:11-20): giữ class + `role="tab"`, style thành text 14px + underline 2px active, gap 24, border-bottom chung 1px; sticky top 60px (dưới topbar mới).
- **Card lớn:** `.set-card` = radius 16, padding 28 32, margin-bottom 24, border 1px `--border`; `.panel-title` → **title 16px sans 600** (bỏ mono uppercase `app.css:170-173`), thêm `.set-desc` mô tả xám 13px dưới title (text mô tả: tái dùng key `set.hint.*`? Không — cần mô tả nhóm mới; **thêm key** `set.group_desc.model|github|openai|review|skills` en+vi; parity test bắt buộc).
- **Row pattern:** giữ `.set-row` grid 2 cột (settings.css:28-33), thêm mô tả xám dưới label; control cao 36-40.
- **Autosave:** giữ nguyên hành vi v1 (`.set-msg` "Đang lưu…/Đã lưu ✓" — settings.js:428-470, SET_AUTOSAVE_MS=800 settings.js:351). **Lưu ý contract:** `verify_settings.py` neo `.set-save-card` và `.set-discard` (verify_settings.py:49-81) — **hai selector này KHÔNG còn tồn tại trong code hiện tại** (grep `web/` → 0 hit `[measured]`). Quyết định v2: **giữ autosave, cập nhật `tmp/verify_settings.py`** (đã có bản mới hơn `tmp/check/l2c_verify.py` kiểm autosave). Đây là ngoại lệ duy nhất được phép sửa verify script; ghi rõ trong §D.
- **LLM panel:** giữ `#llm-panel` `.panel-solid`, nút Save converse `.llm-save` (trắng primary duy nhất màn settings) + `.llm-clear` + confirm; style card lớn như các card khác.
- **Nguồn ảnh:** `ai-review-settings.png`.

### A6. Scan theo Cubic codebase-scan

**Nguồn:** `tmp/cubic-ui/scan-tables.png` + `scan-item.png`:
- 1 card lớn radius 12 chứa: title `Violations (25)` + count xám; hàng control: search `Search issues, files, or fixes...` rộng, 3 select `All severities | All confidence | All categories`, icon download phải.
- Bảng 4 cột: `Issue` (dòng 1 title trắng 14px, dòng 2 path mono xám 12px incl. `:214-263`), `Category` (text xám), `Status` (icon vòng tròn + `Resolved`/`Open`), `Score` (thanh bar mini + số mono phải, dưới là `△ 8/10 ⊙ 8/10` metric phụ). Header bảng xám 13px; row cao ~76px, hairline.
- Click row mở **drawer overlay từ trái** (scan-item.png): panel rộng ~70%, nền đen liền, top action bar `Resolve` (trắng) `Dismiss` (ghost) trái + `Copy`, prev/next, `×` phải; dưới: path mono + link icon, title 22px, chip meta `Open · 50 · High · code-quality · Low severity · High confidence`, nội dung Executive Summary đánh số, `What's at Risk`.

**Áp dụng cho `#/scan` (giữ `#sc-body .sc-row`, `#sc-sev`, `#sc-rule`, `#sc-rescan` — verify_wiki_scan.py:38-40, scan.js:60-110):**

- 1 card `--panel` radius 12 padding 0: header row (title `Findings` + count + `.sc-sev` chip row + `#sc-rule` select + `#sc-rescan` ghost + search `#sc-q` mới? **Có** — Cubic có search; thêm input `#sc-q` lọc client-side (scan.js render đã filter theo state; thêm 1 field vào `_scanState`), không đổi API).
- Bảng giữ `<table class="tbl">` trong `#sc-body` với `<tr class="sc-row" data-i>` (scan.js:78-83 — **giữ selector**). Restyle 4 cột: severity badge, rule mono, `file:line` mono 2 dòng (title = snippet?), snippet. Thêm cột Score? Không có dữ liệu score từ API `[measured]` (`dashboard_scan.py:138-150` chỉ trả rule/severity/file/line/snippet) → **không bịa cột Score**; giữ 4 cột hiện có, style theo Cubic.
- **Drawer phải** thay panel inline (`scanDetailHtml` scan.js:115-127): `.sc-detail` đổi thành overlay `position: fixed; inset: 0 0 0 auto; width: min(70%, 880px); background: --bg; border-left: 1px; z-index: 50`; action bar: `← →` prev/next finding + `×` close; body: sev badge + rule + `file:line` + `<pre class="sc-snippet">` + danh sách same-file. Click row mở, `Esc` đóng (thêm vào handler Escape hiện có chrome.js:19-23 — phải đặt trước palette/kbd theo tầng thứ tự overlay).
- **Nguồn ảnh:** `scan-tables.png`, `scan-item.png`.

### A7. Logs (Stream)

**Nguồn:** Cubic review page gộp tool-call trong chat thành 1 dòng collapsible (`ai-chat-tour.png` phần chat: khối "Explored PR context, Focus Code · 2 actions" chỉ 1 dòng, expand ra sau).

- **Giữ nguyên logic gộp ×N** v1 (stream.js:51-105, `LOG_GROUP_MAX=20`) — đây là điểm đã đạt. Chỉ restyle theo token v2:
  - `.stream` card radius 12 nền `--sunken` (giữ, `stream.css:4-8`), bar trên sticky.
  - `.log-line` mono 12px; `.log-cnt` pill accent; `.log-dupe` indent; level màu theo `.lvl-*/.lv-*` (giữ `app.css:251-259`, verify smoke không neo nhưng README/contract nhắc).
  - Thêm đường kẻ ngăn theo phút? Không — YAGNI.
- **Nguồn ảnh:** `ai-chat-tour.png` (pattern gộp), `review-in-cubic.png`.

### A8. Command palette ⌘K theo Cubic command bar

**Nguồn:** `inbox-sections.png` (góc phải topbar có search icon); docs Cubic `command-bar.md` (trong `llms.txt`: `Cmd+K` + gõ `#` tìm PR; hiển thị shortcut bên phải item; chia nhóm). Không có ảnh palette mở trong bộ ảnh, dùng mô tả docs + pattern Linear.

**Áp dụng cho palette (giữ `.pal-wrap/.pal/.pal-input/.pal-list/.pal-item/.pal-foot`, palette.js:31-84; verify_smoke.py:37-41):**

- Khung: width `min(640px, calc(100vw - 32px))`, `margin-top: 12vh`, nền `--panel`, radius 12, border 1px, **không shadow**; input 48px với icon search trái; list chia nhóm có header nhóm 11px xám (`Đi tới`, `Hành động`, `PR gần đây`); mỗi item 44px: label trái + hint phải dạng `.kbd` chip (giữ `.pal-hint`).
- **Quick-pick 1–9:** thêm keydown trong `onPalKey`: khi palette mở, phím `1..9` chọn thẳng item thứ 1..9 trong danh sách đã lọc (chỉ khi input rỗng? **Quyết định:** khi input rỗng vì gõ số trong ô tìm kiếm phải giữ nguyên chức năng text; hiển thị số ở mép trái item khi input rỗng). Đây là **thêm phím mới trong palette**, không đổi nghĩa phím global (contract §4).
- Context items: giữ hành vi v1 (palette.js:7-19).
- **Nguồn ảnh:** `inbox-sections.png` (vị trí search trên topbar), docs `command-bar` trong `tmp/cubic-ui/llms.txt:10`.

---

## B. Design tokens v2 (Hallmark Floor bắt buộc)

Thay toàn bộ `:root` trong `web/app.css:5-54` và copy đồng bộ vào `web/login.html:11-20` (một nguồn hex, hai chỗ dán — vì login không load được app.css qua đường dẫn ổn định, ghi chú tại `login.html:9-10`).

```css
:root {
  /* surfaces — Cubic: trang đen, panel sáng hơn 1 bậc, control sáng hơn nữa */
  --bg:       #09090B;                 /* page (Cubic CSS bundle #09090b) [measured] */
  --panel:    #17181A;                 /* section/card container (Cubic #17181A) */
  --sunken:   #0E0E10;                 /* inset: input, code, stream, diff body */
  --hover:    #1E1F23;                 /* hover surface */
  --control:  #27272A;                 /* select/switch track/pill nền (Cubic #27272a x26 lần) [measured] */

  /* borders — 1px, KHÔNG shadow */
  --border:        #1F1F21;
  --border-strong: #2E2E33;

  /* text — WCAG >= 4.5:1 trên --bg */
  --text:   #FAFAFA;                   /* tiêu đề, dữ liệu chính */
  --text-1: #D4D4D8;                   /* body */
  --text-2: #A1A1AA;                   /* meta mang thông tin (4.6:1) [inferred từ audit v1] */
  --text-3: #8A8A93;                   /* CHỈ trang trí/placeholder; #606167 của Cubic REJECT (3.2:1) */

  /* brand accent — mint, dùng RẤT tiết chế */
  --accent:     #28E99F;
  --accent-ink: #052E1C;
  --focus:      #28E99F;

  /* semantic */
  --ok:   #05DF72;  --ok-bg:   #1A3723;   /* additions, approve, done */
  --warn: #F5B942;
  --err:  #FF6568;  --err-bg:  #23191C;   /* deletions, failed, P0 */

  /* diff */
  --add-bg: #1A3723;  --add-ink: #05DF72;
  --del-bg: #23191C;  --del-ink: #FF6568;

  /* severity — MỘT nguồn, mọi màn */
  --sev-p0: #FF6568;  --sev-p0-bg: #2B1619;
  --sev-p1: #FF9A61;  --sev-p1-bg: #2A1C14;
  --sev-p2: #F5B942;  --sev-p2-bg: #2A2317;
  --sev-p3: #A1A1AA;  --sev-p3-bg: #202024;

  /* radius — 8 control, 10 diff-file, 12 section/topbar-pill, 16 card lớn */
  --radius-sm: 4px;
  --radius:    8px;
  --radius-md: 10px;
  --radius-lg: 12px;
  --radius-xl: 16px;

  /* spacing scale duy nhất */
  --sp-1: 4px; --sp-2: 8px; --sp-3: 12px; --sp-4: 16px;
  --sp-5: 24px; --sp-6: 32px;

  /* typography — GIỮ system stack, không web font (non-goal dependency) */
  --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  --mono: ui-monospace, "SF Mono", "Cascadia Code", Menlo, Consolas, monospace;

  /* motion — chỉ transform/opacity */
  --dur: 130ms;
  --ease: cubic-bezier(.2, .7, .3, 1);
}
```

| Quy tắc | Giá trị | Lý do / nguồn |
|---|---|---|
| Màu/font | 100% qua `var(--*)` khai báo tại `:root` | Hallmark Floor #1 |
| Nền | `--bg` → `--panel` → `--control` sáng dần; không `#000` | ảnh Cubic + `tmp/cubic-ui/app.css` |
| Muted text | `--text-2 #A1A1AA` cho mọi meta; cấm `#606167` | đo audit v1: 3.2:1 fail; #A1A1AA đạt 4.6:1 |
| Primary button | nền `--text`, chữ `--bg`; **1 nút/màn hình** | Cubic "Review"/"Merge" trắng; v1 giữ |
| Accent mint | chỉ: focus ring, nav active bar 2px, link, series chart chính, switch ON | tránh loãng semantics success |
| Severity | `.sev.sev-pN` giữ làm nguồn duy nhất (app.css:263-271) | verify + mọi view dùng chung |
| Shadow | **không dùng** — phân tầng bằng border + nền | Hallmark Floor, ảnh Cubic |
| Transition | chỉ `transform`/`opacity`/`color`/`background`/`border-color`; **cấm `transition: all`**, cấm animate `width/height/top/left` | Floor #2. Baseline: 0 hit `transition:all` `[measured]` |
| `overflow-x` | `clip` trên cả `html` và `body` | Floor #4 (app.css:56-61 đã đúng) |
| Grid tracks | `minmax(0, 1fr)` cho mọi track có ảnh/nội dung dài | Floor #5 |
| Focus | `:focus-visible` outline 2px `--focus`, hiện tức thì trên mọi control | Floor #6 (app.css:64 hiện 1px — nâng 2px) |
| Reduced motion | block `@media (prefers-reduced-motion: reduce)` tắt animation/transition | Floor #7 (app.css:474-476 giữ, bổ sung cho geometry mới) |
| Breakpoint | **duy nhất 1100px** | chốt v1 §11.2, giữ |
| Container | `max-width: 1200px; margin-inline: auto` | Floor #14, app.css:151 |
| Label | sans, sentence case, size nhỏ hơn body 1 bậc; **không uppercase/tracked-caps** trên table head/label — ngoại lệ được giữ có lý do: `.panel-title` mono uppercase cũ **bị thay** bằng sans 13px 600; mono chỉ dùng cho dữ liệu (path, số, key) | Floor #9; Cubic dùng label sentence case |
| Emoji icon | cấm; giữ SVG inline + morphicons (`boot.js:21-68`) | Floor #11, non-goal icon-lib |
| Card-trong-card | cấm: settings card lớn KHÔNG lồng card con; row bên trong dùng hairline | Floor #11 |
| Touch target | ≥44×44px dưới 1100px (giữ app.css:469-471) | CLAUDE.md UI rule |
| Contrast | text ≥4.5:1, `--text-3` không dùng cho chữ <18px mang thông tin | WCAG + audit v1 #6 |
| Page invariance | 1 container width, 1 column gap (24px), 1 primary style | Hallmark app-scope invariants |

---

## C. Luồng UX mới (state chart người dùng đi qua)

Toàn bộ sau login (cookie `ai_review_session`, TTL 7 ngày — `dashboard_auth.py:34-35`). Route giữ nguyên 100%.

```
login.html
  │  POST /auth/login → cookie → redirect /dashboard/
  ▼
TOPBAR (hiện ở mọi view)
  │  nav ngang: Now · Reviews · Stats · Eval · Benchmark · Wiki · Scan · Stream · Settings
  │  phải: Search(⌘K) · conn · clock · EN/VI · ? · ↻
  ▼
Now  #/overview  ──────────────────────────────────────────┐
  trạng thái hero + 4 KPI + verdict mới nhất + queue       │
  │ click KPI "Lỗi" ──────────────► Stream #/logs          │
  │ click verdict ────────────────► PR detail               │
  ▼                                                         │
Reviews #/reviews (Inbox sections)                          │
  [Cần xử lý n] [Đang review n] [Xong n] [Đã merge/đóng n]  │
  │ click row / Enter (j/k)                                 │
  ▼                                                         │
PR detail #/reviews/:repo/:pr                               │
  header (verdict + score + CTA GitHub trắng)               │
  ├─ rail Findings (380px) ── expand Details/Reasoning/     │
  │                            Suggestion, Copy fix prompt  │
  ├─ diff card từng file (expand/collapse all)              │
  ├─ artifact panel (verdict/score/staleness/run selector)  │
  └─ history <details> (runs + timeline)                    │
  │ ← Back / breadcrumb / Esc? (Esc chỉ đóng overlay)       │
  ▼                                                         │
quay lại Inbox (g r, ⌘K, hoặc 2)                            │
                                                            │
Nhánh phân tích: Stats ──► tab Tổng quan / Findings         │
                 Eval    ──► Run evals (1 primary) ──► poll│
                 Benchmark ─► A/B compare                   │
Nhánh tri thức:  Wiki    ──► card ──► doc 3 vùng (toc/page)◄┘
                 Scan    ──► card lớn ──► drawer phải
Nhánh vận hành:  Stream  ──► live SSE, / focus filter
                 Settings ─► tab gạch chân ─► card autosave
                              └ LLM card: Save + confirm
Overlay bất kỳ lúc nào: ⌘K command bar · ? keyboard help · toast
```

### C1. Bảng màn hình — vùng, nội dung, states, primary action

| Màn | Route | Vùng chính (theo thứ tự dọc) | Empty | Loading | Error | Primary DUY NHẤT |
|---|---|---|---|---|---|---|
| Login | `/login`, `/dashboard/login.html` | card 340px giữa màn: brand mark + `Sign in` + 2 field + nút | — | nút disabled + "Đang đăng nhập…" | `.err` inline, focus password; network error | **Sign in** (trắng full-width 44px) |
| Now | `#/overview` | (1) status hero 24px + dot; (2) KPI strip 4 ô `.stat`; (3) panel Verdict mới nhất (`#ov-verdicts` — `.vchip` + `tbody tr` giữ); (4) Queue; (5) Breakers; (6) Chain `#ov-chain`; (7) Events `#ov-events` | hiếm khi empty; panel rỗng dùng `.empty` 1 dòng | `.skel` khớp shape từng panel | panel `.stale` mờ + tooltip giờ cũ; `errBox` retry | không có (màn đọc); link "Mở Stream" trong KPI lỗi |
| Reviews | `#/reviews` | toolbar (search/outcome/repo/counts) → 4 section card (`#rv-inbox`) → `<details>` raw feed (`#rv-table`, `#rv-raw-note`) | `.empty` + CTA "Mở Stream" (`empty.inbox`); filtered-empty CTA xoá lọc | `.skel` 4 row | partial: `/activity` fail vẫn render từ runs (giữ reviews.js:359+); cả hai fail → `.err-box` retry | không có; row action retrigger là ghost |
| PR detail | `#/reviews/:repo/:pr` | topbar phụ (breadcrumb + CTA) → header card → 2 cột: findings rail + diff card → artifact → history `<details>` | findings clean (`✓` xanh, `review-detail.js:303`); files none | `.skel` 2 cột (`skel.sk-cols`) | meta err fallback (author từ runs); `/pr` fail → findings từ runs | **Open on GitHub** (trắng) |
| Stats | `#/stats` | tab gạch chân → KPI grid → 2 panel cạnh nhau → bảng day/repo/model/author (pager) → acceptance/quality → memory | `stats.empty` | `.skel` | `err.stats` + retry | không có |
| Eval | `#/eval` | toolbar (Run evals + job status) → recall/judge bars → `#ev-compare` → ledger `#ev-runs` → cases `#ev-cases` → specs → `#ev-analytics` (token) | `empty.no_runs` / `empty.eval_runs` | btn disabled + `ev.job` | `err.eval` + retry; 409/429 toast `ev.busy` | **Run evals** (trắng) |
| Benchmark | `#/benchmark` | `#bm-stats` strip → `#bm-trends` → `#bm-ab` (2 select) → `#bm-compare` bảng → `#bm-research` | `empty.benchmark` (research vẫn render) | `.skel` | `err.benchmark`; /eval fail nhưng /benchmarks OK → stats err + research giữ (benchmark.js:42-45) | không có |
| Wiki | `#/wiki` | search `#wk-q` + grid `.wk-card` (2-3 cột) | danh sách rỗng | `.skel` | `err.generic` | không có |
| Wiki doc | `#/wiki/:repo` | header (repo + badges `.st` + Sync) → 3 vùng: `.wk-toc` 230px / `.wk-page` / `.wk-onpage` 200px | `wk.unavailable` (remote repo) | `.skel` | `errBox` | **Generate/Sync** trong header (`#wk-sync` xanh? → giữ `.btn` ghost vì không phải hành động thường xuyên; **quyết định**: ghost) |
| Scan | `#/scan` | 1 card lớn: title+count → toolbar (search `#sc-q` mới, `#sc-sev` chips, `#sc-rule`, `#sc-rescan`) → bảng 4 cột `#sc-body` (pager) → **drawer phải** khi chọn row | `sc.empty` | `.skel` 5 | toast `set.save_fail` hiện có (scan.js:102) → đổi sang `err.scan` key mới | **Rescan** (ghost) — không có primary thường trực |
| Stream | `#/logs` | bar (filter `#log-filter`, follow `#log-autoscroll`, pause `#log-pause`, counts `#log-counts`) → `#log-body` inset | "Đang kết nối…" | connecting | conn err pill (SSE fail-open poll giữ main.js) | không có |
| Settings | `#/settings` | tab gạch chân `#set-nav` → `#set-body`: card lớn mỗi nhóm (autosave) + `#llm-panel` cuối | `empty.settings` | `.skel` 6 | `.set-msg` đỏ + toast; row giữ dirty | **Save** (chỉ trong LLM card) |
| Overlays | — | ⌘K command bar; `?` help; `#toasts` | — | — | toast `.err` | — |

### C2. Điểm quyết định chính (decision points)

1. **Inbox → detail:** click row (trừ link/button) hoặc `j/k`+`Enter`; row focus giữ qua re-render 20s (reviews.js:333-338).
2. **Detail → run khác:** `#art-run-sel` đổi artifact; expand file; expand finding (state `_openFindings` 20s — review-detail.js:5 giữ).
3. **Scan → drawer:** click row; `←/→` trong drawer chuyển finding; `Esc` đóng drawer (ưu tiên trước palette/kbd).
4. **Settings dirty:** autosave debounce 800ms; rời tab khi đang pending → flush khi `hashchange` (settings.js hiện chưa có flush — **bổ sung**: `window.addEventListener("hashchange", flushDirtyCards)` một lần, gọi `saveSettingsCard` cho card có timer; giữ hành vi cũ).
5. **Eval run:** disable nút + poll 5s; 409/429 toast (giữ eval.js:40-58).

---

## D. Contract BẮT BUỘC GIỮ NGUYÊN (không được vi phạm khi code)

### D1. 9 hash route + detail routes — KHÔNG đổi tên

`#/overview`, `#/reviews`, `#/reviews/:repo/:pr`, `#/stats`, `#/eval`, `#/benchmark`, `#/wiki`, `#/wiki/:repo`, `#/scan`, `#/logs`, `#/settings` (`router.js:5-37`; `tmp/contract-v2.md` §3). Default khi hash rỗng/không hợp lệ = `overview`.

### D2. Toàn bộ selector neo bởi `tmp/verify_*.py` — giữ sự tồn tại + ngữ nghĩa

Trích trực tiếp từ 8 script verify (`tmp/verify_artifact.py`, `verify_charts.py`, `verify_eval.py`, `verify_pager.py`, `verify_settings.py`, `verify_smoke.py`, `verify_wiki_scan.py`, `verify_wiki2.py`) bằng grep selector `[measured]`:

| Nhóm | Selector phải còn (giữ cấu trúc bao quanh tự do) | Script |
|---|---|---|
| Inbox | `#rv-inbox`, `#rv-inbox tbody tr`, `#rv-inbox .vchip`, `#rv-filter`, `#rv-outcome`, `#rv-repo`, `#rv-counts`, `#rv-inbox-note`, `#rv-table`, `#rv-raw-note` | verify_artifact.py:154-157; verify_smoke |
| Overview | `#ov-verdicts`, `#ov-verdicts .vchip`, `#ov-verdicts tbody tr`, `#ov-queue`, `#ov-breakers`, `#ov-chain`, `#ov-events`, `#ov-stats`, `#ov-state`, `#ov-state-text`, `#ov-sub` | verify_artifact.py:161-164; overview.js |
| Stats | `.kpi-grid .kpi`, `.kpi-label`, `.kpi-d`, `#st-body`, `#st-body svg`, `#st-body .panel-title`, `#st-body .chart svg path.ch-main`, `#st-body svg.ch-donut circle`, `#st-body svg rect.ch-bar`, `#st-body details.chart-data`, `#st-tbl-{day,repo,model,author}` + `.pager [data-pg]`, `#stf-body`, `#stf-body .pager`, `#stf-body .pager .t-meta`, `#stf-body tbody tr`, `#stf-verdicts .vchip` | verify_charts.py:89-103; verify_pager.py:69-88 |
| Eval/Benchmark | `#ev-run`, `#ev-job-status`, `#ev-recall`, `#ev-judge`, `#ev-compare`, `#ev-compare select`, `#ev-runs`, `#ev-runs .pager`, `#ev-runs tbody tr`, `#ev-runs th`, `#ev-cases`, `#ev-cases .pager`, `#ev-cases tbody tr`, `#ev-analytics`, `#ev-analytics .panel-title`, `#ev-analytics svg`, `#bm-stats .stat`, `#bm-trends svg`, `#bm-ab`, `#bm-ab select`, `#bm-compare th` | verify_eval.py:51-65; verify_pager.py:91-103; verify_charts.py:118-119 |
| PR detail / artifact | `#rvd-head`, `#rvd-artifact`, `#rvd-artifact .panel`, `#rvd-artifact .panel-title`, `.art-verdict`, `.art-score`, `.art-sum`, `.art-badge`, `.art-clean`, `.art-outdated-note`, `.art-moved`, `.art-file`, `.art-file-head`, `.art-file.open`, `.art-file.open .art-finds li`, `.art-ev .diff-line`, `.art-ev .diff-add`, `.art-ev .diff-del`, `.art-unver-it`, `.art-unanchored`, `#art-run-sel`, `#art-json`, `.fndx summary`, `#rvd-findings`, `#rvd-fnd-note`, `#rvd-triage`, `#rvd-files`, `#rvd-files-expand`, `#rvd-files-collapse`, `#rvd-runs`, `#rvd-events` | verify_artifact.py:92-128; review-detail.js:132-170 |
| Diff | `.diff-file`, `.diff-file-head`, `.diff-body`, `.row-focus` | diff.js; app.css |
| Scan | `#sc-body .sc-row`, `#sc-sev`, `#sc-rule`, `#sc-rescan` | verify_wiki_scan.py:38-40 |
| Settings | `#set-nav`, `#set-nav .set-nav-link`, `#set-body`, `#set-*` card ids, `#llm-panel`, `.set-row`, `.set-key`, `.set-name`, `.set-input`, `.set-msg`, `.set-count`, `.set-ovr`, `.set-ovr-note`, `.set-sw`, `.set-track`, `.set-ctl`, `.set-sub`, `.set-card:not([hidden])` | verify_settings.py:33-89; verify_smoke.py:30-32 |
| Wiki | `.wk-card`, `.wk-card-name`, `.wk-card-when`, `.wk-card-actions .btn`, `.wk-gen`, `#wk-q`, `.wk-toc a`, `.wk-page`, `.wk-page table`, `.wk-page code`, `.wk-page pre`, `.wk-doc-sub`, `#wk-back`, `#wk-doc`, `#wk-doc .panel`, `#wk-doc .e-hint`, `#wk-detail .panel`, `#wk-detail .st` | verify_wiki2.py:65-103; verify_wiki_scan.py:17-34 |
| Stream | `#log-filter`, `#log-autoscroll`, `#log-pause`, `#log-body`, `#log-counts`, `.lvl-*`, `.lv-*`, `.log-line`, `.log-grp`, `.log-cnt` | stream.js; contract §2 |
| Chrome | `#view`, `#lang`, `#conn`, `#clock`, `#refresh`, `#kbd-btn`, `#palette-btn`, `.nav a[data-route]`, `.pal-wrap/.pal/.pal-input/.pal-item.sel`, `.kbd-*`, `.skel`, `.stale`, `.vchip`, `.st-*`, `.lv-*`, `.toast(.err)`, `.crumbs`, `.empty .e-action .e-hint`, `.err-box`, `.pager`, `.kpi-grid` | verify_smoke.py:20-57; contract §2 |

**Hai selector trong `tmp/verify_settings.py` không còn tồn tại trong code** (`.set-save-card`, `.set-discard` — grep 0 hit `[measured]`): vì v1 đã chuyển sang autosave, bản verify mới nhất là `tmp/check/l2c_verify.py`. **Quyết định:** v2 giữ autosave, cập nhật `tmp/verify_settings.py` theo `tmp/check/l2c_verify.py` (bỏ 2 selector chết, giữ phần còn lại). Đây là ngoại lệ duy nhất được phép sửa verify script; mọi selector khác phải giữ.

### D3. Keyboard map — giữ nguyên nghĩa

| Phím | Hành vi | Nguồn |
|---|---|---|
| ⌘K/Ctrl+K | toggle command palette | chrome.js:12-16 |
| Esc | đóng overlay trên cùng: **drawer scan (mới) → palette → kbd help** | chrome.js:19-23 + bổ sung |
| `?` | toggle help overlay | chrome.js:34, keys.js:48-50 |
| `/` | focus `#rv-filter` hoặc `#log-filter` | chrome.js:35-39 |
| `1`–`9` | goto overview/reviews/stats/eval/benchmark/wiki/scan/logs/settings | keys.js:5-6 |
| `G`+letter (900ms) | goto o/r/s/e/b/w/c/l/t | keys.js:7-8, chrome.js:55-60 |
| j/k/Enter | di chuyển + mở row inbox | chrome.js:40-53 |
| R | reload view | chrome.js:61 |

Được **thêm** (không đổi nghĩa cũ): `1–9` trong palette (chọn item khi input rỗng), `←/→` trong scan drawer. Mọi phím mới phải xuất hiện trong overlay `?` (`kbdRows()` keys.js:28-39).

### D4. i18n — parity tuyệt đối

- Dict `en` và `vi` trong `web/feature/core/i18n.js:6-386` (en) và `:386-766` (vi); hiện **572 key mỗi bên, parity True** `[measured]` (đếm bằng regex của test).
- Mọi key mới thêm **cả en + vi** trong 1 lần; không xoá key cũ; `t("...")` literal mới phải resolve trong en (`tests/web_i18n_parity_test.py:41-53`).
- Key mới dự kiến: `set.group_desc.*` (5), `sc.search_ph`, `sc.drawer_close`, `sc.prev/next`, `rv.sec.*_hint` (nếu dùng), `det.jump_diff`, `top.search`, `pal.group.goto/actions/prs`. Mỗi key đúng 1 dòng en + 1 dòng vi.

### D5. API / auth / prefix / SSE — không đổi

- **23 route** `/api/dashboard/*` `[measured]` grep `@_dash.router` (get 19 + post 4) + `/api/v1/logs/stream` + `/retrigger`: giữ nguyên path, query, shape.
- Auth: cookie `ai_review_session`, TTL 7 ngày, 401 API → redirect `ROOT + "dashboard/login.html"` (util.js:35-37), page 302 relative (dashboard_auth.py:310-313); login 2 endpoint `/api/dashboard/auth/login` + `/auth/login` (dashboard_auth.py:252-255).
- Prefix-aware: `ROOT` từ `currentScript.src` (`boot.js:10-16`) — mọi fetch/SSE/link qua `API`/`ROOT`, không hardcode `/api/...`.
- SSE 2 luồng: `/api/dashboard/events` (queue poke, events.js:14-21) + `/api/v1/logs/stream` (stream.js:25); fail-open polling giữ (main.js:5).
- Port 3000 (`github_app.py:609`), mount `/dashboard` (`github_app.py:592-593`), nginx chỉ proxy `/api/v1/` + `/retrigger` (`deploy/nginx.default.conf:8-26`) — không đụng.

### D6. Vanilla + test không sửa

- Không build step, không dependency mới, không web font, không icon lib (`web/vendor/morphicons` giữ nguyên).
- `tests/dashboard_test.py`, `tests/dashboard_auth_test.py`, `tests/dashboard_llm_test.py`, `tests/web_i18n_parity_test.py` phải pass nguyên trạng. Số file JS dưới `web/feature/**` phải ≥10 (`web_i18n_parity_test.py:36-38`) — v2 chỉ thêm file nếu cần, không giảm.

---

## E. Kế hoạch implement theo lớp

> Nguyên tắc: mỗi lớp tự chứa, chạy được, không để lại UI nửa vời. Thứ tự bắt buộc vì L2 dựa trên token/shell của L1.

### L1 — Shell + tokens (nền)

1. `web/index.html`: thay `<aside class="rail">…</aside>` (index.html:20-78) bằng `<header class="topbar">` chứa brand + `<nav class="nav">` 9 item + `.topbar-actions` (giữ `#lang #conn #clock #kbd-btn #palette-btn #refresh`); bỏ `.shell` (đổi `<div class="shell">` + `<main id="view">` thành `<header>` + `<main id="view" class="page">`); giữ `#toasts` (index.html:83).
2. `web/app.css`:
   - Viết lại `:root` theo §B (đổi tên `--bg-raise→--panel`, `--bg-sunken→--sunken`, `--bg-hover→--hover`, `--bg-ctrl→--control`, `--line→--border`, `--line-strong→--border-strong`; **hoặc** giữ tên cũ làm alias 1 dòng nếu muốn diff nhỏ — Ponytail: **đổi tên thẳng + sed toàn bộ** vì alias tồn tại vĩnh viễn là nợ; chỉ 9 file CSS).
   - Xoá block rail (app.css:72-147), viết `.topbar` mới; `.page` bỏ flex, giữ `max-width:1200px`.
   - Restyle `.panel` → card? **Quyết định:** giữ `.panel` (dùng ~40 chỗ) nhưng đổi style thành **không card** (hairline) — chỉ **section container** (`.rv-sec`, `.rvd-cols` cards, settings cards, scan card) là card. Điều này tránh đổi markup 40 chỗ và tránh "cardocalypse" (Floor: không card-trong-card).
   - `.btn-primary`: giữ trắng; `.btn`: giữ; thêm `.btn-danger`? chỉ dùng chỗ LLM clear — giữ `.btn-ghost` + màu err qua class `.is-danger` (không token mới).
   - Breakpoint 1100px: topbar nav scroll ngang, `.page` padding 20, touch 44.
3. `web/login.html`: đồng bộ token (login.html:11-20) theo tên mới; giữ nguyên form/hành vi (login.html:81-121); thêm `:focus-visible` 2px.
4. `web/feature/core/*.js`: không đổi logic; `router.js:25` selector `.nav a` vẫn khớp (nav vẫn là `.nav a`); `chrome.js` không đổi.
5. **Xoá CSS chết:** media query `.rail` (app.css:447-455), `.rail-*`, `.nav-ico` sizing nếu nav text-only (giữ SVG? **Quyết định: nav topbar text-only**, bỏ icon để đúng Cubic; `.nav-ico` chết → xoá khỏi index.html + CSS; tooltip/title vẫn giữ qua `data-i18n-title`).

**Kiểm chứng L1:** `verify_smoke.py` pass (nav, palette, lang, help), không overflow ngang ở 1440/1100/390, login đăng nhập được.

### L2 — Từng view (mỗi view một diff tự chứa, đúng thứ tự)

| Bước | View | Việc chính | Selector bắt buộc còn |
|---|---|---|---|
| L2.1 | Overview | KPI strip `.stat` theo Cubic (label sans 13, số 26 mono), thứ tự verdicts→queue→breakers→chain→events (đã đúng v1) | `#ov-*`, `#ov-verdicts .vchip`, `.vchip` |
| L2.2 | Reviews inbox | `renderInbox` (reviews.js:293-339): section card mới, **render cả 4 section kể cả rỗng**, row 56px avatar 28, findings dạng `P1 2 · P2 3` (bậc 0 ẩn), state cluster giữ `inboxStateHtml`, retrigger icon 32px ở mobile | `#rv-inbox tbody tr`, `#rv-inbox .vchip`, `#rv-*`, `.rv-sec*`, `_rvSecState`, `.row-focus` |
| L2.3 | PR detail | header card + topbar phụ + CTA phải (review-detail.js:125-229), diff file card (`diff.js:99-110`), stub marker finding ở gutter (chỉ khi data có), nút Jump-to-diff ≤1100px | `#rvd-head`, `#rvd-findings`, `#rvd-files`, `.diff-*`, `.art-*` (artifact.js giữ nguyên) |
| L2.4 | Stats | tab gạch chân (anchor `#stf-body`), KPI 40px, 2 panel cạnh nhau, bảng giữ | `.kpi-*`, `#st-*`, `#stf-*`, `.pager`, `details.chart-data`, `rect.ch-bar` |
| L2.5 | Eval | toolbar Run evals, bars, ledger/cases/specs/analytics restyle card | `#ev-*` toàn bộ |
| L2.6 | Benchmark | strip/trends/AB/compare/research restyle | `#bm-*` toàn bộ |
| L2.7 | Scan | card lớn + search `#sc-q` (state client) + drawer phải thay `scanDetailHtml` (scan.js:115-128), `Esc` đóng drawer thêm vào chrome.js:19-23 | `#sc-body .sc-row`, `#sc-sev`, `#sc-rule`, `#sc-rescan` |
| L2.8 | Wiki | card grid mới (radius 12, hover border), doc 3 vùng giữ, `#wk-detail`? (không tồn tại trong code — verify_wiki_scan neo nhưng chỉ dùng `#wk-doc`; **không thêm** `#wk-detail`; ghi chú sửa verify script nếu cần) | `.wk-card*`, `.wk-toc a`, `.wk-page*`, `#wk-doc`, `#wk-back`, `#wk-q`, `.st` |
| L2.9 | Stream | restyle bar/body/log pills | `#log-*`, `.log-*`, `.lv-*` |
| L2.10 | Settings | tab gạch chân + card lớn + mô tả nhóm (key mới), autosave giữ, LLM giữ | `#set-nav .set-nav-link`, `.set-card`, `.set-row`, `.set-sw`, `.set-ctl`, `#llm-panel`, `.llm-save`, `.llm-clear` |
| L2.11 | Palette | command bar 640, nhóm, quick-pick 1–9 khi input rỗng | `.pal-*` toàn bộ |

**Kiểm chứng mỗi bước:** chạy verify script tương ứng + chụp ảnh 1440/1100/390 + đối chiếu ảnh Cubic tương ứng.

### L3 — Dọn dẹp + nghiệm thu

1. Xoá CSS chết: `.rail*`, `.shell` (nếu không còn), `.nav-ico` (nếu bỏ icon), style cũ không còn selector dùng (grep từng class trước khi xoá).
2. Chạy toàn bộ: `python -m pytest tests/dashboard_test.py tests/dashboard_auth_test.py tests/dashboard_llm_test.py tests/web_i18n_parity_test.py -q`; 8 script `tmp/verify_*.py` với `tmp/dash_server.py` (:3100); kiểm tra không overflow ngang tại 1440/1280/1101/1100/900/390 trên 9 route + 2 detail route.
3. Soát Floor: 0 `transition:all`, 0 màu literal ngoài `:root` (grep hex trong `web/feature/*/*.css`), `overflow-x: clip` cả html+body, focus-visible 2px mọi control, reduced-motion block, 1 primary/view.
4. Cập nhật README mục Ops Dashboard (README.md:68-88) mô tả shell mới — chỉ sửa mô tả UI, không đổi endpoint table.

---

## F. Non-goals v2

1. **Không đổi API backend** — 23 route `/api/dashboard/*` + `/retrigger` + SSE shape giữ nguyên.
2. **Không đổi test** — 4 file test Python phải pass; ngoại lệ duy nhất: cập nhật `tmp/verify_settings.py` (bỏ selector chết `.set-save-card/.set-discard`) và rà `#wk-detail` (script cũ neo selector không tồn tại), ghi rõ trong PR.
3. **Không đổi nghĩa phím cũ** — chỉ thêm phím trong palette và drawer.
4. **Không thêm dependency/font/icon-lib/build step**; system stack + SVG inline.
5. **Không light theme** — dark-only.
6. **Không chat AI panel** — không có API chat (`[measured]` không route nào).
7. **Không đổi route/hash**, không thêm query state mới ngoài filter hiện có.
8. **Không thêm filter toàn cục Stats** (repo/time) — backend chưa hỗ trợ; dropdown Cubic không dựng.
9. **Không làm checkbox "Viewed" trong diff, không snooze/draft, không merge/approve từ dashboard** — không có API tương ứng, dựng sẽ là tính năng giả.
10. **Không virtualize bảng** — giữ cap hiện có (inbox 100, diff 400 dòng, files 50 — diff.js:71,123).

---

## G. Rủi ro & câu hỏi mở

| Rủi ro | Mức | Giảm thiểu |
|---|---|---|
| Đổi tên token (`--bg-raise` → `--panel`…) làm sót chỗ dùng | Trung bình | sed toàn bộ 9 CSS + grep `var(--bg-raise|--line|--line-strong|--bg-hover|--bg-ctrl|--bg-sunken)` = 0; giữ `--radius-md/--bg-2` alias hiện có thêm 1 sprint rồi xoá |
| `verify_settings.py` fail vì selector chết | Cao | Cập nhật script theo `tmp/check/l2c_verify.py` — đã ghi ở D2 |
| Inbox render 4 section rỗng làm trang dài khi ít PR | Thấp | Section rỗng header 48px × 4 = 192px; chấp nhận, giống Cubic |
| Drawer scan đè topbar trên mobile | Trung bình | Drawer `inset: 0` full-screen dưới 1100px; ≥1100px `width: 70%` phải, topbar vẫn thao tác được? **Quyết định:** drawer phủ từ top 0, có nút ×; keyboard Esc |
| Nav text-only mất icon → khó nhận diện (audit #7 từng lo) | Thấp | Nav luôn có label text trên ≥1100px; dưới 1100px scroll ngang vẫn có label (không icon-only nên không cần tooltip) — giải quyết luôn vấn đề audit #7 |
| Marker finding trên diff cần logic mới | Trung bình | Chỉ thêm khi map `finding.file` khớp `f.filename` từ `#rvd-findings` data; nếu không truyền được thì **không hiển thị** (không fake); có thể làm ở L2.3b |
| Màu `--add-bg #1A3723` tương phản chữ xanh thấp | Thấp | Chữ diff dùng `--add-ink #05DF72` trên nền đó = ~6:1 `[guess cần đo bằng computed style khi implement]`; nếu <4.5:1 nâng `--add-ink` lên `#7CE8A8` |

**Câu hỏi mở — ĐÃ CHỐT bởi user ngày 2026-12-11:**
1. Diff body nền `--sunken #0E0E10` (kiểu console), khung file card `--panel #17181A`.
2. Topbar **chỉ logo mark, KHÔNG wordmark chữ** (kể cả >=1100px).

---

*Ghi chú evidence: selector/ID liệt kê ở §D đọc bằng grep trực tiếp 8 script `tmp/verify_*.py` ngày 2026-12-11 `[measured]`; i18n 572 key/bên parity True đo bằng regex của `tests/web_i18n_parity_test.py` `[measured]`; 23 route đo bằng grep `@_dash.router` `[measured]`; token hex Cubic lấy từ `tmp/cubic-ui/app.css` (`#09090b` ×15, `#27272a` ×26, `#fafafa` ×10, `#a1a1aa`, `#05df72`, `#ff6568`) `[measured]`; mô tả layout lấy từ 8 ảnh đã xem trực tiếp `[measured from image]`. Không có URL ảnh nào ngoài `tmp/cubic-ui/`.*

