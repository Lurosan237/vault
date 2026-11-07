// vault — scouting desk UI. Vanilla JS, no build step.
// Everything that came from the web (titles, summaries, URLs) is untrusted:
// it only reaches the DOM through esc()/safeUrl().

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const main = $("#main");

const TOKEN = (() => {
  const t = $('meta[name="vault-token"]')?.content || "";
  return t.startsWith("__") ? "" : t;
})();

// ---------- helpers -------------------------------------------------------

async function api(path, { method = "GET", body } = {}) {
  const headers = { Accept: "application/json" };
  if (TOKEN) headers["X-Vault-Token"] = TOKEN;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const r = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!r.ok) {
    let detail = r.statusText;
    try { detail = (await r.json()).detail || detail; } catch { /* not json */ }
    const err = new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    err.status = r.status;
    throw err;
  }
  return r.json();
}

const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ESC[c]);

function safeUrl(u) {
  try {
    const url = new URL(u);
    return url.protocol === "http:" || url.protocol === "https:" ? url.href : "#";
  } catch { return "#"; }
}
function domain(u) {
  try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return ""; }
}

// Tiny, safe markdown: escape first, then **bold**, `code`, and #12 refs.
function md(s) {
  return esc(s)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/(^|[\s(])#(\d+)\b/g, '$1<a class="idref" data-ref="$2">#$2</a>')
    .replace(/\n{2,}/g, "</p><p class=\"lede\">")
    .replace(/\n/g, "<br>");
}

function parseTime(s) {
  if (!s) return null;
  const iso = s.includes("T") ? s : s.replace(" ", "T");
  return new Date(/Z|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + "Z");
}
function ago(s) {
  const d = parseTime(s);
  if (!d || isNaN(d)) return "—";
  const m = Math.round((Date.now() - d) / 60000);
  if (m < 1) return "just now";
  if (m < 60) return `${m}m ago`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h}h ago`;
  const days = Math.round(h / 24);
  return days < 14 ? `${days}d ago` : d.toLocaleDateString();
}
function longDate(s) {
  const d = parseTime(s);
  return d && !isNaN(d)
    ? d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })
    : "";
}

const SOURCE_LABEL = {
  github_trending: "GitHub", hackernews: "Hacker News", devto: "dev.to",
  telegram: "Telegram", manual: "you", feeds: "RSS feeds",
};
// explore:<subject> finds read as "explore · <subject>"
const sourceLabel = (s) => SOURCE_LABEL[s] ||
  (s?.startsWith("n8n:") ? s.replace("n8n:", "n8n · ") : s?.startsWith("feed:") ? s.slice(5) : s?.startsWith("explore:") ? s.replace("explore:", "explore · ") : s);
// "dev.to · dev.to" says nothing twice; only show the domain when it adds something.
const showDomain = (i) => {
  const d = domain(i.url), l = sourceLabel(i.source).toLowerCase();
  return d && !(d === l || (i.source === "github_trending" && d === "github.com"));
};
const sourceAndDomain = (i) => sourceLabel(i.source) + (showDomain(i) ? ` · ${domain(i.url)}` : "");
const SIZE_LABEL = { weekend: "weekend", month: "a month", long_haul: "long haul" };
const DECISION_LABEL = { recreate: "Recreating", build_new: "Building new", skip: "Skipped" };
const analystLabel = (a) => (a === "claude-scheduled" ? "Claude · daily review" : a);
const tier = (r) => (r == null ? "none" : r >= 8 ? "hot" : r >= 4 ? "mid" : "low");

let toastTimer;
function toast(msg, action) {
  const t = $("#toast");
  t.innerHTML = `<span>${esc(msg)}</span>`;
  if (action) {
    const b = document.createElement("button");
    b.textContent = action.label;
    b.onclick = () => { t.classList.remove("show"); action.run(); };
    t.append(b);
  }
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), action ? 6000 : 3200);
}

function store(key, val) {
  try {
    if (val === undefined) return localStorage.getItem(key);
    if (val === null) localStorage.removeItem(key); else localStorage.setItem(key, val);
  } catch { return null; }
}

// ---------- theme ---------------------------------------------------------

function applyTheme(t) {
  if (t) document.documentElement.dataset.theme = t;
  else delete document.documentElement.dataset.theme;
}
function toggleTheme() {
  const cur = document.documentElement.dataset.theme ||
    (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  const next = cur === "dark" ? "light" : "dark";
  applyTheme(next);
  store("vault-theme", next);
}
applyTheme(store("vault-theme"));
$("#theme-toggle").onclick = toggleTheme;

// ---------- status rail ---------------------------------------------------

let STATUS = null;
async function refreshStatus() {
  try {
    STATUS = await api("/api/status");
  } catch (e) {
    setSignal("sig-api", "bad", "down");
    return;
  }
  setSignal("sig-api", "ok", `:${STATUS.api.port}`);
  setSignal("sig-n8n", STATUS.n8n.reachable ? "ok" : "warn", STATUS.n8n.reachable ? "on" : "off");
  const b = STATUS.last_briefing;
  setSignal("sig-review", b ? (Date.now() - parseTime(b.created_at) < 36e5 * 30 ? "ok" : "warn") : "", b ? ago(b.created_at) : "none");
  // Only reviewed finds worth a look; unread and low scorers don't nag.
  const badge = $("#badge-inbox");
  badge.hidden = !STATUS.attention;
  badge.textContent = STATUS.attention;
  badge.title = `${STATUS.attention} reviewed finds scored ${STATUS.attention_min_relevance}+ waiting for a decision`;
}
function setSignal(id, cls, text) {
  const el = $("#" + id);
  el.className = "signal " + (cls || "");
  $("em", el).textContent = text;
}

// ---------- finding card --------------------------------------------------

function cardHTML(it) {
  const a = it.analysis;
  const r = a?.relevance;
  const meter = Array.from({ length: 10 }, (_, i) => `<i class="${r != null && i < r ? "on" : ""}"></i>`).join("");
  const size = a?.size || it.meta?.suggested_size;
  const tags = (it.tags || []).filter((t) => !t.includes(":")).slice(0, 3);
  const stars = (it.tags || []).find((t) => /^(stars|pts|reactions):/.test(t));
  return `
  <article class="card ${tier(r)} ${it.decision ? "decided" : ""}" id="item-${it.id}" data-id="${it.id}" tabindex="-1">
    <div class="score ${r == null ? "none" : ""}">
      <span class="n">${r ?? "–"}</span><span class="of">${r == null ? "UNREAD" : "/ 10"}</span>
      ${r != null ? `<span class="meter">${meter}</span>` : ""}
    </div>
    <div class="body">
      <div class="card-head">
        <h3><a href="${esc(safeUrl(it.url))}" target="_blank" rel="noopener noreferrer">${esc(it.title)}</a></h3>
        <span class="card-id">#${it.id}</span>
      </div>
      <div class="meta">
        <span class="tag">${esc(sourceLabel(it.source))}</span>
        ${showDomain(it) ? `<span>${esc(domain(it.url))}</span>` : ""}
        ${stars ? `<span>${esc(stars.replace(":", " "))}</span>` : ""}
        ${size ? `<span class="size">${esc(SIZE_LABEL[size] || size)}</span>` : ""}
        ${tags.map((t) => `<span>${esc(t)}</span>`).join("")}
      </div>
      ${a ? `
        <p class="what">${esc(a.summary)}</p>
        ${a.why_it_matters ? `<p class="why">${esc(a.why_it_matters)}</p>` : ""}
        ${a.recreate_idea || a.new_idea ? `
          <div class="ideas">
            ${a.recreate_idea ? `<div class="idea recreate"><h4>↻ Recreate it</h4>${esc(a.recreate_idea)}</div>` : ""}
            ${a.new_idea ? `<div class="idea new"><h4>✦ Build something new</h4>${esc(a.new_idea)}</div>` : ""}
          </div>` : ""}
      ` : `
        ${it.description ? `<p class="what">${esc(it.description)}</p>` : ""}
        <p class="pending-note">Not reviewed yet — the next daily review will read it.</p>
      `}
      ${it.status === "expired" && !it.decision ? `<p class="pending-note">Expired undecided — still yours to decide if it's worth it.</p>` : ""}
      <div class="actions">${actionsHTML(it)}</div>
    </div>
  </article>`;
}

function actionsHTML(it) {
  if (it.decision) {
    const proj = it.project_id ? ` <a href="#/projects" title="Open projects">→ project #${it.project_id}</a>` : "";
    return `
      <span class="stamp ${esc(it.decision)}">${esc(DECISION_LABEL[it.decision] || it.decision)}${proj}</span>
      ${it.decision_note ? `<span class="muted">“${esc(it.decision_note)}”</span>` : ""}
      <button class="btn ghost small" data-act="reopen">Undo <kbd>U</kbd></button>`;
  }
  return `
    <button class="btn primary" data-act="recreate">↻ Recreate <kbd>R</kbd></button>
    <button class="btn accent" data-act="build_new">✦ Build new <kbd>N</kbd></button>
    <button class="btn" data-act="skip">Skip <kbd>S</kbd></button>
    <input class="input note-input" placeholder="note for next time (optional)" maxlength="300" aria-label="Decision note">`;
}

