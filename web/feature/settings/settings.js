/* feature/settings.js — split from app.js */
"use strict";

/* ---------- Settings ---------- */
// VI display names for schema field labels; falls back to the server `label`.
const SET_LABEL_VI = {
  "model": "Model chính",
  "fallback_models": "Model dự phòng",
  "model_weak": "Model yếu",
  "ai_timeout": "Timeout LLM (giây)",
  "http_request_timeout": "Timeout HTTP request (giây)",
  "num_retries": "Số lần retry mỗi LLM call",
  "retry_same_model_on_timeout": "Retry cùng model khi timeout",
  "retry_same_model_on_length": "Retry cùng model khi lỗi độ dài",
  "response_language": "Ngôn ngữ phản hồi",
  "log_level": "Mức log",
  "max_output_tokens": "Token output tối đa",
  "custom_model_max_tokens": "Token tối đa cho custom model",
  "publish_output": "Nơi publish output review",
  "publish_output_progress": "Publish tiến trình output",
  "deployment_type": "Kiểu triển khai GitHub",
  "app_id": "GitHub App ID",
  "installation_id": "GitHub App installation ID",
  "api_base": "API base URL",
  "enable_large_pr_chunking": "Chia chunk PR lớn",
  "max_number_of_calls": "Số LLM call tối đa mỗi review",
  "semantic_chunking": "Chunking theo ngữ nghĩa",
  "chunk_prior_findings_summary": "Tóm tắt findings trước theo chunk",
  "business_logic_pass_enabled": "Bật pass business-logic",
  "business_logic_pass_model": "Model cho pass business-logic",
  "business_logic_pass_timeout_seconds": "Timeout pass business-logic (giây)",
  "business_logic_pass_repo_context_max_chars": "Repo context tối đa (ký tự)",
  "business_logic_pass_max_chunks": "Số chunk tối đa của pass",
  "finding_verification_enabled": "Xác minh findings",
  "finding_verification_batch_size": "Kích thước batch xác minh",
  "finding_verification_timeout_seconds": "Timeout xác minh (giây)",
  "finding_verification_total_timeout_seconds": "Tổng timeout xác minh (giây)",
  "learnings_enabled": "Bật learnings theo repo",
  "learnings_max_chars": "Learnings tối đa (ký tự)",
  "inline_key_issues": "Inline các issue quan trọng",
  "persistent_inline_comments": "Comment inline tồn tại",
  "num_max_findings": "Số findings tối đa mỗi review",
  "enable_review_skip": "Bỏ qua review khi không có thay đổi",
  "final_update_message": "Tin nhắn cập nhật cuối",
  "enable_intro_text": "Bật text giới thiệu",
  "enable_help_text": "Bật text hướng dẫn",
  "enable_review_coverage_footer": "Bật footer coverage review",
  "require_risk_assessment": "Bắt buộc đánh giá rủi ro",
  "require_merge_recommendation": "Bắt buộc khuyến nghị merge",
  "require_failure_modes": "Bắt buộc liệt kê failure modes",
  "review_dimensions_enabled": "Bật review theo nhiều chiều",
  "enabled": "Bật skills",
  "paths": "Đường dẫn skills",
  "max_skills_tokens": "Token skills tối đa",
};

const humanizeSettingKey = (k) => k
  .replace(/^(?:shino_|ai_review_)/, "")
  .split("_").filter(Boolean)
  .map(w => w[0].toUpperCase() + w.slice(1)).join(" ");

const settingLabel = (key, meta) => {
  if (lang === "vi" && SET_LABEL_VI[key]) return SET_LABEL_VI[key];
  return (meta && meta.label) || humanizeSettingKey(key) || key;
};

const _setGroupNames = () => ({
  model: t("set.groups.model"), github: t("set.groups.github"),
  openai: t("set.groups.openai"), review: t("set.groups.review"),
  skills: t("set.groups.skills"),
});

