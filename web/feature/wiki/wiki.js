/* feature/wiki/wiki.js — split from app.js */
"use strict";

/* ---------- Wiki ---------- */
let _wikiRepos = [], _wikiQ = "", _wikiDoc = null, _wikiPage = 0;
let _wikiBusy = false, _wikiRepo = "";

const fmtAgo = (iso) => {
  const ms = Date.now() - Date.parse(iso || "");
  if (!isFinite(ms) || ms < 0) return "";
  const s = ms / 1000;
  if (s < 60) return Math.floor(s) + "s";
  if (s < 3600) return Math.floor(s / 60) + "m";
  if (s < 86400) return Math.floor(s / 3600) + "h";
  return Math.floor(s / 86400) + "d";
};

const wikiGo = repo => { location.hash = "#/wiki/" + encodeURIComponent(repo); };

async function renderWiki() {
  _wikiRepos = []; _wikiQ = ""; _wikiDoc = null; _wikiRepo = "";
  view.innerHTML = head(t("page.wiki"), t("page.wiki.note")) +
    `<div id="wk-body">${skel(4)}</div>`;
  try {
    const d = await api("/wiki");
    setConn("ok");
    _wikiRepos = d.repos || [];
    renderWikiList();
  } catch (e) {
    setConn("err");
    $("#wk-body").innerHTML = errBox(t("err.generic"));
  }
}

function renderWikiList() {
  const q = _wikiQ.toLowerCase();
  const repos = _wikiRepos.filter(r => !q || r.name.toLowerCase().includes(q));
  $("#wk-body").innerHTML =
    `<div class="toolbar" style="margin-bottom:12px">
      <input id="wk-q" type="search" placeholder="${esc(t("wk.search_ph"))}" value="${esc(_wikiQ)}" aria-label="${esc(t("wk.search_ph"))}" style="max-width:340px">
      <span class="t-meta">${t("wk.repos", { n: _wikiRepos.length })}</span>
    </div>` +
    (repos.length ? `<div class="wk-grid">${repos.map(r => {
      const ago = r.has_wiki ? fmtAgo(r.wiki_updated_at) : "";
      const sub = [
        r.reviews ? t("wk.reviews", { n: fmtNum(r.reviews) }) : "",
        r.last_seen ? String(r.last_seen).slice(0, 10) : "",
      ].filter(Boolean).join(" · ");
      const when = r.has_wiki
        ? [ago ? t("wk.updated", { ago }) : "", r.wiki_pages ? t("wk.pages_n", { n: r.wiki_pages }) : ""]
            .filter(Boolean).join(" · ") + (r.wiki_generator === "llm" ? " · " + t("wk.gen_ai") : "")
        : t("wk.no_wiki");
      return `
      <div class="wk-card" data-open="${esc(r.name)}" role="button" tabindex="0" aria-label="${esc(r.name)}">
        <div class="wk-card-top">
          <span class="wk-card-name" title="${esc(r.path || r.name)}">${esc(r.name)}</span>
          ${r.local ? `<span class="wk-tag">${esc(t("wk.local"))}</span>` : ""}
        </div>
        <div class="wk-card-sub faint">${esc(sub || r.path || "")}</div>
        <div class="wk-card-foot">
          <span class="wk-card-when faint">${esc(when)}</span>
          <span class="wk-card-actions">
            ${r.has_wiki
              ? `<button class="btn btn-ghost btn-sm wk-gen" data-repo="${esc(r.name)}">${t("wk.sync")}</button>
                 <button class="btn btn-sm wk-open" data-repo="${esc(r.name)}">${t("wk.open")}</button>`
              : `<button class="btn btn-sm wk-gen" data-repo="${esc(r.name)}">${t("wk.generate")}</button>`}
          </span>
        </div>
      </div>`;
    }).join("")}</div>`
    : empty(t("wk.no_repos")));
  $("#wk-q").oninput = e => { _wikiQ = e.target.value; renderWikiList(); $("#wk-q").focus(); };
  document.querySelectorAll(".wk-open").forEach(b => b.onclick = ev => { ev.stopPropagation(); wikiGo(b.dataset.repo); });
  document.querySelectorAll(".wk-gen").forEach(b => b.onclick = ev => {
    ev.stopPropagation();
    const r = _wikiRepos.find(x => x.name === b.dataset.repo);
    if (r && r.has_wiki) wikiSync(r, b);
    else if (r && r.local) wikiCardGenerate(r, b);
    else wikiGo(b.dataset.repo);
  });
  document.querySelectorAll(".wk-card[data-open]").forEach(c => {
    c.onclick = () => wikiGo(c.dataset.open);
    c.onkeydown = e => { if (e.key === "Enter") wikiGo(c.dataset.open); };
  });
}

