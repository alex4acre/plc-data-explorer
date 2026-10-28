// SPDX-License-Identifier: MIT
// PLC Data Explorer UI. The ctrlX sidebar opens /plc-data-explorer/?token=<bearer token>; every API call sends it back.

"use strict";

const API = "api/v1";
const POLL_MS = 500;
const TOKEN = (() => {
  const t = new URLSearchParams(location.search).get("token");
  try {
    if (t) sessionStorage.setItem("token", t);
    return t || sessionStorage.getItem("token") || "";
  } catch (e) {
    return t || "";
  }
})();

const $ = (id) => document.getElementById(id);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const enc = encodeURIComponent;

const state = {};          // variable path -> {type, value, writable} or {error}
const cells = new Set();   // every value cell on the page: {path, el, err, editing}
const treeNodes = new Map();     // normal tree: node path -> <li>
let filterNodes = new Map();     // the filtered tree (same paths, its own <li>s)
let watch = [];            // pinned entries {path, type: "leaf"|"folder"} (kept in config.json)
let writeOn = false;       // the header switch; deliberately not persisted

async function api(method, path, body) {
  const opts = { method, headers: { Authorization: "Bearer " + TOKEN } };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(API + path, opts);
  const text = await r.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch (e) { data = { error: text }; }
  if (!r.ok) throw new Error((data && data.error) || r.status + " " + r.statusText);
  return data;
}

// browser-side conveniences (the open/closed state of watch groups, the Suggestions switch); never essential
function lsGet(key, fallback) {
  try {
    const v = localStorage.getItem(key);
    return v === null ? fallback : JSON.parse(v);
  } catch (e) {
    return fallback;
  }
}

function lsSet(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* private window: not remembered */ }
}

