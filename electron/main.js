"use strict";
// Open AY Desktop: Electron shell.
//
// The Python server (server.py) does all the work: chats, replies, tools, approvals, balance.
// This file only:
//   - starts that server on a free local port (or reuses one already running from this folder),
//   - shows it in a locked-down window (no Node in the page; navigation stays on the app),
//   - keeps replies running from the tray when the window closes, if you choose (Settings: keep running
//     in the tray, start with Windows: then scheduled tasks run while the window is closed),
//   - shuts the server down when you quit. The server also exits by itself if this process dies,
//     because it watches its stdin (--exit-with-stdin),
//   - installs updates from GitHub Releases (electron-updater), as allowed in Settings,
//   - registers the quick-entry shortcut (Ctrl+Alt+Space), dictation (Windows speech
//     recognition) and saving exported chats.
const { app, BrowserWindow, Tray, Menu, Notification, dialog, shell, ipcMain, nativeImage, nativeTheme, session, globalShortcut } = require("electron");
const { spawn, spawnSync } = require("child_process");
const fs = require("fs");
const net = require("net");
const path = require("path");

const SMOKE = process.argv.includes("--smoke");          // npm run smoke: start, load, report, quit
const HIDDEN = process.argv.includes("--hidden");        // started with Windows: stay in the tray until opened
const DEV = !app.isPackaged;
const SERVER_DIR = DEV ? path.join(__dirname, "..") : path.join(process.resourcesPath, "app-server");
const ICON = path.join(__dirname, "icon.png");
const TRAY_ICON = path.join(__dirname, "tray.png");  // simplified arch: the eyes blur at 16 px
const APP_SLUG = "open-ay-desktop";

let server = null;     // the Python process, when this shell started it
let origin = "";       // http://127.0.0.1:<port>
let win = null;
let tray = null;
let quitting = false;
let serverLog = "";
let pythonUsed = "";
const background = { keepInTray: false, startAtLogin: false, told: false };

// The smoke test runs beside an installed copy that may be open (or in the tray): its own profile, and no
// single-instance lock, which would otherwise make it quit before reporting anything
if (SMOKE) app.setPath("userData", path.join(app.getPath("temp"), "open-ay-desktop-smoke"));
if (!SMOKE && !app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => showWindow());
  app.whenReady().then(start);
}

async function start() {
  if (process.platform === "win32") app.setAppUserModelId("com.arothm.openaydesktop");  // the installer's appId: Windows shows notifications under it
  session.defaultSession.setPermissionRequestHandler((_wc, permission, allow) => allow(permission === "clipboard-sanitized-write"));
  ipcMain.handle("pick-folder", async () => {
    const r = await dialog.showOpenDialog(win, { title: "Choose a folder to share with this chat", properties: ["openDirectory"] });
    return r.canceled ? "" : r.filePaths[0];
  });
  ipcMain.handle("save-text", (_e, name, text, ext) => saveText(name, text, ext));
  ipcMain.handle("dictate", () => dictate());
  ipcMain.handle("quick-entry", (_e, on) => setQuickEntry(Boolean(on)));
  ipcMain.handle("update-check", () => updates.check(true));
  ipcMain.handle("update-download", () => updates.download());
  ipcMain.handle("update-install", () => updates.install());
  ipcMain.handle("update-auto", (_e, on) => updates.setAuto(Boolean(on)));
  ipcMain.handle("update-restart", (_e, mode) => updates.setRestart(mode === "now" ? "now" : "quit"));
  ipcMain.handle("update-state", () => updates.state);
  ipcMain.handle("background", (_e, opts) => setBackground(opts || {}));
  ipcMain.handle("notify", (_e, n) => notify(n || {}));
  browserIpc();
  try {
    origin = (DEV && (await findRunningServer())) || (await startServer());
    createWindow();
    if (!SMOKE) browserCommands();  // the models' browser commands, also while the window is in the tray
    const cfg = await fetch(origin + "/api/config").then((r) => r.json()).catch(() => ({}));
    setQuickEntry(cfg.quickEntry !== false);
    setBackground({ keepInTray: cfg.keepInTray === true, startAtLogin: cfg.startAtLogin === true });
    if (HIDDEN) ensureTray();
    updates.restartNow = cfg.updateRestart === "now";
    updates.start(cfg.autoUpdate !== false);
  } catch (e) {
    dialog.showErrorBox("Open AY Desktop", String(e.message || e));
    app.exit(1);
  }
}

// ---------------------------------------------------------------- the Python server
function findPython() {
  // Order: OPENAY_PYTHON (if set), the Python bundled with the installer (scripts/fetch-python.js),
  // then a system install. pythonw avoids a console window.
  const bundled = DEV ? null : path.join(process.resourcesPath, "python", "pythonw.exe");
  const candidates = [process.env.OPENAY_PYTHON, bundled && fs.existsSync(bundled) ? bundled : null, "pythonw", "python", "py"].filter(Boolean);
  for (const cmd of candidates) {
    const pre = cmd === "py" ? ["-3"] : [];
    const r = spawnSync(cmd, [...pre, "-c", "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)"], { windowsHide: true });
    if (r.status === 0) return { cmd, pre };
  }
  return null;
}

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer(); s.unref(); s.on("error", reject);
    s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => resolve(port)); });
  });
}

