"use strict";
// Open AY Desktop, part 2 of the window: projects, scheduled tasks, the terminal and preview panel,
// export, dictation and quick entry. Uses the helpers and state from app.js (loaded first).

// ---------------------------------------------------------------- projects
const proj = { current: null, folders: [] };
async function loadProjects() {
  try { state.projects = (await api("/api/projects")).projects; } catch { state.projects = []; }
  if (state.projectFilter && !state.projects.some((p) => p.id === state.projectFilter)) state.projectFilter = "";
  renderProjectPicker(); renderChatList();
}
function renderProjectPicker() {
  const p = state.projects.find((x) => x.id === state.projectFilter);
  $("#projectBtn .name").textContent = p ? p.name : "All chats";
  $("#projectBtn").classList.toggle("on", Boolean(p));
  $("#projectMenu").innerHTML = `<button type="button" role="menuitem" data-proj="" class="${p ? "" : "sel"}">${ic("project", "sm")}All chats</button>`
    + state.projects.map((x) => `<button type="button" role="menuitem" data-proj="${esc(x.id)}" class="${x.id === state.projectFilter ? "sel" : ""}">${ic("folder", "sm")}${esc(x.name)}</button>`).join("")
    + `<div class="menu-sep"></div><button type="button" role="menuitem" data-proj-manage>${ic("settings", "sm")}Manage projects…</button>`;
}
$("#projectBtn").addEventListener("click", (e) => { e.stopPropagation(); $("#projectMenu").classList.toggle("open"); });
document.addEventListener("click", (e) => { if (!e.target.closest(".proj-picker")) $("#projectMenu").classList.remove("open"); });
$("#projectMenu").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return; $("#projectMenu").classList.remove("open");
  if (b.hasAttribute("data-proj-manage")) { openProjects(state.projectFilter); return; }
  state.projectFilter = b.dataset.proj || ""; renderProjectPicker(); renderChatList();
  if (state.chat && state.projectFilter && state.chat.projectId !== state.projectFilter) newChat();
  toast(state.projectFilter ? "New chats start in this project" : "Showing all chats");
});

function openProjects(id) { openSettings("secProjects", { project: id }); }
async function showProjects(id) {  // Settings > Projects
  await loadProjects();
  const pick = [id, proj.current, state.projects[0]?.id].find((x) => x && state.projects.some((p) => p.id === x));
  editProject(pick || null);
}
function renderProjectList() {
  $("#projectList").innerHTML = state.projects.map((p) => `<button class="skill-item ${p.id === proj.current ? "sel" : ""}" data-pid="${esc(p.id)}" type="button"><span class="av c${hashIndex(p.id, 4)}">${esc(initials(p.name))}</span><span class="tx"><div class="n">${esc(p.name)}</div><div class="d">${(p.folders || []).length} folder${(p.folders || []).length === 1 ? "" : "s"}</div></span></button>`).join("")
    || '<div class="skill-list-note">No projects yet. Create one to group chats that share folders, instructions and memory.</div>';
}
async function editProject(id) {
  proj.current = id; const p = state.projects.find((x) => x.id === id) || { name: "", instructions: "", folders: [], capabilities: {}, skills: [] };
  $("#projName").value = p.name; $("#projInstructions").value = p.instructions || ""; proj.folders = (p.folders || []).map((f) => ({ ...f }));
  const c = p.capabilities || {};
  $("#projMode").value = c.mode || (c.editMode ? modeOf(c) : "");
  $("#projDelete").disabled = !id; $("#projNewChat").disabled = !id; $("#projMemory").value = ""; $("#projMemory").disabled = !id;
  $("#projMemory").placeholder = id ? "- Ships on Fridays" : "Save the project first";
  renderProjFolders(); renderProjectList();
  try {
    const sk = (await api("/api/skills")).skills; const on = new Set(p.skills || []);
    $("#projSkills").innerHTML = sk.map((s) => `<label class="skill-check"><span>${esc(s.name)}<span class="d">${esc(s.description)}</span></span><input type="checkbox" data-skill="${esc(s.id)}" ${on.has(s.id) ? "checked" : ""}></label>`).join("") || '<span class="help">No skills yet.</span>';
  } catch {}
  if (id) { try { const m = await api("/api/memory?scope=" + encodeURIComponent(id)); if (proj.current === id) { $("#projMemory").value = m.text; proj.memory = m.text; } } catch {} }
}
function renderProjFolders() {
  $("#projFolders").innerHTML = proj.folders.map((f, i) => `<div class="folder-row" data-i="${i}">${ic("folder", "sm")}<span class="p" title="${esc(f.path)}">&lrm;${esc(f.path)}</span><label>Allow edits <input type="checkbox" class="small" data-pw="${i}" ${f.write ? "checked" : ""}></label><button class="icon-btn sm" type="button" data-pdel="${i}" aria-label="Remove folder">${ic("x", "sm")}</button></div>`).join("")
    || '<div class="help">No folders: chats in this project start without file access.</div>';
}
$("#projFolders").addEventListener("click", (e) => {
  const d = e.target.closest("[data-pdel]"); if (d) { proj.folders.splice(+d.dataset.pdel, 1); renderProjFolders(); return; }
  const w = e.target.closest("[data-pw]"); if (w) proj.folders[+w.dataset.pw].write = w.checked;
});
function projAddFolder(raw) { const p = String(raw || "").trim().replace(/^"|"$/g, ""); if (!p) return; if (!proj.folders.some((f) => f.path.toLowerCase() === p.toLowerCase())) proj.folders.push({ path: p, write: false }); $("#projFolderPath").value = ""; renderProjFolders(); }
$("#projAddFolder").addEventListener("click", () => projAddFolder($("#projFolderPath").value));
$("#projBrowse").addEventListener("click", async () => {
  try { const picked = window.openay?.pickFolder ? await window.openay.pickFolder() : (await api("/api/pick-folder", { method: "POST" })).path; if (picked) projAddFolder(picked); } catch (e) { toast(e.message); }
});
$("#projectList").addEventListener("click", (e) => { const b = e.target.closest("[data-pid]"); if (b) editProject(b.dataset.pid); });
$("#projectNew").addEventListener("click", () => { editProject(null); $("#projName").focus(); });
$("#projSave").addEventListener("click", async () => {
  const body = { id: proj.current || undefined, name: $("#projName").value, instructions: $("#projInstructions").value, folders: proj.folders,
    capabilities: $("#projMode").value ? { mode: $("#projMode").value } : {},
    skills: [...document.querySelectorAll("#projSkills [data-skill]")].filter((x) => x.checked).map((x) => x.dataset.skill) };
  try {
    const saved = await api("/api/projects", { method: "POST", body: JSON.stringify(body) });
    if (proj.current && $("#projMemory").value !== (proj.memory ?? ""))
      await api("/api/memory", { method: "POST", body: JSON.stringify({ scope: saved.id, text: $("#projMemory").value }) });
    await loadProjects(); editProject(saved.id); toast("Project saved");
  } catch (e) { toast(e.message); }
});
$("#projDelete").addEventListener("click", async () => {
  const p = state.projects.find((x) => x.id === proj.current); if (!p || !confirm(`Delete the project "${p.name}" and its memory?\n\nIts chats stay, outside any project. Shared folders aren't touched.`)) return;
  try { await api("/api/projects/" + encodeURIComponent(p.id), { method: "DELETE" }); await loadProjects(); editProject(state.projects[0]?.id || null); loadChats(); toast("Project deleted"); } catch (e) { toast(e.message); }
});
$("#projNewChat").addEventListener("click", () => { state.projectFilter = proj.current; renderProjectPicker(); closeSettings(); newChat(); renderChatList(); });