/* card "Generate" on the local repo: run generation, then open the doc page */
async function wikiCardGenerate(r, btn) {
  if (_wikiBusy) return;
  _wikiBusy = true;
  const old = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = t("wk.generating"); }
  try {
    const d = await fetch(API + "/wiki/generate", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ repo: "local" }),
    }).then(r => r.json());
    if (d.ok && d.pages) {
      toast(t("wk.generated"), "ok");
      r.has_wiki = true; r.wiki_updated_at = d.updated_at;
      r.wiki_pages = d.pages.length; r.wiki_generator = d.generator;
      renderWikiList();
      wikiGo(r.name);
    } else {
      toast(d.error || t("set.save_fail"), "err");
      if (btn) { btn.disabled = false; btn.textContent = old; }
    }
  } catch (e) {
    toast(t("set.save_fail"), "err");
    if (btn) { btn.disabled = false; btn.textContent = old; }
  }
  _wikiBusy = false;
}

/* card "Sync" on a repo that already has a wiki: regenerate in place */
async function wikiSync(r, btn) {
  if (_wikiBusy) return;
  _wikiBusy = true;
  const old = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = t("wk.generating"); }
  try {
    const d = await fetch(API + "/wiki/generate", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ repo: r.local ? "local" : r.name }),
    }).then(r => r.json());
    if (d.ok) {
      toast(t("wk.generated"), "ok");
      r.has_wiki = true; r.wiki_updated_at = d.updated_at;
      r.wiki_pages = (d.pages || []).length; r.wiki_generator = d.generator;
      renderWikiList();
    } else {
      toast(d.error || t("set.save_fail"), "err");
    }
  } catch (e) {
    toast(t("set.save_fail"), "err");
  }
  _wikiBusy = false;
  if (btn) { btn.disabled = false; btn.textContent = old; }
}

/* ---------- wiki detail page (#/wiki/<repo>) ---------- */
async function renderWikiDetail(repo) {
  _wikiRepo = repo; _wikiDoc = null; _wikiPage = 0;
  window.scrollTo(0, 0);
  view.innerHTML = head(t("page.wiki"), "") +
    crumbs([[t("page.wiki"), "#/wiki"]], repo) +
    `<button class="btn btn-ghost btn-sm wk-back" id="wk-back">← ${esc(t("wk.back"))}</button>
     <div id="wk-doc">${skel(3)}</div>`;
  $("#wk-back").onclick = () => { location.hash = "#/wiki"; };
  try {
    const d = await api("/wiki?repo=" + encodeURIComponent(repo));
    setConn("ok");
    if (d.available === false) {
      $("#wk-doc").innerHTML = panel(t("wk.repo"), esc(repo),
        `<div class="e-hint">${esc(t("wk.unavailable"))}</div>`);
      return;
    }
    if (d.generated && d.pages && d.pages.length) {
      _wikiDoc = d;
      renderWikiDoc();
    } else {
      renderWikiCta(d);
    }
  } catch (e) {
    setConn("err");
    $("#wk-doc").innerHTML = errBox(t("err.generic"));
  }
}

function renderWikiCta(d) {
  const host = $("#wk-doc"); if (!host) return;
  const st = d.stats || {};
  host.innerHTML =
    `<div class="panel wk-cta">
      <div class="wk-cta-title">${esc(d.repo || _wikiRepo)}</div>
      <div class="wk-cta-sub">${esc(t("wk.cta_sub", {
        files: fmtNum(st.file_count || 0), dirs: fmtNum(st.dir_count || 0) }))}</div>
      <button class="btn" id="wk-cta-gen">${t("wk.generate")}</button>
    </div>`;
  $("#wk-cta-gen").onclick = ev => wikiGeneratePage(d.repo || _wikiRepo, ev.target);
}

