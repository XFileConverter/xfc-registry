"use strict";
// Viewer for index.json. Index content comes from third-party manifests: build the DOM with
// textContent only, never innerHTML.

let index = { modules: {}, formats: {}, conversions: [] };

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") node.className = v;
    else if (k === "onclick") node.addEventListener("click", v);
    else node.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

function safeUrl(url) {
  return typeof url === "string" && url.startsWith("https://") ? url : "#";
}

// MAJOR.MINOR.PATCH + optional a|b|rcN, as a sortable array; an unparsable version sorts first.
function versionKey(v) {
  const m = /^(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?$/.exec(String(v));
  if (!m) return [-1];
  return [+m[1], +m[2], +m[3], { a: 0, b: 1, rc: 2 }[m[4]] ?? 3, +(m[5] || 0)];
}

function compareVersions(a, b) {
  const x = versionKey(a), y = versionKey(b);
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    const d = (x[i] ?? -1) - (y[i] ?? -1);
    if (d) return d;
  }
  return 0;
}

// Highest version, not the newest by date (a 0.1.x fix published after 0.2.0 must not win).
function highest(rels) {
  return rels.reduce((best, r) => (!best || compareVersions(r.version, best.version) > 0 ? r : best), undefined);
}

function latest(mod) {
  const rels = mod.releases || [];
  return { stable: highest(rels.filter((r) => !r.prerelease)), beta: highest(rels.filter((r) => r.prerelease)) };
}

// ---------------------------------------------------------------- modules tab

function renderModules() {
  const q = document.getElementById("search").value.trim().toLowerCase();
  const kind = document.getElementById("kind").value;
  const body = document.getElementById("modules");
  body.replaceChildren();
  let shown = 0;
  for (const [id, mod] of Object.entries(index.modules)) {
    const hay = [id, mod.description, ...(mod.tags || [])].join(" ").toLowerCase();
    if ((kind && mod.kind !== kind) || (q && !hay.includes(q))) continue;
    shown++;
    const { stable, beta } = latest(mod);
    const version = el("td", {},
      stable ? stable.version : el("span", { class: "muted" }, "—"),
      beta && (!stable || compareVersions(beta.version, stable.version) > 0) ? el("span", { class: "badge" }, `beta ${beta.version}`) : null);
    const row = el("tr", { class: "module" },
      el("td", {}, el("span", { class: "id" }, id), mod.default ? el("span", { class: "badge" }, "default") : null),
      el("td", {}, mod.kind),
      version,
      el("td", {}, mod.description,
        mod.deprecated ? el("span", { class: "badge warn" }, typeof mod.deprecated === "string" ? `deprecated: ${mod.deprecated}` : "deprecated") : null,
        mod.stale ? el("span", { class: "badge warn" }, "data may be outdated") : null));
    const details = el("tr", { class: "details", hidden: "" }, el("td", { colspan: "4" }, moduleDetails(id, mod)));
    row.addEventListener("click", () => {
      details.hidden = !details.hidden;
      if (!details.hidden) history.replaceState(null, "", `#module=${encodeURIComponent(id)}`);
    });
    if (location.hash === `#module=${encodeURIComponent(id)}`) details.hidden = false;
    body.append(row, details);
  }
  document.getElementById("empty").hidden = shown > 0;
}

function moduleDetails(id, mod) {
  const { stable, beta } = latest(mod);
  const rel = stable || beta;
  const xfc = rel ? rel.manifest.xfc || {} : {};
  const requires = Object.entries(xfc.requires || {}).map(([k, v]) => `${k} ${v}`).join(", ");
  const convs = (xfc.conversions || []).map((c) => `${c.from.join(", ")} → ${c.to.join(", ")}`);
  return el("dl", {},
    el("dt", {}, "Install"), el("dd", {}, el("code", {}, `xfc-cli modules install ${id}`)),
    el("dt", {}, "Repository"), el("dd", {}, el("a", { href: safeUrl(`https://github.com/${mod.repo}`) }, mod.repo)),
    el("dt", {}, "Platforms"), el("dd", {}, (mod.platforms || []).join(", ")),
    el("dt", {}, "Tags"), el("dd", {}, (mod.tags || []).join(", ") || "—"),
    el("dt", {}, "Maintainers"), el("dd", {}, (mod.maintainers || []).join(", ") || "—"),
    rel ? [el("dt", {}, "Requires"), el("dd", {}, requires || "—")] : null,
    rel && rel.manifest.dependencies?.length ? [el("dt", {}, "Python packages"), el("dd", {}, rel.manifest.dependencies.join(", "))] : null,
    convs.length ? [el("dt", {}, "Conversions"), el("dd", {}, convs.map((c) => el("div", {}, c)))] : null,
    el("dt", {}, "Releases"),
    el("dd", {}, (mod.releases || []).length
      ? mod.releases.map((r) => el("div", {}, el("a", { href: safeUrl(r.url) }, r.version),
          r.prerelease ? el("span", { class: "badge" }, "beta") : null,
          el("span", { class: "muted" }, ` ${(r.published_at || "").slice(0, 10)}`)))
      : el("span", { class: "muted" }, "no releases yet")));
}