// Cards keep their item data so actions can re-render them in place.
const ITEMS = new Map();
function registerItems(items) { items.forEach((i) => ITEMS.set(i.id, i)); }

async function act(card, action) {
  const id = Number(card.dataset.id);
  const note = $(".note-input", card)?.value.trim() || null;
  try {
    let it;
    if (action === "reopen") {
      it = await api(`/api/inbox/${id}/reopen`, { method: "POST" });
      toast(`#${id} is back in the queue`);
    } else {
      const res = await api(`/api/inbox/${id}/decision`, { method: "POST", body: { decision: action, note } });
      it = await api(`/api/inbox/${id}`);
      const msg = action === "skip" ? `Skipped #${id}` : `${DECISION_LABEL[action]} → project #${res.project_id}`;
      toast(msg, { label: "Undo", run: () => act($(`#item-${id}`) || card, "reopen") });
    }
    ITEMS.set(id, it);
    const fresh = document.createRange().createContextualFragment(cardHTML(it)).firstElementChild;
    card.replaceWith(fresh);
    if (action !== "reopen") focusNext(fresh); else setFocus(fresh);
    refreshStatus();
  } catch (e) {
    toast(`Couldn't save: ${e.message}`);
  }
}

main.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-act]");
  if (btn) {
    const card = btn.closest(".card");
    if (card) act(card, btn.dataset.act);
    return;
  }
  const ref = e.target.closest(".idref");
  if (ref) {
    const card = $(`#item-${ref.dataset.ref}`);
    if (card) { $$(".also").forEach((d) => d.open = d.open || d.contains(card)); setFocus(card); }
  }
});

// ---------- keyboard ------------------------------------------------------

let focused = null;
function setFocus(card, { scroll = true } = {}) {
  if (!card) return;
  focused?.classList.remove("focus");
  focused = card;
  card.classList.add("focus");
  if (scroll) card.scrollIntoView({ block: "nearest", behavior: "smooth" });
}
function visibleCards() {
  return $$(".card", main).filter((c) => c.offsetParent !== null);
}
function focusNext(from) {
  const cards = visibleCards();
  const i = cards.indexOf(from);
  const next = cards.slice(i + 1).find((c) => !c.classList.contains("decided")) || cards[i + 1];
  if (next) setFocus(next);
}

document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName);
  if (typing) {
    if (e.key === "Escape") document.activeElement.blur();
    return;
  }
  const cards = visibleCards();
  const k = e.key.toLowerCase();
  if (k === "t") return toggleTheme();
  if (k === "1") return (location.hash = "#/briefing");
  if (k === "2") return (location.hash = "#/inbox");
  if (k === "3") return (location.hash = "#/explore");
  if (k === "4") return (location.hash = "#/projects");
  if (k === "5") return (location.hash = "#/studio");
  if (k === "6") return (location.hash = "#/desk");
  if (!cards.length) return;
  const i = cards.indexOf(focused);
  if (k === "j" || e.key === "ArrowDown" && i >= 0) { e.preventDefault(); setFocus(cards[Math.min(i + 1, cards.length - 1)]); }
  else if (k === "k" || e.key === "ArrowUp" && i >= 0) { e.preventDefault(); setFocus(cards[Math.max(i - 1, 0)]); }
  else if (!focused || !main.contains(focused)) return;
  else if (k === "r" && !focused.classList.contains("decided")) act(focused, "recreate");
  else if (k === "n" && !focused.classList.contains("decided")) act(focused, "build_new");
  else if (k === "s" && !focused.classList.contains("decided")) act(focused, "skip");
  else if (k === "u" && focused.classList.contains("decided")) act(focused, "reopen");
  else if (k === "o") $("h3 a", focused)?.click();
  else if (k === "e") { e.preventDefault(); $(".note-input", focused)?.focus(); }
});

const KEYS = `<p class="keys"><kbd>J</kbd><kbd>K</kbd> move · <kbd>R</kbd> recreate · <kbd>N</kbd> build new · <kbd>S</kbd> skip · <kbd>E</kbd> note · <kbd>U</kbd> undo · <kbd>O</kbd> open · <kbd>1</kbd>–<kbd>6</kbd> pages · <kbd>T</kbd> theme</p>`;

// ---------- views ---------------------------------------------------------

