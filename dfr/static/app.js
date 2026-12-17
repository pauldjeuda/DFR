/* Interface DFR (chantier C6). Tout le contenu dynamique est construit avec textContent : jamais de HTML injecté. */
"use strict";
const SVGNS = "http://www.w3.org/2000/svg";
const CSRF = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
const page = document.body.dataset.page;
const $ = (s, r = document) => r.querySelector(s);

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "text") el.textContent = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return el;
}
function icon(name, cls = "") {
  const s = document.createElementNS(SVGNS, "svg");
  s.setAttribute("class", "i " + cls); s.setAttribute("aria-hidden", "true");
  const u = document.createElementNS(SVGNS, "use"); u.setAttribute("href", "#i-" + name); s.append(u);
  return s;
}
const clear = (el) => { while (el.firstChild) el.removeChild(el.firstChild); return el; };
function fill(el, ...kids) { clear(el).append(...kids.flat().filter((k) => k != null && k !== false).map((k) => k.nodeType ? k : document.createTextNode(String(k)))); return el; }

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: { "Accept": "application/json" } };
  if (init.method !== "GET") init.headers["X-CSRF-Token"] = CSRF;
  if (opts.body !== undefined) { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.body); }
  let res;
  try { res = await fetch(path, init); } catch (e) { throw new Error("Le service DFR ne répond pas. Vérifiez qu’il est lancé."); }
  let data = null;
  try { data = await res.json(); } catch (e) { /* corps vide */ }
  if (!res.ok) throw new Error((data && data.error) || "Une erreur est survenue (" + res.status + ").");
  return data;
}

function toast(message, { error = false, action = null } = {}) {
  const box = $("#toasts"); if (!box) return;
  const t = h("div", { class: "toast" + (error ? " err" : "") }, h("span", { text: message }));
  if (action) t.append(h("button", { type: "button", onclick: () => { action.run(); t.remove(); } }, action.label));
  box.append(t); setTimeout(() => t.remove(), 6000);
}
const fail = (e) => toast(e.message, { error: true });

/* mise en forme */
const UNITS = ["o", "Ko", "Mo", "Go", "To"];
function fmtSize(n) {
  n = Number(n) || 0; let i = 0;
  while (n >= 1000 && i < UNITS.length - 1) { n /= 1000; i++; }
  return (i === 0 ? String(Math.round(n)) : n.toFixed(n < 10 ? 1 : 0).replace(".", ",")) + " " + UNITS[i];
}
function fmtDate(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000), now = new Date();
  const day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const time = d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
  const diff = (day(now) - day(d)) / 86400000;
  if (diff === 0) return "Aujourd’hui, " + time;
  if (diff === 1) return "Hier, " + time;
  return d.toLocaleDateString("fr-FR", { day: "numeric", month: "short", year: "numeric" });
}
function ago(ts) {
  if (!ts) return "jamais";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "il y a " + Math.round(s) + " s";
  if (s < 3600) return "il y a " + Math.round(s / 60) + " min";
  if (s < 86400) return "il y a " + Math.round(s / 3600) + " h";
  const d = Math.round(s / 86400); return "il y a " + d + (d > 1 ? " jours" : " jour");
}
const initials = (name) => (name || "··").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("") || "··";
const EVENTS = { sync_push: "Envoi", sync_pull: "Réception", bootstrap_receive: "Réception", apply_delete: "Suppression reçue", delete: "Suppression",
  rename: "Renommage", conflict_resolved: "Conflit résolu", conflict: "Conflit", safety_confirm: "Suppression confirmée", safety_cancel: "Suppression annulée",
  peer_refused: "Appareil refusé", web_access: "Accès à l’interface", pair_ok: "Appareil ajouté", revoke: "Appareil retiré" };
const LEVELS = { info: ["check", "Information"], warning: ["warn", "Attention"], error: ["warn", "Erreur"] };

/* état global : barre latérale, bannières */
let profile = null;
function paintProfile(p) {
  profile = p; const a = $("#avatar"), i = $("#avatar-i");
  if (a && i && p) { i.textContent = initials(p.name); a.style.background = p.color; }
}
function banner(status) {
  const box = $("#global-banner"); if (!box) return;
  let node = null;
  if (!status || status.state === "service_unavailable") node = notice("danger", "warn", "Le service DFR est arrêté", "La synchronisation ne fonctionne pas. Rien n’est perdu. Relancez DFR depuis le menu Applications.", "alert");
  else if (status.state === "root_unavailable") node = notice("danger", "warn", "Dossier partagé introuvable", (status.root_status && status.root_status.message) || "DFR ne supprime rien ailleurs tant que ce dossier est absent.", "alert");
  else if (status.state === "paused") node = notice("warn", "pause", "Synchronisation en pause", "Vos modifications sont gardées et seront envoyées à la reprise.", "status");
  else if (status.state === "awaiting_confirmation") node = notice("warn", "warn", "Suppression à confirmer", "DFR a arrêté une suppression importante en attendant votre décision.", "status", h("a", { class: "btn", href: "/suppression", style: "margin-top:8px" }, "Voir"));
  fill(box, node);
}
function notice(kind, ic, title, text, role, extra) {
  return h("div", { class: "notice " + kind, role }, icon(ic), h("div", null, h("h2", { text: title }), h("p", { text }), extra));
}
function skeleton(n = 3, height = 56) { return Array.from({ length: n }, () => h("div", { class: "skel", style: "height:" + height + "px;margin-bottom:10px" })); }
function empty(ic, title, text) { return h("div", { class: "empty" }, icon(ic), h("h2", { text: title }), h("p", { text })); }

/* flux d'événements, avec repli par interrogation périodique */
function live(onStatus) {
  let es = null, timer = null;
  const poll = async () => { try { onStatus(await api("/api/status")); } catch (e) { onStatus(null); } };
  const startPolling = () => { if (!timer) { poll(); timer = setInterval(poll, 5000); } };
  const open = () => {
    if (!window.EventSource) return startPolling();
    es = new EventSource("/api/events");
    es.addEventListener("status", (ev) => { try { const d = JSON.parse(ev.data); onStatus(d.state === "service_unavailable" ? null : d); } catch (e) { /* ignoré */ } });
    es.onerror = () => { if (es.readyState === EventSource.CLOSED) { es = null; startPolling(); } };
  };
  poll(); open();
}

/* ------------------------------------------------------------------------------------------------ pages */
const pages = {};

