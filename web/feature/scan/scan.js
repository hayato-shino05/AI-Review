/* feature/scan.js — split from app.js */
"use strict";

/* ---------- Codebase scan ---------- */
const _scanState = { sev: "all", rule: "", q: "", sel: null };
let _scanData = null, _scanPg = { n: 1 };
let _scanRoots = [], _scanRoot = "";

const SC_SEV_ORDER = { high: 0, medium: 1, low: 2 };

/* Keys added by v2 sit in tmp/i18n-keys-misc.txt until merged into i18n.js;
   the fallback keeps the control readable in the meantime. */
const scTr = (k, fb) => (I18N.en && I18N.en[k] != null) ? t(k) : fb;

function scSevBadge(sev) {
  const cls = sev === "high" ? "sev-p0" : sev === "medium" ? "sev-p2" : "sev-p3";
  return `<span class="sev ${cls}" title="${esc(t("sc." + sev))}">${esc(t("sc." + sev))}</span>`;
}

async function renderScan() {
  view.innerHTML = head(t("page.scan"), t("page.scan.note")) +
    `<div id="sc-body">${skel(5)}</div>`;
  try {
    const rl = await api("/scan?roots=1").catch(() => null);
    _scanRoots = (rl && rl.roots) || [];
    _scanRoot = (rl && rl.default) || "";
    const d = await api("/scan" + (_scanRoot ? "?root=" + encodeURIComponent(_scanRoot) : ""));
    setConn("ok");
    _scanData = d; _scanState.sel = null; _scanState.sev = "all"; _scanState.rule = ""; _scanState.q = ""; _scanPg.n = 0;
    renderScanData();
  } catch (e) {
    setConn("err");
    $("#sc-body").innerHTML = errBox(t("err.generic"));
  }
}

function scanFiltered() {
  const d = _scanData || {};
  const sev = _scanState.sev, rule = _scanState.rule.toLowerCase(), q = _scanState.q.toLowerCase();
  const hit = (f, needle) =>
    !needle || f.rule.toLowerCase().includes(needle) || f.file.toLowerCase().includes(needle) ||
    String(f.snippet || "").toLowerCase().includes(needle);
  return (d.findings || []).filter(f =>
    (sev === "all" || f.severity === sev) && hit(f, rule) && hit(f, q));
}

/* Filtered findings in severity/file order; also feeds drawer prev/next. */
function scanRows() {
  return scanFiltered().sort((a, b) =>
    (SC_SEV_ORDER[a.severity] ?? 9) - (SC_SEV_ORDER[b.severity] ?? 9) ||
    a.file.localeCompare(b.file) || a.line - b.line);
}