// ---------------------------------------------------------------- scheduled tasks
const sched = { current: null, tasks: [] };
function openSchedules() { openSettings("secSchedules"); }
async function showSchedules() {  // Settings > Scheduled tasks
  await loadSchedules();
  editSchedule(sched.tasks.some((t) => t.id === sched.current) ? sched.current : sched.tasks[0]?.id || null);
}
async function loadSchedules() {
  try { sched.tasks = (await api("/api/schedules")).tasks; } catch (e) { sched.tasks = []; toast(e.message); }
  if (!state.projects.length) await loadProjects();
  renderScheduleList();
}
const WHEN = { daily: "Every day", weekdays: "Weekdays", weekly: "Weekly", hourly: "Every few hours", once: "Once" };
const fmtTime = (ms) => ms ? new Date(ms).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
function renderScheduleList() {
  $("#schedList").innerHTML = sched.tasks.map((t) => `<button class="skill-item ${t.id === sched.current ? "sel" : ""}" data-sid="${esc(t.id)}" type="button"><span class="av c${hashIndex(t.id, 4)}">${ic("clock", "sm")}</span><span class="tx"><div class="n">${esc(t.name)}</div><div class="d">${t.enabled ? (t.nextRun ? "Next: " + esc(fmtTime(t.nextRun)) : WHEN[t.kind]) : "Off"}${t.lastError ? " · last run failed" : ""}</div></span></button>`).join("")
    || '<div class="skill-list-note">No scheduled tasks yet.</div>';
}
function editSchedule(id) {
  sched.current = id; const t = sched.tasks.find((x) => x.id === id) || { name: "", prompt: "", kind: "daily", time: "09:00", day: 0, every: 4, enabled: true, model: state.config.defaultModel || currentModel() };
  $("#schedName").value = t.name; $("#schedPrompt").value = t.prompt; $("#schedKind").value = t.kind; $("#schedTime").value = t.time || "09:00";
  $("#schedDay").value = String(t.day ?? 0); $("#schedEvery").value = t.every || 4; $("#schedAt").value = t.at || "";
  $("#schedProject").innerHTML = '<option value="">No project (no folders)</option>' + state.projects.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("");
  $("#schedProject").value = t.projectId || "";
  const names = [...new Set([t.model, ...state.models.map((m) => m.name)].filter(Boolean))];
  $("#schedModel").innerHTML = names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join(""); $("#schedModel").value = t.model || names[0] || "";
  $("#schedEnabled").checked = t.enabled !== false; $("#schedDelete").disabled = !id; $("#schedRunNow").disabled = !id;
  const last = t.lastRun ? `Last run ${fmtTime(t.lastRun)}${t.lastError ? " failed: " + t.lastError : ""}.` : "Hasn't run yet.";
  $("#schedNext").textContent = (t.nextRun ? `Next run ${fmtTime(t.nextRun)}. ` : "") + last;
  schedKindChanged(); renderScheduleList();
}
function schedKindChanged() {
  const k = $("#schedKind").value;
  $("#schedTime").hidden = !["daily", "weekdays", "weekly"].includes(k); $("#schedDay").hidden = k !== "weekly";
  $("#schedEvery").hidden = k !== "hourly"; $("#schedAt").hidden = k !== "once";
}
$("#schedKind").addEventListener("change", schedKindChanged);
$("#schedList").addEventListener("click", (e) => { const b = e.target.closest("[data-sid]"); if (b) editSchedule(b.dataset.sid); });
$("#schedNew").addEventListener("click", () => { editSchedule(null); $("#schedName").focus(); });
$("#schedSave").addEventListener("click", async () => {
  const body = { id: sched.current || undefined, name: $("#schedName").value, prompt: $("#schedPrompt").value, kind: $("#schedKind").value,
                 time: $("#schedTime").value, day: Number($("#schedDay").value), every: Number($("#schedEvery").value), at: $("#schedAt").value,
                 projectId: $("#schedProject").value || null, model: $("#schedModel").value, enabled: $("#schedEnabled").checked };
  try { const t = await api("/api/schedules", { method: "POST", body: JSON.stringify(body) }); await loadSchedules(); editSchedule(t.id); toast("Task saved"); }
  catch (e) { toast(e.message); }
});
$("#schedDelete").addEventListener("click", async () => {
  if (!sched.current || !confirm("Delete this scheduled task? Chats it already started stay.")) return;
  try { await api("/api/schedules/" + encodeURIComponent(sched.current), { method: "DELETE" }); await loadSchedules(); editSchedule(sched.tasks[0]?.id || null); } catch (e) { toast(e.message); }
});
$("#schedRunNow").addEventListener("click", async () => {
  try {
    const r = await api("/api/schedules/run", { method: "POST", body: JSON.stringify({ id: sched.current }) });
    if (r.lastError) { toast(r.lastError); return; }
    closeSettings(); await loadChats(); openChat(r.lastChat);
  } catch (e) { toast(e.message); }
});

// ---------------------------------------------------------------- the side panel: Tasks, Terminal, Files, Preview, Browser
const panel = { tab: "tasks" };
const PANES = { tasks: "#tasksPane", terminal: "#termPane", files: "#filesPane", changes: "#changesPane", preview: "#previewPane", browser: "#browserPane" };
const TAB_BTNS = { tasks: "#tabTasks", terminal: "#tabTerminal", files: "#tabFiles", changes: "#tabChanges", preview: "#tabPreview", browser: "#tabBrowser" };
function togglePanel(open) {
  const show = open ?? $("#panel").hidden; $("#panel").hidden = !show;
  if (show) { setTab(panel.tab); } else if (typeof brViewTell === "function") brViewTell();
}
function setTab(tab) {
  panel.tab = tab;
  for (const [t, sel] of Object.entries(PANES)) { $(sel).hidden = t !== tab; $(TAB_BTNS[t]).classList.toggle("primary", t === tab); }
  refreshPanel(); renderTasksPane(); if (typeof brViewTell === "function") brViewTell();
}
function writableFolders() { return (state.chat?.folders || []).filter((f) => f.write); }
function refreshPanel() {
  if ($("#panel").hidden) return;
  if (panel.tab === "terminal") renderTermTabs();
  else if (panel.tab === "files") renderFiles();
  else if (panel.tab === "changes") renderChanges();
  else if (panel.tab === "preview") renderPreviewList();
  else if (panel.tab === "browser") ensureBrowser();
}
function onChatChanged() { files.dir = null; files.file = null; refreshPanel(); }

// Resize the panel by dragging its left edge (the width is remembered on this PC)
(() => {
  const set = (w) => { const max = Math.max(360, innerWidth * 0.7); w = Math.max(340, Math.min(max, w)); $("#panel").style.setProperty("--panel-w", w + "px"); return w; };
  try { const saved = Number(localStorage.getItem("openay.panelWidth")); if (saved) set(saved); } catch { /* storage may be off */ }
  $("#panelResize").addEventListener("pointerdown", (e) => {
    e.preventDefault(); const handle = e.currentTarget; handle.setPointerCapture(e.pointerId); document.body.classList.add("resizing");
    const move = (ev) => set(innerWidth - ev.clientX);
    const up = () => { handle.removeEventListener("pointermove", move); document.body.classList.remove("resizing");
      try { localStorage.setItem("openay.panelWidth", String(parseInt(getComputedStyle($("#panel")).width, 10))); } catch { /* ignore */ } };
    handle.addEventListener("pointermove", move); handle.addEventListener("pointerup", up, { once: true });
  });
})();