// Group descriptions ship in tmp/i18n-keys-misc.txt until merged into i18n.js;
// the English fallback keeps the description visible in the meantime.
const SET_GROUP_DESC_FALLBACK = {
  model: "Primary and fallback LLM models, timeouts and retries.",
  github: "GitHub integration identity used for webhooks and publishing.",
  openai: "OpenAI-compatible endpoint and credentials.",
  review: "Chunking, business-logic pass, verification and output options.",
  skills: "Skill packs loaded into the review context.",
};
const setGroupDesc = (section) => {
  const k = "set.group_desc." + section;
  return I18N.en[k] ? t(k) : (SET_GROUP_DESC_FALLBACK[section] || "");
};

let _setNavItems = [];

function setActiveTab(targetId) {
  document.querySelectorAll("#set-body .set-card, #set-body #llm-panel").forEach(el => {
    el.hidden = el.id !== targetId;
  });
  document.querySelectorAll("#set-nav .set-nav-link").forEach(b => {
    b.classList.toggle("active", b.dataset.target === targetId);
    b.setAttribute("aria-selected", b.dataset.target === targetId ? "true" : "false");
  });
}

async function renderSettings() {
  _setNavItems = [];
  view.innerHTML = head(t("page.settings"), t("page.settings.note") + " · " + t("set.note_restart")) +
    `<nav class="set-nav" id="set-nav" role="tablist" hidden></nav>` +
    `<div id="set-body">${skel(6)}</div>`;
  const body = $("#set-body");
  body.addEventListener("click", onSettingClick);
  body.addEventListener("input", onSetFieldInput);
  body.addEventListener("change", onSetFieldInput);
  const nav = $("#set-nav");
  nav.onclick = (e) => {
    const b = e.target.closest(".set-nav-link");
    if (!b) return;
    setActiveTab(b.dataset.target);
    nav.parentElement.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  await loadSettings();
}

async function loadSettings() {
  const body = $("#set-body"); if (!body) return;
  try {
    const [d, schema, llm] = await Promise.all([
      api("/settings"),
      api("/settings/schema").catch(() => null),
      api("/llm").catch(() => null),
    ]);
    setConn("ok");
    // key -> schema field ({type, hint, writable}); absent = read-only
    const meta = {};
    for (const g of (schema && schema.groups) || [])
      for (const f of g.fields || []) meta[f.key] = f;
    const names = _setGroupNames();
    const groups = d.groups || [];
    body.innerHTML = (llm ? llmPanelHtml(llm) : "") +
      (groups.length ? groups.map(g => settingsCardHtml(g, meta, names)).join("")
        : empty(t("empty.settings")));
    // section tabs — one card visible at a time (Cubic-style settings tabs)
    const prevTab = (document.querySelector("#set-nav .set-nav-link.active") || {}).dataset?.target;
    const nav = $("#set-nav");
    if (nav) {
      _setNavItems = [];
      if (llm) _setNavItems.push({ id: "llm-panel", label: t("llm.title") });
      for (const g of groups) _setNavItems.push({ id: "set-" + g.section, label: names[g.section] || g.section });
      nav.hidden = _setNavItems.length < 2;
      nav.innerHTML = _setNavItems.map((c, i) =>
        `<button type="button" role="tab" class="set-nav-link" data-target="${esc(c.id)}"
          aria-selected="${i === 0 ? "true" : "false"}">${esc(c.label)}</button>`).join("");
      const keep = _setNavItems.find(c => c.id === prevTab) ? prevTab : _setNavItems[0].id;
      if (_setNavItems.length >= 2) setActiveTab(keep);
      else document.querySelectorAll("#set-body .set-card, #set-body #llm-panel").forEach(el => { el.hidden = false; });
    } else {
      document.querySelectorAll("#set-body .set-card, #set-body #llm-panel").forEach(el => { el.hidden = false; });
    }
  } catch (e) {
    setConn("err");
    body.innerHTML = errBox(t("err.settings"));
  }
}

/* Client-side control mapping: schema `type` + a small enum table for
   known-small domains. Anything else falls back to a text input; lists are
   edited as comma-separated strings (the POST endpoint re-splits them). */
const SET_ENUMS = {
  log_level: ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
  response_language: ["en-US", "ja-JP", "vi-VN", "zh-CN", "it-IT", "ko-KR", "en", "ja", "vi", "zh"],
  deployment_type: ["app", "user"],
};

// Review-pipeline sub-sections, in display order. "output" is the fallback.
const SET_REVIEW_CHUNK_KEYS = new Set([
  "enable_large_pr_chunking", "max_number_of_calls",
  "semantic_chunking", "chunk_prior_findings_summary",
]);
const SET_REVIEW_SUB_ORDER = ["chunking", "business", "verification", "learnings", "output"];

function reviewSubgroups(fields) {
  const buckets = { chunking: [], business: [], verification: [], learnings: [], output: [] };
  for (const f of fields) {
    const k = f.key;
    if (SET_REVIEW_CHUNK_KEYS.has(k)) buckets.chunking.push(f);
    else if (k.startsWith("business_logic_pass")) buckets.business.push(f);
    else if (k.startsWith("finding_verification")) buckets.verification.push(f);
    else if (k.startsWith("learnings")) buckets.learnings.push(f);
    else buckets.output.push(f);
  }
  return SET_REVIEW_SUB_ORDER.map(id => ({ id, fields: buckets[id] }));
}

const setDisplayVal = (v) => {
  if (Array.isArray(v)) return v.map(x => String(x)).join(", ");
  if (v && typeof v === "object") return JSON.stringify(v);
  return v == null ? "" : String(v);
};

// Canonical comparable/payload form per control kind.
function canonSetting(kind, v) {
  if (kind === "bool") return v === true || String(v).toLowerCase() === "true";
  if (kind === "number") {
    if (v === "" || v == null) return "";
    const n = Number(v);
    return Number.isFinite(n) ? n : String(v);
  }
  return v == null ? "" : String(v);
}

function settingKind(f, meta) {
  const ty = (meta && meta.type) ||
    (typeof f.value === "boolean" ? "boolean"
      : Array.isArray(f.value) ? "list"
      : typeof f.value === "number" ? "number" : "string");
  if (ty === "boolean") return "bool";
  if (ty === "number") return "number";
  if (SET_ENUMS[f.key]) return "select";
  return "text";
}

function settingControlHtml(f, meta, kind, writable, label, hint) {
  if (!writable) return `<span class="set-val">${fmtVal(f.value)}</span>`;
  const disp = setDisplayVal(f.value);
  if (kind === "bool") {
    const on = f.value === true || String(f.value).toLowerCase() === "true";
    return `<label class="set-sw" title="${esc(hint)}"><input type="checkbox" ${on ? "checked" : ""} aria-label="${esc(label)}"><span class="set-track" aria-hidden="true"></span></label>`;
  }
  if (kind === "number" && (disp === "" || Number.isFinite(Number(disp)))) {
    return `<input class="set-input" type="number" step="any" value="${esc(disp)}" aria-label="${esc(label)}">`;
  }
  if (kind === "select") {
    const opts = SET_ENUMS[f.key].slice();
    if (disp && !opts.includes(disp)) opts.unshift(disp);
    return `<select class="set-input set-select" aria-label="${esc(label)}">` +
      opts.map(o => `<option value="${esc(o)}"${o === disp ? " selected" : ""}>${esc(o)}</option>`).join("") +
      `</select>`;
  }
  return `<input class="set-input" type="text" spellcheck="false" value="${esc(disp)}" aria-label="${esc(label)}" title="${esc(hint)}">`;
}

function settingRowHtml(f, meta) {
  const writable = !(meta && meta.writable === false);
  const kind = settingKind(f, meta);
  const ckind = kind === "bool" ? "bool" : kind === "number" ? "number" : "text";
  const orig = esc(String(canonSetting(ckind, setDisplayVal(f.value))));
  const label = settingLabel(f.key, meta);
  const hintKey = "set.hint." + f.key;
  const hint = I18N.en[hintKey] ? t(hintKey) : "";
  const badge = `<span class="set-ovr" title="${esc(t("set.overridden"))}"${f.overridden ? "" : " hidden"}>●</span>`;
  return `<div class="set-row" data-key="${esc(f.key)}" data-ckind="${ckind}" data-orig="${orig}">
    <div class="set-meta"><span class="set-name">${esc(label)}${badge}</span>
      <span class="set-key">${esc(f.key)}</span>
      ${hint ? `<span class="set-hint">${esc(hint)}</span>` : ""}</div>
    <div class="set-ctl">${settingControlHtml(f, meta, kind, writable, label, hint)}</div>
  </div>`;
}

function settingsCardHtml(g, meta, names) {
  const fields = g.fields || [];
  const ovr = fields.filter(f => f.overridden).length;
  const rows = f => `<div class="set-rows">${f.map(x => settingRowHtml(x, meta)).join("")}</div>`;
  const body = g.section === "review"
    ? reviewSubgroups(fields).map(s => s.fields.length
        ? `<div class="set-sub">${esc(t("set.sub." + s.id))}</div>${rows(s.fields)}` : "").join("")
    : rows(fields);
  const desc = setGroupDesc(g.section);
  return `<section class="panel set-card" id="set-${esc(g.section)}">
    <div class="set-card-head">
      <div class="set-card-title">
        <h2 class="panel-title">${esc(names[g.section] || g.section)}</h2>
        ${desc ? `<p class="set-desc">${esc(desc)}</p>` : ""}
      </div>
      <span class="set-card-status">
        <span class="panel-note set-ovr-note">${ovr ? esc(t("set.overrides", { n: ovr })) : ""}</span>
        <span class="faint set-count"></span>
        <span class="set-msg" aria-live="polite"></span>
      </span>
    </div>
    <div class="panel-body">${body || empty(t("empty.settings"))}</div></section>`;
}

function llmPanelHtml(llm) {
  const envLocked = llm.source === "env";
  const keyHint = llm.api_key_set
    ? t("llm.key_set", { hint: llm.api_key_hint || "…" })
    : t("llm.key_unset");
  const srcNote = envLocked ? ` <span class="faint">· ${esc(t("llm.src_env"))}</span>` : "";
  const row = (name, key, ctl, hint) => `<div class="set-row">
    <div class="set-meta"><span class="set-name">${esc(name)}</span>
      <span class="set-key">${esc(key)}</span>
      ${hint ? `<span class="set-hint">${esc(hint)}</span>` : ""}</div>
    <div class="set-ctl">${ctl}</div></div>`;
  return `<section class="panel panel-solid" id="llm-panel" data-orig-base="${esc(llm.api_base || "")}">
    <div class="panel-head"><span class="panel-title">${esc(t("llm.title"))}</span>
    <span class="panel-note">${esc(t("llm.note"))}</span></div>
    <div class="panel-body">
      <div class="set-rows">
        ${row("api_base", "openai.api_base",
          `<input id="llm-base" class="set-input" type="text" spellcheck="false"
            value="${esc(llm.api_base || "")}" placeholder="https://…" aria-label="api_base">`,
          t("set.hint.api_base"))}
        ${row("api_key", "openai.api_key",
          `<input id="llm-key" class="set-input" type="password" autocomplete="off"
            placeholder="${esc(keyHint)}" aria-label="api_key" ${envLocked ? "disabled" : ""}>`,
          t("llm.key_hint"))}
      </div>
      <div class="set-editbox" id="llm-actions">
        <button class="btn btn-primary btn-sm llm-save">${t("set.save")}</button>
        <button class="btn btn-ghost btn-sm llm-clear"
          ${llm.api_key_set && !envLocked ? "" : "disabled"}>${t("llm.clear_key")}</button>
        <span class="faint set-msg" id="llm-msg"></span>${srcNote}
      </div>
    </div></section>`;
}

async function postLlm(payload) {
  const r = await fetch(API + "/llm", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify(payload),
  });
  const d = await r.json().catch(() => ({}));
  return { ok: r.ok, data: d };
}