function renderScanData() {
  const d = _scanData || {};
  const bs = d.by_severity || {};
  const chip = (id, label, n) =>
    `<button type="button" class="btn btn-sm sc-sev${_scanState.sev === id ? " on" : ""}" data-sev="${id}">${esc(label)} <b class="mono">${fmtNum(n ?? 0)}</b></button>`;
  const rules = Object.keys(d.by_rule || {}).sort();
  const rows = scanRows();
  const w = pageWin(rows.length, _scanPg.n); _scanPg.n = w.p;
  const sel = _scanState.sel;
  const sub = [d.root || _scanRoot || "",
    `${t("sc.files")} ${fmtNum(d.files_scanned)}`,
    d.generated_at ? t("sc.generated", { ms: d.duration_ms ?? "—" }) : ""].filter(Boolean).join(", ");

  const rootPicker = _scanRoots.length > 1
    ? `<label class="sc-root-pick">${esc(scTr("sc.root", "Scanning"))}
         <select id="sc-root" class="set-input set-select sc-root-sel" aria-label="${esc(scTr("sc.root", "Scanning"))}">
           ${_scanRoots.map(r => `<option value="${esc(r.path)}"${r.path === (d.root || _scanRoot) ? " selected" : ""}>${esc(r.name)} — ${esc(r.path)}</option>`).join("")}
         </select></label>`
    : (d.root ? `<span class="sc-root-static mono" title="${esc(d.root)}">${esc(scTr("sc.root", "Scanning"))}: ${esc(d.root)}</span>` : "");

  $("#sc-body").innerHTML =
    `<section class="sc-card">
      <div class="sc-head">
        <div class="sc-head-main">
          <h2 class="sc-title">${t("sc.findings")} <span class="sc-count">${fmtNum(rows.length)}</span></h2>
          <div class="sc-sub mono">${esc(sub)}</div>
        </div>
        <div class="sc-toolbar">
          ${rootPicker}
          <input id="sc-q" type="search" value="${esc(_scanState.q)}"
            placeholder="${esc(scTr("sc.search_ph", "Search findings, files or rules…"))}"
            aria-label="${esc(scTr("sc.search_ph", "Search findings, files or rules…"))}">
          <div class="chip-row" id="sc-sev">
            ${chip("all", t("sc.all"), d.findings_total)}
            ${chip("high", t("sc.high"), bs.high)}
            ${chip("medium", t("sc.medium"), bs.medium)}
            ${chip("low", t("sc.low"), bs.low)}
          </div>
          <select id="sc-rule" class="set-input set-select sc-rule-sel" aria-label="${esc(t("sc.rule"))}">
            <option value="">${esc(t("sc.filter_rule"))}</option>
            ${rules.map(r => `<option value="${esc(r)}"${r === _scanState.rule ? " selected" : ""}>${esc(r)} (${fmtNum(d.by_rule[r])})</option>`).join("")}
          </select>
          <button class="btn btn-ghost btn-sm" id="sc-rescan">${t("sc.rescan")}</button>
        </div>
      </div>
      <div class="sc-table-wrap">
        ${rows.length ? `<table class="tbl sc-tbl"><thead><tr>
          <th>${t("sc.issue")}</th><th>${t("sc.category")}</th><th>${t("sc.status")}</th><th class="num">${t("sc.score")}</th>
        </tr></thead><tbody>${rows.slice(w.start, w.end).map((f, i) => {
          const idx = w.start + i;
          const on = sel && sel.file === f.file && sel.line === f.line && sel.rule === f.rule;
          return `<tr class="sc-row${on ? " on" : ""}" data-i="${idx}">
            <td class="sc-issue-cell"><div class="sc-issue-title">${esc(f.title || f.rule)}</div>
              <div class="mono sc-loc-sub">${esc(f.file)}:${f.line}</div></td>
            <td class="sc-cat-cell">${esc(f.category || f.rule)}</td>
            <td class="sc-status-cell">${scSevBadge(f.severity)}</td>
            <td class="num sc-score-cell"><span class="mono">${esc(f.score ?? "")}</span></td>
          </tr>`;
        }).join("")}</tbody></table>` + pagerHtml(rows.length, _scanPg.n)
          : `<div class="empty sc-empty">${esc(t("sc.empty"))}</div>`}
      </div>
    </section>` +
    (sel ? scanDetailHtml(sel, rows) : "");

  $("#sc-sev").onclick = (e) => {
    const c = e.target.closest(".sc-sev"); if (!c) return;
    _scanState.sev = c.dataset.sev; _scanState.sel = null; _scanPg.n = 0;
    renderScanData();
  };
  const qEl = $("#sc-q");
  if (qEl) qEl.oninput = () => {
    const pos = qEl.selectionStart;
    _scanState.q = qEl.value; _scanState.sel = null; _scanPg.n = 0;
    renderScanData();
    const nq = $("#sc-q");
    if (nq) { nq.focus(); nq.setSelectionRange(pos, pos); }
  };
  const rs = $("#sc-rule");
  if (rs) rs.onchange = () => { _scanState.rule = rs.value; _scanState.sel = null; _scanPg.n = 0; renderScanData(); };
  const rp = $("#sc-root");
  if (rp) rp.onchange = async () => {
    _scanRoot = rp.value; _scanState.sel = null; _scanPg.n = 0;
    $("#sc-body").innerHTML = skel(5);
    try {
      _scanData = await api("/scan?root=" + encodeURIComponent(_scanRoot));
      _scanState.sev = "all"; _scanState.rule = ""; _scanState.q = "";
      renderScanData();
    } catch (e) { $("#sc-body").innerHTML = errBox(t("err.generic")); }
  };
  const rb = $("#sc-rescan");
  if (rb) rb.onclick = async () => {
    rb.disabled = true; rb.textContent = t("sc.scanning");
    try {
      const nd = await fetch(API + "/scan?fresh=1" + (_scanRoot ? "&root=" + encodeURIComponent(_scanRoot) : ""), { cache: "no-store" }).then(r => r.json());
      _scanData = nd; _scanState.sel = null; _scanPg.n = 0;
      renderScanData();
    } catch (e) { toast(scTr("err.scan", "Scan failed"), "err"); }
    rb.disabled = false; rb.textContent = t("sc.rescan");
  };
  document.querySelectorAll("#sc-body .sc-row").forEach(tr => {
    tr.onclick = () => {
      _scanState.sel = rows[+tr.dataset.i];
      renderScanData();
    };
  });
  bindPager($("#sc-body .sc-table-wrap"), rows.length, () => _scanPg.n, p => { _scanPg.n = p; }, renderScanData);
  document.querySelectorAll(".sc-detail [data-nav]").forEach(b =>
    b.onclick = () => scanNav(Number(b.dataset.nav)));
  const cl = $(".sc-detail .sc-close");
  if (cl) cl.onclick = scanCloseDetail;
  const ov = $(".sc-overlay");
  if (ov) ov.onclick = (e) => { if (e.target === ov) scanCloseDetail(); };
}