// ---------------------------------------------------------------- Terminal: real shells (pty_win.py), one framed page per tab
const terms = { active: {}, frames: new Map(), list: [] };  // active: chat id -> terminal id
function themeName() { return document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"); }
async function renderTermTabs() {
  const chat = state.chat;
  const sel = $("#termCwd"); const prev = sel.value; const folders = chat?.folders || [];
  sel.innerHTML = folders.map((f) => `<option value="${esc(f.path)}">${esc(f.path.split(/[\\/]/).filter(Boolean).pop() || f.path)}</option>`).join("") || '<option value="">Home folder</option>';
  if (folders.some((f) => f.path === prev)) sel.value = prev;
  $("#termNew").disabled = !chat;
  if (!chat) { terms.list = []; drawTermTabs(); $("#termEmpty").textContent = "Start a chat first: a terminal belongs to a chat and opens in its folder."; return; }
  let r; try { r = await api("/api/terminals?chatId=" + encodeURIComponent(chat.id)); } catch { return; }
  if (!r.available) { $("#termEmpty").textContent = "Terminals need Windows 10 (version 1809) or newer."; $("#termNew").disabled = true; }
  terms.list = r.terminals || [];
  for (const [id, frame] of terms.frames) if (!terms.list.some((t) => t.id === id)) { frame.remove(); terms.frames.delete(id); }  // closed, or another chat's
  if (!terms.list.some((t) => t.id === terms.active[chat.id])) terms.active[chat.id] = terms.list.at(-1)?.id;
  drawTermTabs();
}
function drawTermTabs() {
  const chat = state.chat; const active = chat && terms.active[chat.id];
  $("#termTabs").innerHTML = terms.list.map((t, i) => `<button type="button" role="tab" class="term-tab${t.id === active ? " on" : ""}${t.alive ? "" : " ended"}" data-term="${esc(t.id)}" title="${esc(t.cwd)}">${esc(t.title)} ${i + 1}<span class="x" data-close-term="${esc(t.id)}" title="Close" aria-label="Close terminal">×</span></button>`).join("");
  $("#termEmpty").hidden = terms.list.length > 0;
  for (const t of terms.list) {
    let frame = terms.frames.get(t.id);
    if (!frame) {
      frame = document.createElement("iframe"); frame.className = "term-frame"; frame.title = "Terminal";
      frame.src = `/terminal.html?id=${encodeURIComponent(t.id)}&theme=${themeName()}`; $("#termHost").append(frame); terms.frames.set(t.id, frame);
    }
    frame.hidden = t.id !== active;
  }
  const f = active && terms.frames.get(active); if (f) setTimeout(() => f.contentWindow?.postMessage({ type: "focus" }, location.origin), 60);
}
$("#termNew").addEventListener("click", async () => {
  if (!state.chat) return;
  try {
    const t = await api("/api/terminals", { method: "POST", body: JSON.stringify({ chatId: state.chat.id, cwd: $("#termCwd").value, cols: 100, rows: 30 }) });
    terms.active[state.chat.id] = t.id; await renderTermTabs();
  } catch (e) { toast(e.message); }
});
$("#termTabs").addEventListener("click", async (e) => {
  const x = e.target.closest("[data-close-term]");
  if (x) {
    const t = terms.list.find((v) => v.id === x.dataset.closeTerm);
    if (t?.alive && !confirm("Close this terminal? Anything running in it stops.")) return;
    await api(`/api/terminals/${encodeURIComponent(x.dataset.closeTerm)}/close`, { method: "POST", body: "{}" }).catch(() => {});
    terms.frames.get(x.dataset.closeTerm)?.remove(); terms.frames.delete(x.dataset.closeTerm); renderTermTabs(); return;
  }
  const b = e.target.closest("[data-term]"); if (!b || !state.chat) return;
  terms.active[state.chat.id] = b.dataset.term; drawTermTabs();
});
addEventListener("message", (e) => { if (e.origin === location.origin && e.data?.type === "terminal-ended") renderTermTabs(); });

// ---------------------------------------------------------------- Files: browse the chat's folders, view and edit files
const files = { dir: null, file: null };
function rootsOf() { return (state.chat?.folders || []).map((f) => f.path); }
const normP = (p) => String(p || "").replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase();
async function renderFiles(dir) {
  if (dir !== undefined) files.dir = dir;
  $("#fileEditor").hidden = !files.file; $("#filesBrowse").hidden = Boolean(files.file);
  if (files.file) return;
  if (!state.chat || !rootsOf().length) { $("#filesPath").textContent = ""; $("#filesList").innerHTML = '<div class="empty-note">Share a folder with this chat to browse it here.</div>'; $("#filesUp").disabled = true; return; }
  let r; try { r = await api(`/api/files/list?chatId=${encodeURIComponent(state.chat.id)}&path=${encodeURIComponent(files.dir || "")}`); }
  catch (e) { $("#filesList").innerHTML = `<div class="menu-note">${esc(e.message)}</div>`; return; }
  $("#filesPath").textContent = r.path || "Shared folders"; $("#filesPath").title = r.path || "";
  $("#filesUp").disabled = !files.dir;
  $("#filesList").innerHTML = r.entries.map((x) => `<button type="button" class="file-row${x.dir ? " dir" : ""}" data-path="${esc(x.path)}" data-dir="${x.dir ? 1 : ""}">${ic(x.dir ? "folder" : "file", "sm")}<span class="n">${esc(r.path ? x.name : x.path)}</span><span class="s">${x.dir ? "" : humanBytes(x.size || 0)}</span></button>`).join("")
    + (r.truncated ? '<div class="help">Only the first 2,000 entries are shown.</div>' : "") || '<div class="empty-note">Empty folder.</div>';
}
$("#filesList").addEventListener("click", (e) => { const b = e.target.closest(".file-row"); if (!b) return; if (b.dataset.dir) renderFiles(b.dataset.path); else openFile(b.dataset.path); });
$("#filesUp").addEventListener("click", () => {
  if (!files.dir) return;
  const isRoot = rootsOf().some((r) => normP(r) === normP(files.dir));
  renderFiles(isRoot ? "" : files.dir.replace(/[\\/][^\\/]+[\\/]?$/, ""));
});
$("#filesRefresh").addEventListener("click", () => renderFiles());
async function openFile(path) {
  try {
    const r = await api(`/api/files/read?chatId=${encodeURIComponent(state.chat.id)}&path=${encodeURIComponent(path)}`);
    files.file = { path: r.path, modified: r.modified, write: r.write, saved: r.text };
    $("#filePath").textContent = r.path.split(/[\\/]/).pop(); $("#filePath").title = r.path; $("#fileText").value = r.text;
    $("#fileText").readOnly = !r.write; $("#fileSave").hidden = !r.write; $("#fileState").textContent = r.write ? "" : "read-only";
    renderFiles();
  } catch (e) { toast(e.message); }
}
function fileDirty() { return files.file && files.file.write && $("#fileText").value !== files.file.saved; }
$("#fileText").addEventListener("input", () => { $("#fileState").textContent = fileDirty() ? "edited" : ""; });
$("#fileBack").addEventListener("click", () => { if (fileDirty() && !confirm("Discard your changes to this file?")) return; files.file = null; renderFiles(); });
async function saveFile() {
  if (!files.file?.write) return;
  try {
    const r = await api("/api/files/write", { method: "POST", body: JSON.stringify({ chatId: state.chat.id, path: files.file.path, content: $("#fileText").value, modified: files.file.modified }) });
    files.file.modified = r.modified; files.file.saved = $("#fileText").value; $("#fileState").textContent = "saved"; toast("Saved. The earlier version is in Trash.");
  } catch (e) { toast(e.message); }
}
$("#fileSave").addEventListener("click", saveFile);
$("#fileText").addEventListener("keydown", (e) => { if (e.ctrlKey && e.key.toLowerCase() === "s") { e.preventDefault(); saveFile(); } });

// ---------------------------------------------------------------- Browser: off-screen tabs run by the desktop app (electron/main.js)
// This tab is a live view of them: the app sends frames of the tab you're looking at, and your clicks, scrolling and
// keys go to the page. The models use the same tabs, also while the window is in the tray.
const B = window.openay?.browser;
const br = { state: { tabs: [], active: null }, frame: null, moveAt: 0 };
function brActive() { return br.state.tabs.find((t) => t.id === br.state.active) || null; }
function brVisible() { return !$("#panel").hidden && panel.tab === "browser"; }
function brViewTell() { if (!B) return; const t = brActive(); B.view(brVisible() && t ? t.id : null, $("#browserHost").clientWidth * devicePixelRatio).catch(() => {}); }
function ensureBrowser() {
  if (!B) { $("#brNote").textContent = "The browser works in the desktop app."; $("#brUrl").disabled = $("#brSize").disabled = $("#brNewTab").disabled = true; return; }
  B.state().then(drawBrowser).catch(() => {});
}
function drawBrowser(st) {
  if (st) br.state = st;
  const t = brActive();
  $("#brTabs").innerHTML = br.state.tabs.map((x) => `<button type="button" role="tab" class="term-tab${x.active ? " on" : ""}" data-brtab="${esc(x.id)}" title="${esc(x.url)}">${x.loading ? '<span class="dot run"></span>' : ""}${esc((x.title || "New tab").slice(0, 24))}<span class="x" data-brclose="${esc(x.id)}" title="Close tab" aria-label="Close tab">×</span></button>`).join("");
  if (document.activeElement !== $("#brUrl")) $("#brUrl").value = t && t.url !== "about:blank" ? t.url : "";
  const sizes = [...$("#brSize").options].map((o) => o.value);
  if (t && !sizes.includes(t.viewport.name)) $("#brSize").insertAdjacentHTML("beforeend", `<option value="${esc(t.viewport.name)}">${esc(t.viewport.name.replace("x", "×"))}</option>`);
  if (t) $("#brSize").value = t.viewport.name;
  $("#brSize").disabled = !t; $("#brBack").disabled = !t?.canGoBack; $("#brReload").disabled = !t;
  $("#brNote").hidden = Boolean(t); $("#brFrame").hidden = !t;
  if (!t) br.frame = null;
  brViewTell();
}
if (B) {
  B.onState(drawBrowser);
  B.onFrame((f) => { if (f.tab !== br.state.active) return; br.frame = f; $("#brFrame").src = f.src; });
  B.onActivity(() => { $("#tabBrowser").classList.add("live"); clearTimeout(br.liveTimer); br.liveTimer = setTimeout(() => $("#tabBrowser").classList.remove("live"), 4500); });
  new ResizeObserver(brViewTell).observe($("#browserHost"));
}
function browserUrl(raw) { const v = raw.trim(); if (!v) return ""; if (/^https?:\/\//i.test(v)) return v; return (/^(localhost|127\.0\.0\.1|\[::1\])(:|\/|$)/i.test(v) ? "http://" : "https://") + v; }
$("#brUrl").addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || !B) return; const url = browserUrl($("#brUrl").value); if (!url) return;
  const t = brActive(); (t ? B.act("navigate", t.id, url) : B.act("new", "", url)).catch((err) => toast(err.message)); $("#browserHost").focus();
});
$("#brNewTab").addEventListener("click", () => { B?.act("new", "", "").then(() => $("#brUrl").focus()); });
$("#brTabs").addEventListener("click", (e) => {
  const x = e.target.closest("[data-brclose]"); if (x) { B.act("close", x.dataset.brclose); return; }
  const b = e.target.closest("[data-brtab]"); if (b) B.act("activate", b.dataset.brtab);
});
$("#brBack").addEventListener("click", () => { const t = brActive(); if (t) B.act("back", t.id); });
$("#brReload").addEventListener("click", () => { const t = brActive(); if (t) B.act("reload", t.id); });
$("#brSize").addEventListener("change", () => { const t = brActive(); if (t) B.act("viewport", t.id, $("#brSize").value); });
// Your input on the live view: the picture is scaled to fit, so map back to the page's own pixels
function brPoint(e) {
  const t = brActive(); const vp = br.frame?.viewport || t?.viewport; if (!t || !vp) return null;
  const r = $("#brFrame").getBoundingClientRect(); const scale = Math.min(r.width / vp.width, r.height / vp.height);
  const ox = r.left + (r.width - vp.width * scale) / 2, oy = r.top;  // centred across, pinned to the top (.br-frame)
  const x = (e.clientX - ox) / scale, y = (e.clientY - oy) / scale;
  return x < 0 || y < 0 || x > vp.width || y > vp.height ? null : { tab: t.id, x, y };
}
const brMods = (e) => [e.ctrlKey && "control", e.shiftKey && "shift", e.altKey && "alt"].filter(Boolean);
$("#brFrame").addEventListener("mousedown", (e) => e.preventDefault());  // keep the focus on the view, not the picture
$("#brFrame").addEventListener("click", (e) => { const p = brPoint(e); if (p) { $("#browserHost").focus(); B.input(p.tab, { type: "click", x: p.x, y: p.y, mods: brMods(e) }); } });
$("#brFrame").addEventListener("mousemove", (e) => { if (Date.now() - br.moveAt < 80) return; br.moveAt = Date.now(); const p = brPoint(e); if (p) B.input(p.tab, { type: "move", x: p.x, y: p.y }); });
$("#browserHost").addEventListener("wheel", (e) => { const p = brPoint(e); if (!p) return; e.preventDefault(); B.input(p.tab, { type: "wheel", x: p.x, y: p.y, dx: e.deltaX, dy: e.deltaY }); }, { passive: false });
$("#browserHost").addEventListener("keydown", (e) => {
  const t = brActive(); if (!t || !B || ["Control", "Shift", "Alt", "Meta"].includes(e.key)) return;
  if (e.ctrlKey && ["n", "b", "t", "j"].includes(e.key.toLowerCase())) return;  // the app's own shortcuts still work
  e.preventDefault(); e.stopPropagation(); B.input(t.id, { type: "key", key: e.key, mods: brMods(e) });
});