async function wikiGeneratePage(repo, btn) {
  if (_wikiBusy) return;
  _wikiBusy = true;
  const old = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = t("wk.generating"); }
  try {
    const d = await fetch(API + "/wiki/generate", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ repo: repo || "local" }),
    }).then(r => r.json());
    if (d.ok && d.pages) {
      toast(t("wk.generated"), "ok");
      _wikiDoc = d; _wikiPage = 0;
      const r = _wikiRepos.find(x => x.name === repo || x.local);
      if (r) { r.has_wiki = true; r.wiki_updated_at = d.updated_at; r.wiki_pages = d.pages.length; r.wiki_generator = d.generator; }
      renderWikiDoc();
    } else {
      toast(d.error || t("set.save_fail"), "err");
      if (btn) { btn.disabled = false; btn.textContent = old; }
    }
  } catch (e) {
    toast(t("set.save_fail"), "err");
    if (btn) { btn.disabled = false; btn.textContent = old; }
  }
  _wikiBusy = false;
}

function mdInline(s) {
  return esc(s)
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*\n]+)\*/g, "<em>$1</em>")
    .replace(/\[([^\]\n]+)\]\((https?:[^)\s]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
}

let _mdHn = 0;
function pageHeadings(md) {
  const out = [];
  let inCode = false;
  for (const line of String(md || "").split("\n")) {
    if (/^```/.test(line)) { inCode = !inCode; continue; }
    if (inCode) continue;
    const m = line.match(/^(#{2,3})\s+(.*)$/);
    if (m) out.push({ id: "wk-h" + (out.length + 1), lvl: m[1].length,
                      text: m[2].replace(/[*`]/g, "").trim() });
  }
  return out;
}

