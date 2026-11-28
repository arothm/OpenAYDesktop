"""Terminals for the Terminal panel: a real shell in a Windows pseudo console (ConPTY), through ctypes, so the app
needs no compiled module. The window shows it with xterm.js (terminal.html) and talks to it over HTTP:
output as an event stream, keystrokes and resizes as POSTs.

A terminal belongs to a chat and starts in one of its folders, with the app's environment minus the Ollama key.
It keeps running when the window closes, and stops when its chat is deleted, when it's closed, or when the app quits.
"""

import codecs
import ctypes
import os
import re
import secrets
import shutil
import threading
import time
from ctypes import wintypes

KEEP = 400_000         # characters of output kept, so a reopened tab shows what happened
MAX_PER_CHAT = 6
SHELLS = ("pwsh.exe", "powershell.exe", "cmd.exe")

_terminals = {}        # id -> Terminal
_lock = threading.Lock()


class TerminalError(Exception):
    pass


if os.name == "nt":
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    HPCON = wintypes.HANDLE

    class COORD(ctypes.Structure):
        _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                    ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD), ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                    ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                    ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

    class STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE), ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]

    k32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p, wintypes.DWORD]
    k32.CreatePseudoConsole.argtypes = [COORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(HPCON)]
    k32.CreatePseudoConsole.restype = ctypes.c_long  # HRESULT
    k32.ResizePseudoConsole.argtypes = [HPCON, COORD]
    k32.ResizePseudoConsole.restype = ctypes.c_long
    k32.ClosePseudoConsole.argtypes = [HPCON]
    k32.ClosePseudoConsole.restype = None
    k32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    k32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
    k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    k32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD,
                                   ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFOEXW), ctypes.POINTER(PROCESS_INFORMATION)]
    k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]

    EXTENDED_STARTUPINFO_PRESENT = 0x00080000
    STARTF_USESTDHANDLES = 0x00000100  # with no handles: the shell must not inherit this process's own (redirected) stdio
    CREATE_UNICODE_ENVIRONMENT = 0x00000400
    PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
    INFINITE = 0xFFFFFFFF


def available():
    return os.name == "nt" and hasattr(ctypes, "WinDLL") and hasattr(k32, "CreatePseudoConsole")


def default_shell():
    for name in SHELLS:
        path = shutil.which(name)
        if path:
            return path
    return os.environ.get("COMSPEC") or "cmd.exe"


