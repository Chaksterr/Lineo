// Lineo : copilote data. Une conversation (français ou anglais) ; chaque réponse est accompagnée
// d'un diagramme (artefact) du morceau de graphe concerné. Vanilla JS, SVG, aucune dépendance.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const SVG = "http://www.w3.org/2000/svg";

// ---------------------------------------------------------------------------
// Textes de l'interface (en anglais ; la réponse, elle, suit la langue de la question)
// ---------------------------------------------------------------------------
const I18N = {
  en: {
    slogan: "Know what breaks, <b>before it breaks</b>.",
    themeDark: "Switch to dark mode",
    themeLight: "Switch to light mode",
    fullMap: "Full map",
    importBtn: "Import a project",
    projectsBtn: "Choose a project",
    projectsTitle: "Projects",
    projectsSub: "Choose the dbt project to explore. Nothing is loaded until you pick one.",
    importNew: "Import a new project",
    chooseProject: "Choose a project",
    load: "Load", loaded: "Loaded", unload: "Unload",
    importedOn: "imported", noCatalog: "no catalog.json",
    noSaved: "No project imported yet.",
    unloadConfirm: "Unload this project? The graph will be emptied. Its files are kept, so you can load it again later.",
    loadEnrich: "Run the AI enrichment (free when the project has not changed)",
    importTitle: "Import your dbt project",
    importStep1: "In your dbt project, run <code>dbt docs generate</code> (it connects to your warehouse, without rebuilding anything).",
    importStep2: "Drop the files from the <code>target/</code> folder here: <b>manifest.json</b> (required) and <b>catalog.json</b> (for column-level lineage).",
    dropTitle: "Drag the files here or click to choose them",
    dropSub: "manifest.json + catalog.json",
    dialectLabel: "Warehouse SQL:",
    dialectAuto: "detected automatically",
    enrichLabel: "Enrich with AI",
    enrichSub: "Descriptions, PII detection and search by meaning. Calls Azure OpenAI once per table: a few minutes and a small cost on a large project.",
    replaceWarn: "The imported project replaces the one currently loaded.",
    cancel: "Cancel", close: "Close", importGo: "Import", openProject: "Open the project",
    needManifest: "manifest.json missing",
    loadedProject: (p, ai) => `Loaded project: <b>${p.name}</b>${p.adapter ? ` · ${p.adapter}` : ""}${ai ? "" : " · no AI"}`,
    emptyTitle: "No project selected",
    emptySub: "Choose a project you already imported, or import a new one: run <code>dbt docs generate</code> in your dbt project, then drop its <code>target/manifest.json</code> and <code>target/catalog.json</code>.",
    placeholderEmpty: "Choose a project first…",
    welcomeTitle: "What do you want to know about your data?",
    welcomeLead: "Lineo knows your dbt project: every table, every column, every transformation, all the way to metrics and dashboards. Ask in plain words: you get a short answer, and a <b>diagram</b> showing where the data comes from and what breaks if it changes.",
    tryAsking: "Try for example",
    placeholder: "Ask a question about your data…",
    disclaimer: "Lineo only answers from the lineage graph. It never shows personal values.",
    connected: "Connected",
    offline: "Disconnected",
    connectedTip: (p) => `Lineo is reading the lineage graph${p ? ` of ${p}` : ""} from Neo4j.`,
    offlineTip: "Neo4j is not reachable. Start it with: docker compose up -d",
    thinking: "Searching the graph",
    found: "Elements used:",
    techDetails: "Technical details",
    stats: { models: "models", columns: "columns", column_flows: "column links", metrics: "KPIs", dashboards: "dashboards", pii_columns: "PII columns" },
    kinds: { impact: "Impact", origin: "Origin", pii: "Personal data", context: "Context", map: "Full map" },
    titles: {
      impact: (f) => `What breaks if ${f} changes`,
      origin: (f) => `Where ${f} comes from`,
      pii: () => "Where the personal data is",
      context: (f) => `${f} in the platform`,
      map: () => "The whole platform",
    },
    explain: {
      impact: (f, n) => `If you change or drop <b>${f}</b>, the <b>${n} element(s) in red</b> break.`,
      origin: (f) => `<b>${f}</b> is built from the elements <b>in blue</b>, top to bottom.`,
      pii: (n, t) => `<b>${n} PII column(s)</b> in <b>${t} table(s)</b> (red outline). Elements below receive these tables.`,
      context: (f) => `<b>${f}</b> in the middle: what it depends on above, what uses it below.`,
      map: () => "From raw data (top) to metrics and dashboards (bottom).",
    },
    legend: { focus: "subject of the question", upstream: "origin", impacted: "breaks", downstream: "uses it", found: "also found", pii: "contains PII" },
    types: { seed: "seed", source: "source", view: "view", table: "table", metric: "KPI", dashboard: "dashboard" },
    cardSub: (n) => `Diagram · ${n} element(s) · click to open`,
    colPath: "Column-by-column path",
    joins: "Used to join or filter",
    joinOn: "join", filter: "filter", via: "via",
    downstreamCols: "Downstream columns",
    tests: "Tests that would fail",
    piiCols: "PII columns",
    category: "Category", documented: "Documented as PII?", flows: "Flows to", yes: "yes", notDocumented: "no, to document",
    sourceCol: "source column",
    clickNode: "Click an element of the diagram to see its card.",
    f: { materialized: "Materialized", grain: "Grain", onePer: "one row per", tags: "Tags", columns: "Columns", type: "Type", key: "Key", primaryKey: "primary key", pii: "PII", refTo: "References", refBy: "Referenced by", tests: "Tests", origin: "Origin", formula: "Formula", builtFrom: "Built from", tablesRead: "Tables read", usedBy: "Used by", owner: "Owner", link: "Link", builtFromDash: "Built from", warning: "warning", back: "← table", none: "none", ai: "AI" },
  },
};
const T = () => I18N.en;

