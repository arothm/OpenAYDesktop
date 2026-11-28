"""1.19: real terminals (ConPTY), background processes, the Files pane, and the browser pane bridge.

Run with:  python -m unittest discover -s tests -v
"""

import http.client
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capabilities  # noqa: E402
import pty_win  # noqa: E402
import server  # noqa: E402
from test_phase4 import stream_calls  # noqa: E402
from test_runs import RunTestCase, call, say  # noqa: E402

PY = sys.executable


def line(*args):
    return subprocess.list2cmdline([PY, *args])


def wait_for(fn, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if fn(): return True
        time.sleep(0.1)
    return False


@unittest.skipUnless(pty_win.available(), "ConPTY needs Windows 10 1809+")
class TerminalTests(RunTestCase):
    def tearDown(self):
        pty_win.close_all(); super().tearDown()

    def test_a_terminal_runs_commands_and_the_model_can_read_it(self):
        cid = self.chat()
        t = pty_win.open_terminal(cid, str(self.shared), 100, 30, env=server.command_env())
        self.assertTrue(wait_for(lambda: "PS " in t.plain_tail(20) or ">" in t.plain_tail(20)))
        t.write("echo terminal-ok-42\r")
        self.assertTrue(wait_for(lambda: t.plain_tail(40).count("terminal-ok-42") >= 2))
        self.script = [call("read_terminal", lines=20), say("done")]
        chat = self.run_to_end(cid)
        out = next(m for m in chat["messages"] if m.get("tool_name") == "read_terminal")["content"]
        self.assertIn("terminal-ok-42", out); self.assertNotIn("\x1b[", out)

    def test_the_key_is_not_in_the_terminal_and_deleting_the_chat_closes_it(self):
        cid = self.chat()
        with mock.patch.dict(os.environ, {"OLLAMA_API_KEY": "secret-key-123"}):
            t = pty_win.open_terminal(cid, str(self.shared), env=server.command_env())
        wait_for(lambda: len(t.plain_tail(5)) > 0)
        t.write("echo [$env:OLLAMA_API_KEY]\r")
        self.assertTrue(wait_for(lambda: "[]" in t.plain_tail(40)))
        server.delete_chat(cid)
        self.assertEqual([], pty_win.for_chat(cid)); self.assertTrue(wait_for(lambda: not t.alive, 10))

    def test_the_terminal_page_has_its_own_style_rule(self):
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler); httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            port = httpd.server_address[1]
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5); conn.request("GET", "/terminal.html", headers={"Host": "127.0.0.1:%d" % port})
            r = conn.getresponse(); r.read()
            self.assertIn("'unsafe-inline'", r.getheader("Content-Security-Policy")); self.assertIn("frame-ancestors 'self'", r.getheader("Content-Security-Policy"))
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5); conn.request("GET", "/", headers={"Host": "127.0.0.1:%d" % port})
            r = conn.getresponse(); r.read()
            self.assertNotIn("unsafe-inline", r.getheader("Content-Security-Policy"))  # the window keeps the strict rule
        finally:
            httpd.shutdown()


class ProcessTests(RunTestCase):
    def setUp(self):
        super().setUp()
        self.server_cmd = line("-c", "import time; print('dev server ready', flush=True); time.sleep(60)")
        server.load_config.return_value = dict(server.DEFAULT_CONFIG, apiKey="k", allowedCommands=[self.server_cmd], minBalanceUsd=0)

    def tearDown(self):
        server.stop_all_processes(); super().tearDown()

    def test_start_read_and_stop_a_background_process(self):
        cid = self.chat(mode="auto")
        self.script = [stream_calls(("start_process", {"command": self.server_cmd, "name": "dev"})), stream_calls(("process_output", {"name": "dev"})),
                       stream_calls(("stop_process", {"name": "dev"})), say("done")]
        chat = self.run_to_end(cid)
        started = next(m for m in chat["messages"] if m.get("tool_name") == "start_process")["content"]
        self.assertIn("dev server ready", started); self.assertIn('running in the background as "dev"', started)
        self.assertIn("dev server ready", next(m for m in chat["messages"] if m.get("tool_name") == "process_output")["content"])
        self.assertIn("Stopped", next(m for m in chat["messages"] if m.get("tool_name") == "stop_process")["content"])
        self.assertTrue(server.process_list(cid)[0]["done"])

    def test_commands_off_the_list_ask_and_deleting_the_chat_stops_them(self):
        cid = self.chat(mode="manual")
        self.script = [stream_calls(("start_process", {"command": self.server_cmd, "name": "dev"})), say("ok")]
        server.ENGINE.start(cid, {"text": "go"}); run = self.wait(cid, lambda r: r.approval)
        self.assertIn("background process", run.approval["data"]["title"]); server.ENGINE.decide(cid, run.approval["id"], True); self.wait(cid)
        job = server.process_job(cid, "dev"); self.assertFalse(job.done)
        server.delete_chat(cid)
        self.assertTrue(wait_for(lambda: job.done, 10))


