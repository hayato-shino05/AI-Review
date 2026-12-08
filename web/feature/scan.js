/* feature/scan.js — split from app.js */
"use strict";

/* ---------- Codebase scan ---------- */
const _scanState = { sev: "all", rule: "", sel: null };
let _scanData = null, _scanPg = { n: 1 };

const SC_SEV_ORDER = { high: 0, medium: 1, low: 2 };

function scSevBadge(sev) {
  const cls = sev === "high" ? "bad" : sev === "medium" ? "mid" : "";
  return `<span class="st ${cls === "" ? "st-idle" : cls === "bad" ? "st-err" : "st-run"}">${esc(t("sc." + sev))}</span>`;
}

async function renderScan() {
  view.innerHTML = head(t("page.scan"), t("page.scan.note")) +
    `<div id="sc-body">${skel(5)}</div>`;
  try {
    const d = await api("/scan");
    setConn("ok");
    _scanData = d; _scanState.sel = null; _scanState.sev = "all"; _scanState.rule = ""; _scanPg.n = 1;
    renderScanData();
  } catch (e) {
    setConn("err");
    $("#sc-body").innerHTML = errBox(t("err.generic"));
  }
}

function scanFiltered() {
  const d = _scanData || {};
  const sev = _scanState.sev, rule = _scanState.rule.toLowerCase();
  return (d.findings || []).filter(f =>
    (sev === "all" || f.severity === sev) &&
    (!rule || f.rule.toLowerCase().includes(rule) || f.file.toLowerCase().includes(rule)));
}