function applyLang() {
  document.querySelectorAll("[data-i18n]").forEach((e) => (e.textContent = T()[e.dataset.i18n]));
  document.querySelectorAll("[data-i18n-html]").forEach((e) => (e.innerHTML = T()[e.dataset.i18nHtml]));
  $("#ask-input").placeholder = T().placeholder;
  loadExamples();
  renderStats();
  setThemeLabel();
  if (current) openArtifact(current); // ré-étiquette le diagramme ouvert
  setStatus();
}

// ---------------------------------------------------------------------------
// Thème clair / sombre (le choix initial est fait dans index.html, avant le rendu)
// ---------------------------------------------------------------------------
function setThemeLabel() {
  const label = document.documentElement.dataset.theme === "dark" ? T().themeLight : T().themeDark;
  $("#theme").title = label;
  $("#theme").setAttribute("aria-label", label);
}
$("#theme").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("lineo-theme", next);
  setThemeLabel();
});

// ---------------------------------------------------------------------------
async function api(path, options = {}) {
  const res = await fetch("/api" + path, {
    headers: { "Content-Type": "application/json" },
    ...options,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    let msg = data.detail ?? res.statusText;
    if (Array.isArray(msg)) msg = msg.map((d) => d.msg).join(" ; ");
    throw new Error(msg);
  }
  return data;
}

let stats = null, health = null;
async function loadExamples() {
  if (!$("#examples")) return;
  const list = await api("/examples?lang=en").catch(() => []);
  if ($("#examples")) $("#examples").innerHTML = list.map(([k, q]) => `<button><small>${esc(k)}</small>${esc(q)}</button>`).join("");
}
function renderStats() {
  if (!stats) return;
  const empty = !stats.models && !stats.sources;
  $("#btn-map").hidden = empty;
  $("#btn-projects").textContent = !empty && stats.project ? "▾ " + stats.project.name : T().projectsBtn;
  if ($("#welcome")) {
    $("#empty").hidden = !empty;
    ["#stats", "#examples", ".examples-title"].forEach((sel) => ($(sel).hidden = empty));
  }
  $("#ask-input").placeholder = empty ? T().placeholderEmpty : T().placeholder;
  if ($("#project")) $("#project").innerHTML = stats.project && !empty ? T().loadedProject({ ...stats.project, name: esc(stats.project.name), adapter: esc(stats.project.adapter ?? "") }, stats.ai_described > 0) : "";
  $("#stats").innerHTML = Object.entries(T().stats)
    .map(([k, label]) => `<span class="${k === "pii_columns" ? "alert" : ""}"><b>${esc(stats[k])}</b> ${esc(label)}</span>`)
    .join("");
}
function setStatus() {
  if (health === null) return;
  $("#status").className = "status " + (health ? "ok" : "ko");
  $("#status").textContent = health ? T().connected : T().offline;
  $("#status").title = health ? T().connectedTip(stats?.project?.name) : T().offlineTip;
}

// ---------------------------------------------------------------------------
// Conversation
// ---------------------------------------------------------------------------
function markdown(text) {
  const inline = (s) => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  const out = [];
  let list = null;
  for (const raw of text.split("\n")) {
    const line = raw.trimEnd();
    const ul = line.match(/^\s*[-*]\s+(.*)/), ol = line.match(/^\s*\d+[.)]\s+(.*)/);
    const kind = ul ? "ul" : ol ? "ol" : null;
    if (kind) {
      if (list !== kind) { if (list) out.push(`</${list}>`); out.push(`<${kind}>`); list = kind; }
      out.push(`<li>${inline((ul ?? ol)[1])}</li>`);
      continue;
    }
    if (list) { out.push(`</${list}>`); list = null; }
    if (line.trim()) out.push(`<p>${inline(line.replace(/^#+\s*/, ""))}</p>`);
  }
  if (list) out.push(`</${list}>`);
  return out.join("");
}