async function saveLlmConfig() {
  const panel = $("#llm-panel"); if (!panel) return;
  const msg = $("#llm-msg");
  const base = ($("#llm-base") || {}).value ?? "";
  const key = ($("#llm-key") || {}).value ?? "";
  const payload = {};
  // Only send api_base when edited — the GET value may be userinfo-masked.
  if (base.trim() !== (panel.dataset.origBase || "")) payload.api_base = base.trim();
  if (key) payload.api_key = key;
  if (!Object.keys(payload).length) {
    if (msg) msg.textContent = t("llm.no_change");
    return;
  }
  try {
    const { ok, data: d } = await postLlm(payload);
    if (!ok) {
      const text = d.error || t("set.save_fail");
      toast(text, "err");
      if (msg) msg.textContent = text;
      return;
    }
    toast(t("llm.saved"), "ok");
    await loadSettings();
  } catch (e) {
    toast(t("set.save_fail"), "err");
  }
}

async function clearLlmKey() {
  if (!confirm(t("llm.clear_confirm"))) return;
  const msg = $("#llm-msg");
  try {
    const { ok, data: d } = await postLlm({ clear_api_key: true });
    if (!ok) {
      const text = d.error || t("set.save_fail");
      toast(text, "err");
      if (msg) msg.textContent = text;
      return;
    }
    toast(t("llm.cleared"), "ok");
    await loadSettings();
  } catch (e) {
    toast(t("set.save_fail"), "err");
  }
}

