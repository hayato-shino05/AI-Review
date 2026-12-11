# Dashboard redesign v3 — Cubic-faithful layout (thay thế hoàn toàn v2)

## Mục tiêu
Làm dashboard của AI Review trông và hoạt động **giống cubic.dev** thật (ảnh mẫu trong `tmp/cubic-ui/*.png`), KHÔNG dùng lại layout hairline của v2. Refactor được phép, nhưng **hard contract giữ nguyên 100%** (xem `tmp/contract-v2.md`).

## Nguồn ảnh thật Cubic (đọc trước khi code)
- `tmp/cubic-ui/inbox-sections.png` — topbar + inbox sections dạng card
- `tmp/cubic-ui/review-in-cubic.png` — PR detail 3 cột (sidebar trái Chat/Comments, giữa diff, phải Reviewers/Checks/GROUPED tree)
- `tmp/cubic-ui/analytics-ai-review.png` — tabs + 3 summary cards + charts trong card (stacked bars, severity bars TRẮNG với nhãn P0 Critical...)
- `tmp/cubic-ui/scan-tables.png`, `scan-item.png`, `ai-review-settings.png`, `ai-chat-tour.png`, `grouped-changes.png`, `signin.html`
- Token thật từ `tmp/cubic-ui/app.css`: bg #09090B, panel #17181A, border #1F1F21, text #FAFAFA, muted #A1A1AA, accent xanh lá, add #05DF72/#1A3723, del #FF6568/#23191C, radius card 16px

## Điểm khác biệt chính so với v2 (phải sửa)
1. **Tất cả content blocks là CARDS**: `.panel` chuyển thành card: `background: var(--panel); border: 1px solid var(--border); border-radius: var(--radius-xl); padding`. Bỏ style hairline (border-top, transparent bg). Áp dụng cho: inbox sections, PR rows container, KPI cards, chart cards, settings cards, scan tables, wiki cards, overview panels.
2. **Topbar giống Cubic**: logo mark (ô vuông bo nhỏ) trái; nav text-only 13-14px muted, active sáng hơn (không pill nền); cụm phải là các icon-button gọn + avatar circle. **Nhưng giữ nguyên các id contract**: `#conn #clock #lang #refresh #kbd-btn #palette-btn` — restyle thành icon/small control, không được xoá. `#view #toasts` giữ nguyên.
3. **Inbox (Reviews)**: trên phải content có repo-picker dạng select pill ("N repositories"). Mỗi section là 1 card bo góc; header: chevron ▸/▾ + tên section + count cách xa (muted). Row: avatar tròn 28px, title 14px medium, meta dưới 12px muted (`author · repo#pr · ×checks · □findings`), phải là `+14 −0` (xanh/đỏ), icon, time muted ("19m").
4. **PR detail 3 cột**: grid `260px minmax(0,1fr) 260px`. Trái: segmented tabs Chat/Comments + khung chat. Giữa: PR header (title `#240 Add coupon...` to, branches `coupon-codes → develop`, status chip pill xanh "Ready to merge", meta row avatar/time/files/+194 −0/tests, description), tabs Changes/Discussion (underline), grouped changes, diff file dạng card (header: file icon + name + path muted + +add −del + Viewed + ⋯; body sunken line numbers, gutter marker khi có finding). Phải: Reviewers (avatar + name + checkbox), Checks, GROUPED file tree (số thứ tự + group title + files với icon, có search). Top-right actions: nút phụ (Merge dropdown với dot xanh) + nút TRẮNG primary (Review/Open on GitHub).
5. **Analytics/Stats**: tabs text trên cùng với underline active (có chip "Beta" nếu cần); **3 summary cards** trên cùng chia đều, mỗi card: label muted 13px, value to (40px), delta với mũi tên ↑/↓ màu (xanh lá tốt, đỏ xấu); charts nằm trong card bo góc, legend trên chart; severity bars TRẮNG với nhãn dưới trục `P0 Critical / P1 High / P2 Medium / P3 Low`; stacked bar xanh lá (fixed) + xanh dương (posted) + đường fix-rate.
6. **Login**: đồng bộ với `tmp/cubic-ui/signin.html` (giữ token inline trong login.html).

## Hard contract (KHÔNG VI PHẠM — xem tmp/contract-v2.md)
- Giữ nguyên: ~60 verify selectors, ~45 chrome ids, 9 `data-route`, 9 hash routes + 2 detail routes, keyboard map (⌘K, Esc, ?, /, 1-9, G+letter, j/k/Enter, R), i18n parity (en==vi, mọi `t("...")` literal phải có trong en), auth flow, prefix `/ai-review/`.
- KHÔNG sửa file test. KHÔNG đụng `.secrets.toml`/`private-key.pem`/`settings_prod/`.
- i18n key MỚI: ghi vào `tmp/i18n-keys-v3-<layer>.txt` (mỗi dòng `key = en | vi`), coordinator merge vào `web/feature/core/i18n.js` sau. KHÔNG sửa i18n.js trực tiếp.
- KHÔNG dùng git stash/checkout/restore; đọc code cũ bằng `git show HEAD:<path>` nếu cần.

## Phân công agent (owner-per-file, chạy song song)
- **v3-l1-shell** owns: `web/index.html`, `web/app.css`, `web/login.html`, `web/feature/core/charts.css`. Viết topbar Cubic-style (giữ ids), chuyển `.panel`/base layout sang card system, KPI/chart card styles, login đồng bộ Cubic signin.
- **v3-l2-reviews** owns: `web/feature/reviews/{reviews.js,reviews.css,review-detail.js,diff.js,artifact.js}`. Inbox sections card + repo picker pill; PR detail 3 cột; diff file card; grouped changes.
- **v3-l2-stats** owns: `web/feature/stats/{stats.js,stats.css}`, `web/feature/overview/*`, `web/feature/eval/*`, `web/feature/benchmark/*`. Tabs underline, 3 summary cards, chart cards, severity bars trắng + nhãn Critical/High/Medium/Low.
- **v3-l2-misc** owns: `web/feature/{scan,wiki,stream,settings,palette,core}/*` (trừ i18n.js — chỉ đọc). Scan table trong card, wiki cards, settings cards, palette/stream đồng bộ card style, chrome.js/keys.js chỉ thêm nếu cần (giữ keyboard map).

## Hallmark Floor (vẫn áp dụng)
:root tokens cho mọi màu/font; không `transition: all`; không animate width/height/top/left; `overflow-x: clip` html+body; `minmax(0,1fr)` cho grid; `:focus-visible`; `prefers-reduced-motion`; không emoji làm icon; không uppercase/tracking labels; không middle-dot meta (dùng ", " hoặc "/"); 1 breakpoint 1100px; không box-shadow (phân cấp bằng border+bg).

## Verify sau khi các agent xong (coordinator)
1. `node --check` mọi JS đổi; `python -m pytest tests/ -q` phải 1290 passed; VPS subset 105 passed 1 skipped.
2. Grep contract: đủ ids/routes/selectors trong code mới.
3. Hallmark sweep: 0 `transition: all`, 0 hex ngoài :root, 0 uppercase CSS, 0 `·` trong feature JS.
4. Commit + push, VPS `git pull --ff-only`, `systemctl restart ai-review`, health check 200/302 + 34 routes.