pages.accueil = function () {
  const stats = $("#stats"), devices = $("#devices");
  let paused = false, devCache = null;
  const stat = (ic, label, value, unit, extra, inline) => h("div", { class: "card stat" }, h("span", { class: "small", text: label }),
    h("div", { class: "v" }, icon(ic), h("span", { text: value }), unit ? h("small", { text: unit }) : null, inline), extra);
  function chart(buckets) {
    const svg = clear($("#chart")); const max = Math.max(1, ...buckets); const w = 320, hh = 110;
    const pts = buckets.map((v, i) => [i * (w / 23), hh - (v / max) * (hh - 10)]);
    const line = document.createElementNS(SVGNS, "polyline");
    line.setAttribute("points", pts.map((p) => p.join(",")).join(" ")); line.setAttribute("fill", "none");
    line.setAttribute("stroke", "#0F2218"); line.setAttribute("stroke-width", "2.5"); line.setAttribute("vector-effect", "non-scaling-stroke");
    svg.append(line);
  }
  function paint(s) {
    banner(s);
    if (!s) { fill($("#state-chip"), icon("warn", "sm"), "Service arrêté"); return; }
    const sum = s.summary || {}; paused = !!s.paused;
    const chip = $("#state-chip"); chip.className = "chip big";
    fill(chip, icon(paused ? "pause" : s.state === "ok" && !sum.queue ? "check" : "sync", "sm"), paused ? "En pause" : s.state === "ok" ? (sum.queue ? "Synchronisation en cours" : "Tout est à jour") : "À vérifier");
    const peers = devCache ? devCache.items : [];
    fill(stats,
      stat("laptop", "Appareils en ligne", String(peers.filter((d) => d.state === "online").length), "/ " + peers.length),
      stat("file", "Fichiers partagés", sum.files == null ? "–" : sum.files.toLocaleString("fr-FR")),
      stat("warn", "Conflits à revoir", String(conflictCount), null, null, conflictCount ? h("a", { class: "warn-t", href: "/conflits", style: "display:inline-flex;align-items:center;min-height:44px;font-size:13px;font-weight:600", text: "Action requise" }) : null),
      stat("db", "Espace utilisé", fmtSize(sum.bytes).split(" ")[0], fmtSize(sum.bytes).split(" ")[1]),
      stat("clock", "Dernière synchronisation", sum.last_success ? ago(sum.last_success).replace("il y a ", "") : "–"));
    fill($("#pct"), String(sum.percent ?? 0), h("small", { text: "%" }));
    $("#gauge").setAttribute("aria-label", "Synchronisation à " + (sum.percent ?? 0) + " pour cent");
    $("#gauge-sub").textContent = sum.queue ? sum.queue + " fichier" + (sum.queue > 1 ? "s" : "") + " en attente d’envoi" : "À jour";
    const btn = $("#pause-btn"); fill(btn, icon(paused ? "play" : "pause", "sm"), h("span", { text: paused ? "Reprendre" : "Mettre en pause" }));
    chart(sum.hourly_bytes || new Array(24).fill(0));
    const tl = clear($("#transfers"));
    if (!(sum.transfers || []).length) tl.append(h("li", { class: "small", text: "Aucun transfert pour le moment." }));
    for (const t of (sum.transfers || []).slice(0, 5)) {
      const out = t.event === "sync_push" || t.event === "delete";
      tl.append(h("li", { class: "tile row", style: "justify-content:space-between;flex-wrap:nowrap;gap:8px" }, h("span", { style: "word-break:break-all", text: t.path || "—" }),
        h("span", { class: "small", style: "white-space:nowrap", text: (EVENTS[t.event] || t.event) + (t.bytes ? " · " + fmtSize(t.bytes) : "") })));
    }
  }
  let conflictCount = 0, last = null;
  async function refreshDevices() {
    try {
      devCache = await api("/api/devices");
      const list = devCache.items;
      fill(devices, h("div", { class: "card sel" }, h("div", { class: "row", style: "flex-wrap:nowrap;align-items:center" }, h("span", { class: "icon-box" }, icon("laptop")),
        h("div", null, h("h2", { text: (profile && profile.computer_name) || "Cet ordinateur" }), h("span", { class: "small", text: "Cet appareil" })))),
        list.map((d) => h("div", { class: "card" }, h("div", { class: "row", style: "flex-wrap:nowrap;align-items:center" }, h("span", { class: "icon-box" }, icon("laptop")),
          h("div", null, h("h2", { text: d.name }), stateLabel(d))))),
        h("a", { class: "card dashed row", href: "/ajouter", style: "align-items:center;justify-content:center;text-decoration:none;min-height:56px" }, icon("plus"), "Ajouter un appareil"));
      if (last) paint(last);
    } catch (e) { fill(devices, notice("warn", "warn", "Appareils indisponibles", e.message, "status")); }
  }
  $("#pause-btn").addEventListener("click", async () => { try { await api("/api/sync/" + (paused ? "resume" : "pause"), { method: "POST" }); toast(paused ? "Synchronisation reprise." : "Synchronisation en pause."); } catch (e) { fail(e); } });
  $("#resync-btn").addEventListener("click", async () => { try { await api("/api/sync/resync", { method: "POST" }); toast("Vérification lancée."); } catch (e) { fail(e); } });
  api("/api/conflicts").then((c) => { conflictCount = (c || []).filter((x) => (x.status || "open") === "open" && (x.kind || "conflict") === "conflict").length; if (last) paint(last); }).catch(() => {});
  refreshDevices(); setInterval(refreshDevices, 15000);
  live((s) => { last = s; paint(s); });
};

function stateLabel(d) {
  const map = { online: ["check", "En ligne", "ok"], offline: ["clock", "Hors ligne" + (d.last_seen ? " · " + ago(d.last_seen) : ""), "warn"], paused: ["pause", "En pause", "warn"], review: ["warn", "Absent depuis longtemps : à revoir", "warn"] };
  const [ic, text, kind] = map[d.state] || map.offline;
  return h("span", { class: "chip " + kind }, icon(ic, "sm"), text);
}

