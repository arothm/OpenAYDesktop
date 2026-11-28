"""MCP connectors: a small Model Context Protocol client, without extra libraries.

A connector is a server you add in Settings > Connectors:
  * a command (stdio): the app starts it and exchanges JSON-RPC messages, one per line, on its stdin/stdout;
  * a web address (Streamable HTTP): each message is a POST; the answer is JSON or a short event stream.

The app asks each server for its tools (tools/list) and offers them to chats that have the connector on, named
"mcp_<connector>_<tool>". A call (tools/call) returns text and images. Servers start on first use and keep running
until the app quits or the connector is changed.
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import deque

PROTOCOL = "2025-06-18"
START_TIMEOUT = 60        # seconds for a server to start and answer initialize (npx may download it first)
CALL_TIMEOUT = 180
MAX_RESULT = 24_000       # characters of a tool result given to the model
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class MCPError(Exception):
    pass


def slug(text, n=20):
    s = re.sub(r"[^A-Za-z0-9]+", "_", str(text or "")).strip("_").lower()
    return (s or "server")[:n]


class Server:
    def __init__(self, cfg, app_version="", env=None):
        self.cfg, self.app_version = cfg, app_version
        self.base_env = dict(env if env is not None else os.environ)
        self.lock = threading.RLock()
        self.proc, self.session, self.tools, self.error = None, None, None, ""
        self.pending, self.next_id = {}, 1
        self.log = deque(maxlen=200)
        self.info = {}

    # ------------------------------------------------------------ lifecycle
    @property
    def http(self):
        return self.cfg.get("type") == "http"

    def running(self):
        return self.session is not None if self.http else (self.proc is not None and self.proc.poll() is None)

    def ensure(self):
        with self.lock:
            if self.running() and self.info:
                return
            self.stop()
            try:
                if not self.http:
                    self._spawn()
                r = self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                                "clientInfo": {"name": "open-ay-desktop", "version": self.app_version}}, START_TIMEOUT)
                self.info = r or {}
                self.notify("notifications/initialized")
                self.error = ""
            except Exception as e:  # noqa: BLE001 - shown in Settings > Connectors
                self.error = str(e); self.stop()
                raise MCPError("%s couldn't start: %s" % (self.cfg.get("name") or "The connector", e))

    def _spawn(self):
        command = str(self.cfg.get("command") or "").strip()
        if not command:
            raise MCPError("No command.")
        exe = shutil.which(command) or command
        args = [str(a) for a in self.cfg.get("args") or []]
        env = dict(self.base_env); env.pop("OLLAMA_API_KEY", None)
        env.update({str(k): str(v) for k, v in (self.cfg.get("env") or {}).items()})
        try:
            self.proc = subprocess.Popen([exe, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                         cwd=os.path.expanduser("~"), env=env, creationflags=NO_WINDOW)
        except OSError as e:
            raise MCPError("Couldn't run %s: %s" % (command, e))
        threading.Thread(target=self._read_out, args=(self.proc,), daemon=True, name="mcp-out").start()
        threading.Thread(target=self._read_err, args=(self.proc,), daemon=True, name="mcp-err").start()

    def stop(self):
        with self.lock:
            p, self.proc = self.proc, None
            sess, self.session = self.session, None
            self.info, self.tools = {}, None
            for waiter in list(self.pending.values()):
                waiter["error"] = "The connector stopped."; waiter["event"].set()
            self.pending.clear()
        if p is not None and p.poll() is None:
            try:
                p.stdin.close()
            except OSError:
                pass
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, creationflags=NO_WINDOW) if os.name == "nt" else p.kill()
        if sess and self.http:
            try:
                req = urllib.request.Request(self.cfg["url"], method="DELETE", headers=dict(self._headers(), **{"Mcp-Session-Id": sess}))
                urllib.request.urlopen(req, timeout=5).close()
            except Exception:  # noqa: BLE001 - not every server supports ending a session
                pass

    # ------------------------------------------------------------ stdio
    def _read_out(self, proc):
        for raw in proc.stdout:
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                self.log.append("[not JSON] " + raw.decode("utf-8", "replace")[:300]); continue
            self._dispatch(msg, proc)
        with self.lock:
            for waiter in list(self.pending.values()):
                waiter["error"] = "The connector's program ended. %s" % (" ".join(list(self.log)[-3:]))[:500]; waiter["event"].set()

    def _read_err(self, proc):
        for raw in proc.stderr:
            self.log.append(raw.decode("utf-8", "replace").rstrip()[:500])

    def _dispatch(self, msg, proc=None):
        if not isinstance(msg, dict):
            return
        if "id" in msg and ("result" in msg or "error" in msg):
            waiter = self.pending.get(msg["id"])
            if waiter:
                waiter["msg"] = msg; waiter["event"].set()
        elif msg.get("method") == "notifications/tools/list_changed":
            self.tools = None
        elif "id" in msg and msg.get("method"):  # a request from the server: answer the simple ones
            result = {"ping": {}, "roots/list": {"roots": []}}.get(msg["method"])
            reply = {"jsonrpc": "2.0", "id": msg["id"]}
            if result is not None:
                reply["result"] = result
            else:
                reply["error"] = {"code": -32601, "message": "Not supported by Open AY Desktop"}
            self._send(reply, proc)

    def _send(self, msg, proc=None):
        p = proc or self.proc
        if p is None or p.poll() is not None:
            raise MCPError("The connector isn't running.")
        p.stdin.write((json.dumps(msg) + "\n").encode("utf-8")); p.stdin.flush()

    # ------------------------------------------------------------ HTTP
    def _headers(self):
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": PROTOCOL}
        h.update({str(k): str(v) for k, v in (self.cfg.get("headers") or {}).items()})
        return h

    def _post(self, msg, timeout):
        headers = self._headers()
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        req = urllib.request.Request(self.cfg["url"], data=json.dumps(msg).encode("utf-8"), headers=headers, method="POST")
        try:
            r = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            body = e.read(500).decode("utf-8", "replace")
            raise MCPError("The server answered %d %s%s" % (e.code, e.reason, (": " + body) if body else ""))
        except (urllib.error.URLError, OSError) as e:
            raise MCPError("Couldn't reach %s: %s" % (self.cfg["url"], getattr(e, "reason", e)))
        with r:
            if r.headers.get("Mcp-Session-Id"):
                self.session = r.headers["Mcp-Session-Id"]
            elif self.session is None:
                self.session = ""
            kind = (r.headers.get("Content-Type") or "").lower()
            if "id" not in msg:
                return None
            if "text/event-stream" in kind:  # read events until the answer to this request
                data = []
                for raw in r:
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if line.startswith("data:"):
                        data.append(line[5:].lstrip())
                    elif not line and data:
                        try:
                            m = json.loads("\n".join(data))
                        except ValueError:
                            m = None
                        data = []
                        if isinstance(m, dict) and m.get("id") == msg["id"]:
                            return m
                        if m is not None:
                            self._dispatch(m)
                raise MCPError("The server's event stream ended without an answer.")
            body = r.read(20_000_000)
            try:
                m = json.loads(body.decode("utf-8"))
            except ValueError:
                raise MCPError("The server's answer isn't JSON.")
            return m[0] if isinstance(m, list) and m else m

    # ------------------------------------------------------------ JSON-RPC
    def request(self, method, params=None, timeout=CALL_TIMEOUT):
        with self.lock:
            rid = self.next_id; self.next_id += 1
        msg = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        if self.http:
            reply = self._post(msg, timeout)
        else:
            waiter = {"event": threading.Event(), "msg": None, "error": None}
            self.pending[rid] = waiter
            try:
                self._send(msg)
                end, proc = time.time() + timeout, self.proc
                while not waiter["event"].wait(0.25):
                    if proc is None or proc.poll() is not None:  # it ended: say why instead of waiting out the timeout
                        time.sleep(0.3)
                        raise MCPError("The connector's program ended (code %s). %s" % (
                            proc.poll() if proc else "?", " ".join(list(self.log)[-4:])[:600]))
                    if time.time() > end:
                        raise MCPError("No answer to %s within %d seconds." % (method, timeout))
            finally:
                self.pending.pop(rid, None)
            if waiter["error"]:
                raise MCPError(waiter["error"])
            reply = waiter["msg"]
        if not isinstance(reply, dict):
            raise MCPError("No answer to %s." % method)
        if reply.get("error"):
            err = reply["error"]
            raise MCPError(str(err.get("message") if isinstance(err, dict) else err))
        return reply.get("result")

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if self.http:
            self._post(msg, 30)
        else:
            self._send(msg)

    # ------------------------------------------------------------ tools
    def list_tools(self):
        self.ensure()
        if self.tools is None:
            tools, cursor = [], None
            for _ in range(20):
                r = self.request("tools/list", {"cursor": cursor} if cursor else {}, 60) or {}
                tools.extend(t for t in r.get("tools") or [] if isinstance(t, dict) and t.get("name"))
                cursor = r.get("nextCursor")
                if not cursor:
                    break
            self.tools = tools
        return self.tools

    def call(self, name, arguments, timeout=CALL_TIMEOUT):
        self.ensure()
        return self.request("tools/call", {"name": name, "arguments": arguments or {}}, timeout) or {}


def read_only(tool):
    ann = tool.get("annotations") or {}
    return bool(ann.get("readOnlyHint"))


def result_parts(result):
    """(text, images[base64], is_error) from a tools/call result."""
    texts, images = [], []
    for c in result.get("content") or []:
        if not isinstance(c, dict):
            continue
        kind = c.get("type")
        if kind == "text":
            texts.append(str(c.get("text") or ""))
        elif kind == "image" and c.get("data"):
            images.append(str(c["data"]))
            texts.append("[image: %s]" % (c.get("mimeType") or "image"))
        elif kind == "resource":
            r = c.get("resource") or {}
            texts.append(str(r.get("text") or "[resource %s]" % r.get("uri", "")))
        elif kind == "resource_link":
            texts.append("[link: %s %s]" % (c.get("name") or "", c.get("uri") or ""))
        elif kind == "audio":
            texts.append("[audio]")
    if not texts and result.get("structuredContent") is not None:
        texts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    text = "\n".join(t for t in texts if t)
    if len(text) > MAX_RESULT:
        text = text[:MAX_RESULT] + "\n[... %d more characters left out]" % (len(text) - MAX_RESULT)
    return text, images, bool(result.get("isError"))


# ---------------------------------------------------------------- the app's servers

_servers = {}           # connector id -> Server
_lock = threading.Lock()


def server_for(cfg, app_version=""):
    """The running Server for a connector; replaced when the connector's settings change."""
    key = json.dumps({k: cfg.get(k) for k in ("type", "command", "args", "env", "url", "headers")}, sort_keys=True)
    with _lock:
        s = _servers.get(cfg["id"])
        if s is not None and getattr(s, "key", None) != key:
            s.stop(); s = None
        if s is None:
            s = Server(cfg, app_version); s.key = key
            _servers[cfg["id"]] = s
        s.cfg = cfg
        return s


def forget(cid):
    with _lock:
        s = _servers.pop(cid, None)
    if s:
        s.stop()


def stop_all():
    for cid in list(_servers):
        forget(cid)


def status(cid):
    s = _servers.get(cid)
    if s is None:
        return {"running": False, "tools": None, "error": ""}
    return {"running": s.running(), "tools": len(s.tools) if s.tools is not None else None, "error": s.error,
            "log": list(s.log)[-8:]}
