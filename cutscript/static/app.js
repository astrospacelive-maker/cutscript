/* Cutscript front-end. Plain JS, no build step. */
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const FILLERS = new Set(["um","umm","uh","uhh","uhm","erm","er","ah","ahh","hmm","hm","mm","mmm","eh",
  "э","ээ","эээ","мм","ммм","эм","ам","ee","eee"]);
const norm = w => w.toLowerCase().replace(/[^\p{L}\p{N}']+/gu, "");
const isFiller = w => FILLERS.has(norm(w));
const fmt = t => { t = Math.max(0, t || 0); const m = Math.floor(t / 60), s = Math.floor(t % 60);
  return m >= 60 ? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`; };
const secs = t => (t < 60 ? t.toFixed(1) + "s" : fmt(t));
const esc = s => s.replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

async function api(path, opt = {}) {
  const r = await fetch(path, { headers: opt.body ? { "Content-Type": "application/json" } : {}, ...opt,
    body: opt.body && typeof opt.body !== "string" ? JSON.stringify(opt.body) : opt.body });
  const j = r.headers.get("content-type")?.includes("json") ? await r.json() : null;
  if (!r.ok) throw new Error(j?.error || r.statusText);
  return j;
}
function toast(html, { err = false, ms = 3200 } = {}) {
  const t = document.createElement("div");
  t.className = "toast" + (err ? " err" : ""); t.innerHTML = html;
  $("#toasts").append(t);
  if (ms) setTimeout(() => { t.classList.add("out"); setTimeout(() => t.remove(), 300); }, ms);
  return t;
}
async function waitJob(id, onProgress) {
  for (;;) {
    const j = await api(`/api/job/${id}`);
    onProgress?.(j.progress);
    if (j.status === "done") return j.result;
    if (j.status === "error") throw new Error(j.error);
    await new Promise(r => setTimeout(r, 400));
  }
}
const download = (url, name) => { const a = document.createElement("a"); a.href = url; if (name) a.download = name; document.body.append(a); a.click(); a.remove(); };

/* ---------------- editing model (mirror of cutscript/edit.py) ---------------- */
function keepSegments(words, dels, duration, pad, maxSilence) {
  if (duration <= 0) return [];
  if (!words.length) return [[0, duration]];
  const kept = []; for (let i = 0; i < words.length; i++) if (!dels[i]) kept.push(i);
  if (!kept.length) return [];
  const long = (a, b) => maxSilence != null && b - a > maxSilence;
  const segs = []; const f = words[kept[0]];
  let start = (kept[0] > 0 || long(0, f.s)) ? Math.max(0, f.s - pad) : 0;
  for (let k = 0; k < kept.length - 1; k++) {
    const a = kept[k], b = kept[k + 1], wa = words[a], wb = words[b];
    if (b - a > 1 || long(wa.e, wb.s)) {
      const end = wa.e + pad, nxt = wb.s - pad;
      if (nxt > end) { segs.push([start, end]); start = nxt; }
    }
  }
  const li = kept[kept.length - 1], l = words[li];
  const end = (li < words.length - 1 || long(l.e, duration)) ? Math.min(duration, l.e + pad) : duration;
  segs.push([start, end]);
  return segs.filter(([s, e]) => e - s > 0.02);
}
const total = segs => segs.reduce((a, [s, e]) => a + e - s, 0);

/* ---------------- state ---------------- */
const S = { pid: null, proj: null, words: [], dels: new Uint8Array(), segs: [], undo: [], redo: [], texts: {},
  pad: 0.08, maxSilence: null, outDur: 0, spans: [], gaps: [], now: -1, saveT: 0, peaks: null, preview: true,
  hits: [], hitPos: -1, me: null, lanBase: null };
const video = $("#video");
const dur = () => S.proj?.duration || video.duration || 0;

/* ---------------- routing ---------------- */
addEventListener("hashchange", route);
function route() { const pid = location.hash.slice(1); if (pid) openProject(pid); else showHome(); }

/* ---------------- home ---------------- */
const ico = (id, cls = "") => `<svg class="ic ${cls}"><use href="#i-${id}"/></svg>`;
const initials = n => (n || "?").trim().split(/\s+/).slice(0, 2).map(x => x[0]).join("").toUpperCase();
const hue = n => [...(n || "")].reduce((a, c) => (a * 31 + c.charCodeAt(0)) % 360, 210);
function paintAvatar(el, name) { el.textContent = initials(name); el.style.setProperty("--h", hue(name)); }
const pref = (k, d) => { const v = localStorage.getItem("pref." + k); return v == null ? d : JSON.parse(v); };
const setPref = (k, v) => localStorage.setItem("pref." + k, JSON.stringify(v));

async function loadMe(force) {
  if (!S.me || force) S.me = await api("/api/me").catch(() => S.me);
  const me = S.me; if (!me) return;
  const role = me.role === "admin" ? "Superadmin" : "Member";
  paintAvatar($("#sideAvatar"), me.name); $("#sideName").textContent = me.name; $("#sideRole").textContent = role;
}
function setView(v) {
  $("#app").classList.toggle("editing", v === "editor");
  $$(".nav-item[data-nav]").forEach(b => b.classList.toggle("on", b.dataset.nav === v));
}
$$(".nav-item[data-nav]").forEach(b => b.onclick = () => { if (b.dataset.nav === "home") location.hash = ""; else if (S.lastPid) location.hash = S.lastPid; });
$("#newBtn").onclick = () => { if (location.hash) location.hash = ""; $("#file").click(); };

let projList = [];
async function showHome() {
  video.pause(); video.removeAttribute("src"); video.load(); studioReset();
  $("#editor").hidden = true; $("#home").hidden = false; S.pid = null; setView("home");
  document.title = "Cutscript";
  await loadMe();
  for (const k of ["lang", "model"]) {
    const v = localStorage.getItem(k) ?? (k === "lang" ? S.me?.defaults?.language : S.me?.defaults?.model);
    if (v != null) $("#" + k).value = v;
  }
  const h = new Date().getHours(), part = h < 5 ? "Good night" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
  const first = (S.me?.name || "").split(" ")[0];
  $("#greet").textContent = first && first !== "Owner" ? `${part}, ${first}` : part;
  projList = await api("/api/projects").catch(() => []);
  const saved = projList.reduce((a, p) => a + (p.edited != null ? Math.max(0, p.duration - p.edited) : 0), 0);
  $("#homeStats").textContent = projList.length
    ? `${projList.length} project${projList.length > 1 ? "s" : ""}` + (saved > 1 ? ` · ${fmt(saved)} of dead air removed so far` : "") + " · everything stays on this computer"
    : "Edit video by editing text — privately, on this computer.";
  $("#navCount").textContent = projList.length || "";
  $("#recentCount").textContent = projList.length ? String(projList.length) : "";
  renderCards();
}
function renderCards() {
  const q = $("#projSearch").value.trim().toLowerCase();
  const list = projList.filter(p => !q || p.name.toLowerCase().includes(q));
  const box = $("#recent"); box.innerHTML = "";
  $("#emptyProjects").hidden = projList.length > 0;
  list.forEach((p, n) => {
    const c = document.createElement("div");
    c.className = "pcard"; c.style.animationDelay = `${Math.min(n, 12) * 35}ms`;
    const saved = p.edited != null ? p.duration - p.edited : 0;
    const kept = p.edited != null && p.duration ? p.edited / p.duration * 100 : 100;
    c.innerHTML = `<div class="thumb">${p.has_video ? `<img loading="lazy" alt="" src="/api/project/${p.id}/thumb">` : ico("music")}
      <span class="dur">${fmt(p.duration)}</span></div>
      <div class="body"><div class="name"></div><div class="meta">${!p.transcribed ? `<span class="new">Not transcribed yet</span>` :
      saved > 0.5 ? `${fmt(p.edited)} final <span class="save">−${fmt(saved)}</span>` : `Ready to edit`}</div>
      ${p.transcribed ? `<div class="progress-line" title="Length after your edits"><span style="width:${kept.toFixed(1)}%"></span></div>` : ""}</div>
      <button class="del" title="Remove project">${ico("x")}</button>`;
    c.querySelector(".name").textContent = p.name;
    c.querySelector("img")?.addEventListener("error", e => e.target.remove());
    c.onclick = e => { if (!e.target.closest(".del")) location.hash = p.id; };
    c.querySelector(".del").onclick = async () => {
      if (!confirm(`Remove “${p.name}” from Cutscript?\nIts copy and exports will be deleted.`)) return;
      await api(`/api/project/${p.id}`, { method: "DELETE" }); showHome();
    };
    box.append(c);
  });
}
$("#projSearch").oninput = renderCards;
for (const k of ["lang", "model"]) $("#" + k).onchange = e => localStorage.setItem(k, e.target.value);

function upload(file) {
  const t = toast(`<div class="spinner" style="width:16px;height:16px"></div> Importing <b></b> <span>0%</span>`, { ms: 0 });
  t.querySelector("b").textContent = file.name;
  const fd = new FormData(); fd.append("file", file);
  const x = new XMLHttpRequest();
  x.open("POST", "/api/upload");
  x.upload.onprogress = e => e.lengthComputable && (t.querySelector("span").textContent = Math.round(e.loaded / e.total * 100) + "%");
  x.onload = () => {
    t.remove();
    let j = {}; try { j = JSON.parse(x.responseText || "{}"); } catch {}
    if (x.status >= 300) return toast(j.error || "Import failed", { err: true });
    location.hash = j.id;
  };
  x.onerror = () => { t.remove(); toast("Import failed", { err: true }); };
  x.send(fd);
}
$("#file").onchange = e => { e.target.files[0] && upload(e.target.files[0]); e.target.value = ""; };
const drop = $("#drop");
["dragenter", "dragover"].forEach(ev => addEventListener(ev, e => { e.preventDefault(); if (!$("#home").hidden) drop.classList.add("over"); }));
["dragleave", "drop"].forEach(ev => addEventListener(ev, e => { e.preventDefault(); if (ev === "drop" || !e.relatedTarget) drop.classList.remove("over"); }));
addEventListener("drop", e => { const f = e.dataTransfer?.files?.[0]; if (f && !$("#home").hidden) upload(f); });
drop.onkeydown = e => (e.key === "Enter" || e.key === " ") && $("#file").click();

/* ---------------- editor ---------------- */
async function openProject(pid) {
  let p;
  try { p = await api(`/api/project/${pid}`); } catch { location.hash = ""; return; }
  $("#home").hidden = true; $("#editor").hidden = false; setView("editor"); loadMe();
  Object.assign(S, { pid, lastPid: pid, proj: p, rev: p.rev, pending: false, undo: [], redo: [], now: -1, texts: {}, peaks: null, hits: [], preview: pref("preview", true) });
  $("#previewBtn").classList.toggle("on", S.preview);
  $("#navCurrent").hidden = false; $("#navCurrentName").textContent = p.name;
  closeFind();
  S.pad = p.settings.pad; S.maxSilence = p.settings.max_silence;
  $("#projName").textContent = p.name; document.title = p.name + " — Cutscript";
  $("#audioOnly").hidden = p.has_video;
  $("#search").value = ""; $("#searchCount").textContent = ""; $("#cutAll").hidden = true;
  video.src = `/media/${pid}`;
  $("#silenceOn").checked = S.maxSilence != null;
  $("#silenceRow").hidden = S.maxSilence == null;
  if (S.maxSilence != null) $("#silence").value = S.maxSilence;
  sliderFill();
  studioLoad(p.settings.studio);
  api(`/api/project/${pid}/peaks`).then(pk => { if (S.pid === pid) { S.peaks = pk; drawTimeline(); } }).catch(() => {});
  if (p.words) return loadWords(p.words);
  S.words = []; S.dels = new Uint8Array(); $("#doc").innerHTML = ""; recompute();
  transcribe();
}

async function transcribe() {
  const pid = S.pid;
  $("#progress").hidden = false; $("#progBar").style.width = "0%";
  $("#progTitle").textContent = "Preparing…";
  try {
    const { job } = await api(`/api/project/${pid}/transcribe`, { method: "POST",
      body: { model: $("#model").value, language: $("#lang").value } });
    const t0 = performance.now();
    await waitJob(job, p => {
      $("#progBar").style.width = Math.max(3, p * 100) + "%";
      const el = (performance.now() - t0) / 1000;
      const eta = p > 0.05 ? Math.max(0, el / p - el) : null;
      $("#progTitle").textContent = p > 0 ? `Transcribing… ${Math.round(p * 100)}%` : "Loading speech model…";
      $("#progSub").textContent = eta != null ? `About ${secs(eta)} left · runs on this computer` : "Runs on this computer. The first time, the speech model is downloaded once.";
    });
    if (S.pid !== pid) return;
    const proj = await api(`/api/project/${pid}`);
    S.proj = proj; S.rev = proj.rev; loadWords(proj.words);
    toast(`Transcribed ${proj.words.length.toLocaleString()} words`);
    // optional one-click cleanup right after transcription (Settings → Editing)
    if (pref("autoPause", false)) { $("#silence").value = pref("pause", 0.8); sliderFill(); $("#silenceOn").checked = true; $("#silenceRow").hidden = false; S.maxSilence = +$("#silence").value; recompute(true); }
    if (pref("autoFill", false)) $("#fillerBtn").click();
  } catch (e) {
    toast("Transcription failed: " + esc(e.message), { err: true, ms: 9000 });
  } finally { $("#progress").hidden = true; }
}

function loadWords(words) {
  S.words = words; S.dels = Uint8Array.from(words, w => (w.del ? 1 : 0));
  renderDoc(); recompute();
}

function renderDoc() {
  const doc = $("#doc"); doc.innerHTML = ""; S.spans = []; S.gaps = [];
  if (!S.words.length) { doc.innerHTML = `<p class="empty">No speech found in this file.</p>`; return; }
  let p, inPara = 0;
  const newPara = i => {
    p = document.createElement("p");
    const ts = document.createElement("span"); ts.className = "ts"; ts.textContent = fmt(S.words[i].s); ts.dataset.t = S.words[i].s;
    p.append(ts); doc.append(p); inPara = 0;
  };
  newPara(0);
  S.words.forEach((w, i) => {
    if (i > 0) {
      const prev = S.words[i - 1], gap = w.s - prev.e;
      const endSentence = /[.?!…]$/.test(prev.w);
      if (gap > 2 || (endSentence && (gap > 1 || inPara > 60))) newPara(i);
      else p.append(" ");
      if (gap >= 0.6) {
        const g = document.createElement("span");
        g.className = "gap"; g.textContent = gap.toFixed(1) + "s"; g.dataset.a = i - 1;
        p.append(g, " "); S.gaps.push(g);
      }
    }
    const s = document.createElement("span");
    s.className = "w" + (isFiller(w.w) ? " filler" : "") + ((w.p ?? 1) < 0.45 ? " low" : "");
    s.textContent = w.w; s.dataset.i = i;
    p.append(s); S.spans.push(s); inPara++;
  });
}

function recompute(save = false) {
  const d = dur();
  S.segs = keepSegments(S.words, S.dels, d, S.pad, S.maxSilence);
  S.outDur = total(S.segs);
  S.spans.forEach((s, i) => s.classList.toggle("del", !!S.dels[i]));
  for (const g of S.gaps) {
    const a = +g.dataset.a, mid = (S.words[a].e + S.words[a + 1].s) / 2;
    g.classList.toggle("cut", !!(S.dels[a] || S.dels[a + 1]) || !inSeg(mid));
  }
  // live numbers for the cleanup cards
  if (S.words.length) {
    const fill = []; S.words.forEach((w, i) => { if (!S.dels[i] && isFiller(w.w)) fill.push(i); });
    const withF = S.dels.slice(); fill.forEach(i => (withF[i] = 1));
    const fSave = S.outDur - total(keepSegments(S.words, withF, d, S.pad, S.maxSilence));
    $("#fillerInfo").innerHTML = fill.length ? `${fill.length} found · <span class="hl">saves ${secs(fSave)}</span>` : "None left — nice and clean";
    $("#fillerBtn").disabled = !fill.length;
    const thr = +$("#silence").value;
    const base = total(keepSegments(S.words, S.dels, d, S.pad, null));
    const withP = total(keepSegments(S.words, S.dels, d, S.pad, thr));
    let n = 0; for (let i = 0; i < S.words.length - 1; i++) if (!S.dels[i] && !S.dels[i + 1] && S.words[i + 1].s - S.words[i].e > thr) n++;
    $("#pauseInfo").innerHTML = n ? `${n} longer than ${thr.toFixed(1)}s · <span class="hl">${S.maxSilence != null ? "saved" : "saves"} ${secs(base - withP)}</span>` : `No pauses over ${thr.toFixed(1)}s`;
    const cut = S.dels.reduce((a, b) => a + b, 0);
    $("#editInfo").textContent = cut ? `${cut} word${cut > 1 ? "s" : ""} cut · ${Object.keys(S.texts).length || "no"} fixes` : "Nothing cut yet";
  } else {
    $("#fillerInfo").textContent = "um, uh, ee, mm…"; $("#pauseInfo").textContent = "Shorten silences"; $("#editInfo").textContent = "Nothing cut yet";
  }
  const saved = d - S.outDur;
  $("#stat").innerHTML = S.words.length ? `<b>${fmt(S.outDur)}</b><span>of ${fmt(d)}</span>` + (saved > 0.5 ? `<span class="save">−${fmt(saved)}</span>` : "") : "";
  $("#sumOrig").textContent = fmt(d);
  $("#sumFinal").textContent = fmt(S.words.length ? S.outDur : d);
  $("#sumSaved").textContent = S.words.length && saved > 0.05 ? "−" + fmt(saved) : "0:00";
  $("#sumBar").style.width = (S.words.length && d ? S.outDur / d * 100 : 100) + "%";
  $("#undoBtn").disabled = !S.undo.length; $("#redoBtn").disabled = !S.redo.length;
  drawTimeline();
  if (save) scheduleSave();
}
const inSeg = t => S.segs.some(([s, e]) => t >= s && t <= e);

function scheduleSave() {
  $("#saveState").textContent = "Saving…"; $("#saveState").classList.add("saving");
  S.pending = true; clearTimeout(S.saveT);
  S.saveT = setTimeout(saveNow, 500);
}
async function saveNow() {
  clearTimeout(S.saveT);
  const pid = S.pid; if (!pid) return;
  try {
    S.pending = false;
    const r = await api(`/api/project/${pid}`, { method: "PUT",
      body: { words: Array.from(S.dels), texts: S.texts, settings: { pad: S.pad, max_silence: S.maxSilence } } });
    if (pid === S.pid) S.rev = r.rev;
    if (pid === S.pid) { $("#saveState").textContent = "Saved"; $("#saveState").classList.remove("saving"); }
  } catch (e) { $("#saveState").textContent = "Not saved"; toast("Could not save: " + esc(e.message), { err: true }); }
}

/* Live sync: when the project is changed somewhere else (Claude through MCP, another window),
   the open editor picks the change up within a couple of seconds. Undo brings back what was here. */
setInterval(async () => {
  const pid = S.pid;
  if (!pid || S.pending || document.hidden || !S.words?.length) return;
  try {
    const { rev, by } = await api(`/api/project/${pid}/rev`);
    if (pid !== S.pid || S.pending || !S.rev || rev === S.rev) return;
    const p = await api(`/api/project/${pid}`);
    if (pid !== S.pid || S.pending) return;
    if (p.words?.length === S.dels.length) S.undo.push(S.dels.slice()); else S.undo = [];
    S.redo = [];
    const top = $("#docWrap").scrollTop;
    S.proj = p; S.rev = p.rev; S.texts = {};
    S.pad = p.settings.pad; S.maxSilence = p.settings.max_silence;
    $("#silenceOn").checked = S.maxSilence != null; $("#silenceRow").hidden = S.maxSilence == null;
    if (S.maxSilence != null) { $("#silence").value = S.maxSilence; sliderFill(); }
    loadWords(p.words); $("#docWrap").scrollTop = top;
    if (JSON.stringify(p.settings.studio || null) !== JSON.stringify(S.studio)) studioLoad(p.settings.studio);
    toast(by === "claude" ? "Claude edited this project · <a href=\"#\" data-undo>Undo</a>" : "Updated from another window", { ms: 4000 });
  } catch {}
}, 2000);

function commit(mutate) {
  S.undo.push(S.dels.slice()); if (S.undo.length > 300) S.undo.shift();
  S.redo = []; mutate(); recompute(true);
}
function undo() { if (!S.undo.length) return; S.redo.push(S.dels.slice()); S.dels = S.undo.pop(); recompute(true); toast("Undone", { ms: 1200 }); }
function redo() { if (!S.redo.length) return; S.undo.push(S.dels.slice()); S.dels = S.redo.pop(); recompute(true); }

/* ---------------- selection ---------------- */
function selectedWords() {
  const sel = getSelection();
  if (!sel.rangeCount || sel.isCollapsed) return [];
  const r = sel.getRangeAt(0);
  if (!$("#doc").contains(r.commonAncestorContainer)) return [];
  return S.spans.filter(s => r.intersectsNode(s)).map(s => +s.dataset.i);
}
function toggleWords(idx) {
  if (!idx.length) return false;
  const allDeleted = idx.every(i => S.dels[i]);
  commit(() => idx.forEach(i => (S.dels[i] = allDeleted ? 0 : 1)));
  getSelection().removeAllRanges(); $("#selbar").hidden = true;
  return true;
}
let selT;
document.addEventListener("selectionchange", () => { clearTimeout(selT); selT = setTimeout(placeSelbar, 120); });
function placeSelbar() {
  const bar = $("#selbar"), idx = selectedWords();
  if (!idx.length || $("#editor").hidden || document.activeElement?.isContentEditable || $$(".modal").some(m => !m.hidden)) { bar.hidden = true; return; }
  const r = getSelection().getRangeAt(0).getBoundingClientRect(), wrap = $("#docWrap"), wr = wrap.getBoundingClientRect();
  bar.style.left = (r.left + r.width / 2 - wr.left) + "px";
  bar.style.top = (r.top - wr.top + wrap.scrollTop - 10) + "px";
  const restore = idx.every(i => S.dels[i]);
  bar.querySelector("[data-act=cut] span").textContent = restore ? "Restore" : `Cut ${idx.length > 1 ? idx.length + " words" : ""}`.trim();
  bar.hidden = false;
}
$("#selbar").addEventListener("mousedown", e => e.preventDefault());       // keep the selection
$("#selbar").onclick = e => {
  const act = e.target.closest("button")?.dataset.act, idx = selectedWords();
  if (!act || !idx.length) return;
  if (act === "cut") toggleWords(idx);
  if (act === "play") { video.currentTime = S.words[idx[0]].s; video.play(); getSelection().removeAllRanges(); $("#selbar").hidden = true; }
  if (act === "copy") { navigator.clipboard?.writeText(idx.map(i => S.words[i].w).join(" ")); toast("Copied", { ms: 1200 }); }
};

/* click a word -> seek; click a timestamp -> seek; double-click -> fix the word */
$("#doc").addEventListener("mouseup", e => {
  const ts = e.target.closest(".ts");
  if (ts) { video.currentTime = +ts.dataset.t; highlight(true); return; }
  const s = e.target.closest(".w");
  if (!s || s.isContentEditable || !getSelection().isCollapsed) return;
  video.currentTime = S.words[+s.dataset.i].s + 0.01;
  highlight(true);
});
$("#doc").addEventListener("dblclick", e => {
  const s = e.target.closest(".w"); if (!s) return;
  const i = +s.dataset.i, before = S.words[i].w;
  s.contentEditable = "true"; s.focus();
  const r = document.createRange(); r.selectNodeContents(s); getSelection().removeAllRanges(); getSelection().addRange(r);
  const done = ok => {
    s.contentEditable = "false"; s.removeEventListener("keydown", key); s.removeEventListener("blur", blur);
    const v = s.textContent.trim().replace(/\s+/g, " ");
    if (ok && v && v !== before) { S.words[i].w = v; S.texts[i] = v; s.classList.add("fixed"); s.classList.toggle("filler", isFiller(v)); recompute(true); toast("Word fixed", { ms: 1200 }); }
    s.textContent = S.words[i].w;
  };
  const key = ev => { if (ev.key === "Enter") { ev.preventDefault(); done(true); } if (ev.key === "Escape") { ev.preventDefault(); done(false); } ev.stopPropagation(); };
  const blur = () => done(true);
  s.addEventListener("keydown", key); s.addEventListener("blur", blur);
});

/* ---------------- search ---------------- */
function runSearch() {
  S.hits.forEach(i => S.spans[i]?.classList.remove("hit"));
  S.hits = []; S.hitPos = -1;
  const q = $("#search").value.trim().split(/\s+/).map(norm).filter(Boolean);
  if (q.length) {
    for (let i = 0; i <= S.words.length - q.length; i++) {
      let ok = true;
      for (let k = 0; k < q.length; k++) if (norm(S.words[i + k].w) !== q[k]) { ok = false; break; }
      if (ok) for (let k = 0; k < q.length; k++) S.hits.push(i + k);
    }
  }
  S.hits.forEach(i => S.spans[i].classList.add("hit"));
  S.qLen = q.length;
  const n = q.length ? S.hits.length / q.length : 0;
  $("#searchCount").textContent = q.length ? (n ? `${n} found` : "No matches") : "";
  $("#cutAll").hidden = !n;
  $("#cutAll").textContent = S.hits.length && S.hits.every(i => S.dels[i]) ? "Restore all" : `Cut all ${n}`;
}
function jumpHit(dir) {
  const n = S.qLen ? S.hits.length / S.qLen : 0; if (!n) return;
  $$(".w.cur").forEach(x => x.classList.remove("cur"));
  S.hitPos = ((S.hitPos < 0 && dir < 0 ? 0 : S.hitPos) + dir + n) % n;
  const first = S.hits[S.hitPos * S.qLen];
  for (let k = 0; k < S.qLen; k++) S.spans[S.hits[S.hitPos * S.qLen + k]].classList.add("cur");
  S.spans[first].scrollIntoView({ block: "center", behavior: "smooth" });
  video.currentTime = S.words[first].s;
  $("#searchCount").textContent = `${S.hitPos + 1} of ${n}`;
}
function openFind() { $("#findbar").hidden = false; $("#search").focus(); $("#search").select(); }
function closeFind() { $("#search").value = ""; runSearch(); $("#findbar").hidden = true; $$(".w.cur").forEach(x => x.classList.remove("cur")); }
$("#findBtn").onclick = () => ($("#findbar").hidden ? openFind() : closeFind());
$("#findClose").onclick = closeFind;
$("#findNext").onclick = () => jumpHit(1);
$("#findPrev").onclick = () => jumpHit(-1);
$("#search").oninput = runSearch;
$("#search").onkeydown = e => {
  if (e.key === "Enter") { e.preventDefault(); jumpHit(e.shiftKey ? -1 : 1); }
  if (e.key === "Escape") { e.preventDefault(); closeFind(); }
};
$("#undoBtn").onclick = undo;
$("#redoBtn").onclick = redo;
$("#cutAll").onclick = e => {
  e.preventDefault();
  const restore = S.hits.every(i => S.dels[i]), n = S.hits.length;
  commit(() => S.hits.forEach(i => (S.dels[i] = restore ? 0 : 1)));
  runSearch();
  toast(`${restore ? "Restored" : "Cut"} ${n} word${n > 1 ? "s" : ""} · <a href="#" data-undo>Undo</a>`);
};

/* ---------------- cleanup ---------------- */
$("#fillerBtn").onclick = () => {
  const idx = []; S.words.forEach((w, i) => { if (!S.dels[i] && isFiller(w.w)) idx.push(i); });
  if (!idx.length) return;
  commit(() => idx.forEach(i => (S.dels[i] = 1)));
  toast(`Removed ${idx.length} filler sound${idx.length > 1 ? "s" : ""} · <a href="#" data-undo>Undo</a>`);
};
function sliderFill() {
  const el = $("#silence"); el.style.setProperty("--p", ((el.value - el.min) / (el.max - el.min) * 100) + "%");
  $("#silenceVal").textContent = (+el.value).toFixed(1) + "s";
}
$("#silenceOn").onchange = e => {
  $("#silenceRow").hidden = !e.target.checked;
  S.maxSilence = e.target.checked ? +$("#silence").value : null; recompute(true);
};
$("#silence").oninput = e => { sliderFill(); if ($("#silenceOn").checked) S.maxSilence = +e.target.value; recompute(true); };
$("#restoreBtn").onclick = () => {
  if (!S.dels.some(Boolean) && S.maxSilence == null) return;
  commit(() => S.dels.fill(0));
  $("#silenceOn").checked = false; $("#silenceRow").hidden = true; S.maxSilence = null; recompute(true);
  toast("Everything restored · <a href=\"#\" data-undo>Undo</a>");
};
$("#toasts").addEventListener("click", e => { if (e.target.closest("[data-undo]")) { e.preventDefault(); undo(); } });

/* ---------------- playback ---------------- */
const togglePlay = () => (video.paused ? video.play() : video.pause());
$("#playBtn").onclick = togglePlay;
$(".player").onclick = togglePlay;
video.onplay = () => { $("#icPlay").hidden = true; $("#icPause").hidden = false; $(".player").classList.add("playing"); };
video.onpause = () => { $("#icPlay").hidden = false; $("#icPause").hidden = true; $(".player").classList.remove("playing"); };
video.onloadedmetadata = () => { if (!S.proj?.duration) recompute(); drawTimeline(); };
$("#speed").onclick = e => {
  const b = e.target.closest("button"); if (!b) return;
  $$("#speed button").forEach(x => x.classList.toggle("on", x === b));
  video.playbackRate = +b.dataset.v;
};
$("#previewBtn").onclick = e => { S.preview = !S.preview; e.currentTarget.classList.toggle("on", S.preview);
  e.currentTarget.querySelector("span").textContent = S.preview ? "Edited" : "Original";
  toast(S.preview ? "Playing the edited version" : "Playing the original", { ms: 1500 }); };

/* ---------------- Studio sound ----------------
   The clean track is rendered once on this computer (studio.wav). While previewing, the video is
   muted and the clean track follows it: play, pause, seek and speed stay in step. */
const studioAudio = $("#studioAudio");
S.studio = null; S.ab = 1; S.studioBusy = false;
function studioInfo(st) {
  $("#studioInfo").textContent = !st ? "Remove background noise, clearer voice"
    : `${st.strength[0].toUpperCase() + st.strength.slice(1)} · ${st.noise === "learned from pauses" ? "learned from pauses" : "noise estimated"}`;
}
function studioReset() { studioAudio.pause(); studioAudio.removeAttribute("src"); video.muted = false; }
function studioLoad(st) {
  studioReset();
  S.studio = st || null; S.ab = 1;
  $("#studioOn").checked = !!st; $("#studioRow").hidden = !st; $("#studioProg").hidden = true;
  $$("#studioSeg button").forEach(b => b.classList.toggle("on", b.dataset.s === (st?.strength || "medium")));
  $$("#studioAB button").forEach(b => b.classList.toggle("on", b.dataset.ab === "1"));
  if (st) studioAudio.src = `/media/${S.pid}/studio?v=${Math.round(st.at || 0)}`;
  studioInfo(st);
}
async function studioRun(strength) {
  const pid = S.pid;
  if (S.studioBusy) return;
  S.studioBusy = true;
  $("#studioRow").hidden = false; $("#studioProg").hidden = false; $("#studioSeg").classList.add("busy");
  const bar = $("#studioProg span"); bar.style.width = "2%";
  $("#studioInfo").textContent = "Cleaning up the sound on this computer…";
  try {
    const { job } = await api(`/api/project/${pid}/studio`, { method: "POST", body: { strength } });
    const st = await waitJob(job, p => { bar.style.width = Math.max(2, p * 100) + "%"; });
    if (S.pid !== pid) return;
    const t = video.currentTime;
    S.rev = (await api(`/api/project/${pid}/rev`)).rev;
    studioLoad(st); studioAudio.currentTime = t;
    toast(st.noise === "learned from pauses" ? "Studio sound on · noise learned from your pauses" : "Studio sound on", { ms: 2600 });
  } catch (e) {
    toast("Studio sound failed: " + esc(e.message), { err: true, ms: 9000 });
    if (S.pid === pid) studioLoad(S.studio);
  } finally { S.studioBusy = false; $("#studioSeg").classList.remove("busy"); $("#studioProg").hidden = true; }
}
$("#studioOn").onchange = async e => {
  if (e.target.checked) return studioRun($("#studioSeg button.on")?.dataset.s || "medium");
  if (S.studioBusy) { e.target.checked = true; return; }
  try { await api(`/api/project/${S.pid}/studio`, { method: "POST", body: { strength: null } }); S.rev = (await api(`/api/project/${S.pid}/rev`)).rev; studioLoad(null); toast("Studio sound off", { ms: 1500 }); }
  catch (err) { e.target.checked = true; toast(esc(err.message), { err: true }); }
};
$("#studioSeg").onclick = e => {
  const b = e.target.closest("button"); if (!b || b.classList.contains("on")) return;
  $$("#studioSeg button").forEach(x => x.classList.toggle("on", x === b));
  studioRun(b.dataset.s);
};
$("#studioAB").onclick = e => {
  const b = e.target.closest("button"); if (!b) return;
  S.ab = +b.dataset.ab;
  $$("#studioAB button").forEach(x => x.classList.toggle("on", x === b));
};
function studioSync() {
  const on = !!(S.studio && studioAudio.src && S.ab && !S.studioBusy);
  video.muted = on;
  if (!on || video.paused) { if (!studioAudio.paused) studioAudio.pause(); return; }
  if (studioAudio.playbackRate !== video.playbackRate) studioAudio.playbackRate = video.playbackRate;
  if (Math.abs(studioAudio.currentTime - video.currentTime) > 0.08) studioAudio.currentTime = video.currentTime;
  if (studioAudio.paused) studioAudio.play().catch(() => {});
}

function outTime(t) {
  let acc = 0;
  for (const [s, e] of S.segs) { if (t < s) return acc; if (t <= e) return acc + t - s; acc += e - s; }
  return acc;
}
function tick() {
  requestAnimationFrame(tick);
  if (!S.pid) return;
  let t = video.currentTime;
  const preview = S.preview && S.segs.length && S.words.length;
  if (preview && !video.paused && !inSeg(t)) {
    const next = S.segs.find(([s]) => s > t);
    if (next) video.currentTime = t = next[0]; else { video.pause(); video.currentTime = t = S.segs.at(-1)[1]; }
  }
  studioSync();
  $("#tCur").textContent = fmt(preview ? outTime(t) : t);
  $("#tDur").textContent = fmt(preview ? S.outDur : dur());
  $("#playhead").style.left = `calc(${(t / (dur() || 1)) * 100}% - 1px)`;
  highlight(false);
}
function highlight(force) {
  const t = video.currentTime, w = S.words;
  let lo = 0, hi = w.length - 1, i = -1;
  while (lo <= hi) { const m = (lo + hi) >> 1; if (w[m].s <= t) { i = m; lo = m + 1; } else hi = m - 1; }
  if (i >= 0 && t > w[i].e + 0.35) i = -1;
  if (i === S.now && !force) return;
  S.spans[S.now]?.classList.remove("now");
  S.now = i;
  const s = S.spans[i];
  if (!s) return;
  s.classList.add("now");
  if (!video.paused || force) {
    const r = s.getBoundingClientRect(), box = $("#docWrap").getBoundingClientRect();
    if (r.top < box.top + 80 || r.bottom > box.bottom - 100) s.scrollIntoView({ block: "center", behavior: "smooth" });
  }
}
requestAnimationFrame(tick);

/* ---------------- waveform timeline ---------------- */
function drawTimeline() {
  const c = $("#tl"), dpr = devicePixelRatio || 1, w = c.clientWidth, h = c.clientHeight;
  if (!w || $("#editor").hidden) return;
  c.width = w * dpr; c.height = h * dpr;
  const g = c.getContext("2d"); g.scale(dpr, dpr);
  const d = dur() || 1, css = getComputedStyle(document.documentElement);
  const blue = css.getPropertyValue("--blue").trim(), red = css.getPropertyValue("--red").trim(), dim = css.getPropertyValue("--label-3").trim();
  const bw = 3, step = 4, n = Math.floor(w / step), mid = h / 2;
  for (let k = 0; k < n; k++) {
    const t = (k + .5) / n * d;
    let v;
    if (S.peaks) { const a = Math.floor(k / n * S.peaks.length), b = Math.max(a + 1, Math.floor((k + 1) / n * S.peaks.length)); v = Math.max(...S.peaks.slice(a, b)); }
    else v = S.words.some(x => t >= x.s && t <= x.e) ? .5 : .06;
    const kept = !S.words.length || inSeg(t);
    g.fillStyle = kept ? blue : red; g.globalAlpha = kept ? .85 : .35;
    const bh = Math.max(2, v * (h - 16));
    g.beginPath(); g.roundRect ? g.roundRect(k * step, mid - bh / 2, bw, bh, 1.5) : g.rect(k * step, mid - bh / 2, bw, bh); g.fill();
  }
  if (S.words.length) {                         // cut bands along the bottom
    g.globalAlpha = .9; g.fillStyle = red; let prev = 0;
    for (const [s, e] of [...S.segs, [d, d]]) { if (s - prev > 0.01) g.fillRect(prev / d * w, h - 3, (s - prev) / d * w, 3); prev = e; }
  }
  g.globalAlpha = 1;
}
addEventListener("resize", drawTimeline);
$("#timeline").onclick = e => {
  const r = e.currentTarget.getBoundingClientRect();
  video.currentTime = (e.clientX - r.left) / r.width * dur(); highlight(true);
};
$("#timeline").onmousemove = e => {
  const r = e.currentTarget.getBoundingClientRect(), x = e.clientX - r.left, tip = $("#tlTip");
  tip.hidden = false; tip.style.left = Math.min(Math.max(x, 24), r.width - 24) + "px"; tip.textContent = fmt(x / r.width * dur());
};
$("#timeline").onmouseleave = () => ($("#tlTip").hidden = true);

/* ---------------- export sheet ---------------- */
let expFormat = "mp4";
$("#exportBtn").onclick = openExport;
function openExport() {
  if (!S.words.length) return toast("Wait for the transcript first");
  const video_ = S.proj.has_video;
  $$("#formats button").forEach(b => { b.disabled = !video_ && (b.dataset.f === "mp4" || b.dataset.f === "vertical"); });
  if (!video_ && (expFormat === "mp4" || expFormat === "vertical")) expFormat = "mp3";
  selectFormat(expFormat);
  const saved = dur() - S.outDur;
  $("#expSummary").textContent = `${fmt(S.outDur)} final` + (saved > 0.5 ? ` · −${fmt(saved)}` : "");
  $("#expProgress").hidden = true; $("#expGo").disabled = false;
  getSelection().removeAllRanges(); $("#selbar").hidden = true;
  $("#exportSheet").hidden = false;
}
function selectFormat(f) {
  expFormat = f;
  $$("#formats button").forEach(b => b.classList.toggle("on", b.dataset.f === f));
  $("#optCaptions").hidden = !(f === "mp4" || f === "vertical");
  $("#optNorm").hidden = !(f === "mp4" || f === "vertical" || f === "mp3" || f === "wav");
  $("#optStudio").hidden = !S.studio || !(f === "mp4" || f === "vertical" || f === "mp3" || f === "wav");
  $("#expOptions").hidden = $("#optCaptions").hidden && $("#optNorm").hidden && $("#optStudio").hidden;
  if (f === "vertical") $("#expCaptions").checked = true;
  $("#expGo").textContent = f === "srt" || f === "txt" ? "Download" : "Export";
  engineNote();
}
function engineNote() {
  const f = expFormat, ext = (S.proj?.name.match(/\.[^.]+$/)?.[0] || "").toLowerCase();
  const el = $("#expEngine");
  el.hidden = f === "srt" || f === "txt";
  const studio = !!S.studio && $("#expStudio").checked;
  const fast = !$("#expCaptions").checked && !$("#expNorm").checked &&
    ((f === "mp4" && [".mp4", ".mov", ".m4v", ".m4a"].includes(ext) && !studio) || (f === "wav" && (ext === ".wav" || studio)));
  el.classList.toggle("fast", fast);
  el.querySelector("b").textContent = fast ? "Instant and lossless" : "Re-encoded";
  el.querySelector("small").textContent = fast
    ? "Cutscript Engine copies the original frames untouched. Takes seconds, even for long videos."
    : f === "mp3" ? "MP3 is always re-encoded."
    : studio && f === "mp4" ? "The picture is redrawn once to carry the cleaned-up sound. Turn Studio sound off here for an instant, lossless export." : f === "vertical" ? "Reframing to 9:16 redraws every frame." :
      "Captions or loudness change the picture or sound, so the file is re-encoded. Turn them off for an instant, lossless export.";
}
$("#expCaptions").addEventListener("change", engineNote);
$("#expNorm").addEventListener("change", engineNote);
$("#expStudio").addEventListener("change", engineNote);
$("#formats").onclick = e => { const b = e.target.closest("button"); if (b) selectFormat(b.dataset.f); };
$("#expGo").onclick = async () => {
  await saveNow();
  const pid = S.pid, f = expFormat;
  if (f === "srt" || f === "txt") { download(`/api/project/${pid}/${f}`); $("#exportSheet").hidden = true; return toast(f === "srt" ? "Subtitles downloaded" : "Transcript downloaded"); }
  $("#expGo").disabled = true; $("#expProgress").hidden = false;
  const bar = $("#expProgress .bar span"), pct = $("#expProgress b");
  try {
    const { job } = await api(`/api/project/${pid}/export`, { method: "POST", body: {
      format: f === "vertical" ? "mp4" : f, vertical: f === "vertical",
      burn_captions: $("#expCaptions").checked, normalize: $("#expNorm").checked,
      studio: !!S.studio && $("#expStudio").checked } });
    const t0 = performance.now();
    const res = await waitJob(job, p => { bar.style.width = p * 100 + "%"; pct.textContent = Math.round(p * 100) + "%"; });
    if (res.lossless) toast(`Lossless export in ${((performance.now() - t0) / 1000).toFixed(1)}s · original quality kept`, { ms: 5000 });
    const url = `/api/project/${pid}/download/${encodeURIComponent(res.file)}`;
    download(url, res.file);
    $("#exportSheet").hidden = true;
    toast(`Exported ${fmt(res.duration)} · <a href="${url}" download>Download again</a>`, { ms: 8000 });
  } catch (e) { toast("Export failed: " + esc(e.message), { err: true, ms: 9000 }); }
  finally { $("#expGo").disabled = false; $("#expProgress").hidden = true; }
};

/* ---------------- keyboard ---------------- */
addEventListener("keydown", e => {
  const mod = e.ctrlKey || e.metaKey, k = e.key.toLowerCase();
  if (mod && k === ",") { e.preventDefault(); openSettings(); return; }
  if (e.key === "Escape" && !$$(".modal").every(m => m.hidden)) { $$(".modal").forEach(m => (m.hidden = true)); return; }
  if ($("#editor").hidden) return;
  if (mod && k === "f") { e.preventDefault(); openFind(); return; }
  if (e.target.closest("input, select, textarea") || e.target.isContentEditable || !$$(".modal").every(m => m.hidden)) return;
  if ((e.key === "Delete" || e.key === "Backspace") && toggleWords(selectedWords())) e.preventDefault();
  else if (mod && k === "z") { e.preventDefault(); e.shiftKey ? redo() : undo(); }
  else if (mod && k === "y") { e.preventDefault(); redo(); }
  else if (mod && k === "e") { e.preventDefault(); openExport(); }
  else if (mod && k === "s") { e.preventDefault(); saveNow(); toast("Saved", { ms: 1000 }); }
  else if (e.key === " " || k === "k") { e.preventDefault(); video.paused ? video.play() : video.pause(); }
  else if (k === "j" || (e.key === "ArrowLeft" && !mod)) { video.currentTime -= 5; highlight(true); }
  else if (k === "l" || (e.key === "ArrowRight" && !mod)) { video.currentTime += 5; highlight(true); }
  else if (e.key === "?") openSettings("shortcuts");
  else if (e.key === "Escape") { if (!$("#findbar").hidden) closeFind(); getSelection().removeAllRanges(); $("#selbar").hidden = true; }
});
$("#backBtn").onclick = async () => { await saveNow(); location.hash = ""; };
addEventListener("beforeunload", () => { if (S.pid) navigator.sendBeacon && saveNow(); });

/* ---------------- sheets: privacy + settings (superadmin) ---------------- */
$$(".modal").forEach(m => m.addEventListener("click", e => { if (e.target === m || e.target.closest("[data-close]")) m.hidden = true; }));
$$("[data-settings]").forEach(b => b.onclick = () => openSettings(b.dataset.settings));
$$(".prefs-nav [data-pane]").forEach(b => b.onclick = () => showPane(b.dataset.pane));
$$("[data-goto]").forEach(b => b.onclick = () => showPane(b.dataset.goto));
/* Settings → Claude: ready-to-paste MCP setup for this computer */
let mcpInfo = null, mcpApp = "desktop";
async function renderMcp() {
  if (!mcpInfo) { try { mcpInfo = await api("/api/mcp"); } catch { return; } }
  const { command, args, env, desktop_config } = mcpInfo;
  const q = a => /[\s"]/.test(a) ? `"${a.replace(/"/g, '\\"')}"` : a;
  const entry = { command, args, ...(Object.keys(env).length ? { env } : {}) };
  const steps = {
    desktop: [`In Claude Desktop open <b>Settings → Developer → Edit Config</b> (the file is <code>${esc(desktop_config)}</code>).`,
              "Paste this inside, save, and restart Claude Desktop.", "Ask Claude: <i>“What Cutscript projects do I have?”</i>"],
    code: ["Run this once in a terminal.", "Start <code>claude</code> and ask: <i>“Remove the filler words from my latest Cutscript project.”</i>"],
    other: ["Add a <b>stdio</b> MCP server with this command, arguments and environment.", "Any app that supports MCP (the open standard) can connect."],
  }[mcpApp];
  $("#mcpSteps").innerHTML = steps.map(x => `<li>${x}</li>`).join("");
  $("#mcpConfig").textContent = mcpApp === "code"
    ? `claude mcp add cutscript --scope user ${Object.entries(env).map(([k, v]) => `-e ${k}=${v} `).join("")}-- ${[command, ...args].map(q).join(" ")}`
    : mcpApp === "desktop" ? JSON.stringify({ mcpServers: { cutscript: entry } }, null, 2).replace(/\[\s+([^\]]*?)\s+\]/g, (m, x) => "[" + x.split(/,\s+/).join(", ") + "]")
    : `command: ${command}\nargs:    ${args.join(" ")}` + (Object.keys(env).length ? `\nenv:     ${Object.entries(env).map(([k, v]) => k + "=" + v).join(" ")}` : "");
}
$("#mcpApp").onclick = e => { const b = e.target.closest("button"); if (!b) return; mcpApp = b.dataset.app;
  $$("#mcpApp button").forEach(x => x.classList.toggle("on", x === b)); renderMcp(); };
