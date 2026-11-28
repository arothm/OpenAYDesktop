"""1.21: the off-screen browser (tabs, page sizes, full-page screenshots), as the models' tools see it.
The browser itself runs in Electron (electron/main.js); `npm run smoke` drives it, also with the window hidden.

Run with:  python -m unittest discover -s tests -v
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402
from test_phase4 import stream_calls  # noqa: E402
from test_release_119 import FakeWindow, wait_for  # noqa: E402
from test_runs import RunTestCase, call, say  # noqa: E402


class BrowserToolTests(RunTestCase):
    def setUp(self):
        super().setUp()
        server.BROWSER.last_poll = 0; server.BROWSER.url = ""
        self.host = FakeWindow({
            "tabs": {"tabs": ["* 1. Shop — http://localhost:3000/ (laptop)", "  2. Docs — http://localhost:3000/docs (mobile)"]},
            "viewport": {"viewport": {"name": "desktop", "width": 1920, "height": 1080, "mobile": False}},
            "screenshot": {"image": "aGk=", "width": 1920, "height": 4200, "viewport": {"name": "desktop"}},
            "open": {"title": "Shop", "elements": [], "text": "hi", "tab": 2, "tabs": 2, "viewport": {"name": "mobile", "width": 390, "height": 844}},
        })
        wait_for(server.BROWSER.window_open, 3)

    def tearDown(self):
        self.host.stop.set(); self.host.thread.join(2); super().tearDown()

    def test_tabs_sizes_and_full_page_screenshots(self):
        cid = self.chat()
        self.script = [stream_calls(("browser_open", {"url": "localhost:3000/docs", "new_tab": True})),
                       call("browser_viewport", size="desktop"),
                       stream_calls(("browser_screenshot", {"full_page": True})),
                       stream_calls(("browser_tabs", {"action": "switch", "tab": 1})), say("done")]
        chat = self.run_to_end(cid)
        out = {m["tool_name"]: m["content"] for m in chat["messages"] if m.get("role") == "tool"}
        self.assertIn("Tab 2 of 2, 390x844 (mobile)", out["browser_open"])
        self.assertIn("1920x1080 (desktop)", out["browser_viewport"])
        self.assertIn("1920x4200 screenshot", out["browser_screenshot"])
        self.assertIn("* 1. Shop", out["browser_tabs"])
        sent = {c["op"]: c["args"] for c in self.host.seen}
        self.assertEqual({"url": "http://localhost:3000/docs", "new_tab": True}, sent["open"])
        self.assertEqual({"full_page": True}, sent["screenshot"]); self.assertEqual({"action": "switch", "tab": 1}, sent["tabs"])
        shot = next(m for m in chat["messages"] if m.get("images") == ["aGk="])  # the screenshot reaches the model, and the chat shows it
        self.assertTrue(shot["shots"]); self.assertIn("1920x4200", shot["captions"][0]); self.assertIn("localhost:3000", shot["captions"][0])

    def test_the_new_tools_are_offered_and_read_only_ones_work_in_plan_mode(self):
        names = {s["function"]["name"] for s in server.tool_specs(server.saved_tool_config(self.chat()))[0]}
        self.assertTrue({"browser_tabs", "browser_viewport"} <= names)
        plan = {s["function"]["name"] for s in server.tool_specs(server.saved_tool_config(self.chat()), plan=True)[0]}
        self.assertTrue({"browser_tabs", "browser_viewport", "browser_screenshot", "browser_open"} <= plan)
        self.assertNotIn("browser_click", plan)


class WindowTests(unittest.TestCase):
    def test_the_window_has_no_webview_any_more(self):
        root = Path(__file__).resolve().parents[1]
        main = (root / "electron" / "main.js").read_text(encoding="utf-8")
        self.assertNotIn("webviewTag: true", main)  # the window can't embed guest pages; tabs are off-screen windows
        self.assertIn("offscreen: true", main)
        html = (root / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="brTabs"', html); self.assertIn('id="brSize"', html)



import json as _json  # noqa: E402
import os as _os  # noqa: E402
import threading as _threading  # noqa: E402
import time as _time  # noqa: E402
import runs  # noqa: E402
import test_phase4  # noqa: E402
from test_release_116 import Gate  # noqa: E402


def _restart():
    """What a restart does to the server: a fresh engine (the saved list on disk stays)."""
    server.ENGINE = runs.Engine(server)


class RestartForUpdateTests(RunTestCase):
    def test_a_reply_pauses_at_its_next_safe_point_and_continues_after_the_restart(self):
        cid = self.chat()
        gate = Gate(call("list_directory", path=str(self.shared)))
        self.script = [gate, say("never sent")]
        server.ENGINE.start(cid, {"text": "build it", "plan": False})
        self.wait(cid, lambda r: len(self.requests) >= 1)
        result = {}
        t = _threading.Thread(target=lambda: result.update(chats=server.prepare_restart(5))); t.start()
        _time.sleep(0.3); gate.open(); t.join(10)
        self.assertEqual([cid], [c["chatId"] for c in result["chats"]])
        chat = server.load_chat(cid)
        self.assertTrue(chat["messages"][-1].get("updatePause"))  # the step finished, then it paused
        self.assertEqual(1, sum(1 for m in chat["messages"] if m.get("role") == "tool"))  # its tool call wasn't cut
        self.assertTrue(_os.path.exists(server.resume_path()))
        _restart()
        self.script = [say("Carrying on.")]
        self.assertEqual([cid], server.resume_after_restart())
        self.wait(cid)
        chat = server.load_chat(cid)
        note = next(m for m in chat["messages"] if m.get("resumed"))
        self.assertTrue(note["auto"]); self.assertIn("restarted to install an update", note["content"])
        self.assertEqual("Carrying on.", chat["messages"][-1]["content"])
        self.assertFalse(_os.path.exists(server.resume_path())); self.assertEqual([], server.resume_after_restart())  # only once

    def test_a_reply_waiting_for_approval_pauses_at_once(self):
        cid = self.chat(mode="manual")
        self.script = [call("create_folder", path=str(self.shared / "x")), say("ok")]
        server.ENGINE.start(cid, {"text": "go"}); self.wait(cid, lambda r: r.approval)
        started = _time.time()
        chats = server.prepare_restart(30)
        self.assertLess(_time.time() - started, 8); self.assertEqual([cid], [c["chatId"] for c in chats])

    def test_an_old_list_is_dropped(self):
        cid = self.chat()
        with open(server.resume_path(), "w", encoding="utf-8") as f:
            _json.dump({"at": int(_time.time()) - server.RESUME_FOR - 60, "chats": [{"chatId": cid}]}, f)
        self.assertEqual([], server.resume_after_restart()); self.assertFalse(server.ENGINE.busy(cid))


class RestartWithSubtasksTests(test_phase4.SubtaskTestCase):
    def test_the_parent_learns_its_paused_subtask_and_how_to_continue_it(self):
        gate = Gate(call("list_directory", path=str(self.shared)))
        self.child_script = {"long job": lambda: gate}
        cid = self.parent()
        self.script = [call("start_subtask", task="long job", title="Long"), say("never")]
        server.ENGINE.start(cid, {"text": "go"})
        end = _time.time() + 5
        while not any(c.get("parentId") == cid for c in server.list_chats()) and _time.time() < end: _time.sleep(0.05)
        _time.sleep(0.3)
        result = {}
        t = _threading.Thread(target=lambda: result.update(chats=server.prepare_restart(10))); t.start()
        _time.sleep(0.3); gate.open(); t.join(20)
        rec = next(c for c in result["chats"] if c["chatId"] == cid)
        self.assertEqual(["Long"], [k["title"] for k in rec["subtasks"]])
        told = next(m for m in server.load_chat(cid)["messages"] if m.get("tool_name") == "start_subtask")["content"]
        self.assertIn("paused for an app update", told); self.assertIn("message_subtask", told)


if __name__ == "__main__":
    unittest.main()