const ICON = `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><g fill="none" stroke="currentColor" stroke-width="1.8"><rect x="2.5" y="4" width="6" height="5" rx="1.2"/><rect x="15.5" y="4" width="6" height="5" rx="1.2"/><rect x="15.5" y="15" width="6" height="5" rx="1.2"/><path d="M8.5 6.5h7M12 6.5v11h3.5"/></g></svg>`;

function addArtifactCard(container, art) {
  const btn = document.createElement("button");
  btn.className = "art-card";
  const paint = () => {
    btn.innerHTML = `<span class="ico">${ICON}</span><span><b>${esc(T().titles[art.intent](art.focus ?? ""))}</b><small>${esc(T().cardSub(art.nodes.length))}</small></span>`;
  };
  paint();
  btn._repaint = paint;
  btn.addEventListener("click", () => openArtifact(art, btn));
  container.append(btn);
  return btn;
}

async function ask(question) {
  $("#welcome")?.remove();
  const msgs = $("#messages");
  msgs.insertAdjacentHTML("beforeend", `<div class="msg user"><div>${esc(question)}</div></div>`);
  const bot = document.createElement("div");
  bot.className = "msg bot";
  bot.innerHTML = `<img src="/assets/lineo-logo.svg" alt="" width="26" height="26"><div class="body"><span class="loading">${esc(T().thinking)}</span></div>`;
  msgs.append(bot);
  msgs.scrollTop = msgs.scrollHeight;
  const send = $(".send");
  send.disabled = true;
  const body = $(".body", bot);
  try {
    const r = await api("/ask", { method: "POST", body: { question } });
    // réponse simple d'abord ; la partie technique (après « ### Details ») est repliée
    const [simple, details = ""] = (r.answer ?? "").split(/^\s*#{1,4}\s*D[ée]tails?\s*:?\s*$/im);
    body.innerHTML = `<div class="answer">${markdown(simple)}</div>`;
    if (r.diagram?.nodes?.length) {
      addArtifactCard(body, r.diagram); // le diagramme s'ouvre seulement si on clique sur la carte
    }
    const hits = [...new Set(r.hits.map((h) => h.name))];
    const used = hits.length
      ? `<div class="sources">${esc(T().found)} ${hits.map((h) => `<span class="chip" data-node="${esc(h)}">${esc(h)}</span>`).join("")}</div>`
      : "";
    if (details.trim() || used)
      body.insertAdjacentHTML("beforeend", `<details class="tech"><summary>${esc(T().techDetails)}</summary>
        ${details.trim() ? `<div class="answer">${markdown(details)}</div>` : ""}${used}</details>`);
  } catch (e) {
    body.innerHTML = `<div class="error">${esc(e.message)}</div>`;
  } finally {
    send.disabled = false;
    msgs.scrollTop = msgs.scrollHeight;
  }
}

const input = $("#ask-input");
$("#ask-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = input.value.trim();
  if (!q) return;
  input.value = "";
  input.style.height = "";
  ask(q);
});
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#ask-form").requestSubmit(); }
});
input.addEventListener("input", () => { input.style.height = ""; input.style.height = input.scrollHeight + "px"; });
$("#examples").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (b) ask(b.lastChild.textContent);
});