pages.appareils = function () {
  const list = $("#list");
  async function load() {
    let data;
    try { data = await api("/api/devices"); } catch (e) { fill(list, notice("danger", "warn", "Impossible de charger les appareils", e.message, "alert")); return; }
    $("#sub").textContent = data.items.length + (data.items.length > 1 ? " appareils appairés" : " appareil appairé") + " · découverte automatique active";
    $("#disc-state").textContent = data.nearby.length ? "Active · " + data.nearby.length + " appareil" + (data.nearby.length > 1 ? "s" : "") + " nouveau" + (data.nearby.length > 1 ? "x" : "") + " détecté" + (data.nearby.length > 1 ? "s" : "") : "Active · aucun nouvel appareil";
    const cards = data.items.map((d) => {
      const rename = h("button", { class: "btn sec", type: "button", onclick: () => renameDevice(d) }, "Renommer");
      const pause = h("button", { class: "btn sec", type: "button", onclick: async () => { try { await api("/api/devices/" + d.id + "/" + (d.state === "paused" ? "resume" : "pause"), { method: "POST" }); load(); } catch (e) { fail(e); } } }, d.state === "paused" ? "Reprendre" : "Mettre en pause");
      const revoke = h("button", { class: "btn danger", type: "button", onclick: () => revokeDevice(d) }, "Révoquer");
      return h("article", { class: "card" }, h("div", { class: "row", style: "flex-wrap:nowrap;align-items:center;margin-bottom:12px" }, h("span", { class: "icon-box" }, icon("laptop")), h("div", null, h("h2", { text: d.name }), h("span", { class: "small", text: d.id }))),
        stateLabel(d), h("p", { class: "small", style: "margin:12px 0", text: d.state === "online" ? "Dernier contact : " + ago(d.last_seen) : d.state === "review" ? "Au-delà du délai d’absence, ses fichiers sont d’abord placés « à revoir » avant d’être partagés." : d.error ? "Il est injoignable pour le moment. La synchronisation reprendra seule." : "" }),
        h("div", { class: "row" }, rename, pause, revoke));
    });
    for (const n of data.nearby) cards.push(h("article", { class: "card dashed" }, h("div", { class: "row", style: "flex-wrap:nowrap;align-items:center;margin-bottom:10px" }, h("span", { class: "icon-box" }, icon("laptop")), h("div", null, h("h2", { text: n.name || n.node || n.id }), h("span", { class: "small", text: (n.address || n.host || "") + " · détecté sur le réseau" }))),
      h("p", { class: "small", style: "margin-bottom:12px", text: "Aucune donnée n’est partagée tant que vous n’avez pas vérifié le code sur les deux appareils." }), h("a", { class: "btn", href: "/ajouter" }, "Vérifier le code")));
    fill(list, cards.length ? cards : empty("laptop", "Aucun appareil", "Ajoutez un premier appareil pour partager vos fichiers."));
    const fw = $("#firewall");
    if (data.firewall && data.firewall.blocked) fill(fw, h("div", { class: "notice warn", role: "status", style: "background:#fff" }, icon("warn"), h("div", null, h("h2", { text: "Pare-feu à vérifier" }), h("p", { text: data.firewall.message || "Le pare-feu de cet appareil peut empêcher les autres de se connecter." }))));
    else clear(fw);
  }
  function renameDevice(d) {
    const name = prompt("Nouveau nom de l’appareil :", d.name);
    if (name && name.trim()) api("/api/devices/" + d.id, { method: "PUT", body: { name } }).then(load).catch(fail);
  }
  function revokeDevice(d) {
    if (confirm("Retirer « " + d.name + " » ?\nCet appareil ne pourra plus se connecter. Vos fichiers ne sont pas supprimés.")) api("/api/devices/" + d.id + "/revoke", { method: "POST" }).then(() => { toast("Appareil retiré."); load(); }).catch(fail);
  }
  fill(list, skeleton(2, 180)); load(); setInterval(load, 10000);
  live(banner);
};

