"use strict";
// One terminal tab (terminal.html, framed by the side panel): xterm.js drawing a shell that runs in the app's server
// (pty_win.py). Output arrives as an event stream; keys, pastes and size changes go back as POSTs.
(() => {
  const params = new URLSearchParams(location.search);
  const id = params.get("id") || "";
  const dark = params.get("theme") ? params.get("theme") === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  const theme = dark
    ? { background: "#0E0F12", foreground: "#E6E8EC", cursor: "#8B9CFF", cursorAccent: "#0E0F12", selectionBackground: "#3B4890" }
    : { background: "#FFFFFF", foreground: "#1D2026", cursor: "#4C5BD4", cursorAccent: "#FFFFFF", selectionBackground: "#C9D1FF",
        black: "#1D2026", white: "#8A8F98", brightWhite: "#5A5F68", yellow: "#9A5B00", brightYellow: "#8A6100" };
  document.documentElement.style.background = document.body.style.background = theme.background;
  const term = new Terminal({ fontFamily: '"Cascadia Mono", "Cascadia Code", Consolas, monospace', fontSize: 13, lineHeight: 1.15,
                              cursorBlink: true, scrollback: 5000, theme });
  const fit = new FitAddon.FitAddon(); term.loadAddon(fit); term.open(document.getElementById("t"));
  const post = (path, body) => fetch(`/api/terminals/${encodeURIComponent(id)}/${path}`,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(() => {});

  // Ctrl+C copies when text is selected (otherwise it interrupts, as usual); Ctrl+V pastes
  term.attachCustomKeyEventHandler((e) => {
    if (e.type !== "keydown" || !e.ctrlKey) return true;
    const k = e.key.toLowerCase();
    if (k === "c" && term.hasSelection()) { navigator.clipboard.writeText(term.getSelection()).catch(() => {}); term.clearSelection(); return false; }
    if (k === "v") return false;  // the browser's own paste reaches xterm's text box
    return true;
  });

  let since = 0, ended = false, timer = 0, es = null;
  function resize() {
    try { fit.fit(); } catch { return; }
    clearTimeout(timer); timer = setTimeout(() => post("resize", { cols: term.cols, rows: term.rows }), 120);
  }
  function connect() {
    es = new EventSource(`/api/terminals/${encodeURIComponent(id)}/stream?since=${since}`);
    es.onmessage = (e) => {
      let m; try { m = JSON.parse(e.data); } catch { return; }
      if (m.data) term.write(m.data);
      if (typeof m.next === "number") since = m.next;
      if (m.end) { ended = true; es.close(); parent.postMessage({ type: "terminal-ended", id }, location.origin); }
    };
    es.onerror = () => { es.close(); if (!ended) setTimeout(connect, 1500); };  // reconnect from where it left off
  }
  term.onData((d) => { if (!ended) post("input", { data: d }); });
  new ResizeObserver(resize).observe(document.getElementById("t"));
  addEventListener("message", (e) => { if (e.origin === location.origin && e.data && e.data.type === "focus") term.focus(); });
  resize(); connect(); term.focus();
})();