function renderScanData() {
  const d = _scanData || {};
  const bs = d.by_severity || {};
  const stat = (label, val, cls) =>
    `<div class="stat"><span class="s-label">${esc(label)}</span><span class="s-num ${cls || ""}">${esc(val)}</span></div>`;
  const chip = (id, label, n) =>
    `<button type="button" class="btn btn-sm sc-sev${_scanState.sev === id ? " on" : ""}" data-sev="${id}">${esc(label)} <b class="mono">${fmtNum(n ?? 0)}</b></button>`;
  const rules = Object.keys(d.by_rule || {}).sort();
  const rows = scanFiltered().sort((a, b) =>
    (SC_SEV_ORDER[a.severity] ?? 9) - (SC_SEV_ORDER[b.severity] ?? 9) || a.file.localeCompare(b.file) || a.line - b.line);
  const w = pageWin(rows.length, _scanPg.n); _scanPg.n = w.p;
  const sel = _scanState.sel;

  $("#sc-body").innerHTML =
    panel("", esc((d.root || "") + (d.generated_at ? " · " + t("sc.generated", { ms: d.duration_ms ?? "—" }) : "")),
      `<div class="stats" style="margin-bottom:12px">
        ${stat(t("sc.files"), fmtNum(d.files_scanned))}
        ${stat(t("sc.findings"), fmtNum(d.findings_total))}
        ${stat(t("sc.high"), fmtNum(bs.high || 0), (bs.high || 0) ? "bad" : "")}
        ${stat(t("sc.medium"), fmtNum(bs.medium || 0))}
        ${stat(t("sc.low"), fmtNum(bs.low || 0))}
      </div>
      <div class="toolbar" style="margin-bottom:10px">
        <div class="chip-row" id="sc-sev">
          ${chip("all", t("sc.all"), d.findings_total)}
          ${chip("high", t("sc.high"), bs.high)}
          ${chip("medium", t("sc.medium"), bs.medium)}
          ${chip("low", t("sc.low"), bs.low)}
        </div>
        <select id="sc-rule" class="set-input set-select" style="max-width:260px" aria-label="${esc(t("sc.rule"))}">
          <option value="">${esc(t("sc.filter_rule"))}</option>
          ${rules.map(r => `<option value="${esc(r)}"${r === _scanState.rule ? " selected" : ""}>${esc(r)} (${fmtNum(d.by_rule[r])})</option>`).join("")}
        </select>
        <button class="btn btn-ghost btn-sm" id="sc-rescan">${t("sc.rescan")}</button>
      </div>`) +
    panel(t("sc.findings"), t("sc.occurrences", { n: rows.length }),
      rows.length ? `<table class="tbl"><thead><tr>
        <th></th><th>${t("sc.rule")}</th><th>${t("sc.location")}</th><th>${t("sc.snippet")}</th>
      </tr></thead><tbody>${rows.slice(w.start, w.end).map((f, i) => {
        const idx = w.start + i;
        const on = sel && sel.file === f.file && sel.line === f.line && sel.rule === f.rule;
        return `<tr class="sc-row${on ? " on" : ""}" data-i="${idx}" style="cursor:pointer">
          <td style="width:14px">${scSevBadge(f.severity)}</td>
          <td class="mono" style="font-size:11.5px;white-space:nowrap">${esc(f.rule)}</td>
          <td class="mono faint" style="font-size:11.5px;white-space:nowrap">${esc(f.file)}:${f.line}</td>
          <td class="mono faint" style="font-size:11.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:420px">${esc(f.snippet)}</td>
        </tr>`;
      }).join("")}</tbody></table>` + pagerHtml(rows.length, _scanPg.n)
      : `<div class="e-hint">${esc(t("sc.empty"))}</div>`) +
    (sel ? scanDetailHtml(sel, rows) : "");

  $("#sc-sev").onclick = (e) => {
    const c = e.target.closest(".sc-sev"); if (!c) return;
    _scanState.sev = c.dataset.sev; _scanState.sel = null; _scanPg.n = 1;
    renderScanData();
  };
  const rs = $("#sc-rule");
  if (rs) rs.onchange = () => { _scanState.rule = rs.value; _scanState.sel = null; _scanPg.n = 1; renderScanData(); };
  const rb = $("#sc-rescan");
  if (rb) rb.onclick = async () => {
    rb.disabled = true; rb.textContent = t("sc.scanning");
    try {
      const nd = await fetch(API + "/scan?fresh=1", { cache: "no-store" }).then(r => r.json());
      _scanData = nd; _scanState.sel = null; _scanPg.n = 1;
      renderScanData();
    } catch (e) { toast(t("set.save_fail"), "err"); }
    rb.disabled = false; rb.textContent = t("sc.rescan");
  };
  document.querySelectorAll("#sc-body .sc-row").forEach(tr => {
    tr.onclick = () => {
      const f = rows[+tr.dataset.i];
      _scanState.sel = f; renderScanData();
    };
  });
  const pagerHost = $("#sc-body .tbl")?.closest(".panel");
  if (pagerHost) bindPager(pagerHost, rows.length, () => _scanPg.n, p => { _scanPg.n = p; }, renderScanData);
}

function scanDetailHtml(sel, rows) {
  const sameFile = (rows.length ? _scanData.findings : [])
    .filter(f => f.rule === sel.rule && f.file === sel.file)
    .sort((a, b) => a.line - b.line);
  return panel(t("sc.detail"), `${esc(sel.rule)} · ${esc(sel.file)}:${sel.line}`,
    `<div class="sc-detail">
      <div class="sc-detail-meta">${scSevBadge(sel.severity)}
        <span class="mono faint" style="font-size:11px">${esc(sel.file)}:${sel.line}</span></div>
      <pre class="sc-snippet">${esc(sel.snippet)}</pre>
      ${sameFile.length > 1 ? `<div class="faint" style="font-size:11.5px;margin:8px 0 4px">${esc(t("sc.same_file"))} · ${sameFile.length}</div>
        <div class="mono" style="font-size:11.5px;line-height:1.7">${sameFile.map(f =>
          `<div class="${f.line === sel.line ? "sc-hl" : ""}">:${f.line}  ${esc(f.snippet.slice(0, 120))}</div>`).join("")}</div>` : ""}
    </div>`);
}