async function viewBriefing(id) {
  const list = (await api("/api/briefings")).briefings;
  if (!list.length) return emptyBriefing();
  let b;
  try { b = await api(id ? `/api/briefings/${id}` : "/api/briefings/latest"); }
  catch (e) { if (e.status === 404) return (location.hash = "#/briefing"); throw e; }
  registerItems(b.items);
  const open = b.items.filter((i) => !i.decision).length;
  const worth = b.items.filter((i) => (i.analysis?.relevance ?? 0) >= 4);
  const TOP = 5;
  const main_ = worth.slice(0, TOP);
  const more = worth.slice(TOP);
  const low = b.items.filter((i) => (i.analysis?.relevance ?? 0) < 4);

  main.innerHTML = `
    <header class="masthead">
      <div>
        <div class="kicker"><b>Briefing №${b.id}</b><span>${esc(longDate(b.created_at))}</span><span>${esc(analystLabel(b.analyst))}</span><span>${b.items.length} finds · ${open} to decide</span></div>
        <h1 class="headline">${esc(b.title)}</h1>
      </div>
      <div class="masthead-tools">
        <select id="pick-briefing" aria-label="Choose briefing">
          ${list.map((x) => `<option value="${x.id}" ${x.id === b.id ? "selected" : ""}>№${x.id} · ${esc(longDate(x.created_at))}</option>`).join("")}
        </select>
      </div>
    </header>
    ${b.summary ? `<p class="lede">${md(b.summary)}</p>` : ""}
    ${b.themes.length ? `<div class="themes">${b.themes.map((t, i) => `
      <button class="theme" data-theme-i="${i}">
        <small>${(t.item_ids || []).length} FINDS</small>
        <b>${esc(t.name)}</b><span>${esc(t.note || "")}</span>
      </button>`).join("")}</div>` : ""}
    <hr class="rule double">
    <div class="section-label">Top ${Math.min(TOP, main_.length) || ""} picks</div>
    <div class="cards" id="main-cards">${main_.map(cardHTML).join("") || `<p class="muted">Nothing scored 4 or higher in this batch.</p>`}</div>
    ${more.length ? `
      <details class="also"><summary>More worth a look · ${more.length}</summary>
        <div class="cards">${more.map(cardHTML).join("")}</div>
      </details>` : ""}
    ${low.length ? `
      <details class="also"><summary>Low relevance · ${low.length} (expire on their own)</summary>
        <div class="cards">${low.map(cardHTML).join("")}</div>
      </details>` : ""}
    ${KEYS}`;

  $("#pick-briefing").onchange = (e) => (location.hash = `#/briefing/${e.target.value}`);
  let activeTheme = null;
  $$(".theme", main).forEach((btn) => btn.onclick = () => {
    const i = Number(btn.dataset.themeI);
    activeTheme = activeTheme === i ? null : i;
    $$(".theme", main).forEach((x) => x.classList.toggle("on", Number(x.dataset.themeI) === activeTheme));
    const ids = activeTheme == null ? null : new Set(b.themes[i].item_ids || []);
    $$(".card", main).forEach((c) => c.hidden = ids ? !ids.has(Number(c.dataset.id)) : false);
    if (ids) $$(".also").forEach((d) => d.open = true);
  });
  const first = $$(".card", main).find((c) => !c.classList.contains("decided"));
  if (first) setFocus(first, { scroll: false });
}

function emptyBriefing() {
  const c = STATUS?.inbox || { new: 0, analyzed: 0 };
  main.innerHTML = `
    <div class="kicker"><b>Briefing</b><span>nothing yet</span></div>
    <h1 class="headline">No briefing yet.</h1>
    <div class="empty">
      <h2>The first review hasn't run.</h2>
      <p>Every morning at 8:00 Claude reads what's in your inbox — ${c.new} waiting right now — and writes a briefing here: what each find is, why it matters to you, and how you could recreate it or build something new from it.</p>
      <p class="muted">Run it now from the Scheduled sidebar in the Claude app, or keep collecting until tomorrow.</p>
      <a class="btn" href="#/inbox" style="margin-top:12px">Open the inbox</a>
    </div>`;
}

const INBOX_FILTERS = [
  ["waiting", "Waiting"], ["analyzed", "Reviewed"], ["new", "Unread"], ["decided", "Decided"],
  ["expired", "Expired"], ["all", "All"],
];
let inboxState = { filter: "waiting", source: "", q: "" };

async function viewInbox() {
  const { items, counts } = await api("/api/inbox?limit=500");
  registerItems(items);
  const sources = [...new Set(items.map((i) => i.source))].sort();
  const n = {
    waiting: counts.new + counts.analyzed, analyzed: counts.analyzed, new: counts.new,
    decided: counts.decided, expired: counts.expired, all: items.length,
  };

  main.innerHTML = `
    <div class="kicker"><b>Inbox</b><span>everything found, waiting for you</span></div>
    <h1 class="page-title">${STATUS ? `${STATUS.attention} worth a look` : `${n.waiting} waiting`}</h1>
    ${STATUS ? `<p class="muted" style="margin:0">${n.waiting} waiting in all · ${counts.new} not reviewed yet · low scorers expire on their own</p>` : ""}
    <form class="drop" id="drop">
      <input class="input" name="url" type="url" required placeholder="Drop a link you found — it joins the next review" aria-label="URL to add">
      <button class="btn primary" type="submit">Add</button>
    </form>
    <div class="toolbar">
      <div class="seg" role="tablist">${INBOX_FILTERS.map(([k, l]) =>
        `<button data-f="${k}" class="${inboxState.filter === k ? "on" : ""}">${l}<span class="c">${n[k]}</span></button>`).join("")}</div>
      <select id="src" aria-label="Source"><option value="">All sources</option>${sources.map((s) =>
        `<option value="${esc(s)}" ${inboxState.source === s ? "selected" : ""}>${esc(sourceLabel(s))}</option>`).join("")}</select>
      <input class="input grow" id="q" placeholder="Search titles, links, summaries" value="${esc(inboxState.q)}">
    </div>
    <div class="rows" id="rows"></div>
    ${KEYS}`;

  const draw = () => {
    const q = inboxState.q.toLowerCase();
    const shown = items.filter((i) => {
      const f = inboxState.filter;
      if (f === "waiting" && !["new", "analyzed"].includes(i.status)) return false;
      if (f !== "waiting" && f !== "all" && i.status !== f) return false;
      if (inboxState.source && i.source !== inboxState.source) return false;
      if (q && !`${i.title} ${i.url} ${i.analysis?.summary || ""}`.toLowerCase().includes(q)) return false;
      return true;
    });
    $("#rows").innerHTML = shown.map((i) => {
      const r = i.analysis?.relevance;
      return `<div class="row" data-row="${i.id}">
        <span class="r ${tier(r)}">${r ?? "·"}</span>
        <span><span class="t">${esc(i.title)}</span><br><span class="s">${esc(sourceAndDomain(i))} · ${esc(ago(i.created_at))}</span></span>
        <span class="st ${esc(i.decision || "")}">${esc(i.decision ? DECISION_LABEL[i.decision] : { new: "unread", analyzed: "reviewed", expired: "expired" }[i.status] || i.status)}</span>
      </div>`;
    }).join("") || `<p class="muted" style="padding:16px 4px">Nothing here.</p>`;
  };
  draw();

  $$(".seg button", main).forEach((b) => b.onclick = () => { inboxState.filter = b.dataset.f; viewInbox(); });
  $("#src").onchange = (e) => { inboxState.source = e.target.value; draw(); };
  $("#q").oninput = (e) => { inboxState.q = e.target.value; draw(); };
  $("#rows").onclick = (e) => {
    const row = e.target.closest(".row");
    if (!row) return;
    const open = row.nextElementSibling?.classList.contains("row-detail");
    $$(".row-detail", main).forEach((d) => d.remove());
    if (open) return;
    const it = ITEMS.get(Number(row.dataset.row));
    row.insertAdjacentHTML("afterend", `<div class="row-detail">${cardHTML(it)}</div>`);
    setFocus(row.nextElementSibling.firstElementChild);
  };
  $("#drop").onsubmit = async (e) => {
    e.preventDefault();
    const url = e.target.url.value.trim();
    try {
      const r = await api("/api/inbox", { method: "POST", body: { url, source: "manual" } });
      toast(r.added.length ? `Added #${r.added[0].id} — it joins the next review` : r.duplicates.length ? "Already in the inbox (or a project)" : r.errors[0]);
      if (r.added.length) { refreshStatus(); viewInbox(); }
    } catch (err) { toast(`Couldn't add: ${err.message}`); }
  };
}