$("#mcpCopy").onclick = async () => {
  try { await navigator.clipboard.writeText($("#mcpConfig").textContent); toast("Copied", { ms: 1200 }); }
  catch { getSelection().selectAllChildren($("#mcpConfig")); toast("Press Ctrl+C to copy", { ms: 2000 }); }
};

function showPane(name) {
  if (name === "claude") renderMcp();
  $$(".prefs-nav > button").forEach(b => b.classList.toggle("on", b.dataset.pane === name));
  $$(".pane").forEach(p => p.classList.toggle("on", p.dataset.pane === name));
  $(".prefs-body").scrollTop = 0;
}
const bytes = n => n > 1e9 ? (n / 1e9).toFixed(1) + " GB" : Math.max(1, Math.round(n / 1e6)) + " MB";
async function openSettings(pane = "profile") {
  const me = await loadMe(true) || S.me;
  const admin = S.me.role === "admin";
  paintAvatar($("#meAvatar"), S.me.name); paintAvatar($("#heroAvatar"), S.me.name);
  $("#meName").textContent = S.me.name; $("#nameInput").value = S.me.name;
  $("#whoami").textContent = admin ? "Superadmin" : "Member";
  $("#roleBadge").textContent = admin ? "Superadmin" : "Member";
  $("#roleText").textContent = admin ? (S.me.here ? "You're at this computer, so you control everything." : "Signed in with the admin link.")
    : "Invited by the owner of this computer. You see only your own projects.";
  $("#signedWhere").textContent = S.me.here ? "On this computer" : "From another device";
  $("#signOut").hidden = !!S.me.here;
  $("#tfaState").textContent = S.me.two_factor ? "On" : "Off";
  $("#myProjects").textContent = projList.length || (await api("/api/projects").catch(() => [])).length;
  $("#aboutVersion").textContent = "Version " + S.me.version;
  $$(".admin-only").forEach(b => (b.hidden = !admin));
  $("#defLang").innerHTML = $("#lang").innerHTML; $("#defLang").value = $("#lang").value;
  $("#defModel").innerHTML = $("#model").innerHTML; $("#defModel").value = $("#model").value;
  const t = localStorage.getItem("theme") || "system";
  $$("#themeSeg button").forEach(b => b.classList.toggle("on", b.dataset.t === t));
  $("#prefAutoFill").checked = pref("autoFill", false); $("#prefAutoPause").checked = pref("autoPause", false);
  $("#prefPreview").checked = pref("preview", true); $("#prefPause").value = pref("pause", 0.8); prefSlider();
  $("#installBtn2").disabled = !installEvt;
  $("#tfaSetup").hidden = true;
  renderTfa(S.me.two_factor);
  if (admin) await renderAdmin();
  if (!admin && (pane === "people" || pane === "storage")) pane = "profile";
  showPane(pane);
  getSelection().removeAllRanges(); $("#selbar").hidden = true;
  $("#settings").hidden = false;
}
$("#nameInput").addEventListener("keydown", e => { if (e.key === "Enter") e.target.blur(); if (e.key === "Escape") { e.target.value = S.me.name; e.target.blur(); } });
$("#nameInput").addEventListener("blur", async e => {
  const v = e.target.value.trim();
  if (!v || v === S.me.name) { e.target.value = S.me.name; return; }
  const r = await api("/api/me", { method: "PUT", body: { name: v } }).catch(() => null);
  if (!r) return toast("Couldn't save your name", { err: true });
  S.me.name = r.name; e.target.value = r.name;
  paintAvatar($("#meAvatar"), r.name); paintAvatar($("#heroAvatar"), r.name); $("#meName").textContent = r.name;
  loadMe(); if (!S.pid) showHome();
  toast("Name saved", { ms: 1200 });
});
$("#signOut").onclick = async () => { await api("/api/logout", { method: "POST" }); location.replace("/"); };
$("#themeSeg").onclick = e => {
  const b = e.target.closest("button"); if (!b) return;
  const t = b.dataset.t;
  if (t === "system") { localStorage.removeItem("theme"); delete document.documentElement.dataset.theme; }
  else { localStorage.setItem("theme", t); document.documentElement.dataset.theme = t; }
  $$("#themeSeg button").forEach(x => x.classList.toggle("on", x === b));
  drawTimeline();
};
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => drawTimeline());
function prefSlider() { const el = $("#prefPause"); el.style.setProperty("--p", ((el.value - el.min) / (el.max - el.min) * 100) + "%"); $("#prefPauseVal").textContent = (+el.value).toFixed(1) + "s"; }
$("#prefPause").oninput = e => { prefSlider(); setPref("pause", +e.target.value); };
$("#prefAutoFill").onchange = e => setPref("autoFill", e.target.checked);
$("#prefAutoPause").onchange = e => setPref("autoPause", e.target.checked);
$("#prefPreview").onchange = e => setPref("preview", e.target.checked);
$("#replayIntro").onclick = () => { localStorage.removeItem("introSeen"); location.href = "/?intro"; };
$("#installBtn2").onclick = () => $("#installBtn").click();
function renderTfa(on) {
  const local = !!S.me?.here;
  $("#tfaState").textContent = on ? "On" : "Off";
  $("#tfaBtn").textContent = on ? "Turn off" : "Turn on";
  $("#tfaBtn").classList.toggle("tint", !on);
  $("#tfaHint").innerHTML = on ? `<span class="pill-ok">On</span> Signing in from another device asks for an authenticator code.`
    : local ? "Protects your admin link when you open Cutscript from another device."
    : "Ask for a code from Google Authenticator every time you sign in.";
  $("#tfaBtn").dataset.on = on ? "1" : "";
}
$("#tfaBtn").onclick = async () => {
  if ($("#tfaBtn").dataset.on) {
    let body = {};
    if (!S.me?.here) { const code = prompt("Enter a current code from your authenticator app to turn two-factor off:"); if (!code) return; body = { code }; }
    try { await api("/api/2fa/disable", { method: "POST", body }); renderTfa(false); toast("Two-factor turned off"); }
    catch (e) { toast(esc(e.message), { err: true }); }
    return;
  }
  const s = await api("/api/2fa/setup", { method: "POST" });
  $("#tfaQr").src = s.qr; $("#tfaSecret").textContent = s.secret;
  $("#tfaSetup").hidden = false; $("#tfaCode").value = ""; $("#tfaCode").focus();
};
$("#tfaForm").onsubmit = async e => {
  e.preventDefault();
  try {
    await api("/api/2fa/enable", { method: "POST", body: { code: $("#tfaCode").value.replace(/\D/g, "") } });
    $("#tfaSetup").hidden = true; renderTfa(true); toast("Two-factor is on");
  } catch (err) { toast(esc(err.message), { err: true }); $("#tfaCode").select(); }
};
async function renderAdmin() {
  const a = await api("/api/admin");
  $("#stProjects").textContent = a.projects;
  $("#stSize").textContent = bytes(a.storage_bytes);
  $("#stBar").style.width = Math.min(100, Math.max(2, a.storage_bytes / 2e10 * 100)) + "%";
  $$(".dataDir").forEach(x => { x.textContent = a.data_dir; x.title = a.data_dir; });
  $("#netOff").hidden = a.network; $("#netOn").hidden = !a.network;
  S.lanBase = a.lan_base;
  renderTfa(a.admin_two_factor);
  const ul = $("#people"); ul.innerHTML = "";
  for (const u of a.users) {
    const li = document.createElement("li");
    li.innerHTML = `<span class="name"></span>${u.two_factor ? `<span class="pill-ok" title="Two-factor on">2FA</span><button class="reset2fa" title="Lost their phone? Let them set it up again">Reset 2FA</button>` : ""}<span class="muted">${u.projects} project${u.projects === 1 ? "" : "s"}</span><button>Revoke</button>`;
    li.querySelector(".name").textContent = u.name;
    li.querySelector(".reset2fa")?.addEventListener("click", async ev => {
      ev.stopPropagation();
      if (!confirm(`Reset two-factor for ${u.name}? They can sign in with their link and set it up again.`)) return;
      await api(`/api/admin/users/${u.id}/2fa`, { method: "DELETE" }); renderAdmin();
    });
    li.querySelector("button").onclick = async () => {
      if (!confirm(`Revoke access for ${u.name}? Their link stops working immediately.`)) return;
      await api(`/api/admin/users/${u.id}`, { method: "DELETE" }); renderAdmin();
    };
    ul.append(li);
  }
}
$("#inviteForm").onsubmit = async e => {
  e.preventDefault();
  const u = await api("/api/admin/users", { method: "POST", body: { name: $("#inviteName").value } });
  const link = (S.lanBase || location.origin) + u.path;
  const out = $("#inviteOut"); out.hidden = false;
  out.innerHTML = `<b>Invite link for <span></span></b><br><code></code><br>Send it privately — anyone with this link can use Cutscript as this person.`;
  out.querySelector("span").textContent = u.name; out.querySelector("code").textContent = link;
  navigator.clipboard?.writeText(link).then(() => toast("Invite link copied"));
  $("#inviteName").value = ""; renderAdmin();
};
const setDefault = (k, v) => { $("#" + (k === "language" ? "lang" : "model")).value = v; localStorage.setItem(k === "language" ? "lang" : "model", v);
  if (S.me?.role === "admin") api("/api/admin/defaults", { method: "PUT", body: { [k]: v } }).catch(() => {}); };