pages.fichiers = function () {
  let cwd = "", items = [], selected = null, states = {}, filter = "";
  const rows = $("#rows");
  const SYNC = { synced: ["check", "À jour", "ok-t"], pending: ["clock", "En attente", ""], conflict: ["warn", "Conflit à revoir", "warn-t"] };
  async function load() {
    fill(rows, h("tr", null, h("td", { colspan: 4 }, skeleton(3, 24))));
    let data;
    try { data = await api("/api/files?path=" + encodeURIComponent(cwd)); } catch (e) { fill(rows); fill($("#files-empty"), notice("danger", "warn", "Dossier illisible", e.message, "alert")); return; }
    items = data.items;
    try { states = await api("/api/files/states?" + items.filter((i) => i.type === "file").map((i) => "path=" + encodeURIComponent(i.path)).join("&")); } catch (e) { states = {}; }
    crumbs(); folderBar(); paint();
  }
  function crumbs() {
    const parts = cwd ? cwd.split("/") : []; const nav = clear($("#crumbs"));
    nav.append(parts.length ? h("button", { type: "button", onclick: () => go("") }, "Partage") : h("span", { "aria-current": "page", text: "Partage" }));
    parts.forEach((p, i) => { nav.append(icon("chev", "sm")); const path = parts.slice(0, i + 1).join("/"); nav.append(i === parts.length - 1 ? h("span", { "aria-current": "page", text: p }) : h("button", { type: "button", onclick: () => go(path) }, p)); });
  }
  const go = (p) => { cwd = p; selected = null; $("#detail").hidden = true; load(); };
  function paint() {
    const shown = items.filter((i) => i.name.toLowerCase().includes(filter));
    fill(rows, shown.map((i) => {
      const st = i.type === "directory" ? ["check", "À jour", "ok-t"] : SYNC[states[i.path]] || SYNC.pending;
      const name = h("button", { class: "rowbtn", type: "button", onclick: () => (i.type === "directory" ? go(i.path) : select(i)) }, icon(i.type === "directory" ? "folder" : "file"), i.name);
      return h("tr", { class: selected && selected.path === i.path ? "sel" : "" }, h("th", { scope: "row", style: "font-weight:500" }, name),
        h("td", null, h("span", { class: "sync " + st[2] }, icon(st[0], "sm"), st[1])), h("td", { class: "num", text: i.type === "directory" ? "" : fmtSize(i.size) }), h("td", { text: fmtDate(i.modified) }));
    }));
    fill($("#files-empty"), shown.length ? null : empty("folder", filter ? "Aucun résultat" : "Aucun fichier ici", filter ? "Essayez un autre nom." : "Importez un fichier ou déposez-le dans le dossier partagé."));
  }
  async function select(item) {
    selected = item; paint();
    const box = $("#detail"); box.hidden = false;
    fill(box, h("div", { class: "row", style: "flex-wrap:nowrap;align-items:center;margin-bottom:12px" }, h("span", { class: "icon-box" }, icon("file")), h("div", null, h("h2", { style: "word-break:break-all", text: item.name }), h("span", { class: "small", text: fmtSize(item.size) + " · modifié " + fmtDate(item.modified).toLowerCase() }))), ...skeleton(2, 30));
    let versions = [], devs = { items: [] };
    try { versions = (await api("/api/files/versions?path=" + encodeURIComponent(item.path))).items; } catch (e) { /* aucune version */ }
    try { devs = await api("/api/devices"); } catch (e) { /* hors ligne */ }
    const vlist = h("ul", { class: "stack", style: "list-style:none;padding:0;margin:8px 0" }, versions.map((v) => h("li", { class: "tile row", style: "justify-content:space-between;align-items:center" },
      h("span", null, v.kind[0].toUpperCase() + v.kind.slice(1) + " · " + fmtDate(v.modified) + " · " + fmtSize(v.size)),
      h("button", { class: "btn sec", type: "button", onclick: () => restore(item, v) }, "Restaurer"))));
    fill(box, h("div", { class: "row", style: "flex-wrap:nowrap;align-items:center;margin-bottom:12px" }, h("span", { class: "icon-box" }, icon("file")), h("div", null, h("h2", { style: "word-break:break-all", text: item.name }), h("span", { class: "small", text: fmtSize(item.size) + " · modifié " + fmtDate(item.modified).toLowerCase() }))),
      h("h2", { text: "Présent sur" }),
      h("ul", { class: "stack", style: "list-style:none;padding:0;margin:8px 0" }, h("li", { class: "tile row", style: "justify-content:space-between" }, (profile && profile.computer_name) || "Cet ordinateur", h("span", { class: "sync" }, icon("check", "sm"), "Ici")), devs.items.map((d) => h("li", { class: "tile row", style: "justify-content:space-between" }, d.name, stateLabel(d)))),
      h("p", { class: "label", style: "margin-top:12px", text: versions.length + (versions.length === 1 ? " version conservée" : " versions conservées") }), versions.length ? vlist : null,
      h("div", { class: "row", style: "margin-top:12px;gap:8px" },
        h("a", { class: "btn lg", href: "/api/files/download?path=" + encodeURIComponent(item.path), download: item.name }, icon("download", "sm"), "Télécharger"),
        h("button", { class: "btn sec lg", type: "button", "data-act": "edit", onclick: () => edit(item) }, "Modifier"),
        h("button", { class: "btn sec lg", type: "button", "data-act": "rename", onclick: () => rename(item) }, "Renommer"),
        h("button", { class: "btn danger lg", type: "button", "data-act": "delete", onclick: () => remove(item) }, "Supprimer")));
  }
  const parentOf = (path) => path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
  async function rename(item) {
    const name = prompt("Nouveau nom :", item.name); if (!name || name === item.name) return;
    const parent = parentOf(item.path);
    try { await api("/api/files/rename", { method: "POST", body: { path: item.path, destination: (parent ? parent + "/" : "") + name } }); toast("Renommé."); selected = null; $("#detail").hidden = true; load(); } catch (e) { fail(e); }
  }
  async function remove(item) {
    const what = item.type === "directory" ? "le dossier « " + item.name + " » et tout ce qu’il contient" : "« " + item.name + " »";
    if (!confirm("Supprimer " + what + " ?\nLes fichiers partent dans la corbeille de chaque appareil et y restent quelques jours.")) return;
    try { await api("/api/files?path=" + encodeURIComponent(item.path), { method: "DELETE" }); toast("Supprimé."); selected = null; $("#detail").hidden = true; load(); } catch (e) { fail(e); }
  }
  async function edit(item) {
    let content;
    try { content = (await api("/api/files/content?path=" + encodeURIComponent(item.path))).content; } catch (e) { fail(e); return; }
    const area = h("textarea", { id: "editor", rows: 14, style: "width:100%;font-family:monospace", "aria-label": "Contenu de " + item.name });
    area.value = content;
    const save = h("button", { class: "btn lg", type: "button", onclick: async () => { try { await api("/api/files/content", { method: "PUT", body: { path: item.path, content: area.value } }); toast("Enregistré."); load(); select(item); } catch (e) { fail(e); } } }, "Enregistrer");
    fill($("#detail"), h("h2", { style: "word-break:break-all", text: item.name }), area, h("div", { class: "row", style: "margin-top:12px;gap:8px" }, save, h("button", { class: "btn sec lg", type: "button", onclick: () => select(item) }, "Annuler")));
  }
  function folderBar() {
    const bar = clear($("#folder-actions"));
    bar.hidden = !cwd;  // masquée à la racine : aucun espace réservé
    if (!cwd) return;
    const here = { path: cwd, name: cwd.split("/").pop(), type: "directory" };
    bar.append(h("button", { class: "btn sec", type: "button", "data-act": "rename-folder", onclick: async () => { const parent = parentOf(cwd); const name = prompt("Nouveau nom du dossier :", here.name); if (!name || name === here.name) return; try { await api("/api/files/rename", { method: "POST", body: { path: cwd, destination: (parent ? parent + "/" : "") + name } }); toast("Renommé."); go(parent ? parent + "/" + name : name); } catch (e) { fail(e); } } }, "Renommer ce dossier"),
      h("button", { class: "btn danger", type: "button", "data-act": "delete-folder", onclick: async () => { const parent = parentOf(cwd); const before = cwd; if (!confirm("Supprimer le dossier « " + here.name + " » et tout ce qu’il contient ?\nLes fichiers partent dans la corbeille de chaque appareil et y restent quelques jours.")) return; try { await api("/api/files?path=" + encodeURIComponent(before), { method: "DELETE" }); toast("Supprimé."); go(parent); } catch (e) { fail(e); } } }, "Supprimer ce dossier"));
  }
  async function restore(item, v) {
    if (!confirm("Remplacer « " + item.name + " » par cette version ?\nLa version actuelle reste conservée.")) return;
    try { await api("/api/files/restore", { method: "POST", body: { path: item.path, version: v.id } }); toast("Version restaurée."); load(); } catch (e) { fail(e); }
  }
  $("#q").addEventListener("input", (e) => { filter = e.target.value.trim().toLowerCase(); paint(); });
  $("#mkdir").addEventListener("click", async () => {
    const name = prompt("Nom du nouveau dossier :"); if (!name) return;
    try { await api("/api/files/directories", { method: "POST", body: { parent: cwd, name } }); toast("Dossier créé."); load(); } catch (e) { fail(e); }
  });
  $("#import").addEventListener("click", () => $("#picker").click());
  $("#picker").addEventListener("change", async (e) => {
    const files = [...e.target.files]; if (!files.length) return;
    const body = new FormData(); body.append("parent", cwd); files.forEach((f) => body.append("files", f));
    try { const res = await fetch("/api/files/upload", { method: "POST", headers: { "X-CSRF-Token": CSRF }, body }); const d = await res.json(); if (!res.ok) throw new Error(d.error || "Import impossible."); toast(files.length + " fichier(s) importé(s)."); load(); } catch (err) { fail(err); }
    e.target.value = "";
  });
  live((s) => { banner(s); if (s && s.state === "root_unavailable") fill($("#root-alert"), null); });
  load();
};