// ---------------------------------------------------------------- route finder

function resolveFormat(text) {
  const t = text.trim().toLowerCase().replace(/^\./, "");
  if (!t) return null;
  // own keys only: typing "constructor" or "__proto__" must not match Object.prototype
  if (Object.hasOwn(index.formats, t)) return t;
  return Object.keys(index.formats).find((id) => (index.formats[id].extensions || []).includes(t)) || null;
}

// Dijkstra over formats; edges are module conversions. Internal formats (xfc/*) may only be
// intermediate steps, exactly like the real planner.
function findRoute(from, to) {
  const edges = Object.create(null);
  for (const c of index.conversions) {
    for (const a of c.from) for (const b of c.to) {
      if (a !== b) (edges[a] ||= []).push({ to: b, module: c.module, cost: c.cost || 1 });
    }
  }
  const dist = { [from]: 0 }, prev = {}, done = new Set();
  while (true) {
    let node = null;
    for (const n in dist) if (!done.has(n) && (node === null || dist[n] < dist[node])) node = n;
    if (node === null) return null;
    if (node === to) break;
    done.add(node);
    for (const e of edges[node] || []) {
      const d = dist[node] + e.cost;
      if (dist[e.to] === undefined || d < dist[e.to]) { dist[e.to] = d; prev[e.to] = { from: node, module: e.module }; }
    }
  }
  const steps = [];
  for (let n = to; n !== from; n = prev[n].from) steps.unshift({ from: prev[n].from, to: n, module: prev[n].module });
  return steps;
}

function renderRoute() {
  const out = document.getElementById("route-result");
  out.replaceChildren();
  const fromText = document.getElementById("from").value, toText = document.getElementById("to").value;
  if (!fromText.trim() || !toText.trim()) return;
  const from = resolveFormat(fromText), to = resolveFormat(toText);
  if (!from || !to) {
    out.append(el("p", { class: "muted" }, `Unknown format: ${!from ? fromText : toText}. No installed module declares it.`));
    return;
  }
  if (index.formats[from].internal || index.formats[to].internal) {
    out.append(el("p", { class: "muted" }, "Internal formats (xfc/…) can't be converted from or to directly."));
    return;
  }
  if (from === to) {
    out.append(el("p", {}, `${from} → ${to}: same format, nothing to convert.`));
    return;
  }
  const steps = findRoute(from, to);
  if (!steps) {
    out.append(el("p", {}, `No route from ${from} to ${to} with the registered modules.`));
    return;
  }
  const modules = [...new Set(steps.map((s) => s.module))];
  out.append(el("div", { class: "route" },
    el("strong", {}, `${from} → ${to}`), el("span", { class: "muted" }, ` · ${steps.length} step${steps.length > 1 ? "s" : ""}`),
    el("ol", {}, steps.map((s) => el("li", {}, `${s.from} → ${s.to} `, el("span", { class: "muted" }, "via "), el("span", { class: "id" }, s.module)))),
    el("p", {}, "Install: ", el("code", {}, `xfc-cli modules install ${modules.join(" ")}`))));
}

// ---------------------------------------------------------------- formats tab

function renderFormats() {
  const body = document.getElementById("formats");
  const list = document.getElementById("format-list");
  body.replaceChildren(); list.replaceChildren();
  for (const [id, f] of Object.entries(index.formats)) {
    body.append(el("tr", {},
      el("td", {}, el("span", { class: "id" }, id), f.internal ? el("span", { class: "badge" }, "internal") : null),
      el("td", {}, f.label || ""),
      el("td", {}, (f.extensions || []).join(", ")),
      el("td", {}, (f.declared_by || []).join(", "))));
    if (!f.internal) {
      list.append(el("option", { value: id }, f.label || id));
      for (const ext of f.extensions || []) list.append(el("option", { value: ext }, `${f.label || id} (.${ext})`));
    }
  }
}

// ---------------------------------------------------------------- setup

for (const tab of document.querySelectorAll(".tab")) {
  tab.addEventListener("click", () => {
    for (const t of document.querySelectorAll(".tab")) t.classList.toggle("active", t === tab);
    for (const p of document.querySelectorAll(".panel")) p.hidden = p.id !== `tab-${tab.dataset.tab}`;
  });
}
document.getElementById("search").addEventListener("input", renderModules);
document.getElementById("kind").addEventListener("change", renderModules);
document.getElementById("from").addEventListener("input", renderRoute);
document.getElementById("to").addEventListener("input", renderRoute);

fetch("index.json", { cache: "no-cache" })
  .then((r) => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); })
  .then((data) => {
    index = data;
    const n = Object.keys(index.modules).length;
    document.getElementById("meta").textContent =
      `${n} module${n === 1 ? "" : "s"} · updated ${new Date(index.generated_at).toLocaleString()}`;
    renderModules(); renderFormats();
  })
  .catch((e) => { document.getElementById("meta").textContent = `Could not load index.json (${e.message}).`; });