// ---------------------------------------------------------------------------
// Artefact : diagramme du morceau de graphe
// ---------------------------------------------------------------------------
let current = null, currentCard = null;
const W = 176, H = 50, GX = 16, GY = 44, PAD = 18; // de haut en bas : sources en haut, dashboards en bas
const COLORS = { seed: "--seed", source: "--seed", view: "--view", table: "--table", metric: "--metric", dashboard: "--dashboard" };
function nodeKind(n) {
  if (n.type === "dashboard" || n.type === "metric") return n.type;
  if (n.kind === "seed" || n.kind === "source") return n.kind;
  return n.materialized === "view" ? "view" : "table";
}
function svgEl(tag, attrs = {}, text) {
  const e = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (text != null) e.textContent = text;
  return e;
}
const clip = (s, n) => (s.length > n ? s.slice(0, n - 1) + "…" : s);

// mise en page en couches : couche = plus long chemin depuis une source ; ordre par barycentre
function layout(nodes, edges) {
  const parents = new Map(nodes.map((n) => [n.name, []]));
  const children = new Map(nodes.map((n) => [n.name, []]));
  edges.forEach((e) => { parents.get(e.target)?.push(e.source); children.get(e.source)?.push(e.target); });
  const layer = new Map();
  const depth = (name, seen = new Set()) => {
    if (layer.has(name)) return layer.get(name);
    if (seen.has(name)) return 0;
    seen.add(name);
    const ps = parents.get(name) ?? [];
    const d = ps.length ? Math.max(...ps.map((p) => depth(p, seen) + 1)) : 0;
    layer.set(name, d);
    return d;
  };
  nodes.forEach((n) => depth(n.name));
  const last = Math.max(0, ...layer.values());
  nodes.forEach((n) => { if (n.type === "dashboard") layer.set(n.name, last); });
  const layers = [];
  nodes.forEach((n) => (layers[layer.get(n.name)] ??= []).push(n.name));
  for (let i = 0; i < layers.length; i++) layers[i] ??= [];
  layers.forEach((l) => l.sort());
  const pos = new Map();
  layers.forEach((l) => l.forEach((name, i) => pos.set(name, i)));
  const bary = (name, rel) => {
    const ns = rel.get(name) ?? [];
    return ns.length ? ns.reduce((s, x) => s + pos.get(x), 0) / ns.length : pos.get(name);
  };
  for (let it = 0; it < 6; it++) {
    const fwd = it % 2 === 0;
    (fwd ? layers.slice(1) : layers.slice(0, -1).reverse()).forEach((l) => {
      l.sort((a, b) => bary(a, fwd ? parents : children) - bary(b, fwd ? parents : children));
      l.forEach((name, i) => pos.set(name, i));
    });
  }
  const widest = Math.max(1, ...layers.map((l) => l.length));
  const coords = new Map();
  layers.forEach((l, li) => {
    const off = ((widest - l.length) * (W + GX)) / 2;
    l.forEach((name, i) => coords.set(name, { x: PAD + off + i * (W + GX), y: PAD + li * (H + GY) }));
  });
  return { coords, width: PAD * 2 + widest * (W + GX) - GX, height: PAD * 2 + layers.length * (H + GY) - GY };
}