pages.activite = function () {
  const LIMIT = 50; let offset = 0, rows = [], peers = [];
  const names = {};
  async function load() {
    const q = new URLSearchParams({ limit: LIMIT + 1, offset }); const per = Number($("#f-period").value);
    if (per) q.set("from", String(Date.now() / 1000 - per));
    if ($("#f-peer").value) q.set("peer", $("#f-peer").value);
    if ($("#f-level").value) q.set("level", $("#f-level").value);
    fill($("#rows"), h("tr", null, h("td", { colspan: 6 }, skeleton(3, 22))));
    let data;
    try { data = await api("/api/logs?" + q); } catch (e) { fill($("#rows")); fill($("#log-empty"), notice("danger", "warn", "Journal indisponible", e.message, "alert")); return; }
    rows = data.items; const text = $("#f-q").value.trim().toLowerCase();
    const more = rows.length > LIMIT; const shown = rows.slice(0, LIMIT).filter((r) => !text || (r.path || "").toLowerCase().includes(text));
    fill($("#rows"), shown.map((r) => { const [ic, lab] = LEVELS[r.level] || LEVELS.info; return h("tr", null,
      h("td", { text: fmtDate(r.ts) }), h("td", null, h("span", { class: "sync " + (r.level === "error" ? "danger-t" : r.level === "warning" ? "warn-t" : "") }, icon(ic, "sm"), lab)),
      h("td", { text: EVENTS[r.event] || r.event }), h("td", { style: "word-break:break-all", text: r.path || "—" }), h("td", { text: r.peer ? (names[r.peer] || r.peer) : "—" }), h("td", { text: (profile && profile.name) || "—" })); }));
    fill($("#log-empty"), shown.length ? null : empty("list", "Rien à afficher", "Aucune activité ne correspond à ces filtres."));
    $("#prev").disabled = offset === 0; $("#next").disabled = !more; $("#pageinfo").textContent = "Page " + (offset / LIMIT + 1);
  }
  api("/api/devices").then((d) => { for (const p of d.items) { names[p.id] = p.name; $("#f-peer").append(h("option", { value: p.id, text: p.name })); } }).catch(() => {});
  $("#filters").addEventListener("submit", (e) => e.preventDefault());
  $("#filters").addEventListener("change", () => { offset = 0; load(); });
  $("#f-q").addEventListener("input", load);
  $("#prev").addEventListener("click", () => { offset = Math.max(0, offset - LIMIT); load(); });
  $("#next").addEventListener("click", () => { offset += LIMIT; load(); });
  live(banner); load();
};

pages.conflits = function () {
  let list = [], current = null, choice = "b";
  async function load() {
    try { list = (await api("/api/conflicts")).filter((c) => (c.status || "open") === "open" && (c.kind || "conflict") === "conflict"); } catch (e) { fill($("#detail"), notice("danger", "warn", "Conflits indisponibles", e.message, "alert")); return; }
    $("#count").textContent = String(list.length);
    const badge = $("#badge-conflits"); badge.hidden = !list.length; badge.textContent = String(list.length);
    fill($("#list"), list.map((c) => h("li", null, h("button", { class: "card row rowbtn" + (current && current.id === c.id ? " sel" : ""), style: "width:100%;display:block;border-radius:18px", type: "button", "aria-pressed": String(!!(current && current.id === c.id)), onclick: () => { current = c; choice = "b"; paint(); load2(); } },
      h("strong", { text: c.path }), h("br"), h("span", { class: "small", text: c.winner + " et " + c.loser }), h("br"), h("span", { class: "small warn-t" }, icon("clock", "sm"), " " + fmtDate(c.ts))))));
    if (!list.length) { current = null; fill($("#list"), h("li", { class: "small", text: "Aucun conflit à revoir." })); fill($("#detail"), empty("check", "Tout est en ordre", "Aucun fichier n’a été modifié en même temps sur deux appareils.")); }
    else if (!current || !list.find((c) => c.id === current.id)) { current = list[0]; paint(); }
    else paint();
  }
  const load2 = () => {};
  function paint() {
    const c = current; if (!c) return;
    const box = (id, who, t, size, label) => h("button", { type: "button", class: "card pick" + (choice === id ? " chosen" : ""), "aria-pressed": String(choice === id), onclick: () => { choice = id; paint(); } },
      h("div", { class: "row", style: "justify-content:space-between;align-items:center" }, h("h2", { text: who }), h("span", { class: "chip", text: label })), h("p", { class: "small", style: "margin:8px 0", text: "Modifiée " + fmtDate(t).toLowerCase() + (size ? " · " + fmtSize(size) : "") }),
      h("span", { class: "sync" }, choice === id ? icon("check", "sm") : null, choice === id ? "Version gardée" : "Garder cette version"));
    const text = choice === "both" ? "Vous gardez les deux versions : la seconde est enregistrée avec « copie » dans son nom." : "Vous gardez la version de " + (choice === "a" ? c.winner : c.loser) + ". L’autre reste restaurable.";
    fill($("#detail"), h("h2", { style: "font-size:22px", text: c.path }), h("p", { class: "small", style: "margin:4px 0 14px", text: "Modifié sur deux appareils. Choisissez la version à garder." }),
      h("div", { class: "compare" }, box("a", c.winner, c.winner_mtime, 0, "Version actuelle"), box("b", c.loser, c.loser_mtime, 0, "Version en conflit")),
      h("div", { class: "row", style: "margin:14px 0" }, h("button", { class: "btn sec lg", type: "button", "aria-pressed": String(choice === "both"), onclick: () => { choice = "both"; paint(); } }, "Garder les deux versions")),
      h("div", { class: "card row", style: "justify-content:space-between;align-items:center" }, h("span", { text }), h("button", { class: "btn lg", type: "button", onclick: apply }, "Appliquer mon choix")));
  }
  async function apply() {
    try { await api("/api/conflicts/" + current.id + "/resolve", { method: "POST", body: { choice } }); toast("Conflit résolu."); current = null; load(); } catch (e) { fail(e); }
  }
  live(banner); load();
};