function scanDetailHtml(sel, rows) {
  const sameFile = ((_scanData && _scanData.findings) || [])
    .filter(f => f.rule === sel.rule && f.file === sel.file)
    .sort((a, b) => a.line - b.line);
  const idx = rows.findIndex(f => f.rule === sel.rule && f.file === sel.file && f.line === sel.line);
  const at = idx >= 0 ? `${idx + 1} / ${rows.length}` : "";
  return `<div class="sc-overlay" role="presentation"><div class="sc-detail" role="dialog" aria-modal="true" aria-label="${esc(t("sc.detail"))}">
    <div class="sc-detail-bar">
      <span class="sc-detail-count mono">${esc(at)}</span>
      <button type="button" class="btn btn-ghost btn-sm sc-nav" data-nav="-1"
        aria-label="${esc(scTr("sc.prev", "Previous finding"))}"${idx <= 0 ? " disabled" : ""}>↑</button>
      <button type="button" class="btn btn-ghost btn-sm sc-nav" data-nav="1"
        aria-label="${esc(scTr("sc.next", "Next finding"))}"${idx < 0 || idx >= rows.length - 1 ? " disabled" : ""}>↓</button>
      <button type="button" class="btn btn-ghost btn-sm sc-close"
        aria-label="${esc(scTr("sc.drawer_close", "Close detail"))}">×</button>
    </div>
    <div class="sc-detail-body">
      <div class="sc-detail-meta">${scSevBadge(sel.severity)}
        <span class="mono sc-rule-name">${esc(sel.rule)}</span></div>
      <div class="sc-detail-title">${esc(sel.title || sel.rule)}</div>
      <div class="mono faint t-xs sc-detail-loc">${esc(sel.file)}:${sel.line}</div>
      <pre class="sc-snippet">${esc(sel.snippet)}</pre>
      ${sameFile.length > 1 ? `<div class="faint t-sm sc-same-file">${esc(t("sc.same_file"))}, ${sameFile.length}</div>
        <div class="mono sc-same-list">${sameFile.map(f =>
          `<div class="${f.line === sel.line ? "sc-hl" : ""}">:${f.line}  ${esc(f.snippet.slice(0, 120))}</div>`).join("")}</div>` : ""}
    </div>
  </div></div>`;
}

function scanNav(delta) {
  const sel = _scanState.sel; if (!sel) return;
  const rows = scanRows();
  const i = rows.findIndex(f => f.rule === sel.rule && f.file === sel.file && f.line === sel.line);
  const next = i >= 0 ? rows[i + delta] : null;
  if (!next) return;
  _scanState.sel = next;
  _scanPg.n = Math.floor((i + delta) / PAGE_SIZE);
  renderScanData();
}

function scanCloseDetail() {
  if (!_scanState.sel) return;
  _scanState.sel = null;
  if (document.getElementById("sc-body")) renderScanData();
}

/* ←/→ walk the detail list while it is open; text fields keep their arrows. */
document.addEventListener("keydown", (e) => {
  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight" && e.key !== "Escape") return;
  if (!document.querySelector(".sc-detail")) return;
  const tag = (document.activeElement && document.activeElement.tagName) || "";
  if (/input|textarea|select/i.test(tag)) return;
  if (e.key === "Escape") { e.preventDefault(); scanCloseDetail(); return; }
  e.preventDefault();
  scanNav(e.key === "ArrowRight" ? 1 : -1);
});