def _env_block(env):
    """A Windows Unicode environment block: NAME=value\\0 ... \\0, sorted case-insensitively."""
    text = "".join("%s=%s\0" % (k, v) for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
    return ctypes.create_unicode_buffer(text, len(text))


class Terminal:
    def __init__(self, chat_id, cwd, cols=100, rows=30, shell=None, env=None):
        if not available():
            raise TerminalError("Terminals need Windows 10 (1809) or newer.")
        self.id = "t" + secrets.token_hex(6)
        self.chat_id, self.cwd = chat_id, cwd
        self.shell = shell or default_shell()
        self.title = os.path.splitext(os.path.basename(self.shell))[0]
        self.text, self.dropped = "", 0
        self.alive, self.exit_code = True, None
        self.started = time.time()
        self.cond = threading.Condition()
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._closing = False
        cols, rows = max(20, min(int(cols), 500)), max(5, min(int(rows), 200))

        in_r, in_w, out_r, out_w = wintypes.HANDLE(), wintypes.HANDLE(), wintypes.HANDLE(), wintypes.HANDLE()
        if not k32.CreatePipe(ctypes.byref(in_r), ctypes.byref(in_w), None, 0) or not k32.CreatePipe(ctypes.byref(out_r), ctypes.byref(out_w), None, 0):
            raise TerminalError("Couldn't create the terminal's pipes (error %d)." % ctypes.get_last_error())
        self.hpc = HPCON()
        hr = k32.CreatePseudoConsole(COORD(cols, rows), in_r, out_w, 0, ctypes.byref(self.hpc))
        k32.CloseHandle(in_r); k32.CloseHandle(out_w)  # the pseudo console has its own copies
        if hr != 0:
            k32.CloseHandle(in_w); k32.CloseHandle(out_r)
            raise TerminalError("Couldn't create a pseudo console (0x%08x)." % (hr & 0xFFFFFFFF))
        self._in, self._out = in_w, out_r

        size = ctypes.c_size_t(0)
        k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        self._attrs = ctypes.create_string_buffer(size.value)
        si = STARTUPINFOEXW()
        si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
        si.StartupInfo.dwFlags = STARTF_USESTDHANDLES  # hStdInput/Output/Error stay NULL: the pseudo console provides them
        si.lpAttributeList = ctypes.cast(self._attrs, ctypes.c_void_p)
        if not k32.InitializeProcThreadAttributeList(si.lpAttributeList, 1, 0, ctypes.byref(size)) or \
                not k32.UpdateProcThreadAttribute(si.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE, self.hpc,
                                                  ctypes.sizeof(HPCON), None, None):
            self._close_handles()
            raise TerminalError("Couldn't attach the pseudo console (error %d)." % ctypes.get_last_error())
        env = dict(env if env is not None else os.environ)
        env.pop("OLLAMA_API_KEY", None)  # commands in this app never see the key
        cmdline = ctypes.create_unicode_buffer('"%s"' % self.shell if " " in self.shell else self.shell)
        self._pi = PROCESS_INFORMATION()
        ok = k32.CreateProcessW(None, cmdline, None, None, False, EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
                                ctypes.cast(_env_block(env), ctypes.c_void_p), cwd, ctypes.byref(si), ctypes.byref(self._pi))
        k32.DeleteProcThreadAttributeList(si.lpAttributeList)
        if not ok:
            err = ctypes.get_last_error(); self._close_handles()
            raise TerminalError("Couldn't start %s (error %d)." % (self.shell, err))
        k32.CloseHandle(self._pi.hThread)
        threading.Thread(target=self._read, daemon=True, name="terminal-read").start()
        threading.Thread(target=self._wait, daemon=True, name="terminal-wait").start()

    # ------------------------------------------------------------ output
    def _read(self):
        buf = ctypes.create_string_buffer(65536); n = wintypes.DWORD()
        while True:
            if not k32.ReadFile(self._out, buf, len(buf), ctypes.byref(n), None) or n.value == 0:
                break
            self._append(self._decoder.decode(buf.raw[:n.value]))
        self._append(self._decoder.decode(b"", final=True))
        with self.cond:
            self.alive = False
            self.cond.notify_all()

    def _append(self, s):
        if not s:
            return
        with self.cond:
            self.text += s
            if len(self.text) > KEEP:
                self.dropped += len(self.text) - KEEP
                self.text = self.text[-KEEP:]
            self.cond.notify_all()

    def _wait(self):
        k32.WaitForSingleObject(self._pi.hProcess, INFINITE)
        code = wintypes.DWORD()
        k32.GetExitCodeProcess(self._pi.hProcess, ctypes.byref(code))
        self.exit_code = code.value
        self._append("\r\n[The shell ended with code %d. Close this tab or open a new one.]\r\n" % code.value)
        threading.Thread(target=self._shutdown, daemon=True).start()  # ends the reader (ClosePseudoConsole flushes)

    def read(self, since=0, timeout=0):
        """(text after character `since`, next offset, alive). Waits up to `timeout` seconds for something new."""
        with self.cond:
            end = time.time() + timeout
            while self.dropped + len(self.text) <= since and self.alive and time.time() < end:
                self.cond.wait(max(0.0, end - time.time()))
            start = max(0, int(since) - self.dropped)
            return self.text[start:], self.dropped + len(self.text), self.alive

    def plain_tail(self, lines=80):
        """The last lines of output without terminal escape codes (read_terminal)."""
        with self.cond:
            text = self.text[-200_000:]
        text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[()][A-Za-z0-9]|\x1b[=>78]", "", text)
        text = re.sub(r"[^\n]*\r(?!\n)", "", text.replace("\r\n", "\n"))  # a carriage return rewrites its line
        out = [l.rstrip() for l in text.split("\n")]
        while out and not out[-1]:
            out.pop()
        return "\n".join(out[-max(1, min(int(lines), 400)):])

    # ------------------------------------------------------------ input and control
    def write(self, data):
        raw = str(data).encode("utf-8")
        if not raw or not self.alive:
            return
        n = wintypes.DWORD()
        k32.WriteFile(self._in, raw, len(raw), ctypes.byref(n), None)

    def resize(self, cols, rows):
        if self.alive and not self._closing:
            k32.ResizePseudoConsole(self.hpc, COORD(max(20, min(int(cols), 500)), max(5, min(int(rows), 200))))

    def close(self):
        if self.alive:
            k32.TerminateProcess(self._pi.hProcess, 1)
        self._shutdown()

    def _shutdown(self):
        with self.cond:
            if self._closing:
                return
            self._closing = True
        k32.ClosePseudoConsole(self.hpc)  # the reader still drains output while this runs, so it can't block
        for h in (self._in, self._out):
            k32.CloseHandle(h)
        k32.CloseHandle(self._pi.hProcess)

    def _close_handles(self):
        k32.ClosePseudoConsole(self.hpc)
        for h in (self._in, self._out):
            k32.CloseHandle(h)

    def info(self):
        return {"id": self.id, "chatId": self.chat_id, "title": self.title, "cwd": self.cwd, "alive": self.alive,
                "exitCode": self.exit_code, "started": int(self.started * 1000)}


# ---------------------------------------------------------------- the app's terminals

def open_terminal(chat_id, cwd, cols=100, rows=30, env=None):
    with _lock:
        mine = [t for t in _terminals.values() if t.chat_id == chat_id]
        if len(mine) >= MAX_PER_CHAT:
            raise TerminalError("A chat can have at most %d terminals. Close one first." % MAX_PER_CHAT)
    t = Terminal(chat_id, cwd, cols, rows, env=env)
    with _lock:
        _terminals[t.id] = t
    return t


def get(term_id, chat_id=None):
    t = _terminals.get(str(term_id or ""))
    if t is None or (chat_id is not None and t.chat_id != chat_id):
        raise TerminalError("That terminal is closed.")
    return t


def for_chat(chat_id):
    return [t for t in list(_terminals.values()) if t.chat_id == chat_id]


def close(term_id):
    with _lock:
        t = _terminals.pop(str(term_id or ""), None)
    if t:
        t.close()
    return bool(t)


def close_chat(chat_id):
    for t in for_chat(chat_id):
        close(t.id)


def close_all():
    for tid in list(_terminals):
        close(tid)