function mdHtml(src) {
  _mdHn = 0;
  const lines = String(src || "").replace(/\r\n/g, "\n").split("\n");
  let html = "", inCode = false, codeBuf = [], listTag = null, tbl = null;
  const closeList = () => { if (listTag) { html += `</${listTag}>`; listTag = null; } };
  const closeTable = () => {
    if (!tbl) return;
    html += "<table class=\"tbl\"><thead><tr>" +
      tbl.head.map(c => `<th>${mdInline(c.trim())}</th>`).join("") +
      "</tr></thead><tbody>" +
      tbl.rows.map(r => "<tr>" + r.map(c => `<td>${mdInline(c.trim())}</td>`).join("") + "</tr>").join("") +
      "</tbody></table>";
    tbl = null;
  };
  for (const raw of lines) {
    const line = raw.replace(/\s+$/, "");
    if (/^```/.test(line)) {
      if (inCode) { html += `<pre><code>${esc(codeBuf.join("\n"))}</code></pre>`; codeBuf = []; inCode = false; }
      else { closeList(); closeTable(); inCode = true; }
      continue;
    }
    if (inCode) { codeBuf.push(raw); continue; }
    if (/^\|.*\|\s*$/.test(line)) {
      closeList();
      const cells = line.slice(1, -1).split("|").map(c => c.trim());
      if (cells.every(c => /^:?-{2,}:?$/.test(c))) continue; // separator row
      if (!tbl) tbl = { head: cells, rows: [] };
      else tbl.rows.push(cells);
      continue;
    }
    closeTable();
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) {
      closeList();
      const lvl = h[1].length;
      const anchor = (lvl === 2 || lvl === 3) ? ` id="wk-h${++_mdHn}"` : "";
      html += `<h${lvl}${anchor}>${mdInline(h[2])}</h${lvl}>`; continue;
    }
    const li = line.match(/^\s*[-*]\s+(.*)$/);
    if (li) {
      closeTable();
      if (listTag !== "ul") { closeList(); html += "<ul>"; listTag = "ul"; }
      html += `<li>${mdInline(li[1])}</li>`; continue;
    }
    const oli = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (oli) {
      closeTable();
      if (listTag !== "ol") { closeList(); html += "<ol>"; listTag = "ol"; }
      html += `<li>${mdInline(oli[1])}</li>`; continue;
    }
    closeList();
    if (!line.trim()) { html += ""; continue; }
    if (/^>\s?/.test(line)) { html += `<blockquote>${mdInline(line.replace(/^>\s?/, ""))}</blockquote>`; continue; }
    if (/^---+\s*$/.test(line)) { html += "<hr>"; continue; }
    if (/^sources?:/i.test(line.trim())) { html += `<p class="wk-src">${mdInline(line)}</p>`; continue; }
    html += `<p>${mdInline(line)}</p>`;
  }
  if (inCode) html += `<pre><code>${esc(codeBuf.join("\n"))}</code></pre>`;
  closeList(); closeTable();
  return html;
}

function renderWikiDoc() {
  const host = $("#wk-doc"); if (!host || !_wikiDoc) return;
  const d = _wikiDoc;
  const pages = d.pages || [];
  _wikiPage = Math.min(_wikiPage, Math.max(0, pages.length - 1));
  const ago = fmtAgo(d.updated_at || d.generated_at);
  const badges = [
    d.gitnexus_indexed ? `<span class="st st-run">${esc(t("wk.gnx"))}</span>` : "",
    d.codegraph_indexed ? `<span class="st st-idle">${esc(t("wk.cgx"))}</span>` : "",
    `<span class="st st-idle">${esc(d.generator === "llm" ? t("wk.gen_ai") : t("wk.structural"))}</span>`,
  ].filter(Boolean).join(" ");
  const pg = pages[_wikiPage] || { title: "", content: "" };
  const heads = pageHeadings(pg.content);
  host.innerHTML =
    `<div class="wk-doc-head">
       <div>
         <div class="wk-doc-title">${esc(d.repo || _wikiRepo)}</div>
         <div class="wk-doc-sub">${ago ? esc(t("wk.updated", { ago })) : ""} ${badges}</div>
       </div>
       <button class="btn btn-sm" id="wk-sync">${t("wk.sync")}</button>
     </div>
     <div class="wk-layout">
       <nav class="wk-toc" aria-label="${esc(t("wk.pages"))}">
         <div class="wk-toc-title">${esc(t("wk.pages"))}</div>
         <input id="wk-pg-q" class="wk-pg-q" type="search" placeholder="${esc(t("wk.search_pages"))}" aria-label="${esc(t("wk.search_pages"))}">
         <div id="wk-pg-list">
           ${pages.map((p, i) => `<a href="#" data-pg="${i}" class="${i === _wikiPage ? "on" : ""}">${esc(p.title)}</a>`).join("")}
         </div>
       </nav>
       <article class="wk-page" id="wk-page">${
         new RegExp("^#\\s+" + String(pg.title || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "i").test((pg.content || "").trim())
           ? "" : `<div class="wk-page-title">${esc(pg.title)}</div>`
       }${mdHtml(pg.content)}</article>
       ${heads.length ? `<aside class="wk-onpage" aria-label="${esc(t("wk.onpage"))}">
         <div class="wk-toc-title">${esc(t("wk.onpage"))}</div>
         ${heads.map(h => `<a href="#${h.id}" data-h="${h.id}" class="${h.lvl === 3 ? "sub" : ""}">${esc(h.text)}</a>`).join("")}
       </aside>` : ""}
     </div>`;
  $("#wk-sync").onclick = ev => wikiGeneratePage(d.repo || _wikiRepo, ev.target);
  const pgq = $("#wk-pg-q");
  if (pgq) pgq.oninput = () => {
    const q = pgq.value.trim().toLowerCase();
    host.querySelectorAll("#wk-pg-list a").forEach(a => {
      a.style.display = !q || a.textContent.toLowerCase().includes(q) ? "" : "none";
    });
  };
  host.querySelectorAll(".wk-toc a[data-pg]").forEach(a => a.onclick = ev => {
    ev.preventDefault();
    _wikiPage = Number(a.dataset.pg);
    renderWikiDoc();
  });
  host.querySelectorAll(".wk-onpage a").forEach(a => a.onclick = ev => {
    ev.preventDefault();
    const el = document.getElementById(a.dataset.h);
    if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
  });
}
