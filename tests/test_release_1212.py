"""1.21.2: no copyable placeholder in the history (and placeholder writes refused), and list_subtasks.

Run with:  python -m unittest discover -s tests -v
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import runs  # noqa: E402
import server  # noqa: E402
import test_phase4  # noqa: E402
from test_phase4 import stream_calls  # noqa: E402
from test_runs import RunTestCase, call, say  # noqa: E402

NOTE = "[4210 characters, sent earlier; read the file to see its current text]"


class PlaceholderTests(RunTestCase):
    def test_a_write_of_the_old_note_is_refused_and_the_file_is_untouched(self):
        for mode in ("auto", "manual"):  # applied directly, and through the review dialog
            cid = self.chat(mode=mode); f = self.shared / ("cart-%s.ts" % mode); f.write_text("real code", encoding="utf-8")
            self.script = [stream_calls(("write_file", {"path": str(f), "content": NOTE})), say("ok")]
            chat = self.run_to_end(cid)  # refused before any review dialog
            step = next(m for m in chat["messages"] if m.get("tool_name") == "write_file")
            self.assertTrue(step["isError"]); self.assertIn("isn't file content", step["content"])
            self.assertEqual("real code", f.read_text(encoding="utf-8"))

    def test_a_write_without_content_and_an_edit_to_the_note_are_refused(self):
        cid = self.chat(mode="auto"); f = self.shared / "a.ts"; f.write_text("x = 1", encoding="utf-8")
        self.script = [stream_calls(("write_file", {"path": str(f)})), stream_calls(("edit_file", {"path": str(f), "old_text": "x = 1", "new_text": NOTE})), say("ok")]
        chat = self.run_to_end(cid)
        steps = [m for m in chat["messages"] if m.get("role") == "tool"]
        self.assertTrue(all(m["isError"] for m in steps)); self.assertEqual("x = 1", f.read_text(encoding="utf-8"))

    def test_copied_notes_are_left_out_of_requests_at_any_age(self):  # 1.22: the whole call and its result (see test_release_122)
        h = [{"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "write_file", "arguments": {"path": "a", "content": NOTE}}}]},
             {"role": "tool", "tool_name": "write_file", "content": "Created a"},
             {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "a"}}}]}]
        self.assertNotIn("sent earlier", json.dumps(runs.lighten(json.loads(json.dumps(h)))))


class ListSubtasksTests(test_phase4.SubtaskTestCase):
    def test_all_subtasks_are_listed_with_their_status(self):
        cid = self.parent()
        self.child_script = {"count apples": say("42 apples"), "count pears": say("7 pears")}
        self.script = [call("start_subtask", task="count apples", title="Apples"), say("done")]
        self.run_to_end(cid)
        self.script = [call("start_subtask", task="count pears", title="Pears"), call("list_subtasks"), say("done")]
        chat = self.run_to_end(cid, text="and pears")
        out = next(m for m in chat["messages"] if m.get("tool_name") == "list_subtasks")["content"]
        self.assertIn("subtasks (2)", out); self.assertIn('"Apples"', out); self.assertIn('"Pears"', out)
        self.assertIn("finished", out); self.assertIn("42 apples", out)
        self.assertIn("list_subtasks", server.READ_ONLY_TOOLS)


if __name__ == "__main__":
    unittest.main()