/* ---------- settings dirty-state / autosave ----------
   Booleans save on change; other fields debounce 800ms while valid. The
   pending timers are keyed by card element so a hashchange flush still has
   the last typed values after the router swaps the view markup. */
const SET_AUTOSAVE_MS = 800;
const _setTimers = new Map(); // card element -> debounce timer

function readSetCtl(row) {
  const el = row.querySelector(".set-ctl input, .set-ctl select");
  if (!el) return null;
  return el.type === "checkbox" ? el.checked : el.value;
}

function rowIsDirty(row) {
  const cur = readSetCtl(row);
  if (cur == null) return false;
  return String(canonSetting(row.dataset.ckind || "text", cur)) !== row.dataset.orig;
}

// Numbers are only sent when the input holds a finite value; empty or NaN
// would be rejected by the server and retried forever.
function rowIsSavable(row) {
  if (!rowIsDirty(row)) return false;
  if (row.dataset.ckind !== "number") return true;
  const cur = readSetCtl(row);
  return cur !== "" && cur != null && Number.isFinite(Number(cur));
}

function refreshSetCard(card) {
  let dirty = 0;
  card.querySelectorAll(".set-row[data-key]").forEach(row => {
    const d = rowIsDirty(row);
    row.classList.toggle("dirty", d);
    if (d) dirty++;
  });
  const cnt = card.querySelector(".set-count");
  if (cnt) cnt.textContent = dirty ? t("set.unsaved", { n: dirty }) : "";
}

