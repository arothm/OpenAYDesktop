"""1.22.2: closing the gap found in the shop comparison test. Several tool calls per step, old command output shortened
in requests, skill files read only when a step needs them, browser_eval and the desktop-width check. (The stall fix is
tested in test_release_122.StallTests.)

Run with:  python -m unittest discover -s tests -v
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import runs  # noqa: E402
import server  # noqa: E402
import skills  # noqa: E402
from test_release_119 import FakeWindow, wait_for  # noqa: E402
from test_runs import RunTestCase, call, say  # noqa: E402

LOG = "$ npm install\n(in D:\\shop, exit code 0, 12.0s)\n" + "\n".join("npm notice line %d" % i for i in range(400)) + "\nadded 212 packages"


def command_step(n):
    return [{"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "run_command", "arguments": {"command": "npm install"}}}]},
            {"role": "tool", "tool_name": "run_command", "content": LOG + " %d" % n}]


class OutputTests(unittest.TestCase):
    def test_old_command_output_is_shortened_and_recent_output_stays_whole(self):
        h = [{"role": "user", "content": "go"}]
        for n in range(5):
            h += command_step(n)
        out = runs.lighten(json.loads(json.dumps(h)))
        results = [m["content"] for m in out if m.get("role") == "tool"]
        for r in results[:2]:  # older than the newest KEEP_OUTPUT_STEPS steps
            self.assertLess(len(r), runs.SHORT_OUTPUT_CHARS); self.assertTrue(r.startswith("$ npm install\n(in D:\\shop, exit code 0"))
            self.assertIn("earlier output not repeated", r); self.assertIn("added 212 packages", r)
        self.assertEqual([LOG + " %d" % n for n in (2, 3, 4)], results[2:])
        self.assertEqual(LOG + " 0", h[2]["content"])  # the chat itself keeps everything

    def test_a_shortened_result_stays_the_same_as_the_chat_grows(self):  # so Ollama's cache of the request start holds
        h = [{"role": "user", "content": "go"}]
        for n in range(4):
            h += command_step(n)
        first = runs.lighten(json.loads(json.dumps(h)))[2]["content"]
        h += command_step(9) + command_step(10)
        self.assertEqual(first, runs.lighten(json.loads(json.dumps(h)))[2]["content"])

    def test_short_output_and_other_tools_are_untouched(self):
        h = [{"role": "user", "content": "go"}]
        for n in range(5):
            h += [{"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "a"}}}]},
                  {"role": "tool", "tool_name": "read_file", "content": "x" * 5000}]
        h += command_step(0)[:1] + [{"role": "tool", "tool_name": "run_command", "content": "$ ok\nfine"}]
        self.assertEqual(h, runs.lighten(json.loads(json.dumps(h))))


class PromptTests(unittest.TestCase):
    def test_the_model_is_asked_to_work_in_few_steps(self):
        note = server.tool_system_note({"folders": []}, [], "")
        self.assertIn("as few steps", note); self.assertIn("in the same response", note)

    def test_the_browser_note_asks_for_eval_and_a_desktop_check(self):
        specs = [{"function": {"name": "browser_eval"}}, {"function": {"name": "browser_open"}}]
        note = server.tool_system_note({"folders": []}, specs, "")
        self.assertIn("browser_eval", note); self.assertIn("desktop width", note)

    def test_skill_files_are_read_only_when_a_step_needs_them(self):
        s = {"id": "rules", "name": "Rules", "path": "C:\\skills\\rules", "body": "Read rules/a.md and rules/b.md.", "description": "",
             "files": [{"path": "rules/a.md", "size": 9000}, {"path": "rules/b.md", "size": 9000}]}
        block = skills._folder_block("C:\\skills", s, True, False, 100_000)
        self.assertIn("only when the current step needs one", block); self.assertIn("not all at the start", block)
        self.assertIn("Read rules/a.md and rules/b.md.", block)  # the skill's own text is sent unchanged


class BrowserEvalTests(RunTestCase):
    def setUp(self):
        super().setUp()
        server.BROWSER.last_poll = 0; server.BROWSER.url = ""
        self.host = FakeWindow({"eval": {"url": "http://localhost:4000/#/cart", "value": '{"items":3,"subtotal":"$53.50"}'}})
        wait_for(server.BROWSER.window_open, 3)

    def tearDown(self):
        self.host.stop.set(); self.host.thread.join(2); super().tearDown()

    def test_the_value_comes_back(self):
        cid = self.chat()
        script = "return { items: document.querySelectorAll('.line').length, subtotal: document.querySelector('.sub').textContent };"
        self.script = [call("browser_eval", script=script), say("done")]
        chat = self.run_to_end(cid)
        tool = next(m for m in chat["messages"] if m.get("tool_name") == "browser_eval")
        self.assertIn('"subtotal":"$53.50"', tool["content"]); self.assertIn("localhost:3000", tool["content"])  # FakeWindow reports its own address
        self.assertEqual({"script": script}, next(c["args"] for c in self.host.seen if c["op"] == "eval"))

    def test_a_failing_script_is_an_error_and_an_empty_one_is_refused(self):
        self.host.pages["eval"] = {"url": "http://localhost:4000/", "error": "TypeError: x is null"}
        cid = self.chat(); self.script = [call("browser_eval", script="return x.y"), call("browser_eval", script=" "), say("done")]
        chat = self.run_to_end(cid)
        tools = [m for m in chat["messages"] if m.get("tool_name") == "browser_eval"]
        self.assertTrue(all(t.get("isError") for t in tools)); self.assertIn("TypeError", tools[0]["content"]); self.assertIn("1-20,000", tools[1]["content"])

    def test_offered_to_main_chats_and_not_in_plan_mode(self):
        cfg = server.saved_tool_config(self.chat())
        self.assertIn("browser_eval", {s["function"]["name"] for s in server.tool_specs(cfg)[0]})
        self.assertNotIn("browser_eval", {s["function"]["name"] for s in server.tool_specs(cfg, plan=True)[0]})


class WindowTests(unittest.TestCase):
    def test_electron_runs_eval_scripts_with_a_time_limit(self):
        js = (Path(__file__).resolve().parents[1] / "electron" / "main.js").read_text(encoding="utf-8")
        self.assertIn('op === "eval"', js); self.assertIn("15000", js); self.assertIn("EVAL_ERROR", js)


if __name__ == "__main__":
    unittest.main()