// Preview: files this chat created or edited (from its tool steps), shown sandboxed (see server.preview_file)
function changedFiles() {
  const out = [];
  for (const m of state.chat?.messages || []) {
    if (!["write_file", "edit_file", "copy_path", "move_path"].includes(m.tool_name) || m.isError) continue;
    const p = String(m.target || m.display || "").trim(); if (p && !out.includes(p)) out.push(p);
  }
  return out.reverse();
}
function previewUrl(path) {
  const roots = state.chat?.folders || []; const norm = (s) => s.replace(/\//g, "\\").toLowerCase().replace(/\\+$/, "");
  for (let i = 0; i < roots.length; i++) {
    const r = norm(roots[i].path); const p = norm(path);
    if (p.startsWith(r + "\\")) return `/preview/${encodeURIComponent(state.chat.id)}/${i}/${path.slice(r.length + 1).split(/[\\/]/).map(encodeURIComponent).join("/")}`;
  }
  return "";
}
function renderPreviewList() {
  const files = changedFiles(); const sel = $("#previewPick"); const prev = sel.value;
  sel.innerHTML = files.map((f) => `<option value="${esc(f)}">${esc(f.split(/[\\/]/).slice(-2).join("/"))}</option>`).join("") || '<option value="">No files changed in this chat yet</option>';
  if (files.includes(prev)) sel.value = prev;
  showPreview();
}
async function showPreview() {
  const path = $("#previewPick").value; const box = $("#previewBody"); const url = path && previewUrl(path);
  if (!url) { box.innerHTML = '<div class="empty-note">Files this chat creates or edits appear here. HTML pages run in a sandbox with no access to the app.</div>'; return; }
  const ext = path.split(".").pop().toLowerCase();
  if (["html", "htm", "svg", "pdf"].includes(ext)) { box.innerHTML = `<iframe class="preview-frame" src="${esc(url)}" title="Preview"></iframe>`; return; }  // isolated by the server: Content-Security-Policy sandbox (see server.PREVIEW_CSP)
  if (["png", "jpg", "jpeg", "gif", "webp", "bmp", "ico"].includes(ext)) { box.innerHTML = `<div class="preview-img"><img src="${esc(url)}" alt=""></div>`; return; }
  try {
    const r = await fetch(url); const text = await r.text();
    box.innerHTML = ext === "md" || ext === "markdown" ? `<div class="content preview-md">${renderMarkdown(text)}</div>` : `<pre class="preview-text">${esc(text.slice(0, 4e5))}</pre>`;
  } catch (e) { box.innerHTML = `<div class="empty-note">${esc(e.message)}</div>`; }
}
$("#previewPick").addEventListener("change", showPreview); $("#previewReload").addEventListener("click", showPreview);
$("#tabTasks").addEventListener("click", () => setTab("tasks")); $("#tasksBtn").addEventListener("click", toggleTasks);
$("#tabTerminal").addEventListener("click", () => setTab("terminal")); $("#tabPreview").addEventListener("click", () => setTab("preview"));
$("#tabFiles").addEventListener("click", () => setTab("files")); $("#tabChanges").addEventListener("click", () => setTab("changes")); $("#tabBrowser").addEventListener("click", () => setTab("browser"));
$("#panelClose").addEventListener("click", () => togglePanel(false));
addEventListener("keydown", (e) => { if (e.ctrlKey && e.key.toLowerCase() === "j") { e.preventDefault(); if ($("#panel").hidden || panel.tab !== "terminal") { togglePanel(true); setTab("terminal"); } else togglePanel(false); } });

// ---------------------------------------------------------------- Changes: what this chat changed, its last reply, or Git
const changes = { seq: 0, open: new Set() };
function diffLines(text) {  // the file's path is in the row, so the ---/+++ header lines are left out
  return text.split("\n").filter((l, i) => !(i < 2 && (l.startsWith("---") || l.startsWith("+++")))).map((l) => {
    const k = l.startsWith("@@") ? "hunk" : l.startsWith("+++") || l.startsWith("---") ? "meta" : l.startsWith("+") ? "add" : l.startsWith("-") ? "del" : "";
    return `<span class="l ${k}">${esc(l) || " "}</span>`;
  }).join("");
}
async function renderChanges() {
  const list = $("#changesList"); if (!state.chat?.id) { list.innerHTML = '<div class="empty-note">Open a chat to see what it changed.</div>'; $("#changesSum").textContent = ""; return; }
  const seq = ++changes.seq; const scope = $("#changesScope").value;
  try {
    const r = await api(`/api/changes?chatId=${encodeURIComponent(state.chat.id)}&scope=${scope}`); if (seq !== changes.seq) return;
    const n = r.files.length;
    $("#changesSum").innerHTML = n ? `${n} file${n === 1 ? "" : "s"} · <span class="a">+${r.added}</span> <span class="d">−${r.removed}</span>` : "";
    if (!n) { list.innerHTML = `<div class="empty-note">${scope === "git" ? (r.repos?.length ? "No uncommitted changes." : "None of this chat's writable folders is a Git repository.") : "No file changes yet."}</div>`; return; }
    const words = { added: "new", deleted: "deleted", modified: "", moved: "moved" };
    list.innerHTML = r.files.map((f) => {
      const open = changes.open.has(f.path) ? " open" : "";
      const tag = words[f.status] ? `<span class="tag ${f.status}">${words[f.status]}</span>` : "";
      const counts = f.status === "moved" ? `<span class="help">from ${esc(baseName(f.from))}</span>` : `<span class="a">+${f.added}</span><span class="d">−${f.removed}</span>`;
      const body = f.diff ? `<pre class="diff">${diffLines(f.diff.replace(/\n$/, ""))}</pre>` : "";
      const note = f.note ? `<div class="help change-note">${esc(f.note)}</div>` : "";
      return `<details class="change"${open} data-path="${esc(f.path)}"><summary title="${esc(f.path)}">${ic("file", "sm")}<span class="cname">${esc(baseName(f.path))}</span><span class="cdir">${esc(f.path.slice(0, -baseName(f.path).length).replace(/[\\/]+$/, ""))}</span>${tag}${counts}</summary>${note}${body}</details>`;
    }).join("");
  } catch (e) { if (seq === changes.seq) list.innerHTML = `<div class="empty-note">${esc(e.message)}</div>`; }
}
$("#changesScope").addEventListener("change", renderChanges); $("#changesRefresh").addEventListener("click", renderChanges);
$("#changesList").addEventListener("toggle", (e) => { const d = e.target.closest?.("details.change"); if (d) d.open ? changes.open.add(d.dataset.path) : changes.open.delete(d.dataset.path); }, true);

// ---------------------------------------------------------------- export as Markdown
function chatMarkdown(chat) {
  const lines = [`# ${chat.title || "Chat"}`, "", `*Exported from Open AY Desktop on ${new Date().toLocaleString()} · model ${chat.model || ""}*`, ""];
  if (chat.compaction?.summary) lines.push("> Earlier messages were summarized:", ...chat.compaction.summary.split("\n").map((l) => "> " + l), "");
  for (const m of chat.messages || []) {
    if (m.role === "user" && !m.auto) {
      lines.push("## You", "");
      for (const a of m.attachments || []) lines.push(`*Attached: ${a.name}*`);
      lines.push(m.content || "", "");
    } else if (m.role === "assistant" && !m.tool_calls?.length && (m.content || m.error)) {
      lines.push(`## ${m.model || "Assistant"}`, "", m.content || `*Error: ${m.error}*`, "");
    } else if (m.role === "tool") {
      lines.push(`*${TOOL_LABEL[m.tool_name] || m.tool_name}: ${m.display || ""}*`, "");
    }
  }
  return lines.join("\n");
}
$("#exportBtn").addEventListener("click", async () => {
  if (!state.chat) { toast("Open a chat to export it"); return; }
  const chat = await api("/api/chats/" + state.chat.id).catch(() => state.chat); const md = chatMarkdown(chat);
  if (window.openay?.saveText) { const where = await window.openay.saveText(chat.title || "chat", md); if (where) toast("Saved to " + where); return; }
  const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([md], { type: "text/markdown" }));
  a.download = (chat.title || "chat").replace(/[\\/:*?"<>|]+/g, " ").trim() + ".md"; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000);
});

// ---------------------------------------------------------------- dictation and quick entry
let listening = false;
$("#micBtn").addEventListener("click", async () => {
  const b = $("#micBtn");
  if (window.openay?.dictate) {
    if (listening) { window.openay.dictate(); return; }  // a second click stops listening
    listening = true; b.classList.add("rec"); b.title = "Listening… click to stop"; toast("Listening… speak, then pause");
    const r = await window.openay.dictate(); listening = false; b.classList.remove("rec"); b.title = "Dictate (Windows speech recognition)";
    if (r.error) toast(r.error); else if (r.text) insertText(r.text); else if (!r.stopped) toast("Didn't catch anything");
    return;
  }
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) { toast("Dictation needs the desktop app. In Windows you can also press Win+H in any text box."); return; }
  const rec = new SR(); rec.lang = navigator.language || "en-US"; rec.interimResults = false;
  rec.onresult = (e) => insertText(e.results[0][0].transcript); rec.onerror = (e) => toast("Dictation: " + e.error);
  rec.onend = () => b.classList.remove("rec"); b.classList.add("rec"); rec.start();
});
function insertText(text) {
  const t = $("#input"); const s = t.selectionStart ?? t.value.length;
  const before = t.value.slice(0, s); const pad = before && !/\s$/.test(before) ? " " : "";
  t.value = before + pad + text + t.value.slice(t.selectionEnd ?? s); t.focus(); autoGrow();
}
if (window.openay?.onQuickEntry) window.openay.onQuickEntry(() => { $(".back.open")?.classList.remove("open"); newChat(); $("#input").focus(); });

loadProjects();

// ---------------------------------------------------------------- Settings > Diagnostics (diagnostics.py)
const fmtN = (n) => (n || 0).toLocaleString();
async function showDiagnostics() {
  $("#diagOn").checked = state.config.diagnostics !== false;
  const days = $("#diagDays").value; const body = $("#diagBody"); body.innerHTML = '<div class="help">Loading…</div>';
  let d; try { d = await api("/api/diagnostics?days=" + days); } catch (e) { body.innerHTML = `<div class="menu-note">${esc(e.message)}</div>`; return; }
  if (!d.events) { body.innerHTML = '<div class="empty-note">Nothing recorded yet. Diagnostics start with the next reply.</div>'; return; }
  const t = d.totals;
  const stat = (v, l, title) => `<div class="stat"${title ? ` title="${esc(title)}"` : ""}><div class="v">${v}</div><div class="l">${l}</div></div>`;
  const secs = (s) => s >= 60 ? `${Math.floor(s / 60)}m ${Math.round(s % 60)}s` : `${s}s`;
  const outcomes = Object.entries(t.outcomes || {}).sort((a, b) => b[1] - a[1]).map(([k, v]) => `${esc(DIAG_OUTCOMES[k] || k)} ${fmtN(v)}`).join(" · ");
  // Where input tokens go: one bar per part, longest first (single hue; labels carry identity)
  const parts = Object.entries(d.requestParts || {}).filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]);
  const partTotal = parts.reduce((s, [, v]) => s + v, 0) || 1;
  const partRows = parts.map(([k, v]) => `<div class="hbar-row"><span class="hbar-l">${esc(DIAG_PARTS[k] || k)}</span><span class="hbar"><i data-pct="${(v / partTotal * 100).toFixed(1)}"></i></span><span class="hbar-v">${kTokens(v)} · ${Math.round(v / partTotal * 100)}%</span></div>`).join("");
  // Tokens per day: single series, hover for the value
  // one slot per day of the period, ending today, so quiet days show as gaps
  const iso = (dt) => `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}-${String(dt.getDate()).padStart(2, "0")}`;
  const daily = [...Array(Number(days))].map((_, i) => { const dt = new Date(); dt.setDate(dt.getDate() - (Number(days) - 1 - i)); const k = iso(dt);
    return [k, d.daily?.[k] || { replies: 0, promptTokens: 0, outputTokens: 0 }]; });
  const maxDay = Math.max(1, ...daily.map(([, x]) => x.promptTokens + x.outputTokens));
  const dayBars = daily.map(([day, x]) => { const v = x.promptTokens + x.outputTokens;
    return `<span class="vbar" title="${esc(day)}: ${fmtN(v)} tokens, ${x.replies} repl${x.replies === 1 ? "y" : "ies"}"><i data-pct="${v ? Math.max(2, v / maxDay * 100).toFixed(1) : 0}"></i></span>`; }).join("");
  const table = (head, rows) => rows.length ? `<table class="diag-table"><thead><tr>${head.map((h, i) => `<th${i ? ' class="num"' : ""}>${h}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c, i) => `<td${i ? ' class="num"' : ""}>${c}</td>`).join("")}</tr>`).join("")}</tbody></table>` : '<div class="help">None yet.</div>';
  const models = Object.entries(d.models || {}).sort((a, b) => b[1].steps - a[1].steps).map(([m, x]) => [esc(m), fmtN(x.replies), fmtN(x.steps), kTokens(x.promptTokens), kTokens(x.outputTokens), kTokens(x.thinkingTokens), x.tokensPerSecond || "–", x.firstTokenSecondsMedian ? x.firstTokenSecondsMedian + "s" : "–", fmtN(x.errorReplies)]);
  const tools = Object.entries(d.tools || {}).sort((a, b) => b[1].resultTokens - a[1].resultTokens).map(([n, x]) => [esc(n), fmtN(x.calls), x.msMedian + " ms", x.msP90 + " ms", kTokens(x.resultTokensAvg), kTokens(x.resultTokens), fmtN(x.errors), fmtN(x.denied)]);
  const approvals = Object.entries(d.approvals || {}).sort((a, b) => b[1].asked - a[1].asked).map(([n, x]) => [esc(n), fmtN(x.asked), fmtN(x.allowed), fmtN(x.asked - x.allowed), secs(x.waitSecondsMedian)]);
  const c = d.compaction || {}; const w = d.window || {};
  const retries = Object.entries(t.retries || {}).map(([k, v]) => `${esc(k)} ×${v}`).join(", ") || "none";
  const errors = Object.entries(t.errors || {}).map(([k, v]) => `${esc(k)} ×${v}`).join(", ") || "none";
  body.innerHTML = `<div class="stat-grid inline diag-stats">
      ${stat(fmtN(t.replies), "Replies" + (t.subtaskReplies ? ` (+${fmtN(t.subtaskReplies)} subtask)` : ""))}
      ${stat(t.stepsPerReply, "Steps per reply")}${stat(kTokens(t.tokensPerReply), "Tokens per reply")}
      ${stat(Math.round(t.cachedShare * 100) + "%", "Input from cache", "Cached input is billed at a much lower rate")}
      ${stat(secs(t.replySecondsMedian), "Typical reply time", `90% of replies finish within ${secs(t.replySecondsP90)}`)}
      ${stat(t.firstTokenSecondsMedian + "s", "Typical wait for first token")}
    </div>
    <div class="help diag-line">Outcomes: ${outcomes || "–"} · Paused at the step limit: ${fmtN(t.stepLimitHits)} · Retries: ${retries} · Messages sent while a reply ran: ${fmtN(t.messagesWhileRunning)} · Errors: ${errors}</div>
    <div class="card"><div class="card-t">Where input tokens go</div><div class="help">Estimated from the size of each part of every request. Total sent: ${kTokens(t.promptTokens)}, of which ${kTokens(t.cachedTokens)} came from the cache.</div><div class="hbars">${partRows}</div></div>
    <div class="card"><div class="card-t">Tokens per day</div><div class="vbars" role="img" aria-label="Tokens sent and received per day">${dayBars}</div><div class="vbar-axis"><span>${esc(daily[0]?.[0] || "")}</span><span>max ${kTokens(maxDay)}</span><span>${esc(daily.at(-1)?.[0] || "")}</span></div></div>
    <div class="card"><div class="card-t">Models</div>${table(["Model", "Replies", "Steps", "Input", "Output", "Thinking", "Tokens/s", "First token", "Errors"], models)}</div>
    <div class="card"><div class="card-t">Tools</div><div class="help">Sorted by how many tokens their results added to later requests.</div>${table(["Tool", "Calls", "Median", "Slowest 10%", "Result avg", "Result total", "Errors", "Denied"], tools)}</div>
    <div class="card"><div class="card-t">Approvals</div>${table(["For", "Asked", "Allowed", "Denied", "Typical wait"], approvals)}</div>
    <div class="card"><div class="card-t">Summaries and the window</div><div class="help">Summaries of older messages: ${fmtN(c.count)} (${fmtN(c.manual)} from Compact, ${fmtN(c.failed)} failed), ${kTokens(c.tokensIn)} summarized into ${kTokens(c.tokensOut)}.<br>Chat redraws: ${fmtN(w.renders)}, ${w.renderMsAvg} ms on average, slowest ${Math.round(w.renderMsMax)} ms; frames that blocked the window for over 50 ms: ${fmtN(w.longFrames)}.</div></div>`;
  body.querySelectorAll("[data-pct]").forEach((el) => el.style.setProperty("--pct", el.dataset.pct + "%"));  // the page's CSP blocks inline styles
}
const DIAG_OUTCOMES = { done: "finished", stopped: "stopped", stepLimit: "step limit", tokenLimit: "token limit", noKey: "no API key", unreachable: "Ollama unreachable", broken: "connection dropped", unexpected: "unexpected error", modelError: "Ollama error" };
const DIAG_PARTS = { systemTokens: "Instructions (system prompt, skills, memory)", toolSpecTokens: "Tool definitions", assistantTokens: "Model's earlier replies and tool calls",
  toolResultTokens: "Tool results", userTokens: "Your messages", summaryTokens: "Summary of older messages" };