const COLS = [
  ["backlog", "Backlog"], ["active", "Active"], ["paused", "Paused"], ["done", "Done"],
];
const SIZE_HELP = {
  weekend: "a quick win", month: "a real project", long_haul: "the big bet",
};

const baseName = (path) => String(path || "").split(/[\\/]/).pop();
const EVENT_LABEL = {
  progress: "progress", status: "status", note: "note", kickoff: "kickoff",
  session: "linked", post_request: "post",
};
const LIVE_MINUTES = 10;
const isLive = (ev) => ev && ev.actor === "claude" && Date.now() - parseTime(ev.created_at) < LIVE_MINUTES * 60000;
let projectsPoll;
let projectsSnapshot = "";
const openTimelines = new Set();

async function viewProjects({ quiet = false } = {}) {
  clearTimeout(projectsPoll);
  const data = await api("/api/projects");
  const snap = JSON.stringify(data);
  // Live refresh: poll quietly, redraw only when something changed.
  const schedule = () => {
    projectsPoll = setTimeout(() => {
      if (location.hash.startsWith("#/projects")) viewProjects({ quiet: true }).catch(() => {});
    }, 8000);
  };
  if (quiet && snap === projectsSnapshot) return schedule();
  projectsSnapshot = snap;

  const { projects, mix, kickoff_on_start: kickoffOnStart } = data;
  const byStatus = (s) => projects.filter((p) => p.status === s || (s === "backlog" && p.status === "candidate"));
  const gaps = ["weekend", "month", "long_haul"].filter((s) => !mix[s]);
  const live = projects.filter((p) => isLive(p.last_event)).length;
  const scrollY = window.scrollY;

  main.innerHTML = `
    <div class="kicker"><b>Projects</b><span>what you're actually building</span>${live ? `<span class="live-tag"><i></i>Claude working on ${live}</span>` : ""}</div>
    <h1 class="page-title">${byStatus("active").length} active · ${byStatus("backlog").length} in the backlog</h1>
    <div class="mix">${["weekend", "month", "long_haul"].map((s) => `
      <div class="mix-cell ${mix[s] ? "" : "gap"}">
        <div class="l">${esc(SIZE_LABEL[s])}</div><div class="n">${mix[s] || 0}</div><div class="d">${SIZE_HELP[s]}</div>
      </div>`).join("")}</div>
    <p class="mix-hint">${gaps.length ? `Keep one of each size going. Missing: <strong>${gaps.map((g) => SIZE_LABEL[g]).join(", ")}</strong>.` : "Nice mix — one quick win, one real project, one big bet."}</p>
    <div class="board">${COLS.map(([s, l]) => {
      const ps = byStatus(s);
      return `<section class="col ${s}"><h3>${l}<span>${ps.length}</span></h3>
        <div class="pcards">${ps.map(pcardHTML).join("") || `<div class="col-empty">—</div>`}</div></section>`;
    }).join("")}</div>`;
  if (quiet) window.scrollTo(0, scrollY);
  openTimelines.forEach((id) => loadTimeline(id));

  $(".board", main).onclick = async (e) => {
    const head = e.target.closest("[data-timeline]");
    if (head) {
      const id = Number(head.dataset.timeline);
      if (openTimelines.has(id)) { openTimelines.delete(id); $(`#tl-${id}`)?.replaceChildren(); }
      else { openTimelines.add(id); loadTimeline(id); }
      return;
    }
    const b = e.target.closest("[data-p]");
    if (!b) return;
    const id = Number(b.closest(".pcard").dataset.pid);
    const p = projects.find((x) => x.id === id);
    const body = {};
    const a = b.dataset.p;
    if (a === "start" || a === "resume" || a === "reopen") body.status = "active";
    if (a === "pause") body.status = "paused";
    if (a === "done") body.status = "done";
    if (a === "archive") body.status = "archived";
    if (a === "plus") body.progress = Math.min(100, p.progress + 10);
    if (a === "minus") body.progress = Math.max(0, p.progress - 10);
    try {
      if (a === "claude") return openInClaude(id);
      if (a === "claude-new") return openInClaude(id, { fresh: true });
      await api(`/api/projects/${id}`, { method: "POST", body });
      if (a === "start" && kickoffOnStart) return openInClaude(id);
      if (a === "archive") toast(`Archived #${id}`, { label: "Undo", run: async () => { await api(`/api/projects/${id}`, { method: "POST", body: { status: p.status } }); viewProjects(); } });
      viewProjects();
    } catch (err) { toast(`Couldn't update: ${err.message}`); }
  };
  $$(".board select", main).forEach((sel) => sel.onchange = async () => {
    const id = Number(sel.closest(".pcard").dataset.pid);
    await api(`/api/projects/${id}`, { method: "POST", body: { size: sel.value } });
    viewProjects();
  });
  schedule();
}

async function loadTimeline(id) {
  const box = $(`#tl-${id}`);
  if (!box) return;
  const { events } = await api(`/api/projects/${id}/events`);
  box.innerHTML = events.length ? `<ol class="timeline">${events.map((ev) => `
    <li class="${esc(ev.actor)}"><span class="who">${ev.actor === "claude" ? "Claude" : "You"}</span>
      <span class="what"><b>${esc(EVENT_LABEL[ev.kind] || ev.kind)}</b> ${esc(ev.text)}</span>
      <span class="when">${esc(ago(ev.created_at))}</span></li>`).join("")}</ol>`
    : `<p class="hint">Nothing yet. Progress, notes and posts from Claude show up here as they happen.</p>`;
}