function banner(text) {
  const b = $("banner");
  b.textContent = text || "";
  b.hidden = !text;
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

// --- values -----------------------------------------------------------------------------------------

function fmtItem(type, v) {
  if (type === "float32") return String(Number(Number(v).toPrecision(7)));
  if (type === "string") return JSON.stringify(v);
  return String(v);
}

function fmt(s) {
  if (s && s.type === "enum") return s.value;
  if (!s || s.value === undefined || s.value === null) return "-";
  if (s.type.startsWith("array_")) {
    const t = s.type.slice(6);
    const text = "[" + s.value.map((v) => fmtItem(t, v)).join(", ") + "]";
    return text.length > 80 ? text.slice(0, 79) + "…" : text;
  }
  if (typeof s.value === "object") return JSON.stringify(s.value);
  return fmtItem(s.type, s.value);
}

function typeLabel(s) {
  return s.type === "enum" ? "enum " + s.enumType : s.type;
}

function editText(s) {
  if (s.type === "string") return s.value;
  if (typeof s.value === "object") return JSON.stringify(s.value);
  return fmtItem(s.type, s.value);
}

function makeCell(path) {
  const box = el("span", "val");
  box.dataset.path = path;
  const txt = el("span", "txt", "…");
  const bools = el("span", "bools");       // two separate buttons, shown for booleans only
  const bTrue = el("button", "bool t", "TRUE");
  const bFalse = el("button", "bool f", "FALSE");
  bools.append(bTrue, bFalse);
  box.append(txt, bools);
  const cell = { path, el: box, txt, bTrue, bFalse, pending: false, err: el("div", "err"), editing: false };
  cell.err.hidden = true;
  bTrue.onclick = () => setBool(cell, true);
  bFalse.onclick = () => setBool(cell, false);
  box.onclick = (e) => { if (e.target === box || e.target === txt) startEdit(cell); };
  cells.add(cell);
  renderCell(cell, false);
  return cell;
}

function renderCell(cell, flash) {
  const s = state[cell.path];
  const box = cell.el;
  box.classList.toggle("bad", !!(s && s.error));
  if (!s) { cell.txt.textContent = "…"; return; }
  if (s.error) {
    cell.txt.textContent = "unreadable";
    box.title = s.error;
    box.classList.remove("w", "isbool");
    return;
  }
  box.classList.toggle("w", !!s.writable);
  box.classList.toggle("ro", !s.writable);
  box.classList.toggle("isbool", s.type === "bool8");
  const text = fmt(s);
  const changed = cell.txt.textContent !== text;
  cell.txt.textContent = text;
  if (s.type === "bool8") {
    const on = s.value === true;
    cell.bTrue.classList.toggle("active", on);
    cell.bFalse.classList.toggle("active", !on);
    cell.bTrue.disabled = cell.bFalse.disabled = !writeOn || !s.writable || cell.pending;
  }
  box.title = typeLabel(s) + (s.writable ? "" : " (read-only)") + (text.length > 40 ? "\n" + text : "");
  if (changed && flash && s.type !== "bool8") {
    box.classList.add("flash");
    setTimeout(() => box.classList.remove("flash"), 400);
  }
}

function showErr(cell, msg) {
  cell.err.textContent = msg;
  cell.err.hidden = !msg;
}

function entryState(e) {
  return { type: e.type, value: e.value, writable: e.writable, enumType: e.enumType, schema: e.schema };
}

const enumCache = {};      // schema node -> Promise of the allowed names (fetched once per type)

function enumNames(schema) {
  if (!enumCache[schema]) {
    enumCache[schema] = api("GET", "/enum?schema=" + enc(schema)).then((r) => r.values);
    enumCache[schema].catch(() => delete enumCache[schema]);
  }
  return enumCache[schema];
}

function setState(path, entry) {
  const old = state[path];
  state[path] = entry.error ? { error: entry.error } : entryState(entry);
  for (const c of cells) {
    if (c.path !== path) continue;
    if (!c.el.isConnected) { cells.delete(c); continue; }
    if (!c.editing) renderCell(c, !!old);
  }
}

// --- writing ----------------------------------------------------------------------------------------

function startEdit(cell) {
  const s = state[cell.path];
  if (!writeOn || !s || s.error || !s.writable || s.type === "bool8" || cell.editing) return;
  if (s.type === "enum") return startEnumEdit(cell, s);
  cell.editing = true;
  const input = el("input");
  input.type = "text";
  input.value = editText(s);
  input.spellcheck = false;
  cell.el.classList.add("editing");
  cell.el.append(input);
  input.focus();
  input.select();
  const done = () => {
    cell.editing = false;
    input.remove();
    cell.el.classList.remove("editing");
    renderCell(cell, false);
  };
  input.onkeydown = async (e) => {
    if (e.key === "Escape") { showErr(cell, ""); done(); }
    if (e.key === "Enter") { if (await writeValue(cell, input.value)) done(); }
  };
  input.onblur = () => { if (cell.editing && !input.busy) { showErr(cell, ""); done(); } };
}

async function startEnumEdit(cell, s) {
  cell.editing = true;
  const select = el("select");
  cell.el.classList.add("editing");
  cell.el.append(select);
  const done = () => {
    cell.editing = false;
    select.remove();
    cell.el.classList.remove("editing");
    renderCell(cell, false);
  };
  try {
    for (const n of await enumNames(s.schema)) {
      const o = el("option", "", n);
      o.selected = n === s.value;
      select.append(o);
    }
  } catch (e) {
    showErr(cell, "Could not read the enum values: " + e.message);
    done();
    return;
  }
  select.focus();
  select.onchange = async () => { if (await writeValue(cell, select.value)) done(); };
  select.onkeydown = (e) => { if (e.key === "Escape") { showErr(cell, ""); done(); } };
  select.onblur = () => { if (cell.editing) { showErr(cell, ""); done(); } };
}

async function setBool(cell, value) {
  const s = state[cell.path];
  if (!s || s.value === value || cell.pending) return;     // the active button does nothing
  cell.pending = true;
  renderCell(cell, false);
  try {
    await writeValue(cell, value);
  } finally {
    cell.pending = false;
    renderCell(cell, false);
  }
}

async function writeValue(cell, value) {
  try {
    const r = await api("PUT", "/node?path=" + enc(cell.path), { value });
    showErr(cell, "");
    setState(cell.path, r);
    return true;
  } catch (e) {
    showErr(cell, e.message);
    renderCell(cell, false);          // puts a toggle back to the real value
    return false;
  }
}

$("write-enable").onchange = (e) => {
  writeOn = e.target.checked;
  document.body.classList.toggle("writeon", writeOn);
  for (const c of cells) renderCell(c, false);
  if (!writeOn) {
    for (const c of cells) { if (c.editing) c.el.querySelector("input[type=text], select").blur(); showErr(c, ""); }
  }
};

// --- tree -------------------------------------------------------------------------------------------

function relName(path) {
  const m = path.match(/^plc\/app\/([^/]+)\/sym(?:\/(.*))?$/);
  return m ? m[1] + (m[2] ? "/" + m[2] : "") : path;
}

function buildNode(entry, map) {
  const li = el("li", "node");
  const row = el("div", "row" + (entry.app ? " app" : ""));
  row.dataset.path = entry.path;
  li.row = row;
  const arrow = el("button", "arrow" + (entry.expandable ? "" : " leaf"));
  arrow.append(el("span", "tri", "▶"));
  arrow.tabIndex = entry.expandable ? 0 : -1;
  arrow.setAttribute("aria-label", "Expand");
  const name = el("span", "name", entry.label || entry.name);
  name.title = entry.path.replace(/^plc\/app\//, "").replace("/sym", "");
  row.append(arrow, name);
  if (entry.watchRoot) {                      // header of a pinned folder in the watch list
    name.append(el("small", "", relName(entry.path)));
    const rm = el("button", "icon", "×");
    rm.title = "Remove from the watch list";
    rm.onclick = () => togglePin(entry.path, true);
    row.append(rm);
    li.onToggle = (open) => { const m = lsGet("pde.watchOpen", {}); m[entry.path] = open; lsSet("pde.watchOpen", m); };
  } else if (entry.expandable && !entry.app) {
    const pin = el("button", "icon pin", "+");
    pin.dataset.path = entry.path;
    pin.onclick = () => togglePin(entry.path, true);
    row.append(pin);
    refreshPin(pin);
  }
  li.append(row);
  li.map = map;
  map.set(entry.path, li);
  if (entry.expandable) {
    if (entry.count !== undefined) name.append(el("span", "count", "(" + entry.count + ")"));
    const toggle = () => toggleNode(li, entry.path);
    arrow.onclick = toggle;
    name.onclick = toggle;
    name.style.cursor = "pointer";
  } else if (entry.app) {
    li.append(el("div", "sub-hint", "No variables published - add a Symbol configuration in PLC Engineering"));
  } else {
    if (entry.error) state[entry.path] = { error: entry.error };
    else state[entry.path] = entryState(entry);
    const cell = makeCell(entry.path);
    const pin = el("button", "icon pin", "+");
    pin.dataset.path = entry.path;
    pin.onclick = () => togglePin(entry.path, false);
    row.append(cell.el, pin, cell.err);
    refreshPin(pin);
  }
  return li;
}

async function expandNode(li, path) {
  if (!li.loaded) {
    const loading = el("div", "loading", "Loading…");
    li.append(loading);
    try {
      const r = await api("GET", "/children?path=" + enc(path));
      const ul = el("ul");
      for (const c of r.children) ul.append(buildNode(c, li.map));
      li.ul = ul;
      li.loaded = true;
      li.append(ul);
    } catch (e) {
      li.row.querySelector(".arrow").classList.remove("open");
      showNodeError(li, e.message);
      return;
    } finally {
      loading.remove();
    }
  }
  li.row.querySelector(".arrow").classList.add("open");
  li.ul.hidden = false;
}

function showNodeError(li, msg) {
  let e = li.querySelector(":scope > .err");
  if (!e) { e = el("div", "err"); li.append(e); }
  e.textContent = "Could not load: " + msg;
}

async function toggleNode(li, path) {
  const arrow = li.row.querySelector(".arrow");
  if (li.loaded && arrow.classList.contains("open")) {
    arrow.classList.remove("open");
    li.ul.hidden = true;
  } else {
    await expandNode(li, path);
  }
  if (li.onToggle) li.onToggle(arrow.classList.contains("open"));
}

async function loadTree() {
  const tree = $("tree");
  try {
    const r = await api("GET", "/apps");
    const ul = el("ul", "tree");
    if (!r.apps.length) {
      tree.append(el("p", "hint", "No PLC application found under plc/app."));
      return;
    }
    for (const a of r.apps) {
      ul.append(buildNode({ name: a.name, path: a.path, expandable: a.hasSym, count: a.count, app: true }, treeNodes));
    }
    tree.append(ul);
    for (const a of r.apps) if (a.hasSym) await expandNode(treeNodes.get(a.path), a.path);
  } catch (e) {
    tree.append(el("p", "hint", "Could not read the PLC applications: " + e.message));
  }
}

async function reveal(path) {
  const m = path.match(/^(plc\/app\/[^/]+\/sym)(?:\/(.*))?$/);
  if (!m) return;
  let cur = m[1];
  const parts = m[2] ? m[2].split("/") : [];
  for (const part of parts) {
    const li = treeNodes.get(cur);
    if (!li) return;
    await expandNode(li, cur);
    cur += "/" + part;
  }
  const li = treeNodes.get(cur);
  if (!li) return;
  li.row.scrollIntoView({ block: "center" });
  li.row.classList.add("hit");
  setTimeout(() => li.row.classList.remove("hit"), 2500);
}

// --- watch list -------------------------------------------------------------------------------------

function isPinned(path) {
  return watch.some((w) => w.path === path);
}

function refreshPin(pin) {
  const on = isPinned(pin.dataset.path);
  pin.textContent = on ? "★" : "+";
  pin.classList.toggle("on", on);
  pin.title = on ? "Remove from the watch list" : "Add to the watch list";
}

async function saveWatch() {
  try {
    await api("PATCH", "/config", { watch });
  } catch (e) {
    banner("Could not save the watch list: " + e.message);
  }
}

function togglePin(path, folder) {
  watch = isPinned(path) ? watch.filter((w) => w.path !== path) : [...watch, { path, type: folder ? "folder" : "leaf" }];
  renderWatch();
  saveWatch();
}

const watchEls = new Map();      // pinned path -> its element, so a change doesn't rebuild the open groups

function makeWatchRow(p) {
  const row = el("div", "wrow");
  row.dataset.path = p;
  const name = el("span", "name", p.split("/").pop());
  name.append(el("small", "", relName(p)));
  name.title = "Show in the tree";
  name.onclick = () => reveal(p);
  const cell = makeCell(p);
  const rm = el("button", "icon", "×");
  rm.title = "Remove from the watch list";
  rm.onclick = () => togglePin(p, false);
  row.append(name, cell.el, rm, cell.err);
  return row;
}

// a pinned folder: a collapsible group that browses like the tree (children load when it is opened)
function makeWatchGroup(p) {
  const ul = el("ul", "tree wgroup");
  ul.dataset.path = p;
  const li = buildNode({ name: p.split("/").pop(), path: p, expandable: true, watchRoot: true }, new Map());
  ul.append(li);
  if (lsGet("pde.watchOpen", {})[p]) expandNode(li, p);
  return ul;
}

function renderWatch() {
  const box = $("watch");
  const want = new Set(watch.map((w) => w.path));
  for (const [p, e] of watchEls) if (!want.has(p)) { e.remove(); watchEls.delete(p); }
  for (const w of watch) {
    if (!watchEls.has(w.path)) watchEls.set(w.path, w.type === "folder" ? makeWatchGroup(w.path) : makeWatchRow(w.path));
    box.append(watchEls.get(w.path));          // appending again moves it: the saved order is kept
  }
  $("watch-empty").hidden = watch.length > 0;
  document.querySelectorAll(".pin").forEach(refreshPin);
}

// --- filter: a path query shown as the tree pruned to the matches ------------------------------------

const OPEN_MATCHES = 30;   // matched folders opened one level; the rest open on click (each open is a request)
let searchId = 0;
let searchTimer = null;

function clearSearch() {
  $("filter").value = "";
  searchId++;
  $("filter-clear").hidden = true;
  $("results").hidden = true;
  $("ftree").replaceChildren();
  $("filter-info").textContent = "";
  filterNodes = new Map();
  $("tree").hidden = false;       // the normal tree was only hidden, so it keeps its expand state
}

function chainEntry(path, name, extra) {
  return { name, label: /^\d+$/.test(name) ? "[" + name + "]" : name, path, ...extra };
}

async function runSearch() {
  const q = $("filter").value.trim();
  const id = ++searchId;
  $("filter-clear").hidden = !q;
  if (!q.replace(/\//g, "").trim()) { if (!q) clearSearch(); return; }
  $("tree").hidden = true;
  $("results").hidden = false;
  const info = $("filter-info");
  info.textContent = "Searching…";
  try {
    const r = await api("GET", "/search?q=" + enc(q));
    if (id !== searchId) return;
    if (r.indexing) {                          // no index yet: wait for it and ask again
      info.textContent = "Indexing…";
      pollIndex();
      setTimeout(() => { if (id === searchId) runSearch(); }, 1000);
      return;
    }
    const map = new Map();
    const matches = new Map(r.results.map((m) => [m.path, m]));
    // values of the matched variables, in one batch
    const leaves = r.results.filter((m) => m.leaf).map((m) => m.path);
    const vals = {};
    if (leaves.length) for (const v of (await api("POST", "/values", { paths: leaves.slice(0, 500) })).values) vals[v.path] = v;
    if (id !== searchId) return;
    // the trie of matches and their ancestors, per application
    const root = { kids: new Map() };
    for (const m of r.results) {
      const rel = m.path.split("/").slice(4);                 // below plc/app/<App>/sym
      let node = root.kids.get(m.app);
      if (!node) { node = { path: `plc/app/${m.app}/sym`, name: m.app, app: true, kids: new Map() }; root.kids.set(m.app, node); }
      let path = node.path;
      for (const seg of rel) {
        path += "/" + seg;
        if (!node.kids.has(seg)) node.kids.set(seg, { path, name: seg, kids: new Map() });
        node = node.kids.get(seg);
      }
    }
    const ul = el("ul", "tree");
    let opened = 0;
    async function fill(li, t) {
      const m = matches.get(t.path);
      if (m && !m.leaf) li.row.classList.add("match");
      if (m && !m.leaf && opened < OPEN_MATCHES) { opened++; await expandNode(li, t.path); }
      else if (t.kids.size) {
        if (!li.ul) { li.ul = el("ul"); li.loaded = true; li.append(li.ul); }
        li.row.querySelector(".arrow").classList.add("open");
        li.ul.hidden = false;
      }
      for (const [name, kid] of t.kids) {
        let cli = map.get(kid.path);
        if (!cli) {
          const mk = matches.get(kid.path);
          const entry = mk && mk.leaf ? chainEntry(kid.path, name, { expandable: false, ...(vals[kid.path] || { error: "no value" }) })
                                      : chainEntry(kid.path, name, { expandable: true });
          cli = buildNode(entry, map);
          li.ul.append(cli);
        }
        await fill(cli, kid);
        if (id !== searchId) return;
      }
      if (m && m.leaf) li.row.classList.add("match");
    }
    for (const t of root.kids.values()) {
      const li = buildNode({ name: t.name, path: t.path, expandable: true, app: true }, map);
      ul.append(li);
      await fill(li, t);
      if (id !== searchId) return;
    }
    filterNodes = map;
    $("ftree").replaceChildren(ul);
    let text = r.total + (r.total === 1 ? " match" : " matches");
    if (r.capped) text = `first ${r.results.length} of ${r.total} matches shown - type more of the path`;
    if (!r.total) text = `No match for '${q}'`;
    if (r.truncated) text += " (the tree is large: the search stopped at its limit and may miss some)";
    if (opened >= OPEN_MATCHES) text += `; ${OPEN_MATCHES} matched folders opened, click the others`;
    info.textContent = text;
  } catch (e) {
    if (id === searchId) info.textContent = "Search failed: " + e.message;
  }
}

$("filter-clear").onclick = () => { clearSearch(); hideSuggest(); };

// --- search index: status and Refresh -----------------------------------------------------------------

let indexPolling = false;

function setIndexStatus(s) {
  const t = $("index-status");
  if (s.state === "building") t.textContent = "Indexing…";
  else if (s.state === "ready") t.textContent = `Index: ${s.variables} variables, ${s.built}` + (s.truncated ? " (limit reached)" : "");
  else if (s.state === "error") t.textContent = "Index failed: " + s.error;
  else t.textContent = "No index";
  $("index-refresh").disabled = s.state === "building";
}

async function pollIndex() {
  if (indexPolling) return;
  indexPolling = true;
  try {
    for (;;) {
      const s = await api("GET", "/index/status");
      setIndexStatus(s);
      if (s.state !== "building") return;
      await sleep(700);
    }
  } catch (e) {
    $("index-status").textContent = "Index: " + e.message;
  } finally {
    indexPolling = false;
  }
}

async function refreshIndex() {
  try {
    setIndexStatus(await api("POST", "/index/refresh", {}));
    pollIndex();
  } catch (e) {
    $("index-status").textContent = "Index: " + e.message;
  }
}

$("index-refresh").onclick = refreshIndex;

// --- suggestions for the last part of the path ----------------------------------------------------------

let suggestOn = lsGet("pde.suggest", true) !== false;
let sugItems = [];
let sugActive = -1;          // the highlighted item, -1 = none
let sugTyped = null;         // what was typed before the arrow keys started filling the box (Esc restores it)
let sugId = 0;
let sugTimer = null;
$("suggest-on").checked = suggestOn;

function hideSuggest() {
  sugId++;
  sugTyped = null;
  sugItems = [];
  sugActive = -1;
  $("suggest").hidden = true;
}

function renderSuggest() {
  const ul = $("suggest");
  ul.replaceChildren();
  sugItems.forEach((it, i) => {
    const li = el("li", "sug" + (i === sugActive ? " active" : ""));
    li.append(el("span", "mark " + (it.folder ? "folder" : "leaf"), it.folder ? "▸" : "•"), el("span", "", it.insert));
    li.title = it.folder ? "Folder" : "Variable";
    li.onmousedown = (e) => { e.preventDefault(); finishSuggest(i, false); };
    ul.append(li);
  });
  ul.hidden = !sugItems.length;
}

async function showSuggest() {
  const text = $("filter").value;
  if (!suggestOn || !text.trim()) { hideSuggest(); return; }
  const id = ++sugId;
  try {
    const r = await api("GET", "/suggest?q=" + enc(text));
    if (id !== sugId) return;
    sugItems = r.suggestions;
    sugActive = -1;                          // nothing highlighted until an arrow key moves there
    sugTyped = null;
    renderSuggest();
  } catch (e) {
    hideSuggest();
  }
}

// replaces the last path part of the box with a suggestion (never adds a slash)
function fillLast(text) {
  const f = $("filter");
  f.value = f.value.slice(0, f.value.lastIndexOf("/") + 1) + text;
  $("filter-clear").hidden = !f.value;
}

// The final selection of item i: it fills the box, the list closes and the tree updates at once.
// With slash=true a FOLDER also gets "/" and the list continues with its children; a leaf has no
// children, so it is selected like Enter (no slash).
function finishSuggest(i, slash) {
  const it = sugItems[i];
  if (!it) return;
  fillLast(it.insert);
  const next = slash && it.folder;
  if (next) $("filter").value += "/";
  clearTimeout(searchTimer);
  runSearch();
  if (next) showSuggest(); else hideSuggest();
  $("filter").focus();
}

// Up/Down only preview: the box shows the highlighted item, the list and the tree stay as they are
function moveSuggest(step) {
  if (sugTyped === null) sugTyped = $("filter").value;
  sugActive = sugActive < 0 ? (step > 0 ? 0 : sugItems.length - 1) : (sugActive + step + sugItems.length) % sugItems.length;
  fillLast(sugItems[sugActive].insert);
  renderSuggest();
}

$("suggest-on").onchange = (e) => {
  suggestOn = e.target.checked;
  lsSet("pde.suggest", suggestOn);
  if (suggestOn) showSuggest(); else hideSuggest();
};

$("filter").oninput = () => {
  sugTyped = null;                             // typing continues from the filled text: the highlight resets
  sugActive = -1;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(runSearch, 300);
  clearTimeout(sugTimer);
  sugTimer = setTimeout(showSuggest, 100);
};

$("filter").onkeydown = (e) => {
  const open = !$("suggest").hidden && sugItems.length > 0;
  if (open && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
    e.preventDefault();
    moveSuggest(e.key === "ArrowDown" ? 1 : -1);
  } else if (e.key === "Enter") {
    e.preventDefault();
    if (open && sugActive >= 0) finishSuggest(sugActive, false);
    else { hideSuggest(); clearTimeout(searchTimer); runSearch(); }          // the typed text is the selection
  } else if (open && e.key === "/" && sugActive >= 0) {
    e.preventDefault();
    finishSuggest(sugActive, true);
  } else if (open && e.key === "Tab") {
    e.preventDefault();
    finishSuggest(sugActive >= 0 ? sugActive : 0, true);                  // like "/" (a leaf: like Enter)
  } else if (e.key === "Escape") {
    if (open) {
      if (sugTyped !== null) { $("filter").value = sugTyped; $("filter-clear").hidden = !sugTyped; }
      hideSuggest();
    } else clearSearch();
  }
};

$("filter").onblur = () => setTimeout(hideSuggest, 150);

// --- live values ------------------------------------------------------------------------------------

function setConn(ok) {
  $("conn").textContent = ok ? "Data Layer connected" : "No connection";
  $("conn").className = "chip " + (ok ? "ok" : "bad");
}

async function pollLoop() {
  for (;;) {
    if (!document.hidden) {
      try {
        const paths = new Set();
        for (const c of cells) {
          if (!c.el.isConnected) cells.delete(c);
          else if (c.el.offsetParent !== null) paths.add(c.path);     // visible = in an expanded node
        }
        if (paths.size) {
          const r = await api("POST", "/values", { paths: [...paths].slice(0, 500) });
          for (const v of r.values) setState(v.path, v);
        }
        setConn(true);
      } catch (e) {
        setConn(false);
      }
    }
    await sleep(POLL_MS);
  }
}

async function start() {
  try {
    watch = (await api("GET", "/config")).watch || [];
  } catch (e) {
    banner(e.message);
  }
  renderWatch();
  refreshIndex();                              // opening the page rebuilds the search index (a walk already running is reused)
  await loadTree();
  pollLoop();
}

start();