$("#diagDays").addEventListener("change", showDiagnostics);
$("#diagOn").addEventListener("change", async (e) => {
  try { state.config = await api("/api/config", { method: "POST", body: JSON.stringify({ diagnostics: e.target.checked }) }); toast(e.target.checked ? "Recording diagnostics" : "Diagnostics recording is off"); }
  catch (err) { toast(err.message); e.target.checked = !e.target.checked; }
});
$("#diagClear").addEventListener("click", async () => {
  if (!confirm("Delete all recorded diagnostics? This can't be undone.")) return;
  try { const r = await api("/api/diagnostics/clear", { method: "POST", body: "{}" }); toast(`Cleared ${r.removed} day${r.removed === 1 ? "" : "s"} of diagnostics`); showDiagnostics(); } catch (e) { toast(e.message); }
});
$("#diagExport").addEventListener("click", async () => {
  let report; try { report = await api("/api/diagnostics/export?days=" + $("#diagDays").value); } catch (e) { toast(e.message); return; }
  const text = JSON.stringify(report, null, 1); const name = "open-ay-diagnostics-" + new Date().toISOString().slice(0, 10);
  if (window.openay?.saveText) { const where = await window.openay.saveText(name, text, "json"); if (where) toast("Saved to " + where); return; }
  const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([text], { type: "application/json" })); a.download = name + ".json"; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000);
});