async function openInClaude(id, { fresh = false } = {}) {
  try {
    const r = await api(`/api/projects/${id}/kickoff${fresh ? "?new=1" : ""}`, { method: "POST" });
    if (r.mode === "continue") {
      if (r.opened) toast("Opening your chat for this project in Claude");
      else toast("Couldn't open Claude automatically", { label: "Open chat", run: () => (location.href = r.url) });
    } else if (r.opened) {
      toast(`Opening Claude Code in ${baseName(r.workspace)} — confirm the folder in the Claude app`);
    } else {
      toast("Couldn't open Claude automatically", { label: "Open link", run: () => (location.href = r.url) });
    }
  } catch (e) { toast(`Couldn't open Claude: ${e.message}`); }
  viewProjects();
}

function pcardHTML(p) {
  const src = (p.notes || "").match(/inspired by (\S+)/)?.[1];
  const btn = (a, l, cls = "") => `<button class="btn small ${cls}" data-p="${a}">${l}</button>`;
  // Linked to a Claude chat → continue it; otherwise offer to start one.
  const claude = p.claude_session
    ? btn("claude", "Continue in Claude", "accent") + btn("claude-new", "New chat", "ghost")
    : btn("claude", "Open in Claude", "accent");
  const actions = {
    backlog: btn("start", "Start", "primary") + btn("archive", "Archive"),
    candidate: btn("start", "Start", "primary") + btn("archive", "Archive"),
    active: claude + btn("minus", "−10%") + btn("plus", "+10%") + btn("pause", "Pause") + btn("done", "Done", "primary"),
    paused: btn("resume", "Resume") + btn("archive", "Archive"),
    done: btn("reopen", "Reopen"),
  }[p.status] || "";
  const ev = p.last_event;
  return `<article class="pcard ${isLive(ev) ? "live" : ""}" data-pid="${p.id}">
    <h4 data-timeline="${p.id}" title="Show activity">${esc(p.title)}</h4>
    <div class="pm">#${p.id} · ${p.size ? esc(SIZE_LABEL[p.size] || p.size) : `<select aria-label="Set size" style="padding:1px 4px;font-size:11.5px"><option value="">set size…</option>${Object.entries(SIZE_LABEL).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select>`}${src ? ` · <a href="${esc(safeUrl(src))}" target="_blank" rel="noopener noreferrer">source ↗</a>` : ""}</div>
    ${p.description ? `<p>${esc(p.description)}</p>` : ""}
    ${p.workspace ? `<div class="pm ws" title="${esc(p.workspace)}">▸ ${esc(baseName(p.workspace))}${p.claude_session ? " · linked to Claude" : ""}</div>` : ""}
    ${p.status === "active" ? `<div class="bar" title="${p.progress}%"><i style="width:${Number(p.progress) || 0}%"></i></div>` : ""}
    ${ev ? `<div class="activity" data-timeline="${p.id}"><i></i><span>${ev.actor === "claude" ? "Claude" : "You"} · ${esc(ago(ev.created_at))}</span> ${esc(EVENT_LABEL[ev.kind] || ev.kind)}: ${esc(ev.text.slice(0, 90))}</div>` : ""}
    <div id="tl-${p.id}"></div>
    <div class="pa">${actions}</div>
  </article>`;
}

let scrapePoll;
async function viewDesk() {
  await refreshStatus();
  const s = STATUS;
  if (!s) throw new Error("API unreachable");
  const runs = s.scrape_runs || [];
  const base = `http://${s.api.host}:${s.api.port}`;
  const snippet = `POST ${base}/api/inbox
Content-Type: application/json${s.api.token_required ? "\nX-Vault-Token: <your token>" : ""}

{"items": [{"url": "https://…", "title": "…", "description": "…",
            "source": "n8n:rss", "tags": "ai, tools"}]}`;

  main.innerHTML = `
    <div class="kicker"><b>Desk</b><span>how vault is wired</span><span>v${esc(s.version)}</span></div>
    <h1 class="page-title">The machinery</h1>
    <div class="desk">
      <section class="panel">
        <h3>Daily review</h3>
        <p class="sub">A Claude scheduled task runs every morning at 8:00 (or as soon as the Claude app opens). It scrapes every source and feed, reads every page, and writes the briefing — nothing else needs to be running.</p>
        <dl class="kv">
          <dt>Last briefing</dt><dd>${s.last_briefing ? `№${s.last_briefing.id} · ${esc(ago(s.last_briefing.created_at))} · ${s.last_briefing.n_items} finds` : "none yet"}</dd>
          <dt>Waiting</dt><dd>${s.inbox.new} unread · ${s.inbox.analyzed} reviewed, undecided</dd>
          <dt>Decided</dt><dd>${s.inbox.decided}</dd>
          <dt>Expired</dt><dd>${s.inbox.expired} <span class="muted">· scored ≤3 and undecided for 3 days, or anything after 3 weeks</span></dd>
        </dl>
      </section>
      <section class="panel">
        <h3>Scrape now</h3>
        <p class="sub">Pull fresh finds from the built-in sources into the inbox. Takes 30–60 seconds.</p>
        <div id="scrape-state" class="muted"></div>
        <button class="btn primary" id="scrape-btn">Scrape now</button>
      </section>
      <section class="panel">
        <h3>n8n</h3>
        <p class="sub">${s.n8n.reachable ? "Running. Point any workflow's HTTP Request node at the endpoint below." : "Not running. Start it with <code>n8n\\start-n8n.cmd</code> in the vault folder."}</p>
        <dl class="kv"><dt>Editor</dt><dd><a href="${esc(safeUrl(s.n8n.url))}" target="_blank" rel="noopener noreferrer">${esc(s.n8n.url)}</a></dd>
        <dt>Status</dt><dd>${s.n8n.reachable ? "reachable" : "not reachable"}</dd></dl>
        <pre class="snippet">${esc(snippet)}</pre>
      </section>
      <section class="panel">
        <h3>Sources</h3>
        <p class="sub">Last run per source. Edit <code>config.yaml</code> to turn them on or off.</p>
        <dl class="kv">${Object.entries(s.sources).map(([name, on]) => {
          const r = runs.find((x) => x.source === name);
          return `<dt>${esc(sourceLabel(name))}</dt><dd>${on ? "" : "<span class='muted'>off · </span>"}${r ? `${esc(ago(r.finished_at))} · ${r.candidates_found} fetched, ${r.new_inserted} new${r.error ? ` · <span style="color:var(--bad)">${esc(r.error)}</span>` : ""}` : "never run"}</dd>`;
        }).join("")}</dl>
      </section>
      <section class="panel wide">
        <h3>What you're scouting for</h3>
        <p class="sub">The reviewer scores relevance against these, and against your past decisions. Edit them in <code>config.yaml</code>.</p>
        <div class="chips">${s.interests.map((t) => `<span class="chip">${esc(t)}</span>`).join("")}</div>
        <div class="chips" style="margin-top:8px">${s.blocklist.map((t) => `<span class="chip block">no ${esc(t)}</span>`).join("")}</div>
      </section>
    </div>`;

  const drawScrape = (st) => {
    const el = $("#scrape-state");
    const btn = $("#scrape-btn");
    if (!el) return;
    btn.disabled = st.running;
    btn.textContent = st.running ? "Scraping…" : "Scrape now";
    if (st.running) el.textContent = `Started ${ago(st.started_at)}…`;
    else if (st.error) el.innerHTML = `<span style="color:var(--bad)">Failed: ${esc(st.error)}</span>`;
    else if (st.result) el.textContent = `Last run ${ago(st.finished_at)}: ${st.result.found} found, ${st.result.new} new, ${st.result.duplicates} already known.`;
    else el.textContent = "";
  };
  const poll = async () => {
    clearTimeout(scrapePoll);
    const st = await api("/api/scrape");
    drawScrape(st);
    if (st.running) scrapePoll = setTimeout(poll, 2000);
    else if (st.result) refreshStatus();
  };
  drawScrape(s.scrape);
  if (s.scrape.running) poll();
  $("#scrape-btn").onclick = async () => {
    await api("/api/scrape", { method: "POST" });
    poll();
  };
}

// ---------- studio (LinkedIn) ----------------------------------------------

const DRAFT_STATUS = { draft: "To review", approved: "Ready to post", posted: "Posted", rejected: "Rejected" };
let studioState = { type: "project_milestone", project: "", notes: "" };

async function viewStudio() {
  const st = await api("/api/studio");
  const open = st.drafts.filter((d) => d.status === "draft" || d.status === "approved");
  const done = st.drafts.filter((d) => d.status === "posted" || d.status === "rejected");
  const toReview = open.filter((d) => d.status === "draft").length;
  const v = st.voice;
  const caps = st.caps;
  const instant = st.instant;
  const projOpts = [...st.projects].sort((a, b) =>
    ["active", "backlog", "paused", "done"].indexOf(a.status) - ["active", "backlog", "paused", "done"].indexOf(b.status));

  main.innerHTML = `
    <div class="kicker"><b>Studio</b><span>LinkedIn posts in your voice</span></div>
    <h1 class="page-title">${toReview ? `${toReview} draft${toReview > 1 ? "s" : ""} to review` : open.length ? `${open.length} ready to post` : "Write something"}</h1>

    <div class="strip">
      <div class="strip-cell ${v.samples.length ? "" : "warn"}">
        <div class="l">Voice</div>
        <div class="v">${v.samples.length} sample${v.samples.length === 1 ? "" : "s"}${v.stale ? ` · <a href="#voice" data-jump="voice">re-analyse</a>` : ""}</div>
        <div class="d">${v.samples.length ? (v.profile ? "profile ready" : "not analysed yet") : "add 2–5 of your real posts below"}</div>
      </div>
      <div class="strip-cell">
        <div class="l">Writer</div>
        <div class="v">Claude${instant.ready ? ` + ${esc(instant.backend)}` : ""}</div>
        <div class="d">${instant.ready ? `${esc(instant.backend)} writes instantly; Claude via requests` : "requests are written by Claude — no API key needed"}</div>
      </div>
      <div class="strip-cell ${caps.can_post ? "" : "warn"}">
        <div class="l">Posting</div>
        <div class="v">${caps.posts_today} today · ${caps.posts_this_week} this week</div>
        <div class="d">${caps.can_post ? "you post it yourself: copy &amp; open LinkedIn" : esc(caps.reason)}</div>
      </div>
    </div>

    <section class="composer">
      <div class="section-label">Write a post</div>
      <div class="compose-grid">
        <label class="field"><span>About</span>
          <select id="c-project">
            <option value="">Nothing specific (general post)</option>
            ${projOpts.map((p) => `<option value="${p.id}" ${String(p.id) === studioState.project ? "selected" : ""}>${esc(p.title)} · ${esc(p.status)}</option>`).join("")}
          </select>
        </label>
        <div class="field"><span>Kind of post</span>
          <div class="seg" id="c-type">${Object.entries(st.post_types).map(([k, t]) =>
            `<button type="button" data-t="${k}" class="${studioState.type === k ? "on" : ""}">${esc(t.label)}</button>`).join("")}</div>
          <p class="hint" id="c-guide">${esc(st.post_types[studioState.type].guide)}</p>
        </div>
        <label class="field wide"><span>Your angle <em>— what happened, what broke, what you want to say</em></span>
          <textarea id="c-notes" rows="3" class="input" placeholder="e.g. the scraper was ranking dev.to above everything because of tag spam; fixed it with round-robin. still hate linkedin.">${esc(studioState.notes)}</textarea>
        </label>
      </div>
      <div class="compose-actions">
        <button class="btn primary" id="c-ask">Ask Claude to write it</button>
        <button class="btn" id="c-now" ${instant.ready ? "" : `disabled title="${esc(instant.why || "no instant writer")}"`}>Write now${instant.ready ? ` with ${esc(instant.backend)}` : ""}</button>
        ${projOpts.length ? "" : `<span class="muted">No projects yet — decide on a find (Recreate / Build new) to get one.</span>`}
      </div>
      ${st.requests.length ? `
        <div class="requests">
          ${st.requests.map((r) => `
            <div class="req">
              <span class="pulse"></span>
              <span><b>${esc(r.project_title || "General post")}</b> · ${esc(st.post_types[r.post_type]?.label || r.post_type)}${r.notes ? ` · <span class="muted">“${esc(r.notes.slice(0, 80))}${r.notes.length > 80 ? "…" : ""}”</span>` : ""}</span>
              <span class="muted">waiting ${esc(ago(r.created_at))}</span>
              <button class="btn ghost small" data-cancel="${r.id}">Cancel</button>
            </div>`).join("")}
          <div class="compose-actions">
            <button class="btn primary" id="c-run">Run now</button>
            <span class="hint">Opens Claude in vault's folder with the writer ready — confirm the folder and press Enter. Otherwise Claude writes these with the 8:00 review.</span>
          </div>
        </div>` : ""}
    </section>

    <div class="section-label">Drafts</div>
    <div class="cards" id="drafts">${open.map((d) => draftHTML(d, st.max_chars)).join("") ||
      `<p class="muted">No drafts yet. Ask for one above.</p>`}</div>
    ${done.length ? `
      <details class="also"><summary>History · ${done.length}</summary>
        <div class="cards">${done.map((d) => draftHTML(d, st.max_chars)).join("")}</div>
      </details>` : ""}

    <details class="also voice" id="voice" ${v.samples.length ? "" : "open"}>
      <summary>Your voice · ${v.samples.length} sample${v.samples.length === 1 ? "" : "s"}</summary>
      <div class="voice-body">
        <p class="hint">Real posts you wrote. Every draft is written to sound like these, and every post you approve (with your edits) is added here automatically.</p>
        ${v.profile_summary ? `<pre class="snippet">${esc(v.profile_summary)}</pre>` : ""}
        <div class="compose-actions">
          <button class="btn" id="v-analyze" ${v.samples.length ? "" : "disabled"}>${v.profile ? "Re-analyse voice" : "Analyse voice"}</button>
        </div>
        <textarea id="v-new" rows="5" class="input" placeholder="Paste one of your real posts…"></textarea>
        <div class="compose-actions"><button class="btn primary" id="v-add">Add sample</button></div>
        <div class="samples">${v.samples.map((smp) => `
          <div class="sample">
            <div class="pm">#${smp.id} · ${esc(smp.source)} · ${esc(ago(smp.created_at))}
              <button class="btn ghost small" data-del-sample="${smp.id}">Remove</button></div>
            <p>${esc(smp.content.slice(0, 280))}${smp.content.length > 280 ? "…" : ""}</p>
          </div>`).join("")}</div>
      </div>
    </details>`;

  // composer
  $("#c-type").onclick = (e) => {
    const b = e.target.closest("[data-t]");
    if (!b) return;
    studioState.type = b.dataset.t;
    $$("#c-type button").forEach((x) => x.classList.toggle("on", x === b));
    $("#c-guide").textContent = st.post_types[studioState.type].guide;
  };
  $("#c-project").onchange = (e) => (studioState.project = e.target.value);
  $("#c-notes").oninput = (e) => (studioState.notes = e.target.value);
  const body = () => ({ project_id: studioState.project ? Number(studioState.project) : null, post_type: studioState.type });
  $("#c-ask").onclick = async () => {
    try {
      await api("/api/studio/requests", { method: "POST", body: { ...body(), notes: studioState.notes } });
      studioState.notes = "";
      toast("Queued for Claude — it writes with the 8:00 review, or Run now in the Claude app");
      viewStudio();
    } catch (e) { toast(`Couldn't queue: ${e.message}`); }
  };
  $("#c-now").onclick = async (e) => {
    const b = e.currentTarget;
    b.disabled = true; b.textContent = "Writing…";
    try {
      const r = await api("/api/studio/generate", { method: "POST", body: body() });
      toast(`Draft #${r.draft_id} written`);
      viewStudio();
    } catch (err) { toast(err.message); b.disabled = false; b.textContent = "Write now"; }
  };
  $("#c-run")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/studio/write-now", { method: "POST" });
      if (r.opened) toast(`Opening Claude with ${r.pending} request${r.pending > 1 ? "s" : ""} — press Enter there; drafts appear here in a minute`);
      else toast("Couldn't open Claude automatically", { label: "Open link", run: () => (location.href = r.url) });
      watchForDrafts(st.drafts.length);
    } catch (e) { toast(e.message); }
  });
  $$("[data-cancel]", main).forEach((b) => b.onclick = async () => {
    await api(`/api/studio/requests/${b.dataset.cancel}/cancel`, { method: "POST" });
    viewStudio();
  });
  $$("[data-jump]", main).forEach((a) => a.onclick = (e) => {
    e.preventDefault();
    const d = $("#voice"); d.open = true; d.scrollIntoView({ behavior: "smooth" });
  });

  // drafts
  // Height follows the text via CSS field-sizing: content.
  $$(".draft textarea", main).forEach((ta) => {
    ta.oninput = () => {
      const c = ta.closest(".draft").querySelector(".counter");
      c.textContent = `${ta.value.length} / ${st.max_chars}`;
      c.classList.toggle("over", ta.value.length > st.max_chars);
      ta.closest(".draft").classList.add("dirty");
    };
  });
  $("#drafts")?.addEventListener("click", draftAction);
  $$(".also .cards", main).forEach((c) => c.addEventListener("click", draftAction));

  // voice
  $("#v-add").onclick = async () => {
    const t = $("#v-new").value.trim();
    try {
      await api("/api/studio/voice/samples", { method: "POST", body: { content: t } });
      toast("Sample added — re-analyse when you're done adding");
      viewStudio().then(() => { $("#voice").open = true; });
    } catch (e) { toast(e.message); }
  };
  $("#v-analyze").onclick = async () => {
    try {
      await api("/api/studio/voice/analyze", { method: "POST" });
      toast("Voice profile updated");
      viewStudio().then(() => { $("#voice").open = true; });
    } catch (e) { toast(e.message); }
  };
  $$("[data-del-sample]", main).forEach((b) => b.onclick = async () => {
    if (!confirm("Remove this voice sample?")) return;
    await api(`/api/studio/voice/samples/${b.dataset.delSample}/delete`, { method: "POST" });
    viewStudio().then(() => { $("#voice").open = true; });
  });
}