function setCardMsg(card, text, cls) {
  const msg = card && card.querySelector(".set-msg");
  if (!msg) return;
  msg.className = "set-msg" + (cls ? " " + cls : "");
  msg.textContent = text || "";
}

function setCardMsgFail(card, text) {
  const msg = card && card.querySelector(".set-msg");
  if (!msg) return;
  msg.className = "set-msg err";
  msg.innerHTML = `${esc(text)} <button type="button" class="set-retry">${esc(t("err.retry"))}</button>`;
}

function scheduleSetSave(card) {
  clearTimeout(_setTimers.get(card));
  _setTimers.set(card, setTimeout(() => saveSettingsCard(card), SET_AUTOSAVE_MS));
}

function onSetFieldInput(e) {
  const row = e.target.closest && e.target.closest(".set-row");
  if (!row || !row.dataset.key) return;
  const card = row.closest(".set-card");
  if (!card) return;
  clearTimeout(card._msgTimer);
  // A checked control fires input+change; keep "Saving…" up during the POST
  // instead of blanking it on the duplicate event.
  if (!card._saving) setCardMsg(card, "");
  refreshSetCard(card);
  if (!rowIsSavable(row)) return;
  // Booleans commit at once; number/select/text debounce the POST.
  if (row.dataset.ckind === "bool") saveSettingsCard(card);
  else scheduleSetSave(card);
}