function drawDiagram(art) {
  const svg = $("#diagram");
  const { coords, width, height } = layout(art.nodes, art.edges);
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("width", width);
  svg.setAttribute("height", height);
  svg.innerHTML = `<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0 L10 5 L0 10 z" fill="context-stroke"/></marker></defs>`;
  const role = new Map(art.nodes.map((n) => [n.name, n.role]));
  const edges = svgEl("g"), nodes = svgEl("g");
  svg.append(edges, nodes);
  art.edges.forEach((e) => {
    const a = coords.get(e.source), b = coords.get(e.target);
    const x1 = a.x + W / 2, y1 = a.y + H, x2 = b.x + W / 2, y2 = b.y - 2, my = (y1 + y2) / 2;
    const rs = role.get(e.source), rt = role.get(e.target);
    let cls = "edge";
    if (rt === "impacted" && (rs === "impacted" || rs === "focus")) cls += " impacted";
    else if (rs === "upstream" && (rt === "upstream" || rt === "focus")) cls += " upstream";
    edges.append(svgEl("path", { class: cls, d: `M${x1} ${y1} C${x1} ${my} ${x2} ${my} ${x2} ${y2}`, "marker-end": "url(#arrow)" }));
  });
  art.nodes.forEach((n) => {
    const { x, y } = coords.get(n.name);
    const k = nodeKind(n);
    const g = svgEl("g", { class: `node ${n.role ?? ""}`, transform: `translate(${x} ${y})`, tabindex: 0, role: "button" });
    g.dataset.node = n.name;
    g.append(svgEl("title", {}, n.description || n.label));
    g.append(svgEl("rect", { class: "box", width: W, height: H, rx: 9 }));
    g.append(svgEl("rect", { width: 5, height: H - 14, x: 6, y: 7, rx: 2.5, style: `fill:var(${COLORS[k]})` }));
    const title = n.type === "metric" || n.type === "dashboard" ? n.label : n.name;
    g.append(svgEl("text", { x: 19, y: 21, "font-weight": 600 }, clip(title, 22)));
    g.append(svgEl("text", { x: 19, y: 38, class: "sub" }, T().types[k] + (n.columns ? ` · ${n.columns} col.` : "")));
    if (n.pii) g.append(svgEl("text", { x: W - 10, y: 38, class: "pii", "text-anchor": "end" }, `PII ${n.pii}`));
    nodes.append(g);
  });
}

function legendFor(art) {
  const roles = [...new Set(art.nodes.map((n) => n.role).filter(Boolean))];
  const order = ["focus", "upstream", "impacted", "pii", "found", "downstream"];
  return order.filter((r) => roles.includes(r)).map((r) => `<span><i class="${r}"></i>${esc(T().legend[r])}</span>`).join("");
}

const chip = (name, cls = "") => `<span class="chip ${cls}" data-node="${esc(name)}">${esc(name)}</span>`;
const chips = (xs, cls) => (xs?.length ? `<div class="chips">${xs.map((x) => chip(x, cls)).join("")}</div>` : `<span class="small">${esc(T().f.none)}</span>`);

function flow(path) {
  return `<div class="flow">${path
    .map((s, i) => {
      const arrow = i
        ? `<span class="arrow"><span class="t">${esc(s.transformation ?? "")}</span>${s.expression ? `<code>${esc(clip(s.expression, 40))}</code>` : ""}→</span>`
        : "";
      return `${arrow}<span class="col" data-node="${esc(s.column)}"><code>${esc(s.column)}</code></span>`;
    })
    .join("")}</div>`;
}

function extraFor(art) {
  const t = T();
  if (art.intent === "origin" && art.column_paths?.length) return `<h4>${esc(t.colPath)}</h4>` + art.column_paths.map(flow).join("");
  if (art.intent === "impact" && art.impact) {
    const i = art.impact;
    let h = "";
    if (i.used_in_joins_or_filters?.length)
      h += `<h4>${esc(t.joins)}</h4><ul class="list">${i.used_in_joins_or_filters
        .map((u) => `<li><code>${esc(u.model)}</code> : ${esc(u.usage === "joins_on" ? t.joinOn : t.filter)} ${esc(t.via)} <code>${esc(u.via)}</code></li>`)
        .join("")}</ul>`;
    if (i.downstream_columns?.length) h += `<h4>${esc(t.downstreamCols)}</h4>${chips(i.downstream_columns.map((c) => c.column), "red")}`;
    if (i.failing_tests?.length) h += `<h4>${esc(t.tests)}</h4><ul class="list">${i.failing_tests.map((x) => `<li><code>${esc(x)}</code></li>`).join("")}</ul>`;
    return h;
  }
  if (art.intent === "pii" && art.pii) {
    return `<h4>${esc(t.piiCols)}</h4><table><thead><tr><th></th><th>${esc(t.category)}</th><th>${esc(t.documented)}</th><th>${esc(t.flows)}</th></tr></thead><tbody>${art.pii.pii_columns
      .map((c) => `<tr><td>${chip(c.table + "." + c.column)}</td><td><span class="tag pii">${esc(c.category ?? "")}</span></td><td>${c.documented_as_pii ? esc(t.yes) : `<span class="tag warn">${esc(t.notDocumented)}</span>`}</td><td>${c.flows_to.map((x) => chip(x)).join(" ")}</td></tr>`)
      .join("")}</tbody></table>`;
  }
  return "";
}