class FilesTests(RunTestCase):
    def test_list_read_and_save_with_a_version_in_trash(self):
        cid = self.chat()
        (self.shared / "sub").mkdir(); f = self.shared / "a.txt"; f.write_text("one", encoding="utf-8")
        roots = server.files_list(cid)
        self.assertEqual([os.path.realpath(self.shared)], [e["path"] for e in roots["entries"]])
        listing = server.files_list(cid, str(self.shared))
        self.assertEqual(["sub", "a.txt"], [e["name"] for e in listing["entries"]]); self.assertTrue(listing["write"])
        r = server.files_read(cid, str(f)); self.assertEqual("one", r["text"]); self.assertTrue(r["write"])
        server.files_write(cid, str(f), "two", r["modified"])
        self.assertEqual("two", f.read_text(encoding="utf-8"))
        self.assertTrue(any(m["kind"] == "version" for m in capabilities.list_trash(capabilities.trash_root(server.CHATS_DIR))))

    def test_refused_outside_read_only_changed_or_binary(self):
        cid = self.chat(write=False)
        f = self.shared / "a.txt"; f.write_text("one", encoding="utf-8")
        with self.assertRaises(capabilities.CapabilityError): server.files_write(cid, str(f), "x")
        with self.assertRaises(capabilities.CapabilityError): server.files_read(cid, str(self.outside / "secret.txt"))
        cid2 = self.chat()
        r = server.files_read(cid2, str(f)); time.sleep(0.05); f.write_text("changed by a reply", encoding="utf-8")
        os.utime(f, (time.time() + 5, time.time() + 5))
        with self.assertRaises(ValueError): server.files_write(cid2, str(f), "mine", r["modified"])
        (self.shared / "b.bin").write_bytes(b"\x00\x01\x02" * 10)
        with self.assertRaises(ValueError): server.files_read(cid2, str(self.shared / "b.bin"))


class FakeWindow:
    """Answers browser commands the way the window does (long poll, then result)."""
    def __init__(self, pages):
        self.pages, self.seen, self.stop = pages, [], threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True); self.thread.start()

    def loop(self):
        while not self.stop.is_set():
            cmd = server.BROWSER.next_command(0.3)
            if not cmd: continue
            self.seen.append(cmd)
            url = cmd["args"].get("url") or "http://localhost:3000/"
            server.BROWSER.result({"id": cmd["id"], "ok": True, "result": dict(self.pages.get(cmd["op"], {}), url=url)})


class BrowserTests(RunTestCase):
    def setUp(self):
        super().setUp()
        server.BROWSER.last_poll = 0; server.BROWSER.url = ""
        self.window = None

    def tearDown(self):
        if self.window: self.window.stop.set(); self.window.thread.join(2)
        super().tearDown()

    def test_without_the_window_the_model_is_told(self):
        cid = self.chat()
        self.script = [call("browser_open", url="localhost:3000"), say("ok")]
        chat = self.run_to_end(cid)
        self.assertIn("needs the Open AY Desktop app running", next(m for m in chat["messages"] if m.get("tool_name") == "browser_open")["content"])

    def test_open_your_app_and_read_its_controls(self):
        self.window = FakeWindow({"open": {"title": "Shop", "elements": ["[1] button: Add to cart"], "text": "Welcome to the shop"}})
        wait_for(server.BROWSER.window_open, 3)
        cid = self.chat()
        self.script = [call("browser_open", url="localhost:3000"), call("browser_click", ref=1), say("ok")]
        chat = self.run_to_end(cid)  # local pages never ask
        out = next(m for m in chat["messages"] if m.get("tool_name") == "browser_open")["content"]
        self.assertIn("[1] button: Add to cart", out); self.assertIn("Welcome to the shop", out)
        self.assertEqual("http://localhost:3000", self.window.seen[0]["args"]["url"]); self.assertFalse(server.load_chat(cid).get("untrusted"))

    def test_other_sites_need_web_search_ask_before_acting_and_count_as_web_content(self):
        self.window = FakeWindow({"open": {"title": "Site"}, "click": {"title": "Site"}})
        wait_for(server.BROWSER.window_open, 3)
        cid = self.chat()
        self.script = [call("browser_open", url="https://example.com"), say("ok")]
        chat = self.run_to_end(cid)
        self.assertIn("web search is off", next(m for m in chat["messages"] if m.get("tool_name") == "browser_open")["content"])
        cid = self.chat(webSearch=True)
        self.script = [call("browser_open", url="https://example.com"), call("browser_click", ref=2), say("ok")]
        server.ENGINE.start(cid, {"text": "go"}); run = self.wait(cid, lambda r: r.approval)
        self.assertIn("example.com", run.approval["data"]["detail"]); server.ENGINE.decide(cid, run.approval["id"], False); self.wait(cid)
        self.assertTrue(server.load_chat(cid).get("untrusted"))

    def test_screenshots_only_for_models_that_see_and_the_tools_can_be_turned_off(self):
        cid = self.chat()
        names = lambda: {s["function"]["name"] for s in server.tool_specs(server.saved_tool_config(cid))[0]}  # noqa: E731
        self.assertIn("browser_screenshot", names())  # the test model reports vision
        with mock.patch.object(server, "model_info", return_value={"capabilities": ["completion", "tools"]}):
            self.assertNotIn("browser_screenshot", names())
        server.load_config.return_value = {"apiKey": "k", "browserTools": False}
        self.assertFalse({n for n in names() if n.startswith("browser_")})


class BrowserLayoutTests(unittest.TestCase):
    def test_the_live_view_fills_the_pane_and_keeps_the_page_shape(self):
        import re
        css = (Path(__file__).resolve().parents[1] / "styles.css").read_text(encoding="utf-8")
        rule = re.search(r"\.br-frame \{([^}]*)\}", css).group(1)
        self.assertIn("object-fit: contain", rule); self.assertIn("height: 100%", rule)  # 1.21: frames of an off-screen tab


if __name__ == "__main__":
    unittest.main()
