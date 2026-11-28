"use strict";
// What the page can reach from Electron: the folder picker, saving an exported chat, dictation,
// the quick-entry shortcut, running in the background, desktop notifications, the browser pane and software updates. No Node, files or shell beyond these.
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("openay", {
  isElectron: true,
  pickFolder: () => ipcRenderer.invoke("pick-folder"),
  saveText: (name, text, ext) => ipcRenderer.invoke("save-text", String(name), String(text), ext === "json" ? "json" : "md"),
  dictate: () => ipcRenderer.invoke("dictate"),
  setQuickEntry: (on) => ipcRenderer.invoke("quick-entry", Boolean(on)),
  setBackground: (opts) => ipcRenderer.invoke("background", { keepInTray: Boolean(opts.keepInTray), startAtLogin: Boolean(opts.startAtLogin) }),
  onQuickEntry: (fn) => ipcRenderer.on("quick-entry", () => fn()),
  notify: (n) => ipcRenderer.invoke("notify", { title: String(n.title || ""), body: String(n.body || ""), chatId: String(n.chatId || "") }),
  onOpenChat: (fn) => ipcRenderer.on("open-chat", (_e, id) => fn(String(id))),
  browser: {  // the off-screen browser tabs (electron/main.js): state, a live view of one tab, and your input
    state: () => ipcRenderer.invoke("browser-state"),
    view: (tab, width) => ipcRenderer.invoke("browser-view", tab ? String(tab) : null, Number(width) || 0),
    input: (tab, ev) => ipcRenderer.invoke("browser-input", String(tab), ev),
    act: (action, tab, value) => ipcRenderer.invoke("browser-do", String(action), tab ? String(tab) : "", value == null ? "" : String(value)),
    onState: (fn) => ipcRenderer.on("browser-state", (_e, s) => fn(s)),
    onFrame: (fn) => ipcRenderer.on("browser-frame", (_e, f) => fn(f)),
    onActivity: (fn) => ipcRenderer.on("browser-activity", (_e, a) => fn(a)),
  },
  updates: {
    state: () => ipcRenderer.invoke("update-state"),
    check: () => ipcRenderer.invoke("update-check"),
    download: () => ipcRenderer.invoke("update-download"),
    install: () => ipcRenderer.invoke("update-install"),
    setAuto: (on) => ipcRenderer.invoke("update-auto", Boolean(on)),
    setRestart: (mode) => ipcRenderer.invoke("update-restart", mode === "now" ? "now" : "quit"),
    onStatus: (fn) => ipcRenderer.on("update-status", (_e, s) => fn(s)),
  },
});