function openArtifact(art, card) {
  current = art;
  if (card) { currentCard?.classList.remove("open"); currentCard = card; card.classList.add("open"); }
  document.querySelectorAll(".art-card").forEach((c) => c._repaint?.());
  const t = T();
  $("#artifact").hidden = false;
  $(".copilot").classList.add("with-artifact");
  $("#art-kind").textContent = t.kinds[art.intent];
  $("#art-kind").className = "kind " + art.intent;
  $("#art-title").textContent = t.titles[art.intent](art.focus ?? "");
  let explain;
  if (art.intent === "impact") explain = t.explain.impact(esc(art.focus), art.nodes.filter((n) => n.role === "impacted").length);
  else if (art.intent === "pii") explain = t.explain.pii(art.pii?.pii_columns.length ?? 0, art.nodes.filter((n) => n.role === "pii").length);
  else explain = t.explain[art.intent](esc(art.focus ?? ""));
  $("#art-explain").innerHTML = explain + " " + esc(t.clickNode);
  $("#art-legend").innerHTML = legendFor(art);
  drawDiagram(art);
  $("#art-extra").innerHTML = extraFor(art);
  $("#art-node").hidden = true;
}
$("#art-close").addEventListener("click", () => {
  $("#artifact").hidden = true;
  $(".copilot").classList.remove("with-artifact");
  currentCard?.classList.remove("open");
  current = null;
});
$("#btn-map").addEventListener("click", async () => {
  const g = await api("/graph");
  openArtifact({ intent: "map", focus: null, nodes: g.nodes, edges: g.edges });
});

// ---------------------------------------------------------------------------
// Fiche d'un élément (clic sur un nœud, une colonne ou un nom)
// ---------------------------------------------------------------------------
document.addEventListener("click", (e) => {
  const target = e.target.closest("[data-node]");
  if (target) showNode(target.dataset.node);
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.target.closest?.("g[data-node]")) showNode(e.target.closest("g[data-node]").dataset.node);
});