async function info(base) {
  try { const r = await fetch(base + "/api/info", { signal: AbortSignal.timeout(800) }); return r.ok ? await r.json() : null; } catch { return null; }
}

async function findRunningServer() {
  // In development the repo's data/ folder is shared with the Edge launcher, so never run two servers on it.
  for (let port = 8765; port < 8775; port++) {
    const i = await info(`http://127.0.0.1:${port}`);
    if (i && i.app === APP_SLUG && path.resolve(i.dir).toLowerCase() === path.resolve(SERVER_DIR).toLowerCase()) return `http://127.0.0.1:${port}`;
  }
  return "";
}

async function startServer() {
  const py = findPython();
  if (!py) throw new Error("Python 3.9 or newer was not found.\n\nInstall it from python.org and tick \"Add python.exe to PATH\", or set OPENAY_PYTHON to a python.exe path."
    + (DEV ? "" : "\n\nThe installer normally includes Python; reinstalling Open AY Desktop may fix this."));
  pythonUsed = py.cmd;
  const port = await freePort();
  const env = { ...process.env, PYTHONDONTWRITEBYTECODE: "1", PYTHONIOENCODING: "utf-8" };
  if (!DEV) env.OPENAY_DATA_DIR = path.join(app.getPath("userData"), "data");  // Program Files isn't writable
  const args = [...py.pre, path.join(SERVER_DIR, "server.py"), "--no-window", "--stay", "--exit-with-stdin", "--port", String(port)];
  server = spawn(py.cmd, args, { cwd: SERVER_DIR, env, windowsHide: true, stdio: ["pipe", "pipe", "pipe"] });
  const keep = (d) => { serverLog = (serverLog + d).slice(-4000); };
  server.stdout.on("data", keep); server.stderr.on("data", keep);
  server.on("exit", (code) => {
    if (quitting) return;
    dialog.showErrorBox("Open AY Desktop", `The app's server stopped unexpectedly (exit code ${code}).\n\n${serverLog.slice(-1500)}`);
    app.exit(1);
  });
  const base = `http://127.0.0.1:${port}`;
  for (const end = Date.now() + 20000; Date.now() < end;) {
    if (await info(base)) return base;
    await new Promise((r) => setTimeout(r, 200));
  }
  throw new Error(`The app's server didn't start.\n\n${serverLog.slice(-1500)}`);
}

// ---------------------------------------------------------------- window and tray
function createWindow() {
  win = new BrowserWindow({
    width: 1200, height: 820, minWidth: 720, minHeight: 520, title: "Open AY Desktop", icon: ICON,
    show: false, backgroundColor: nativeTheme.shouldUseDarkColors ? "#0E0F12" : "#F7F8FA", autoHideMenuBar: true,
    // backgroundThrottling off: hidden in the tray, the page still notices replies finishing (desktop notifications)
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, sandbox: true, nodeIntegration: false, backgroundThrottling: false },
  });
  win.removeMenu();
  const external = (url) => { if (/^https:\/\//i.test(url)) shell.openExternal(url); };
  win.webContents.setWindowOpenHandler(({ url }) => { external(url); return { action: "deny" }; });
  win.webContents.on("will-navigate", (e, url) => { if (!url.startsWith(origin + "/")) { e.preventDefault(); external(url); } });
  win.webContents.on("context-menu", (_e, p) => textMenu(p));  // pages that show their own menu (the sidebar) prevent this
  win.on("close", onClose);
  if (SMOKE) win.webContents.once("did-finish-load", smokeReport);
  else if (!HIDDEN) win.once("ready-to-show", () => win.show());
  win.loadURL(origin + "/");
}

// Right-click on text, a text box or a link: the usual Cut / Copy / Paste menu, with spelling fixes
function textMenu(p) {
  const items = [];
  for (const word of (p.dictionarySuggestions || []).slice(0, 5)) items.push({ label: word, click: () => win.webContents.replaceMisspelling(word) });
  if (items.length) items.push({ type: "separator" });
  if (p.isEditable) {
    items.push({ role: "undo", enabled: p.editFlags.canUndo }, { role: "redo", enabled: p.editFlags.canRedo }, { type: "separator" },
               { role: "cut", enabled: p.editFlags.canCut }, { role: "copy", enabled: p.editFlags.canCopy },
               { role: "paste", enabled: p.editFlags.canPaste }, { type: "separator" }, { role: "selectAll" });
  } else if (p.selectionText && p.selectionText.trim()) {
    items.push({ role: "copy" }, { role: "selectAll" });
  }
  if (p.linkURL && /^https?:\/\//i.test(p.linkURL)) {
    if (items.length) items.push({ type: "separator" });
    items.push({ label: "Copy link", click: () => require("electron").clipboard.writeText(p.linkURL) });
  }
  if (items.length) Menu.buildFromTemplate(items).popup({ window: win });
}

function showWindow() {
  if (!win) return;
  if (win.isMinimized()) win.restore();
  win.show(); win.focus();
}

function ensureTray() {
  if (tray) return;
  tray = new Tray(nativeImage.createFromPath(TRAY_ICON).resize({ width: 16, height: 16 }));
  tray.setToolTip("Open AY Desktop: running in the background");
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: "Open Open AY Desktop", click: showWindow },
    { label: "New chat", click: () => { showWindow(); if (win) win.webContents.send("quick-entry"); } },
    { type: "separator" },
    { label: "Stop replies and quit", click: quit },
  ]));
  tray.on("click", showWindow);
}