pages.securite = async function () {
  live(banner);
  let names = {}, safe = null;
  const who = (id) => (id === "local" ? ((profile && profile.computer_name) || "Cet ordinateur") : names[id] || id);
  async function load() {
    let s, tr;
    try { [s, tr] = await Promise.all([api("/api/safety"), api("/api/trash")]); safe = s; } catch (e) { fill($("#indicators"), notice("danger", "warn", "Informations indisponibles", e.message, "alert")); return; }
    try { const d = await api("/api/devices"); for (const p of d.items) names[p.id] = p.name; } catch (e) { /* noms bruts */ }
    const pend = clear($("#pending"));
    for (const b of s.pending) pend.append(h("section", { class: "alert-bar", role: "alert", "aria-label": "Suppression à confirmer" }, h("span", { class: "ic" }, icon("warn")),
      h("div", { class: "txt" }, h("h2", { text: b.count + " suppression" + (b.count > 1 ? "s" : "") + " en attente de confirmation" }),
        h("p", { text: who(b.origin) + " demande de supprimer " + b.count + " fichier" + (b.count > 1 ? "s" : "") + " (" + Math.round(b.percent) + " % du dossier). Par sécurité, rien n’a été supprimé ici." })),
      h("button", { class: "btn lg", type: "button", onclick: () => openModal(b) }, "Examiner et décider")));
    const stat = (label, valueNode, sub) => h("div", { class: "card stat" }, h("span", { class: "small", text: label }), valueNode, h("span", { class: "small", text: sub }));
    const th = s.thresholds || {};
    const absent = (await api("/api/devices").catch(() => ({ items: [] }))).items.filter((d) => d.state === "review" || d.state === "offline");
    fill($("#indicators"),
      stat("Dossier partagé", s.root.state === "ok" ? h("div", { class: "big-ok" }, icon("check"), "Disponible") : h("div", { class: "big-ok danger-t" }, icon("warn"), "Introuvable"), s.root.state === "ok" ? "Les fichiers sont lus et protégés." : s.root.message),
      stat("Appareils absents", h("div", { class: "v" }, h("span", { text: String(absent.length) })), absent.length ? absent.map((d) => d.name).join(", ") : "Tous les appareils sont présents"),
      stat("Seuil de suppression massive", h("div", { class: "v" }, h("span", { text: String(th.max_delete_percent ?? "–") }), h("small", { text: "%" })), "ou plus de " + (th.max_delete_count ?? "–") + " fichiers : au-delà, les suppressions sont suspendues"),
      stat("Corbeille", h("div", { class: "v" }, h("span", { text: String(s.trash_count) }), h("small", { text: "élément" + (s.trash_count > 1 ? "s" : "") })), "restaurables pendant quelques jours"));
    fill($("#trash"), tr.items.map((t) => h("tr", null, h("th", { scope: "row", text: t.path }), h("td", { text: fmtDate(t.deleted) }), h("td", { class: "num", text: fmtSize(t.size) }),
      h("td", { class: "num" }, h("button", { class: "btn sec", type: "button", onclick: async () => { try { await api("/api/trash/restore", { method: "POST", body: { id: t.id } }); toast("Fichier restauré."); load(); } catch (e) { fail(e); } } }, "Restaurer")))));
    fill($("#trash-empty"), tr.items.length ? null : empty("trash", "La corbeille est vide", "Les fichiers supprimés apparaîtront ici."));
    if (page === "suppression" && s.pending.length && !$("#modal").open) openModal(s.pending[0]);
  }
  function openModal(b) {
    const dlg = $("#modal"), th = (safe && safe.thresholds) || {}; let all = false;
    const paint = () => {
      const shown = all ? b.sample : b.sample.slice(0, 4), more = b.count - shown.length;
      fill(dlg, h("span", { class: "ic", style: "display:grid;place-items:center;width:56px;height:56px;border-radius:50%;background:var(--warn-bg);color:var(--warn)" }, icon("warn")),
        h("button", { class: "btn white round xbtn", type: "button", "aria-label": "Fermer", onclick: () => dlg.close() }, icon("x")),
        h("h2", { id: "m-title", text: "Supprimer " + b.count + " fichier" + (b.count > 1 ? "s" : "") + " ?" }),
        h("p", null, who(b.origin) + " a supprimé " + b.count + " fichier" + (b.count > 1 ? "s" : "") + ", soit ", h("strong", { text: Math.round(b.percent) + " % du dossier partagé" }), ". C’est plus que la limite de sécurité" + (th.max_delete_percent ? " (" + th.max_delete_percent + " %)" : "") + ", donc la suppression est suspendue : rien n’a encore été supprimé sur cet appareil."),
        h("div", { class: "listbox" }, h("p", { class: "label", text: "Exemples de fichiers concernés" }), h("ul", { style: "list-style:none;padding:0;margin:6px 0 0" }, shown.map((p) => h("li", { text: p })), more > 0 ? h("li", { text: "et " + more + " autre" + (more > 1 ? "s" : "") + " fichier" + (more > 1 ? "s" : "") }) : null)),
        h("p", { class: "small", style: "margin-bottom:14px", text: "Si vous confirmez, les fichiers partent dans la corbeille de chaque appareil et y restent quelques jours." }),
        h("button", { class: "btn lg", type: "button", style: "width:100%;margin-bottom:10px", onclick: () => decide(b, "cancel") }, icon("sync", "sm"), "Annuler et restaurer sur " + who(b.origin)),
        h("div", { class: "row" }, h("button", { class: "btn danger lg", type: "button", style: "flex:1", onclick: () => decide(b, "confirm") }, "Confirmer la suppression"),
          h("button", { class: "btn sec lg", type: "button", style: "flex:1", "aria-pressed": String(all), onclick: () => { all = !all; paint(); } }, all ? "Réduire la liste" : "Voir la liste complète")));
    };
    paint(); if (!dlg.open) dlg.showModal();
  }
  async function decide(b, action) {
    try { await api("/api/safety/pending/" + b.id + "/" + action, { method: "POST" }); $("#modal").close(); toast(action === "cancel" ? "Suppression annulée : fichiers restaurés." : "Suppression confirmée : fichiers placés dans la corbeille."); load(); } catch (e) { fail(e); }
  }
  api("/api/settings").then((s) => { $("#ret").textContent = String(s.safety.trash_retention_days); }).catch(() => {});
  load();
};
pages.suppression = pages.securite;