async function showNode(name) {
  if (!current) {
    const g = await api("/graph");
    openArtifact({ intent: "map", focus: null, nodes: g.nodes, edges: g.edges });
  }
  document.querySelectorAll("#diagram .node").forEach((g) => g.classList.toggle("sel", g.dataset.node === name.split(".")[0] || g.dataset.node === name));
  const box = $("#art-node");
  box.hidden = false;
  box.innerHTML = `<span class="loading"></span>`;
  box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  let n;
  try {
    n = await api("/node/" + encodeURIComponent(name));
  } catch (err) {
    box.innerHTML = `<div class="error">${esc(err.message)}</div>`;
    return;
  }
  const f = T().f;
  const tags = (l) => (l ?? []).map((x) => `<span class="tag ${x === "PII" ? "pii" : ""}">${esc(x)}</span>`).join(" ");
  const dl = (rows) => `<dl>${rows.filter(([, v]) => v != null && v !== "" && v !== false).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>`;
  const descr = () => (n.description ? `<p class="desc">${esc(n.description)}</p>` : "") + (n.ai_description ? `<p class="ai"><b>${esc(f.ai)} :</b> ${esc(n.ai_description)}</p>` : "");
  let h = `<div class="head"><div>${n.type === "column" ? `<span class="back" data-node="${esc(n.table)}">${esc(f.back)} ${esc(n.table)}</span>` : `<span class="tag">${esc(n.type)}</span>`}<h3>${esc(n.type === "metric" ? n.label ?? n.node : n.node)}</h3></div><button class="icon" onclick="this.closest('.node-card').hidden=true" aria-label="Close">✕</button></div>`;
  if (n.type === "table") {
    h += descr() + dl([
      [f.materialized, esc(n.materialized ?? n.kind)],
      [f.grain, n.grain?.length ? `${esc(f.onePer)} ${n.grain.map((g) => `<code>${esc(g)}</code>`).join(" + ")}` : null],
      [f.tags, tags(n.tags)],
    ]);
    h += `<h4>${esc(f.columns)} (${n.columns.length})</h4><ul class="cols">${n.columns
      .map((c) => `<li data-node="${esc(n.node + "." + c.name)}"><code>${esc(c.name)}</code><span class="t">${esc(c.data_type ?? "")}</span>${c.primary_key ? `<span class="tag pk">${esc(f.key)}</span>` : ""}${c.pii ? '<span class="tag pii">PII</span>' : ""}${c.description ? `<span class="d">${esc(c.description)}</span>` : ""}</li>`)
      .join("")}</ul>`;
  } else if (n.type === "column") {
    if (n.warning) h += `<p><span class="tag warn">${esc(f.warning)}</span> ${esc(n.warning)}</p>`;
    h += descr() + dl([
      [f.type, esc(n.data_type ?? "")],
      [f.key, n.primary_key ? `<span class="tag pk">${esc(f.primaryKey)}</span>` : null],
      [f.pii, n.pii ? `<span class="tag pii">${esc(n.pii_category ?? "PII")}</span>` : null],
      [f.refTo, n.foreign_key_to?.map((x) => chip(x)).join(" ")],
      [f.refBy, n.referenced_by?.map((x) => chip(x)).join(" ")],
      [f.tags, tags(n.tags)],
      [f.tests, n.tests?.map((x) => `<span class="tag">${esc(x)}</span>`).join(" ")],
    ]);
    h += `<h4>${esc(f.origin)}</h4>` + (Array.isArray(n.origin_paths) ? n.origin_paths.map(flow).join("") : `<p class="small">${esc(T().sourceCol)}</p>`);
  } else if (n.type === "metric") {
    h += descr() + dl([
      [f.formula, `<code>${esc(n.formula)}</code>`],
      [f.builtFrom, n.built_from_metrics?.map((x) => `<code>${esc(x)}</code>`).join("<br>")],
    ]);
    h += `<h4>${esc(f.tablesRead)}</h4>${chips(n.tables)}<h4>${esc(f.columns)}</h4>${chips(n.columns)}<h4>${esc(f.usedBy)}</h4>${chips(n.used_by_metrics)}`;
  } else if (n.type === "dashboard") {
    h += descr() + dl([
      [f.owner, esc(n.owner)],
      [f.link, n.url ? `<a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.url)}</a>` : null],
    ]);
    h += `<h4>${esc(f.builtFromDash)}</h4>${chips(n.built_from.map((x) => x.name))}`;
  }
  box.innerHTML = h;
}

// ---------------------------------------------------------------------------
// Importer un autre projet dbt
// ---------------------------------------------------------------------------
const dlg = $("#import");
let files = { manifest: null, catalog: null };
function showFiles() {
  const t = T();
  const item = (f, name) => (f ? `<span class="ok">✓ ${esc(f.name)}</span>` : "");
  $("#file-list").innerHTML = item(files.manifest) + item(files.catalog) +
    (files.manifest ? "" : (files.catalog ? `<span class="bad">${esc(t.needManifest)}</span>` : ""));
  $("#import-go").disabled = !files.manifest;
}
function addFiles(list) {
  for (const f of list) {
    const n = f.name.toLowerCase();
    if (n.includes("catalog")) files.catalog = f;
    else if (n.includes("manifest") || n.endsWith(".json")) files.manifest = f;
  }
  showFiles();
}
function openImport() {
  files = { manifest: null, catalog: null };
  showFiles();
  $("#import-progress").hidden = true;
  $("#import-form").querySelectorAll("input, select, #import-go").forEach((e) => (e.disabled = false));
  $("#import-go").disabled = true;
  delete $("#import-go").dataset.done;
  $("#import-go").textContent = T().importGo;
  $("#projects").close();
  dlg.showModal();
}
$("#btn-import-empty").addEventListener("click", openImport);
$("#btn-import-new").addEventListener("click", openImport);