// Settings > App: keep running in the tray when the window closes, and start with Windows (hidden, in the tray)
function setBackground(opts) {
  if (typeof opts.keepInTray === "boolean") background.keepInTray = opts.keepInTray;
  if (typeof opts.startAtLogin === "boolean") background.startAtLogin = opts.startAtLogin;
  if (!DEV && !SMOKE) {
    try { app.setLoginItemSettings({ openAtLogin: background.startAtLogin, args: ["--hidden"] }); } catch {}
  }
  if (background.keepInTray && !tray && win && !win.isVisible()) ensureTray();
  return { ...background };
}

function hideToTray() {
  win.hide(); ensureTray();
  if (!background.told && tray && process.platform === "win32") {
    background.told = true;
    try { tray.displayBalloon({ title: "Open AY Desktop is still running", content: "Replies and scheduled tasks keep running here. Right-click the icon to quit." }); } catch {}
  }
}

async function runningReplies() {
  try { const r = await (await fetch(origin + "/api/runs")).json(); return Object.keys(r.runs || {}).length; } catch { return 0; }
}

async function onClose(e) {
  if (quitting) return;
  e.preventDefault();
  if (background.keepInTray) return hideToTray();
  const running = await runningReplies();
  if (!running) return quit();
  const { response } = await dialog.showMessageBox(win, {
    type: "question", title: "Open AY Desktop", defaultId: 0, cancelId: 2,
    buttons: ["Keep running in the background", "Stop replies and quit", "Cancel"],
    message: `${running} ${running === 1 ? "reply is" : "replies are"} still running.`,
    detail: "Keep them running from the system tray, or stop them and quit. Stopped replies keep what they did so far.",
  });
  if (response === 0) hideToTray();
  else if (response === 1) quit();
}