// After Run now, refresh the Studio when the new drafts land (up to ~5 min).
let draftWatch;
function watchForDrafts(countBefore, tries = 0) {
  clearTimeout(draftWatch);
  if (tries > 60 || !location.hash.startsWith("#/studio")) return;
  draftWatch = setTimeout(async () => {
    const st = await api("/api/studio").catch(() => null);
    if (st && st.drafts.length > countBefore) {
      toast("New draft from Claude is in");
      return viewStudio();
    }
    watchForDrafts(countBefore, tries + 1);
  }, 5000);
}

function draftHTML(d, max) {
  const score = d.voice_score == null ? null : Math.round(d.voice_score * 100);
  const editable = d.status === "draft" || d.status === "approved";
  const writer = d.writer === "claude-scheduled" ? "Claude" : d.writer || "";
  return `
  <article class="card draft ${d.status}" data-draft="${d.id}">
    <div class="score ${score == null ? "none" : ""}">
      <span class="n">${score ?? "–"}</span><span class="of">VOICE</span>
    </div>
    <div class="body">
      <div class="card-head">
        <h3>${esc(d.project_title || "General post")}</h3>
        <span class="card-id">#${d.id}</span>
      </div>
      <div class="meta">
        <span class="tag">${esc(DRAFT_STATUS[d.status] || d.status)}</span>
        ${writer ? `<span>by ${esc(writer)}</span>` : ""}
        <span>${esc(ago(d.created_at))}</span>
        ${d.posted_at ? `<span>posted ${esc(ago(d.posted_at))}</span>` : ""}
      </div>
      ${editable
        ? `<textarea class="draft-text" spellcheck="true" aria-label="Draft text">${esc(d.content)}</textarea>
           <div class="counter ${d.content.length > max ? "over" : ""}">${d.content.length} / ${max}</div>`
        : `<p class="draft-final">${esc(d.content)}</p>`}
      <div class="actions">${{
        draft: `<button class="btn primary" data-d="approve">Approve</button>
                <button class="btn" data-d="save">Save edit</button>
                <input class="input note-input" data-reason placeholder="why it's off (optional)" maxlength="200">
                <button class="btn ghost" data-d="reject">Reject</button>`,
        approved: `<button class="btn accent" data-d="copy">Copy &amp; open LinkedIn</button>
                   <button class="btn" data-d="posted">Mark as posted</button>
                   <button class="btn ghost" data-d="save">Save edit</button>`,
      }[d.status] || ""}</div>
    </div>
  </article>`;
}

