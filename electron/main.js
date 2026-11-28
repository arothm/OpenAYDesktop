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
  ipcMain.handle("update-state", () => updates.state);
  ipcMain.handle("background", (_e, opts) => setBackground(opts || {}));
  ipcMain.handle("notify", (_e, n) => notify(n || {}));
  ipcMain.handle("browser-exec", (e, id, op, args) => {
    if (!win || e.sender !== win.webContents) throw new Error("Not allowed.");
    return browserExec(id, String(op), args);
  });
  try {
    origin = (DEV && (await findRunningServer())) || (await startServer());
    createWindow();
    const cfg = await fetch(origin + "/api/config").then((r) => r.json()).catch(() => ({}));
    setQuickEntry(cfg.quickEntry !== false);
    setBackground({ keepInTray: cfg.keepInTray === true, startAtLogin: cfg.startAtLogin === true });
    if (HIDDEN) ensureTray();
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
    // webviewTag: the side panel's browser pane (guests are locked down in guardWebviews)
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, sandbox: true, nodeIntegration: false, backgroundThrottling: false, webviewTag: true },
  });
  win.removeMenu();
  guardWebviews(win.webContents);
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
    u.on("update-downloaded", (i) => this.send({ state: "ready", latest: i.version }));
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
  install() {
    if (!this.updater || this.state.state !== "ready") return false;
    // Stop the server first (the installer replaces its files), then restart into the new version.
    quit(() => this.updater.quitAndInstall(true, true));
    return true;
  },
  setAuto(on) { if (this.updater) this.updater.autoDownload = on; return on; },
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

// ---------------------------------------------------------------- the browser pane (a <webview> in the side panel)
// The page asks for one with webviewTag; every guest is locked down here (no preload, no Node, sandboxed, its own
// session with no permissions) and may only show http(s) pages. The model's browser tools reach it through
// browserExec: the window long-polls the app's server for a command and hands it to this code, which runs it in
// the guest and sends back the result.
const BROWSER_PARTITION = "persist:openay-browser";
const consoleLogs = new Map();  // guest webContents id -> recent console messages

function guardWebviews(contents) {
  contents.on("will-attach-webview", (e, prefs, params) => {
    delete prefs.preload; delete prefs.preloadURL;
    Object.assign(prefs, { nodeIntegration: false, contextIsolation: true, sandbox: true, webSecurity: true, backgroundThrottling: false });
    params.partition = BROWSER_PARTITION;
    if (params.src && !/^(https?:|about:blank)/i.test(params.src)) e.preventDefault();
  });
  contents.on("did-attach-webview", (_e, guest) => {
    guest.setWindowOpenHandler(({ url }) => { if (/^https?:/i.test(url)) guest.loadURL(url); return { action: "deny" }; });  // pop-ups open in place
    guest.on("will-navigate", (e, url) => { if (!/^https?:/i.test(url)) e.preventDefault(); });
    const logs = []; consoleLogs.set(guest.id, logs);
    guest.on("console-message", (ev) => {
      const level = ev.level || "log"; const msg = ev.message || "";
      logs.push(`[${level}] ${String(msg).slice(0, 500)}${ev.lineNumber ? ` (line ${ev.lineNumber})` : ""}`); if (logs.length > 100) logs.shift();
    });
    guest.on("destroyed", () => consoleLogs.delete(guest.id));
  });
  session.fromPartition(BROWSER_PARTITION).setPermissionRequestHandler((_wc, _perm, allow) => allow(false));
}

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

function guestFor(id) {
  const wc = require("electron").webContents.fromId(Number(id));
  if (!wc || wc.isDestroyed() || wc.getType() !== "webview" || !win || wc.hostWebContents !== win.webContents) throw new Error("The browser pane isn't ready.");
  return wc;
}
function settle(wc, ms = 600) {
  return new Promise((resolve) => setTimeout(() => {
    if (!wc.isLoading()) return resolve();
    const t = setTimeout(resolve, 10000); wc.once("did-stop-loading", () => { clearTimeout(t); resolve(); });
  }, ms));
}
async function browserExec(id, op, args) {
  const wc = guestFor(id); args = args || {};
  const ref = (r) => `document.querySelector('[data-oay-ref="${Number(r) || 0}"]')`;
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
    let img = await wc.capturePage(); const { width } = img.getSize();
    if (width > 1280) img = img.resize({ width: 1280 });
    return { url: wc.getURL(), image: img.toJPEG(75).toString("base64") };
  } else if (op === "console") {
    return { url: wc.getURL(), messages: (consoleLogs.get(wc.id) || []).slice(-40) };
  } else if (op !== "read") throw new Error("Unknown browser command.");
  const snap = await wc.executeJavaScript(SNAPSHOT);
  return snap;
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
  // The browser pane: create the view in the side panel, open one of the app's own pages, read its controls
  let browser;
  try {
    browser = await win.webContents.executeJavaScript(`(async () => {
      togglePanel(true); setTab("browser"); const wv = await ensureBrowser();
      const opened = await window.openay.browserExec(wv.getWebContentsId(), "open", { url: location.origin + "/terminal.html" });
      const read = await window.openay.browserExec(wv.getWebContentsId(), "read", {});
      let blocked = ""; try { await window.openay.browserExec(wv.getWebContentsId(), "open", { url: "file:///C:/Windows/win.ini" }); } catch (e) { blocked = "refused"; }
      await new Promise((ok) => setTimeout(ok, 300));
      const host = document.querySelector("#browserHost").getBoundingClientRect(); const box = wv.getBoundingClientRect();
      const inner = await wv.executeJavaScript("innerHeight");
      return { url: opened.url, title: read.title, hasText: typeof read.text === "string", file: blocked,
               fills: { host: Math.round(host.height), view: Math.round(box.height), page: inner, display: getComputedStyle(wv).display } };
    })()`);
  } catch (e) { browser = { error: String(e.message || e) }; }
  process.stdout.write(`SMOKE ${JSON.stringify({ origin, ownServer: Boolean(server), python: pythonUsed, page: JSON.parse(page), server: apiInfo, browser })}\n`);
  quit();
}