function updateOvrNote(card) {
  const note = card.querySelector(".set-ovr-note");
  if (!note) return;
  const n = [...card.querySelectorAll(".set-ovr")].filter(o => !o.hidden).length;
  note.textContent = n ? t("set.overrides", { n }) : "";
}

async function saveSettingsCard(card) {
  // Overlapping changes while a POST is in flight replay once with the newer
  // values instead of racing two baselines.
  if (card._saving) { card._again = true; return; }
  clearTimeout(_setTimers.get(card));
  _setTimers.delete(card);
  const payload = {};
  card.querySelectorAll(".set-row[data-key]").forEach(row => {
    if (!rowIsSavable(row)) return;
    payload[row.dataset.key] = canonSetting(row.dataset.ckind || "text", readSetCtl(row));
  });
  const keys = Object.keys(payload);
  if (!keys.length) { refreshSetCard(card); return; }
  card._saving = true;
  setCardMsg(card, t("set.saving"), "saving");
  try {
    const r = await fetch(API + "/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(payload),
    });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      const bad = [...(d.unknown_keys || []), ...(d.secret_keys || [])].join(", ");
      const text = (d.error || t("set.save_fail")) + (bad ? " — " + bad : "");
      setCardMsgFail(card, text);
      toast(text, "err");
      return;                       // dirty state kept — retry from the message
    }
    const applied = Object.keys(d.applied || {});
    // commit the new baseline only for keys the server actually applied
    card.querySelectorAll(".set-row[data-key]").forEach(row => {
      if (!applied.includes(row.dataset.key)) return;
      const cur = readSetCtl(row);
      if (cur != null) row.dataset.orig = String(canonSetting(row.dataset.ckind || "text", cur));
      const o = row.querySelector(".set-ovr");
      if (o) o.hidden = false;
    });
    refreshSetCard(card);
    updateOvrNote(card);
    setCardMsg(card, t("set.autosaved"), "ok");
    clearTimeout(card._msgTimer);
    card._msgTimer = setTimeout(() => {
      if (card.querySelector(".set-msg")?.classList.contains("ok")) setCardMsg(card, "");
    }, 2200);
  } catch (e) {
    setCardMsgFail(card, t("set.save_fail"));
    toast(t("set.save_fail"), "err");
  } finally {
    card._saving = false;
    if (card._again) { card._again = false; saveSettingsCard(card); }
  }
}

// Navigation while a debounce is pending: flush every card now. The router
// listener may already have swapped the view, but the detached card still
// holds the typed values, so the POST payload stays correct.
window.addEventListener("hashchange", () => {
  const pending = [..._setTimers.keys()];
  pending.forEach(card => saveSettingsCard(card));
});

function onSettingClick(e) {
  const llmSave = e.target.closest(".llm-save");
  if (llmSave) { saveLlmConfig(); return; }
  const llmClear = e.target.closest(".llm-clear");
  if (llmClear) { clearLlmKey(); return; }
  const retry = e.target.closest(".set-retry");
  if (retry) {
    const card = retry.closest(".set-card");
    if (card) saveSettingsCard(card);
  }
}