async function draftAction(e) {
  const b = e.target.closest("[data-d]");
  if (!b) return;
  const card = b.closest(".draft");
  const id = card.dataset.draft;
  const text = $("textarea", card)?.value;
  try {
    if (b.dataset.d === "save") {
      await api(`/api/studio/drafts/${id}`, { method: "POST", body: { content: text } });
      toast("Saved");
    } else if (b.dataset.d === "approve") {
      const r = await api(`/api/studio/drafts/${id}/approve`, { method: "POST", body: { content: text } });
      toast(r.voice_sample_id ? "Approved — and added to your voice" : "Approved");
    } else if (b.dataset.d === "reject") {
      const reason = $("[data-reason]", card)?.value.trim() || null;
      await api(`/api/studio/drafts/${id}/reject`, { method: "POST", body: { reason } });
      toast("Rejected — the reason is kept, the text never becomes a sample");
    } else if (b.dataset.d === "copy") {
      if (card.classList.contains("dirty")) await api(`/api/studio/drafts/${id}`, { method: "POST", body: { content: text } });
      await navigator.clipboard.writeText(text);
      window.open("https://www.linkedin.com/feed/?shareActive=true", "_blank", "noopener");
      toast("Copied. Paste it into LinkedIn, post it, then come back and Mark as posted.");
      return;
    } else if (b.dataset.d === "posted") {
      await api(`/api/studio/drafts/${id}/posted`, { method: "POST" });
      toast("Logged as posted");
    }
    viewStudio();
  } catch (err) { toast(err.message); }
}