// ---------------------------------------------------------------------------
// Choisir un projet : rien n'est chargé par défaut, l'utilisateur choisit
// ---------------------------------------------------------------------------
const pdlg = $("#projects");
async function openProjects() {
  const t = T();
  const list = $("#project-list");
  $("#projects-progress").hidden = true;
  list.innerHTML = `<span class="loading"></span>`;
  pdlg.showModal();
  const r = await api("/projects").catch(() => ({ current: null, saved: [] }));
  list.innerHTML = r.saved.length
    ? r.saved.map((p) => {
        const on = p.name === r.current;
        return `<li class="${on ? "on" : ""}"><span><b>${esc(p.name)}</b><small>${esc(p.adapter ?? "")} · ${esc(t.importedOn)} ${esc(p.saved_at)}${p.has_catalog ? "" : " · " + esc(t.noCatalog)}</small></span>
          ${on ? `<span class="tag pk">${esc(t.loaded)}</span><button class="btn small" data-unload>${esc(t.unload)}</button>`
               : `<button class="btn small primary" data-load="${esc(p.name)}">${esc(t.load)}</button>`}</li>`;
      }).join("")
    : `<li class="none">${esc(t.noSaved)}</li>`;
}
$("#btn-projects").addEventListener("click", openProjects);
$("#btn-choose-empty").addEventListener("click", openProjects);
$("#projects-close").addEventListener("click", () => pdlg.close());
$("#project-list").addEventListener("click", async (e) => {
  const load = e.target.closest("[data-load]"), unload = e.target.closest("[data-unload]");
  if (unload) {
    if (!confirm(T().unloadConfirm)) return;
    await api("/projects/unload", { method: "POST" }).catch((err) => alert(err.message));
    location.reload();
  }
  if (load) {
    $("#project-list").querySelectorAll("button").forEach((b) => (b.disabled = true));
    const box = $("#projects-progress");
    box.hidden = false;
    try {
      await api(`/projects/${encodeURIComponent(load.dataset.load)}/load?enrich=${$("#load-enrich").checked}`, { method: "POST" });
    } catch (err) {
      box.innerHTML = `<div class="err">${esc(err.message)}</div>`;
      return;
    }
    track(box, () => location.reload());
  }
});

// suivi d'un import lancé en arrière-plan côté serveur
function track(box, onDone, onError) {
  const tick = async () => {
    const st = await api("/import/status").catch(() => null);
    if (!st) return setTimeout(tick, 1500);
    box.innerHTML = st.log.map((l) => `<div>${esc(l)}</div>`).join("") +
      (st.state === "running" ? `<div class="loading">${esc(st.elapsed)} s</div>` : "");
    box.scrollTop = box.scrollHeight;
    if (st.state === "running") return setTimeout(tick, 1000);
    box.lastElementChild.className = st.state === "error" ? "err" : "done";
    (st.state === "error" ? onError : onDone)?.();
  };
  tick();
}
["#import-close", "#import-cancel"].forEach((sel) => $(sel).addEventListener("click", () => dlg.close()));
$("#import-files").addEventListener("change", (e) => addFiles(e.target.files));
const drop = $("#drop");
drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
drop.addEventListener("dragleave", () => drop.classList.remove("over"));
drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); addFiles(e.dataTransfer.files); });

$("#import-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if ($("#import-go").dataset.done) { location.reload(); return; }
  const fd = new FormData();
  fd.append("manifest", files.manifest);
  if (files.catalog) fd.append("catalog", files.catalog);
  fd.append("dialect", $("#import-dialect").value);
  fd.append("enrich", $("#import-enrich").checked);
  const box = $("#import-progress");
  box.hidden = false;
  box.innerHTML = `<div class="loading">Upload</div>`;
  $("#import-form").querySelectorAll("input, select, #import-go").forEach((x) => (x.disabled = true));
  const res = await fetch("/api/import", { method: "POST", body: fd });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    box.innerHTML = `<div class="err">${esc(data.detail ?? res.statusText)}</div>`;
    $("#import-form").querySelectorAll("input, select").forEach((x) => (x.disabled = false));
    $("#import-go").disabled = false;
    return;
  }
  track(box, () => {
    $("#import-go").dataset.done = "1";
    $("#import-go").textContent = T().openProject;
    $("#import-go").disabled = false;
  }, () => {
    $("#import-go").disabled = false;
    $("#import-form").querySelectorAll("input, select").forEach((x) => (x.disabled = false));
  });
});

// ---------------------------------------------------------------------------
applyLang();
api("/health").then(() => (health = true)).catch(() => (health = false)).finally(setStatus);
api("/overview").then((s) => { stats = s; renderStats(); setStatus(); }).catch(() => {});