pages.ajouter = function () {
  const area = $("#step-area"); let timer = null;
  const steps = (n) => ["s1", "s2", "s3"].forEach((id, i) => { const li = $("#" + id); if (i + 1 === n) li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current"); });
  function choose() {
    steps(1); clear(timer && clearInterval(timer) || area);
    const found = h("div", { class: "stack", "aria-live": "polite" }, ...skeleton(2, 60));
    fill(area, h("h2", { text: "Que voulez-vous faire ?" }), h("p", { class: "small", style: "margin:4px 0 14px", text: "Ordinateurs trouvés sur votre réseau :" }), found,
      h("div", { class: "row", style: "margin-top:18px" }, h("button", { class: "btn lg", type: "button", onclick: show }, "Afficher un code sur cet ordinateur"), h("button", { class: "btn sec lg", type: "button", onclick: () => join(null) }, "Saisir l’adresse à la main")));
    const refresh = async () => {
      try {
        const d = await api("/api/pairing/candidates");
        fill(found, d.items.length ? d.items.map((n) => h("div", { class: "card row", style: "justify-content:space-between;align-items:center" }, h("span", null, h("h2", { text: n.name || n.node || n.id }), h("span", { class: "small", text: n.address || n.host || "" })), h("button", { class: "btn", type: "button", onclick: () => join(n) }, "Connecter"))) : h("p", { class: "small", text: "Aucun ordinateur trouvé pour le moment. Vérifiez qu’il est allumé, sur le même réseau, et que DFR y est ouvert." }));
      } catch (e) { fill(found, notice("warn", "warn", "Recherche impossible", e.message, "status")); }
    };
    refresh(); timer = setInterval(refresh, 4000);
  }
  async function show() {
    clearInterval(timer); steps(2);
    let st; try { st = await api("/api/pairing/start", { method: "POST" }); } catch (e) { fail(e); return choose(); }
    const code = h("div", { class: "codebox", role: "status", "aria-label": "Code d’appairage", text: String(st.code || "").replace(/(\d{3})(\d{3})/, "$1 $2") });
    fill(area, h("h2", { text: "Saisissez ce code sur l’autre ordinateur" }), h("p", { class: "small", style: "margin:4px 0 14px", text: "Il est valable 5 minutes et ne sert qu’une fois." }), code, h("div", { class: "row", style: "margin-top:16px" }, h("button", { class: "btn sec lg", type: "button", onclick: async () => { await api("/api/pairing/cancel", { method: "POST" }).catch(() => {}); choose(); } }, "Annuler")), h("div", { id: "pair-msg", role: "status", class: "small", style: "margin-top:10px" }));
    timer = setInterval(async () => { try { const s = await api("/api/pairing/status"); if (s.paired || s.state === "paired") done(); else if (!s.active) { clearInterval(timer); toast("Le code a expiré. Recommencez.", { error: true }); choose(); } } catch (e) { /* on réessaie */ } }, 2000);
  }
  function join(node) {
    clearInterval(timer); steps(2);
    const host = h("input", { type: "text", id: "j-host", value: node ? (node.address || node.host || "") : "", autocomplete: "off" });
    const codeIn = h("input", { type: "text", id: "j-code", inputmode: "numeric", maxlength: "7", autocomplete: "off", placeholder: "000 000" });
    const err = h("div", { role: "alert", class: "danger-t" });
    fill(area, h("h2", { text: "Saisissez le code affiché sur l’autre ordinateur" }), h("div", { class: "stack", style: "margin-top:12px" },
      h("div", { class: "field" }, h("label", { for: "j-host", text: "Adresse de l’autre ordinateur" }), host), h("div", { class: "field" }, h("label", { for: "j-code", text: "Code à 6 chiffres" }), codeIn), err,
      h("div", { class: "row" }, h("button", { class: "btn sec lg", type: "button", onclick: choose }, "Retour"), h("button", { class: "btn lg", type: "button", onclick: async () => {
        clear(err);
        try { await api("/api/pairing/join", { method: "POST", body: { host: host.value.trim(), code: codeIn.value } }); done(); } catch (e) { err.textContent = e.message; }
      } }, "Connecter"))));
    codeIn.focus();
  }
  function done() {
    clearInterval(timer); steps(3);
    fill(area, h("div", { class: "notice ok", role: "status" }, icon("check"), h("div", null, h("h2", { text: "Appareil ajouté" }), h("p", { text: "La synchronisation commence. Les fichiers apparaîtront dans quelques instants." }))), h("div", { class: "row", style: "margin-top:16px" }, h("a", { class: "btn lg", href: "/appareils" }, "Voir les appareils")));
  }
  live(banner); choose();
};

function swatches(el, current, onpick) {
  const COLORS = ["#14201A", "#2F6F54", "#3D6B8C", "#8A4B06", "#7A4B7A"], NAMES = ["Noir", "Vert", "Bleu", "Brun", "Violet"];
  const paint = () => fill(el, COLORS.map((c, i) => h("button", { type: "button", class: "swatch", role: "radio", "aria-checked": String(c === current), "aria-label": NAMES[i], style: "background:" + c, onclick: () => { current = c; paint(); onpick(c); } })));
  paint();
}
function toggle(el, on, cb) { el.setAttribute("aria-checked", String(!!on)); el.addEventListener("click", () => { const v = el.getAttribute("aria-checked") !== "true"; el.setAttribute("aria-checked", String(v)); cb && cb(v); }); }

pages.bienvenue = async function () {
  const p = await api("/api/profile").catch(() => ({ name: "", color: "#2F6F54" })); let color = p.color || "#2F6F54";
  const name = $("#name"), ava = $("#ava"); name.value = p.name || "";
  const paintAva = () => { ava.textContent = initials(name.value); ava.style.background = color; };
  swatches($("#swatches"), color, (c) => { color = c; paintAva(); }); name.addEventListener("input", paintAva); paintAva(); name.focus();
  $("#form").addEventListener("submit", async (e) => {
    e.preventDefault(); clear($("#err"));
    if (!name.value.trim()) { $("#err").textContent = "Indiquez votre nom pour continuer."; name.focus(); return; }
    try { await api("/api/profile", { method: "PUT", body: { name: name.value, color } }); location.href = "/assistant/dossier"; } catch (er) { $("#err").textContent = er.message; }
  });
};

function folderChooser(box, start, onpick) {
  async function show(path) {
    let d; try { d = await api("/api/fs/dirs?path=" + encodeURIComponent(path)); } catch (e) { fill(box, h("p", { class: "danger-t", role: "alert", text: e.message })); return; }
    fill(box, h("p", { class: "label", text: "Dossier : " + d.path }), h("ul", { class: "stack", style: "list-style:none;padding:0;max-height:220px;overflow:auto" },
      d.parent ? h("li", null, h("button", { class: "btn sec", type: "button", onclick: () => show(d.parent) }, "↑ Dossier parent")) : null,
      d.dirs.map((n) => h("li", null, h("button", { class: "btn sec", type: "button", onclick: () => show(d.path.replace(/\/$/, "") + "/" + n) }, n)))),
      h("button", { class: "btn", type: "button", onclick: () => onpick(d.path) }, "Utiliser ce dossier"));
  }
  fill(box, h("button", { class: "btn sec", type: "button", onclick: () => show(start) }, "Choisir un autre dossier…"));
}

pages["assistant-dossier"] = async function () {
  let s; try { s = await api("/api/settings"); } catch (e) { fill($("#err"), e.message); return; }
  let root = s.root; $("#computer").value = s.computer_name; $("#root").textContent = root;
  folderChooser($("#chooser"), "/srv", (p) => { root = p; $("#root").textContent = p; toast("Dossier choisi."); });
  $("#form").addEventListener("submit", async (e) => {
    e.preventDefault(); clear($("#err"));
    try { await api("/api/settings", { method: "PUT", body: { computer_name: $("#computer").value, ...(root !== s.root ? { root } : {}) } }); location.href = "/assistant/appareils"; } catch (er) { $("#err").textContent = er.message; }
  });
};

pages["assistant-appareils"] = function () {
  const box = $("#found");
  const refresh = async () => {
    try {
      const d = await api("/api/pairing/candidates");
      fill(box, d.items.length ? d.items.map((n) => h("div", { class: "card row", style: "justify-content:space-between;align-items:center" }, h("span", null, h("h2", { text: n.name || n.node || n.id }), h("span", { class: "small", text: n.address || n.host || "" })), h("a", { class: "btn", href: "/ajouter" }, "Connecter"))) : empty("wifi", "Aucun appareil trouvé", "Vous pourrez en ajouter plus tard depuis « Appareils »."));
    } catch (e) { fill(box, notice("warn", "warn", "Recherche impossible", e.message, "status")); }
  };
  refresh(); setInterval(refresh, 4000);
};

pages.profil = async function () {
  live(banner);
  let p; try { p = await api("/api/profile"); } catch (e) { fill($("#err"), e.message); return; }
  let color = p.color; const name = $("#name"), ava = $("#ava");
  name.value = p.name; $("#fp").textContent = p.cert_id || "Non disponible";
  const paintAva = () => { ava.textContent = initials(name.value); ava.style.background = color; };
  swatches($("#swatches"), color, (c) => { color = c; paintAva(); }); name.addEventListener("input", paintAva); paintAva();
  toggle($("#notif"), p.notifications); toggle($("#auto"), p.autostart);
  $("#form").addEventListener("submit", async (e) => {
    e.preventDefault(); clear($("#err"));
    try { const r = await api("/api/profile", { method: "PUT", body: { name: name.value, color, notifications: $("#notif").getAttribute("aria-checked") === "true", autostart: $("#auto").getAttribute("aria-checked") === "true" } }); paintProfile(r); toast("Profil enregistré."); } catch (er) { $("#err").textContent = er.message; }
  });
  $("#reset").addEventListener("click", async () => {
    if (!confirm("Réinitialiser votre profil ?\nSeuls votre nom et votre couleur sont effacés. Vos fichiers ne sont jamais touchés.")) return;
    try { await api("/api/profile/reset", { method: "POST" }); location.href = "/bienvenue"; } catch (er) { fail(er); }
  });
};

pages.parametres = async function () {
  live(banner);
  let s; try { s = await api("/api/settings"); } catch (e) { toast(e.message, { error: true }); return; }
  $("#ver").textContent = s.version; $("#computer").value = s.computer_name; $("#root").textContent = s.root; $("#port").textContent = String(s.ports.sync);
  $("#s-count").value = s.safety.max_delete_count; $("#s-pct").value = s.safety.max_delete_percent; $("#s-stale").value = s.safety.peer_stale_days; $("#s-trash").value = s.safety.trash_retention_days;
  const save = async (body, ok) => { try { const r = await api("/api/settings", { method: "PUT", body }); toast(ok + (r.restart_required ? " DFR redémarre pour l’appliquer." : "")); return r; } catch (e) { fail(e); return null; } };
  $("#f-general").addEventListener("submit", (e) => { e.preventDefault(); save({ computer_name: $("#computer").value }, "Nom enregistré."); });
  $("#f-safety").addEventListener("submit", (e) => { e.preventDefault(); save({ safety: { max_delete_count: Number($("#s-count").value), max_delete_percent: Number($("#s-pct").value), peer_stale_days: Number($("#s-stale").value), trash_retention_days: Number($("#s-trash").value) } }, "Réglages enregistrés."); });
  $("#copy").addEventListener("click", async () => { try { await navigator.clipboard.writeText($("#root").textContent); toast("Chemin copié."); } catch (e) { toast("Copie impossible : sélectionnez le chemin à la main.", { error: true }); } });
  folderChooser($("#chooser"), "/srv", async (p) => { const r = await save({ root: p }, "Dossier partagé changé."); if (r) $("#root").textContent = r.root; });
  toggle($("#disc"), s.discovery, async (v) => { const r = await save({ discovery: v }, v ? "Découverte activée." : "Découverte désactivée."); if (!r) $("#disc").setAttribute("aria-checked", String(!v)); });
  toggle($("#net"), s.network_access, async (v) => {
    if (v && !confirm("Autoriser l’accès depuis un autre ordinateur ?\nComme il n’y a pas de mot de passe, toute personne de votre réseau pourrait administrer DFR.")) { $("#net").setAttribute("aria-checked", "false"); return; }
    const r = await save({ network_access: v }, v ? "Accès réseau activé." : "Accès réseau désactivé.");
    if (!r) $("#net").setAttribute("aria-checked", String(!v)); else $("#net-msg").textContent = "DFR redémarre : rechargez la page dans quelques secondes.";
  });
  $("#diag-btn").addEventListener("click", async () => {
    try {
      const d = await api("/api/diagnostics"); const rows = [["Service", d.service === "ok" ? "En marche" : d.service || "Arrêté"], ["Version", d.version], ["Identifiant", d.node], ["Dossier partagé", d.root], ["Espace libre", d.disk_free == null ? "—" : fmtSize(d.disk_free) + " sur " + fmtSize(d.disk_total)], ["Ports", "synchronisation " + d.ports.sync + ", appairage " + d.ports.pairing + ", interface " + d.ports.web]];
      fill($("#diag"), rows.flatMap(([k, v]) => [h("dt", { text: k }), h("dd", { text: String(v) })]));
      const blob = new Blob([JSON.stringify(d, null, 2)], { type: "application/json" }), a = h("a", { href: URL.createObjectURL(blob), download: "dfr-diagnostic.json" });
      document.body.append(a); a.click(); a.remove();
    } catch (e) { fail(e); }
  });
};

pages.etats = function () { /* page statique */ };

/* ------------------------------------------------------------------------------------------------ démarrage */
(async function start() {
  try { paintProfile(await api("/api/profile")); } catch (e) { /* bannière gérée par chaque page */ }
  if (pages[page]) pages[page]();
  const badge = $("#badge-conflits");
  if (badge && page !== "conflits") api("/api/conflicts").then((c) => { const n = (c || []).filter((x) => (x.status || "open") === "open" && (x.kind || "conflict") === "conflict").length; badge.hidden = !n; badge.textContent = String(n); }).catch(() => {});
})();