// ---------- explore ---------------------------------------------------------

async function viewExplore({ refresh = false } = {}) {
  if (!main.querySelector(".explore-grid")) {
    main.innerHTML = `<div class="kicker"><b>Explore</b><span>beyond your interests</span></div>
      <h1 class="page-title">What's happening elsewhere</h1><p class="muted">Fetching headlines…</p>`;
  }
  const { subjects } = await api(`/api/explore${refresh ? "?refresh=1" : ""}`);
  main.innerHTML = `
    <div class="kicker"><b>Explore</b><span>beyond your interests</span><span>google news · last 2 days</span></div>
    <h1 class="page-title">What's happening elsewhere</h1>
    <p class="muted" style="margin:0">Fresh headlines on subjects you don't follow yet. Add a subject to your interests and the scrapers and the daily review start counting it.</p>
    <div class="toolbar">
      <form id="add-subject" class="drop" style="margin:0;flex:1">
        <input class="input" name="s" maxlength="40" placeholder="Add a subject to watch, e.g. 3d printing" aria-label="New subject">
        <button class="btn" type="submit">Add subject</button>
      </form>
      <button class="btn ghost" id="refresh">Refresh</button>
    </div>
    <div class="explore-grid">${subjects.map((s) => `
      <section class="subject" data-subject="${esc(s.subject)}">
        <header>
          <h3>${esc(s.subject)}</h3>
          ${s.in_interests
            ? `<span class="stamp build_new">In your interests</span>`
            : `<button class="btn small accent" data-x="interest">+ Add to interests</button>`}
          <button class="btn ghost small" data-x="remove" title="Stop showing this subject">×</button>
        </header>
        ${s.error && !s.items.length ? `<p class="hint">Couldn't load: ${esc(s.error)}</p>` : ""}
        <ol class="headlines">${s.items.map((h) => `
          <li>
            <a href="${esc(safeUrl(h.url))}" target="_blank" rel="noopener noreferrer">${esc(h.title)}</a>
            <span class="pm">${esc(h.source)}${h.published ? ` · ${esc(ago(h.published))}` : ""}
              <button class="btn ghost small" data-x="inbox" data-url="${esc(h.url)}" data-title="${esc(h.title)}">→ Inbox</button></span>
          </li>`).join("") || `<li class="hint">Nothing new in the last 2 days.</li>`}</ol>
      </section>`).join("")}</div>`;

  $("#refresh").onclick = () => viewExplore({ refresh: true });
  $("#add-subject").onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("/api/explore/subjects", { method: "POST", body: { topic: e.target.s.value } });
      viewExplore();
    } catch (err) { toast(err.message); }
  };
  $(".explore-grid", main).onclick = async (e) => {
    const b = e.target.closest("[data-x]");
    if (!b) return;
    const subject = b.closest(".subject").dataset.subject;
    try {
      if (b.dataset.x === "interest") {
        await api("/api/interests", { method: "POST", body: { topic: subject } });
        toast(`“${subject}” is now one of your interests`);
        viewExplore();
      } else if (b.dataset.x === "remove") {
        await api("/api/explore/subjects/remove", { method: "POST", body: { topic: subject } });
        b.closest(".subject").remove();
      } else if (b.dataset.x === "inbox") {
        const r = await api("/api/inbox", { method: "POST", body: {
          url: b.dataset.url, title: b.dataset.title, source: `explore:${subject}`, tags: [subject] } });
        b.disabled = true;
        b.textContent = r.added.length ? "In inbox ✓" : "Already there";
        if (r.added.length) refreshStatus();
      }
    } catch (err) { toast(err.message); }
  };
}

// ---------- router --------------------------------------------------------

async function route() {
  const [, name = "briefing", arg] = location.hash.split("/");
  $$(".nav a").forEach((a) => a.classList.toggle("on", a.dataset.route === name));
  focused = null;
  clearTimeout(scrapePoll);
  clearTimeout(projectsPoll);
  const slow = setTimeout(() => (main.innerHTML = `<div class="loading">Loading…</div>`), 150);
  main.onclick = null;
  try {
    if (name === "inbox") await viewInbox();
    else if (name === "projects") await viewProjects();
    else if (name === "desk") await viewDesk();
    else if (name === "studio") await viewStudio();
    else if (name === "explore") await viewExplore();
    else await viewBriefing(arg ? Number(arg) : null);
    clearTimeout(slow);
    main.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  } catch (e) {
    clearTimeout(slow);
    main.innerHTML = `<div class="empty"><h2>Can't reach vault.</h2><p>${esc(e.message)}</p><p class="muted">Is the vault app (or <code>vault serve</code>) running?</p></div>`;
  }
}

window.addEventListener("hashchange", () => { window.scrollTo(0, 0); route(); });
refreshStatus();
route();
setInterval(refreshStatus, 30000);