$("#defLang").onchange = e => setDefault("language", e.target.value);
$("#defModel").onchange = e => setDefault("model", e.target.value);

/* ---------------- install as an app (PWA) ---------------- */
if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js").catch(() => {});
let installEvt;
addEventListener("beforeinstallprompt", e => { e.preventDefault(); installEvt = e; $("#installBtn").hidden = false; });
$("#installBtn").onclick = async () => { installEvt?.prompt(); await installEvt?.userChoice; $("#installBtn").hidden = true; };

route();

/* ---------------- first-run intro: "hello", edited ---------------- */
(function intro() {
  const el = $("#intro"), q = new URLSearchParams(location.search);
  if (q.has("nointro") || (localStorage.getItem("introSeen") && !q.has("intro"))) return;
  el.hidden = false;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const timers = [], at = (ms, fn) => timers.push(setTimeout(fn, ms));
  const end = () => {
    timers.forEach(clearTimeout); localStorage.setItem("introSeen", "1");
    el.classList.add("out"); setTimeout(() => el.remove(), 650);
  };
  el.addEventListener("click", e => e.target.closest("[data-intro-end]") && end());
  addEventListener("keydown", function k(e) { if (!el.isConnected) return removeEventListener("keydown", k);
    if (e.key === "Escape" || (e.key === "Enter" && el.classList.contains("final"))) { e.preventDefault(); end(); } });
  if (reduced) { el.classList.add("final"); return; }

  const words = $$("#intro .iw"), hello = $("#intro .hello b"), wave = $("#intro .intro-wave");
  // waveform: first 40% of bars belong to the "um, so…" words
  const N = 44, bars = [];
  for (let i = 0; i < N; i++) { const b = document.createElement("span"); if (i < 17) b.className = "c0"; wave.append(b); bars.push(b); }
  const level = i => (i < 17 ? 18 + 30 * Math.abs(Math.sin(i * 1.7)) : 35 + 60 * Math.abs(Math.sin(i * .9) * Math.cos(i * .37)));
  words.forEach((w, i) => at(250 + i * 380, () => w.classList.add("in")));
  bars.forEach((b, i) => at(300 + i * 26, () => (b.style.height = level(i) + "%")));
  at(1750, () => words.slice(0, 2).forEach(w => w.classList.add("sel")));            // select "um, so…"
  at(2250, () => { words.slice(0, 2).forEach(w => w.classList.replace("sel", "struck")); bars.slice(0, 17).forEach(b => b.classList.add("c")); });
  at(2850, () => { words.slice(0, 2).forEach(w => w.classList.add("gone")); bars.slice(0, 17).forEach(b => b.classList.add("gone")); });
  const hellos = ["salom", "привет", "hola", "bonjour", "こんにちは", "你好", "مرحبا", "hello"];
  hellos.forEach((h, i) => at(3700 + i * 520, () => { hello.classList.add("swap"); setTimeout(() => { hello.textContent = h; hello.classList.remove("swap"); }, 280); }));
  // keep the waveform alive while the greetings cycle
  at(3600, () => { const t0 = performance.now(); (function breathe(t) { if (!el.isConnected || el.classList.contains("final")) return;
    bars.slice(17).forEach((b, i) => (b.style.height = 30 + 55 * Math.abs(Math.sin((t - t0) / 260 + i * .55)) + "%")); requestAnimationFrame(breathe); })(t0); });
  at(3700 + hellos.length * 520 + 500, () => el.classList.add("final"));
})();