async function quit(then) {
  if (quitting) return;
  quitting = true;
  globalShortcut.unregisterAll();
  if (server) {  // only shut down a server this shell started
    try { await fetch(origin + "/api/shutdown", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", signal: AbortSignal.timeout(8000) }); } catch {}
    await new Promise((resolve) => {
      if (server.exitCode !== null) return resolve();
      const t = setTimeout(() => { try { server.kill(); } catch {} resolve(); }, 6000);
      server.once("exit", () => { clearTimeout(t); resolve(); });
    });
  }
  if (tray) tray.destroy();
  if (typeof then === "function") return then();  // e.g. install a downloaded update once the server has stopped
  app.exit(0);
}

app.on("before-quit", (e) => { if (!quitting) { e.preventDefault(); quit(); } });

// ---------------------------------------------------------------- software updates (GitHub Releases)
// Checks at start and every 6 hours. With "Install updates automatically" on (Settings), a new
// version downloads in the background and installs when the app quits; otherwise the window
// offers Download and Restart. The window gets every state change on "update-status".
//
// Where to look: first the newest release's latest.yml, straight from its download link. That
// skips GitHub's "latest release" web page, which the built-in GitHub feed reads first and which
// sometimes fails on GitHub's side (504) while downloads still work. If the direct link fails,
// the same check is tried once through the GitHub feed.
const UPDATE_FEEDS = [
  { provider: "generic", url: "https://github.com/arothm/OpenAYDesktop/releases/latest/download" },
  { provider: "github", owner: "arothm", repo: "OpenAYDesktop", releaseType: "release" },
];
const updates = {
  state: { state: DEV ? "dev" : "idle", version: app.getVersion() },
  updater: null,
  quiet: false,  // true while a feed that has a fallback is being tried: its error isn't shown
  send(patch) {
    this.state = { ...this.state, ...patch, version: app.getVersion() };
    if (win && !win.isDestroyed()) win.webContents.send("update-status", this.state);
  },
  start(auto) {
    if (DEV || SMOKE) return;
    try { this.updater = require("electron-updater").autoUpdater; } catch (e) { this.send({ state: "error", error: String(e.message || e) }); return; }
    const u = this.updater;
    u.autoDownload = auto; u.autoInstallOnAppQuit = true; u.logger = null;
    u.on("checking-for-update", () => this.send({ state: "checking", error: "" }));
    u.on("update-available", (i) => this.send({ state: u.autoDownload ? "downloading" : "available", latest: i.version, percent: 0 }));
    u.on("update-not-available", () => this.send({ state: "current", checkedAt: Date.now() }));
    u.on("download-progress", (p) => this.send({ state: "downloading", percent: Math.round(p.percent || 0) }));
    u.on("update-downloaded", (i) => {
      this.send({ state: "ready", latest: i.version });
      if (this.restartNow) setTimeout(() => this.install(), 3000);  // Settings: restart right away (replies pause, then continue)
    });
    u.on("error", (e) => { if (!this.quiet) this.send({ state: "error", error: String((e && e.message) || e).split("\n")[0].slice(0, 300) }); });
    setTimeout(() => this.check(false), 15000);
    setInterval(() => this.check(false), 6 * 3600 * 1000);
  },
  async check(manual) {
    if (!this.updater || ["downloading", "ready"].includes(this.state.state)) return this.state;
    for (let i = 0; i < UPDATE_FEEDS.length; i++) {
      const last = i === UPDATE_FEEDS.length - 1;
      this.updater.setFeedURL(UPDATE_FEEDS[i]);
      this.quiet = !last;
      try { await this.updater.checkForUpdates(); this.quiet = false; return this.state; }  // a download uses the feed that answered
      catch (e) { this.quiet = false; if (last && manual) this.send({ state: "error", error: String(e.message || e).split("\n")[0].slice(0, 300) }); }
    }
    return this.state;
  },
  async download() {
    if (!this.updater || this.state.state !== "available") return this.state;
    this.send({ state: "downloading", percent: 0 });
    try { await this.updater.downloadUpdate(); } catch (e) { this.send({ state: "error", error: String(e.message || e).slice(0, 300) }); }
    return this.state;
  },
  async install() {
    if (!this.updater || this.state.state !== "ready" || this.restarting) return false;
    this.restarting = true;
    // Running replies stop at a safe point and are remembered; the new version continues them when it starts
    // (server.prepare_restart / resume_after_restart). Then the server stops (the installer replaces its files) and
    // the app restarts into the new version.
    this.send({ state: "restarting" });
    try {
      await fetch(origin + "/api/restart/prepare", { method: "POST", headers: { "Content-Type": "application/json" },
                                                     body: JSON.stringify({ wait: 60 }), signal: AbortSignal.timeout(90000) });
    } catch { /* restart anyway: anything still running stops as before */ }
    quit(() => this.updater.quitAndInstall(true, true));
    return true;
  },
  restartNow: false,
  setAuto(on) { if (this.updater) this.updater.autoDownload = on; return on; },
  setRestart(mode) { this.restartNow = mode === "now"; if (this.restartNow && this.state.state === "ready") setTimeout(() => this.install(), 3000); return mode; },
};

// ---------------------------------------------------------------- quick entry, dictation, export
function setQuickEntry(on) {
  globalShortcut.unregister("Control+Alt+Space");
  if (!on || SMOKE) return false;
  return globalShortcut.register("Control+Alt+Space", () => {
    showWindow();
    if (win) win.webContents.send("quick-entry");
  });
}

// Dictation uses Windows' own speech recognition (System.Speech), offline: it listens until you
// pause, then returns the text. It needs a Windows speech language and microphone access for desktop apps.
const DICTATE_PS = [
  "$ErrorActionPreference = 'Stop'",
  "Add-Type -AssemblyName System.Speech",
  "$r = New-Object System.Speech.Recognition.SpeechRecognitionEngine",
  "$r.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))",
  "$r.SetInputToDefaultAudioDevice()",
  "$r.InitialSilenceTimeout = [TimeSpan]::FromSeconds(6)",
  "$r.EndSilenceTimeout = [TimeSpan]::FromSeconds(1.2)",
  "$res = $r.Recognize([TimeSpan]::FromSeconds(30))",
  "[Console]::OutputEncoding = [Text.Encoding]::UTF8",
  "if ($res) { [Console]::Out.Write($res.Text) }",
].join("; ");
let dictation = null;
function dictate() {
  if (dictation) { try { dictation.kill(); } catch {} dictation = null; return Promise.resolve({ stopped: true }); }
  return new Promise((resolve) => {
    const ps = spawn("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", DICTATE_PS], { windowsHide: true });
    dictation = ps; let out = "", err = "";
    ps.stdout.on("data", (d) => { out += d; }); ps.stderr.on("data", (d) => { err += d; });
    ps.on("close", (code) => {
      if (dictation !== ps) return resolve({ stopped: true });
      dictation = null;
      if (code === 0) return resolve({ text: out.trim() });
      const first = err.split("\n").find((l) => l.trim()) || "";
      resolve({ error: /recognizer|language|culture/i.test(err) ? "Windows speech recognition isn't set up for a language (Settings > Time & language > Speech)."
        : /audio|device|microphone/i.test(err) ? "No microphone is available, or desktop apps aren't allowed to use it (Settings > Privacy & security > Microphone)."
        : "Dictation didn't work: " + first.slice(0, 200) });
    });
  });
}

// ---------------------------------------------------------------- the browser: off-screen tabs run here, not in the page
// Each tab is a hidden, off-screen window, so it works with the app's window in the tray and can be any size (a 1080p
// desktop, a laptop, a tablet or a phone with mobile emulation). The models' browser tools reach it through the app's
// server: this process long-polls /api/browser/next and posts the result. The side panel's Browser tab is a live view
// (frames are sent only while you look at it) that forwards your clicks, scrolling and typing.
// Tabs are locked down: their own session with every permission refused, no preload or Node, sandboxed, http(s) only.
const BROWSER_PARTITION = "persist:openay-browser";
const VIEWPORTS = { desktop: [1920, 1080, false], laptop: [1366, 768, false], tablet: [820, 1180, true], mobile: [390, 844, true] };
const MOBILE_UA = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Mobile Safari/537.36";
const browser = { tabs: new Map(), order: [], active: null, seq: 0, viewer: { tab: null, width: 0 }, timer: null, desktopUA: "" };

const SNAPSHOT = `(() => {
  const vis = (el) => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el); return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none"; };
  document.querySelectorAll("[data-oay-ref]").forEach((e) => e.removeAttribute("data-oay-ref"));
  const sel = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=checkbox],[role=tab],[role=menuitem],[role=switch],[contenteditable=""],[contenteditable=true],[onclick]';
  const els = []; let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    if (els.length >= 150 || !vis(el)) continue;
    n++; el.setAttribute("data-oay-ref", String(n));
    const tag = el.tagName.toLowerCase(); const type = (el.getAttribute("type") || "").toLowerCase();
    const label = (el.getAttribute("aria-label") || el.innerText || (type !== "password" ? el.value : "") || el.placeholder || el.title || el.getAttribute("name") || el.alt || "").replace(/\\s+/g, " ").trim().slice(0, 80);
    const role = el.getAttribute("role") || (tag === "a" ? "link" : tag === "input" ? (type || "text") + " field" : tag);
    const href = tag === "a" ? (el.getAttribute("href") || "").slice(0, 80) : "";
    els.push("[" + n + "] " + role + (label ? ": " + label : "") + (href ? " -> " + href : "") + (el.disabled ? " (disabled)" : "") + (el.checked ? " (checked)" : ""));
  }
  const text = (document.body ? document.body.innerText : "").replace(/\\n{3,}/g, "\\n\\n").slice(0, 8000);
  return { url: location.href, title: document.title, elements: els, text };
})()`;

function tabInfo(t, i) {
  return { id: t.id, n: i + 1, title: t.wc.getTitle() || "New tab", url: t.wc.getURL() || "", active: t.id === browser.active,
           loading: t.wc.isLoading(), viewport: t.viewport, canGoBack: t.wc.navigationHistory?.canGoBack?.() ?? t.wc.canGoBack() };
}
function browserState() { return { tabs: browser.order.map((id, i) => tabInfo(browser.tabs.get(id), i)), active: browser.active }; }
function sendState() { if (win && !win.isDestroyed()) win.webContents.send("browser-state", browserState()); }

function viewportOf(size) {
  let name = String(size || "laptop").toLowerCase(), w, h, mobile;
  const m = name.match(/^(\d{3,4})\s*[x×]\s*(\d{3,4})$/);
  if (m) { w = Math.min(3840, Math.max(320, +m[1])); h = Math.min(2400, Math.max(320, +m[2])); mobile = w < 600; name = `${w}x${h}`; }
  else { if (!VIEWPORTS[name]) name = "laptop"; [w, h, mobile] = VIEWPORTS[name]; }
  return { name, width: w, height: h, mobile };
}
// Electron hangs a tab's first load if screen emulation is on before it, and breaks screenshots if the window is resized
// before it: a new tab is made at its size, loads about:blank once, and only then gets its emulation (t.ready).
function newTab(url, size = "laptop") {
  const vp = viewportOf(size);
  const w = new BrowserWindow({ show: false, width: vp.width, height: vp.height, useContentSize: true,
    webPreferences: { offscreen: true, partition: BROWSER_PARTITION, sandbox: true, contextIsolation: true, nodeIntegration: false, backgroundThrottling: false } });
  const t = { id: "b" + (++browser.seq), win: w, wc: w.webContents, viewport: vp, logs: [], image: null, dirty: false, loaded: false };
  if (!browser.desktopUA) browser.desktopUA = t.wc.getUserAgent();
  t.wc.setFrameRate(15);
  t.wc.setWindowOpenHandler(({ url: u }) => { if (/^https?:/i.test(u)) { const n = newTab(u, t.viewport.name); browser.active = n.id; sendState(); } return { action: "deny" }; });
  t.wc.on("will-navigate", (e, u) => { if (!/^https?:/i.test(u)) e.preventDefault(); });
  t.wc.on("console-message", (ev) => { t.logs.push(`[${ev.level || "log"}] ${String(ev.message || "").slice(0, 500)}${ev.lineNumber ? ` (line ${ev.lineNumber})` : ""}`); if (t.logs.length > 100) t.logs.shift(); });
  t.wc.on("paint", (_e, _dirty, image) => { t.image = image; t.dirty = true; });
  for (const ev of ["did-navigate", "did-navigate-in-page", "page-title-updated", "did-stop-loading"]) t.wc.on(ev, sendState);
  browser.tabs.set(t.id, t); browser.order.push(t.id); browser.active = t.id;
  if (vp.mobile) t.wc.setUserAgent(MOBILE_UA);
  t.ready = t.wc.loadURL("about:blank").catch(() => {}).then(() => { t.loaded = true; applyViewport(t); });
  t.wc.on("did-finish-load", () => { if (t.loaded) applyViewport(t, true); });  // keep the emulation across pages
  if (url) t.ready.then(() => t.wc.loadURL(url)).catch(() => {});
  sendState();
  return t;
}
function applyViewport(t, emulationOnly) {
  if (!t.loaded || t.win.isDestroyed()) return;
  const { width: w, height: h, mobile } = t.viewport;
  if (!emulationOnly) t.win.setContentSize(w, h);
  t.wc.enableDeviceEmulation({ screenPosition: mobile ? "mobile" : "desktop", screenSize: { width: w, height: h }, viewSize: { width: w, height: h },
                               deviceScaleFactor: 1, viewPosition: { x: 0, y: 0 }, scale: 1 });
  t.wc.invalidate();
}
function setViewport(t, size) {
  const before = t.viewport; t.viewport = viewportOf(size);
  if (before.mobile !== t.viewport.mobile) t.wc.setUserAgent(t.viewport.mobile ? MOBILE_UA : browser.desktopUA);  // pages see it from their next load
  applyViewport(t);
}
function closeTab(id) {
  const t = browser.tabs.get(id); if (!t) return;
  browser.tabs.delete(id); browser.order = browser.order.filter((x) => x !== id);
  if (browser.active === id) browser.active = browser.order.at(-1) || null;
  if (!t.win.isDestroyed()) t.win.destroy();
  sendState();
}
function activeTab(create) {
  const t = browser.tabs.get(browser.active);
  if (t) return t;
  if (create) return newTab("");
  throw new Error("No browser tab is open. Use browser_open first.");
}
function settle(wc, ms = 600) {
  return new Promise((resolve) => setTimeout(() => {
    if (!wc.isLoading()) return resolve();
    const tm = setTimeout(resolve, 10000); wc.once("did-stop-loading", () => { clearTimeout(tm); resolve(); });
  }, ms));
}
async function capture(t, fullPage) {
  const { width, height } = t.viewport;
  if (fullPage) {
    const total = await t.wc.executeJavaScript("Math.max(document.documentElement.scrollHeight, document.body ? document.body.scrollHeight : 0)").catch(() => height);
    const tall = Math.min(Math.max(height, total || height), 8000);
    if (tall > height) { t.win.setContentSize(width, tall); t.wc.enableDeviceEmulation({ screenPosition: t.viewport.mobile ? "mobile" : "desktop", screenSize: { width, height: tall }, viewSize: { width, height: tall }, deviceScaleFactor: 1, viewPosition: { x: 0, y: 0 }, scale: 1 }); await new Promise((r) => setTimeout(r, 500)); }
    try { const img = await t.wc.capturePage(); return img; } finally { if (tall > height) applyViewport(t); }
  }
  return t.wc.capturePage();
}

// The models' commands (from the app's server) and the panel's own actions
const EVAL_ERROR = "__OAY_EVAL_ERROR__";  // marks a browser_eval script that threw
async function browserExec(op, args) {
  args = args || {};
  const ref = (r) => `document.querySelector('[data-oay-ref="${Number(r) || 0}"]')`;
  if (op === "tabs") {
    const action = String(args.action || "list");
    if (action === "switch" || action === "close") {
      const id = browser.order[(Number(args.tab) || 0) - 1]; if (!id) throw new Error(`There's no tab ${args.tab}.`);
      if (action === "close") closeTab(id); else { browser.active = id; sendState(); }
    }
    const st = browserState(); const cur = browser.tabs.get(browser.active);
    return { url: cur ? cur.wc.getURL() : "", tabs: st.tabs.map((x) => `${x.active ? "*" : " "} ${x.n}. ${x.title} — ${x.url} (${x.viewport.name})`) };
  }
  if (op === "viewport") {
    const t = activeTab(true); await t.ready; setViewport(t, args.size); sendState(); await settle(t.wc, 400);
    return { url: t.wc.getURL(), viewport: t.viewport };
  }
  const t = op === "open" ? (args.new_tab || !browser.tabs.get(browser.active) ? newTab("") : activeTab()) : activeTab();
  const wc = t.wc; await t.ready;
  if (op === "open") {
    const url = String(args.url || "");
    if (!/^https?:\/\//i.test(url)) throw new Error("Only http:// and https:// pages can be opened.");
    try { await wc.loadURL(url); } catch (e) { throw new Error(`Couldn't open ${url}: ${e.code || e.message}${/localhost|127\.0\.0\.1/.test(url) ? " (is the server running?)" : ""}`); }
    await settle(wc, 300);
  } else if (op === "click") {
    const r = await wc.executeJavaScript(`(() => { const el = ${ref(args.ref)}; if (!el) return "missing"; el.scrollIntoView({ block: "center" }); el.focus && el.focus(); el.click(); return "ok"; })()`);
    if (r === "missing") throw new Error(`No control [${args.ref}] on the page now. Use browser_read for the current refs.`);
    await settle(wc);
  } else if (op === "type") {
    const r = await wc.executeJavaScript(`(() => { const el = ${ref(args.ref)}; if (!el) return "missing"; el.scrollIntoView({ block: "center" }); el.focus(); if (el.select) el.select(); return "ok"; })()`);
    if (r === "missing") throw new Error(`No field [${args.ref}] on the page now. Use browser_read for the current refs.`);
    await wc.insertText(String(args.text || ""));
    if (args.submit) { for (const type of ["keyDown", "char", "keyUp"]) wc.sendInputEvent({ type, keyCode: type === "char" ? "\r" : "Enter" }); await settle(wc); }
  } else if (op === "screenshot") {
    let img = await capture(t, Boolean(args.full_page)); const size = img.getSize();
    if (size.width > 1920) img = img.resize({ width: 1920 });
    return { url: wc.getURL(), image: img.toJPEG(72).toString("base64"), width: size.width, height: size.height, viewport: t.viewport };
  } else if (op === "console") {
    return { url: wc.getURL(), messages: t.logs.slice(-40) };
  } else if (op === "eval") {  // browser_eval: an async function body; its return value comes back as JSON
    const script = String(args.script || "");
    const wrapped = `(async () => {\n${script}\n})().then((v) => { try { return JSON.stringify(v === undefined ? null : v); } catch { return String(v); } },
      (e) => "${EVAL_ERROR}" + String((e && e.stack) || e))`;
    let out;
    try {
      out = await Promise.race([wc.executeJavaScript(wrapped, true),
        new Promise((resolve) => setTimeout(() => resolve(EVAL_ERROR + "The script was still running after 15 seconds."), 15000))]);
    } catch (e) {
      // The script reloaded the page or followed a link (a common check: "is it still there after a reload?"): the old
      // page's frame is gone, so its return value is lost. Wait for the new page and say so instead of failing.
      if (/WebFrame was removed|frame was detached|Execution context was destroyed|Render frame was disposed|navigat/i.test(e.message || "")) {
        await settle(wc, 600);
        return { url: wc.getURL(), value: null, reloaded: true };
      }
      out = EVAL_ERROR + (e.message || String(e));
    }
    await settle(wc, 200);
    if (typeof out === "string" && out.startsWith(EVAL_ERROR)) return { url: wc.getURL(), error: out.slice(EVAL_ERROR.length, EVAL_ERROR.length + 2000) };
    return { url: wc.getURL(), value: String(out ?? "null").slice(0, 8000) };
  } else if (op !== "read") throw new Error("Unknown browser command.");
  sendState();
  const snap = await wc.executeJavaScript(SNAPSHOT);
  return Object.assign(snap, { viewport: t.viewport, tab: browser.order.indexOf(t.id) + 1, tabs: browser.order.length });
}
async function browserCommands() {
  while (!quitting) {
    let cmd;
    try { cmd = await fetch(origin + "/api/browser/next", { signal: AbortSignal.timeout(40000) }).then((r) => r.json()); }
    catch { await new Promise((r) => setTimeout(r, 3000)); continue; }
    if (!cmd || !cmd.id) continue;
    let res;
    try { res = { id: cmd.id, ok: true, result: await browserExec(String(cmd.op), cmd.args) }; }
    catch (e) { res = { id: cmd.id, ok: false, error: String(e && e.message || e) }; }
    if (win && !win.isDestroyed()) win.webContents.send("browser-activity", { op: cmd.op });
    await fetch(origin + "/api/browser/result", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(res) }).catch(() => {});
  }
}
// Live frames for the panel: only the tab you're looking at, only while the window is visible, at most ~7 a second
function startFrames() {
  if (browser.timer) return;
  browser.timer = setInterval(() => {
    const t = browser.tabs.get(browser.viewer.tab);
    if (!t || !t.dirty || !t.image || !win || win.isDestroyed() || !win.isVisible() || win.isMinimized()) return;
    t.dirty = false;
    let img = t.image; const w = Math.max(200, Math.min(t.viewport.width, Math.round(browser.viewer.width || t.viewport.width)));
    if (img.getSize().width > w) img = img.resize({ width: w });
    win.webContents.send("browser-frame", { tab: t.id, src: "data:image/jpeg;base64," + img.toJPEG(70).toString("base64"), viewport: t.viewport });
  }, 140);
}
const KEY_NAMES = { ArrowLeft: "Left", ArrowRight: "Right", ArrowUp: "Up", ArrowDown: "Down", " ": "Space" };
function browserInput(id, ev) {
  const t = browser.tabs.get(id); if (!t || !ev) return;
  const wc = t.wc; const x = Math.round(ev.x || 0), y = Math.round(ev.y || 0);
  const mods = (ev.mods || []).filter((m) => ["control", "shift", "alt", "meta"].includes(m));
  if (ev.type === "click") {
    wc.focus();
    wc.sendInputEvent({ type: "mouseDown", x, y, button: "left", clickCount: 1, modifiers: mods });
    wc.sendInputEvent({ type: "mouseUp", x, y, button: "left", clickCount: 1, modifiers: mods });
  } else if (ev.type === "move") wc.sendInputEvent({ type: "mouseMove", x, y });
  else if (ev.type === "wheel") wc.sendInputEvent({ type: "mouseWheel", x, y, deltaX: -(ev.dx || 0), deltaY: -(ev.dy || 0), canScroll: true });
  else if (ev.type === "key") {
    const key = String(ev.key || "");
    if (key.length === 1 && !mods.includes("control") && !mods.includes("meta")) { wc.sendInputEvent({ type: "char", keyCode: key }); return; }
    if (mods.includes("control") && key.toLowerCase() === "v") { wc.paste(); return; }
    const code = KEY_NAMES[key] || key;
    wc.sendInputEvent({ type: "keyDown", keyCode: code, modifiers: mods }); wc.sendInputEvent({ type: "keyUp", keyCode: code, modifiers: mods });
  }
}
function browserIpc() {
  session.fromPartition(BROWSER_PARTITION).setPermissionRequestHandler((_wc, _perm, allow) => allow(false));
  const own = (e) => { if (!win || e.sender !== win.webContents) throw new Error("Not allowed."); };
  ipcMain.handle("browser-state", (e) => { own(e); return browserState(); });
  ipcMain.handle("browser-view", (e, id, width) => { own(e); browser.viewer = { tab: id ? String(id) : null, width: Number(width) || 0 }; const t = browser.tabs.get(browser.viewer.tab); if (t) { t.dirty = true; t.wc.invalidate(); } startFrames(); });
  ipcMain.handle("browser-input", (e, id, ev) => { own(e); browserInput(String(id), ev); });
  ipcMain.handle("browser-do", async (e, action, id, value) => {
    own(e);
    const t = browser.tabs.get(String(id || ""));
    if (action === "new") { const n = newTab(/^https?:/i.test(value || "") ? value : "", browser.tabs.get(browser.active)?.viewport.name); return n.id; }
    if (!t) return null;
    if (action === "close") closeTab(t.id);
    else if (action === "activate") { browser.active = t.id; sendState(); }
    else if (action === "navigate" && /^https?:\/\//i.test(String(value || ""))) t.wc.loadURL(String(value)).catch(() => {});
    else if (action === "back" && t.wc.canGoBack()) t.wc.goBack();
    else if (action === "reload") t.wc.reload();
    else if (action === "viewport") { await t.ready; setViewport(t, value); sendState(); }
    return t.id;
  });
}

// A desktop notification for a reply that finished or needs approval; clicking it opens that chat
function notify({ title, body, chatId }) {
  if (!Notification.isSupported()) return false;
  const n = new Notification({ title: String(title || "Open AY Desktop").slice(0, 120), body: String(body || "").slice(0, 300), icon: ICON, silent: false });
  n.on("click", () => { showWindow(); if (win && chatId) win.webContents.send("open-chat", String(chatId)); });
  n.show();
  return true;
}

async function saveText(name, text, ext) {
  const safe = String(name || "chat").replace(/[\\/:*?"<>|]+/g, " ").trim().slice(0, 120) || "chat";
  const json = ext === "json";  // a diagnostics report; otherwise an exported chat
  const r = await dialog.showSaveDialog(win, { title: json ? "Export diagnostics" : "Export chat", defaultPath: path.join(app.getPath("documents"), safe + (json ? ".json" : ".md")),
                                               filters: [json ? { name: "JSON", extensions: ["json"] } : { name: "Markdown", extensions: ["md"] }] });
  if (r.canceled || !r.filePath) return "";
  await fs.promises.writeFile(r.filePath, String(text || ""), "utf8");
  return r.filePath;
}

// ---------------------------------------------------------------- npm run smoke
async function smokeReport() {
  const page = await win.webContents.executeJavaScript(
    "JSON.stringify({ title: document.title, bridge: Boolean(window.openay && window.openay.isElectron), node: typeof require })");
  const apiInfo = await info(origin);
  // The browser: an off-screen tab at 1080p, open one of the app's own pages, read it, a screenshot, file:// refused,
  // and the same with the window hidden (as in the tray)
  let browserCheck;  // not "browser": that's the browser's own state
  try {
    const opened = await browserExec("open", { url: origin + "/terminal.html", new_tab: true });
    await browserExec("viewport", { size: "desktop" });
    const shot = await browserExec("screenshot", {});
    let blocked = ""; try { await browserExec("open", { url: "file:///C:/Windows/win.ini" }); } catch { blocked = "refused"; }
    win.hide(); await new Promise((r) => setTimeout(r, 300));
    const hidden = await browserExec("screenshot", { full_page: true });
    const evaluated = await browserExec("eval", { script: "await new Promise((r) => setTimeout(r, 50)); return { title: document.title, width: innerWidth };" });
    const thrown = await browserExec("eval", { script: "return missingThing.value;" });
    const reloaded = await browserExec("eval", { script: "location.reload(); await new Promise((r) => setTimeout(r, 3000)); return 1;" });
    browserCheck = { url: opened.url, title: opened.title, shot: [shot.width, shot.height], hiddenShot: [hidden.width, hidden.height], jpegBytes: shot.image.length, file: blocked,
      eval: evaluated.value, evalError: (thrown.error || "").split("\n")[0], evalReload: Boolean(reloaded.reloaded) };
  } catch (e) { browserCheck = { error: String(e.message || e) }; }
  process.stdout.write(`SMOKE ${JSON.stringify({ origin, ownServer: Boolean(server), python: pythonUsed, page: JSON.parse(page), server: apiInfo, browser: browserCheck })}\n`);
  quit();
}