// ---------------------------------------------------------------- Tasks panel: the model's task list, this chat's subtasks, replies running now
let tasksTimer = 0; let tasksActivity = {};
function toggleTasks() {
  const open = $("#panel").hidden || panel.tab !== "tasks";
  if (open) { togglePanel(true); setTab("tasks"); } else togglePanel(false);
}
function tasksVisible() { return !$("#panel").hidden && panel.tab === "tasks"; }
function updateTasksBadge() {
  const id = state.chat?.id; const kids = id ? state.chats.filter((c) => c.parentId === id && state.runs[c.id]).length : 0;
  const others = Object.keys(state.runs).filter((r) => r !== id && !state.chats.some((c) => c.id === r && c.parentId === id)).length;
  const n = kids + others; const badge = $("#tasksCount"); badge.hidden = !n; badge.textContent = n ? String(n) : "";
  $("#tasksBtn").title = n ? `${n} other repl${n === 1 ? "y" : "ies"} running` : "Tasks and replies running now";
  if (tasksVisible()) renderTasksPane();
}
async function refreshTasksActivity() {
  try { const r = await api("/api/activity"); tasksActivity = Object.fromEntries((r.active || []).map((a) => [a.chatId, a])); } catch { tasksActivity = {}; }
}
const TASK_ICON = { done: "check", in_progress: "play", pending: "clock" };
const RUN_LABEL = { running: "running", waiting: "waiting for you", paused: "paused (balance)", wrapping: "wrapping up", asking: "asking its parent" };
function fmtSecs(s) { return s >= 3600 ? `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m` : s >= 60 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${s || 0}s`; }
function runRow(c, extra) {
  const a = tasksActivity[c.id]; const st = state.runs[c.id];
  const status = st ? (RUN_LABEL[a?.status] || RUN_LABEL[st] || st) : "finished";
  const meta = a ? ` · ${a.steps} step${a.steps === 1 ? "" : "s"} · ${fmtSecs(a.seconds)} · ${esc(a.model || "")}` : "";
  return `<div class="task-run${st ? " live" : ""}${st === "waiting" ? " waiting" : ""}"><span class="dot${st ? " run" : ""}"></span><div class="tr-text"><b>${esc(c.title || "Chat")}</b><span class="help">${status}${meta}${extra || ""}</span></div><button class="btn sm" type="button" data-open-chat="${esc(c.id)}">Open</button></div>`;
}
async function renderTasksPane() {
  clearInterval(tasksTimer); tasksTimer = 0;
  if (!tasksVisible()) return;
  await refreshTasksActivity();
  const chat = state.chat; const items = chat?.tasks?.items || [];
  const done = items.filter((t) => t.status === "done").length;
  const plan = items.length ? `<div class="task-list">${items.map((t) => `<div class="task ${t.status}">${ic(TASK_ICON[t.status] || "clock", "sm")}<span>${esc(t.title)}</span></div>`).join("")}</div>`
    : '<div class="help">No task list yet. For work with several steps the model keeps one here and ticks tasks off as it goes.</div>';
  const kids = chat ? state.chats.filter((c) => c.parentId === chat.id) : [];
  const kidIds = new Set(kids.map((c) => c.id));
  const others = Object.keys(state.runs).filter((id) => id !== chat?.id && !kidIds.has(id)).map((id) => state.chats.find((c) => c.id === id)).filter(Boolean);
  let procs = []; try { if (chat) procs = (await api("/api/processes?chatId=" + encodeURIComponent(chat.id))).processes || []; } catch { /* none */ }
  const procRows = procs.map((p) => `<div class="task-run${p.done ? "" : " live"}"><span class="dot${p.done ? "" : " run"}"></span><div class="tr-text"><b>${esc(p.name)}</b><span class="help mono">${esc(p.line)}</span><span class="help">${p.done ? "ended" : "running"} · ${fmtSecs(Math.round(p.seconds))}</span></div>${p.done ? "" : `<button class="btn sm" type="button" data-stop-proc="${esc(p.name)}">Stop</button>`}<button class="btn sm" type="button" data-proc-out="${esc(p.name)}">Output</button></div><pre class="proc-out" data-proc-pre="${esc(p.name)}" hidden></pre>`).join("");
  $("#tasksBody").innerHTML = `<div class="group-label">Task list${items.length ? ` · ${done} of ${items.length} done` : ""}</div>${plan}
    ${procs.length ? `<div class="group-label">Background processes</div>${procRows}` : ""}
    <div class="group-label">Subtasks of this chat</div>${kids.length ? kids.map((c) => runRow(c)).join("") : '<div class="help">None.</div>'}
    <div class="group-label">Running in other chats</div>${others.length ? others.map((c) => runRow(c, c.parentId ? ` · subtask of ${esc(state.chats.find((p) => p.id === c.parentId)?.title || "a chat")}` : "")).join("") : '<div class="help">Nothing else is running.</div>'}`;
  if (kids.some((c) => state.runs[c.id]) || others.length || procs.some((p) => !p.done)) tasksTimer = setTimeout(renderTasksPane, 3000);  // live steps and times
}
$("#tasksBody").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-open-chat]"); if (b) { openChat(b.dataset.openChat); return; }
  const stop = e.target.closest("[data-stop-proc]");
  if (stop) { stop.disabled = true; await api("/api/processes/stop", { method: "POST", body: JSON.stringify({ chatId: state.chat.id, name: stop.dataset.stopProc }) }).catch((err) => toast(err.message)); setTimeout(renderTasksPane, 600); return; }
  const out = e.target.closest("[data-proc-out]");
  if (out) {
    const pre = [...document.querySelectorAll("[data-proc-pre]")].find((x) => x.dataset.procPre === out.dataset.procOut); if (!pre) return;
    clearTimeout(tasksTimer); tasksTimer = 0;  // keep it open while reading
    if (!pre.hidden) { pre.hidden = true; return; }
    try { const r = await api(`/api/processes/output?chatId=${encodeURIComponent(state.chat.id)}&name=${encodeURIComponent(out.dataset.procOut)}`); pre.textContent = r.output.split("\n").slice(-60).join("\n") || "(no output yet)"; pre.hidden = false; }
    catch (err) { toast(err.message); }
  }
});

// ---------------------------------------------------------------- Settings > Connectors (MCP servers; server.py, mcp.py)
const conns = { list: [], current: null };
async function showConnectors(id) {
  try { conns.list = (await api("/api/connectors")).connectors || []; } catch (e) { toast(e.message); return; }
  const pick = [id, conns.current, conns.list[0]?.id].find((x) => x && conns.list.some((c) => c.id === x));
  editConnector(pick || null);
}
function renderConnList() {
  $("#connList").innerHTML = conns.list.map((c) => {
    const st = c.status || {}; const sub = !c.enabled ? "Off" : st.error ? "Couldn't start" : st.tools != null ? `${st.tools} tool${st.tools === 1 ? "" : "s"}` : c.type === "http" ? "Web address" : "Command";
    return `<button class="skill-item ${c.id === conns.current ? "sel" : ""}" data-conn="${esc(c.id)}" type="button"><span class="av c${hashIndex(c.id, 4)}">${esc(initials(c.name))}</span><span class="tx"><div class="n">${esc(c.name)}</div><div class="d">${esc(sub)}</div></span></button>`;
  }).join("") || '<div class="skill-list-note">No connectors yet. Add one, or paste the JSON from an MCP server\'s documentation.</div>';
}
const linesOf = (v) => v.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
function editConnector(id) {
  conns.current = id; const c = conns.list.find((x) => x.id === id) || { name: "", type: "stdio", command: "", args: [], env: {}, url: "", headers: {}, trust: "ask", trusted: false, enabled: true };
  $("#connName").value = c.name; $("#connType").value = c.type || "stdio"; $("#connCommand").value = c.command || ""; $("#connArgs").value = (c.args || []).join("\n");
  $("#connEnv").value = Object.entries(c.env || {}).map(([k, v]) => `${k}=${v}`).join("\n"); $("#connUrl").value = c.url || "";
  $("#connHeaders").value = Object.entries(c.headers || {}).map(([k, v]) => `${k}: ${v}`).join("\n");
  $("#connTrust").value = c.trust || "ask"; $("#connTrusted").checked = Boolean(c.trusted); $("#connEnabled").checked = c.enabled !== false;
  $("#connDelete").disabled = !id; $("#connTest").disabled = !id; showConnKind(); renderConnList();
  const st = c.status || {};
  $("#connStatus").innerHTML = st.error ? `<div class="menu-note">${esc(st.error)}</div>` : id ? '<div class="help">Test starts it and lists its tools.</div>' : "";
}
function showConnKind() { const http = $("#connType").value === "http"; $("#connHttp").hidden = !http; $("#connStdio").hidden = http; }
function connBody() {
  const pairs = (text, sep) => Object.fromEntries(linesOf(text).map((l) => { const i = l.indexOf(sep); return i > 0 ? [l.slice(0, i).trim(), l.slice(i + 1).trim()] : [l, ""]; }));
  return { id: conns.current || undefined, name: $("#connName").value.trim(), type: $("#connType").value, command: $("#connCommand").value.trim(), args: linesOf($("#connArgs").value),
           env: pairs($("#connEnv").value, "="), url: $("#connUrl").value.trim(), headers: pairs($("#connHeaders").value, ":"),
           trust: $("#connTrust").value, trusted: $("#connTrusted").checked, enabled: $("#connEnabled").checked };
}
async function saveConnector() {
  const body = connBody(); const wasNew = !body.id;
  try {
    const r = await api("/api/connectors", { method: "POST", body: JSON.stringify(body) }); conns.list = r.connectors;
    if (wasNew) conns.current = conns.list.at(-1)?.id;
    await refreshConnectorNames(); editConnector(conns.current); toast("Connector saved");
  } catch (e) { toast(e.message); }
}
async function testConnector() {
  if (!conns.current) return; const b = $("#connTest"); b.disabled = true; b.textContent = "Starting…";
  $("#connStatus").innerHTML = '<div class="help">Starting the server and asking for its tools. The first start can take a minute (npx may download it).</div>';
  try {
    const r = await api("/api/connectors/test", { method: "POST", body: JSON.stringify({ id: conns.current }) });
    $("#connStatus").innerHTML = r.ok
      ? `<div class="conn-ok">${ic("check", "sm")}Connected${r.server?.name ? ` to ${esc(r.server.name)}` : ""}: ${r.tools.length} tool${r.tools.length === 1 ? "" : "s"}</div>`
        + `<div class="conn-tools">${r.tools.map((t) => `<div><b class="mono">${esc(t.name)}</b>${t.readOnly ? ' <span class="chip">read-only</span>' : ""}<span class="help">${esc(t.description)}</span></div>`).join("")}</div>`
      : `<div class="menu-note">${esc(r.error)}</div>${(r.log || []).length ? `<pre class="proc-out">${esc(r.log.join("\n"))}</pre>` : ""}`;
    conns.list = (await api("/api/connectors")).connectors || conns.list; renderConnList();
  } catch (e) { $("#connStatus").innerHTML = `<div class="menu-note">${esc(e.message)}</div>`; }
  finally { b.disabled = false; b.textContent = "Test"; }
}
async function refreshConnectorNames() { try { state.config = await api("/api/config"); } catch { /* keep the old list */ } }
$("#connList").addEventListener("click", (e) => { const b = e.target.closest("[data-conn]"); if (b) editConnector(b.dataset.conn); });
$("#connNew").addEventListener("click", () => { editConnector(null); $("#connName").focus(); });
$("#connType").addEventListener("change", showConnKind);
$("#connSave").addEventListener("click", saveConnector); $("#connTest").addEventListener("click", testConnector);
$("#connDelete").addEventListener("click", async () => {
  const c = conns.list.find((x) => x.id === conns.current); if (!c || !confirm(`Delete the ${c.name} connector? Chats that use it lose its tools.`)) return;
  try { conns.list = (await api("/api/connectors/delete", { method: "POST", body: JSON.stringify({ id: c.id }) })).connectors; conns.current = null; await refreshConnectorNames(); showConnectors(); } catch (e) { toast(e.message); }
});
$("#connImport").addEventListener("click", () => { const box = $("#connJsonBox"); box.hidden = !box.hidden; if (!box.hidden) $("#connJson").focus(); });
$("#connJsonCancel").addEventListener("click", () => { $("#connJsonBox").hidden = true; });
$("#connJsonGo").addEventListener("click", async () => {
  try {
    const r = await api("/api/connectors/import", { method: "POST", body: JSON.stringify({ json: $("#connJson").value }) });
    conns.list = r.connectors; conns.current = conns.list.at(-1)?.id; $("#connJsonBox").hidden = true; $("#connJson").value = "";
    await refreshConnectorNames(); editConnector(conns.current); toast(`Added ${r.added.join(", ")}. Press Test to start it.`);
  } catch (e) { toast(e.message); }
});
// Connector checklists (Session settings, Session defaults)
function connectorChecks(box, on) {
  const list = state.config.connectorList || [];
  $(box).innerHTML = list.map((c) => `<label class="skill-check"><span>${esc(c.name)}<span class="d">${c.enabled ? "" : "Off in Connectors"}</span></span><input type="checkbox" data-connector="${esc(c.id)}" ${on.includes(c.id) ? "checked" : ""}></label>`).join("")
    || '<span class="help">No connectors yet. Add them in Settings &gt; Connectors.</span>';
}
const checkedConnectors = (box) => [...document.querySelectorAll(`${box} [data-connector]`)].filter((x) => x.checked).map((x) => x.dataset.connector);

// ---------------------------------------------------------------- pictures full size (screenshots in the chat)
function openPicture(src, caption) {
  closePicture();
  const box = document.createElement("div"); box.id = "picView"; box.className = "pic-view"; box.tabIndex = -1;
  box.innerHTML = `<div class="pic-bar"><span>${esc(caption || "")}</span><button type="button" class="icon-btn" data-pic-close aria-label="Close">${ic("x")}</button></div><div class="pic-scroll"><img alt="" src="${src}"></div>`;
  box.addEventListener("click", (e) => { if (e.target === box || e.target.closest("[data-pic-close]")) closePicture(); });
  document.body.append(box); box.focus();
}
function closePicture() { document.getElementById("picView")?.remove(); }
addEventListener("keydown", (e) => { if (e.key === "Escape" && document.getElementById("picView")) { e.preventDefault(); e.stopImmediatePropagation(); closePicture(); } }, true);
$("#messages").addEventListener("click", (e) => {
  const b = e.target.closest("[data-shot]"); if (!b) return;
  const [i, j] = b.dataset.shot.split(":").map(Number); const m = state.chat?.messages?.[i]; if (!m?.images?.[j]) return;
  openPicture("data:image/jpeg;base64," + m.images[j], (m.captions || [])[j]);
});
