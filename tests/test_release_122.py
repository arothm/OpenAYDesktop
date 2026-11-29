"""1.22: the write loop fixed (writes always sent whole, bad writes left out), subtasks ask the main chat after 3 failed
tool calls in a row, separate step limits with a progress report, plan and progress files kept by the main chat,
subtasks with a main chat's permissions, ask_user, formatting after writes, and the Changes pane.

Run with:  python -m unittest discover -s tests -v
"""

import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import capabilities  # noqa: E402
import context_budget  # noqa: E402
import formatters  # noqa: E402
import runs  # noqa: E402
import server  # noqa: E402
import undo  # noqa: E402
from test_phase4 import SubtaskTestCase  # noqa: E402
from test_runs import RunTestCase, call, say  # noqa: E402


def steps(*items):
    """A child script that answers each request with the next item."""
    it = iter(items)
    return lambda: next(it, say("(no more child script)"))


def write_call(args):
    return {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "write_file", "arguments": args}}]}


class LightenTests(unittest.TestCase):
    def test_a_write_without_content_is_left_out_once_a_newer_step_exists(self):
        h = [{"role": "user", "content": "go"},
             write_call({"path": "a.ts"}), {"role": "tool", "tool_name": "write_file", "content": "Error: write_file was called without content"},
             write_call({"path": "b.ts", "content": "ok"}), {"role": "tool", "tool_name": "write_file", "content": "Created b.ts"}]
        out = runs.lighten(json.loads(json.dumps(h)))
        self.assertEqual(len(h), len(out))  # indexes stay put (compaction refers to them)
        self.assertEqual(["user", "omitted", "omitted", "assistant", "tool"], [m["role"] for m in out])
        sent, _ = context_budget.build(out)
        self.assertNotIn("without content", json.dumps(sent)); self.assertIn('"content": "ok"', json.dumps(sent))

    def test_the_newest_failed_write_stays_so_the_model_sees_what_failed(self):
        h = [write_call({"path": "a.ts"}), {"role": "tool", "tool_name": "write_file", "content": "Error: no content"}]
        self.assertEqual(h, runs.lighten(json.loads(json.dumps(h))))

    def test_a_stopped_step_is_left_alone(self):  # results don't line up one per call
        h = [write_call({"path": "a.ts"}), {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "read_file", "arguments": {"path": "a"}}}]}]
        self.assertEqual(h, runs.lighten(json.loads(json.dumps(h))))


class FailureTests(SubtaskTestCase):
    def test_a_subtask_asks_the_main_chat_after_3_failures_and_carries_on_with_its_answer(self):
        cid = self.parent(mode="bypass"); missing = str(self.shared / "missing.txt")
        self.child_script = {"fix it": steps(call("read_file", path=missing), call("read_file", path=missing),
                                             call("read_file", path=missing), say("fixed with notes.txt"))}
        self.script = [call("start_subtask", task="fix it", title="Fixer"),
                       call("message_subtask", subtask="Fixer", message="Use notes.txt instead."),
                       call("wait_subtasks"), say("all done")]
        chat = self.run_to_end(cid)
        started = next(m for m in chat["messages"] if m.get("tool_name") == "start_subtask")["content"]
        self.assertIn("3 tool calls failed in a row", started); self.assertIn("missing.txt", started)
        waited = next(m for m in chat["messages"] if m.get("tool_name") == "wait_subtasks")["content"]
        self.assertIn("fixed with notes.txt", waited)
        kid = server.load_chat(next(c["id"] for c in server.list_chats() if c.get("parentId") == cid))
        self.assertTrue(any(m.get("failures") for m in kid["messages"]))
        self.assertTrue(any(m.get("fromParent") and "notes.txt" in m["content"] for m in kid["messages"]))

    def test_a_main_chat_is_told_after_3_failures_and_pauses_after_6(self):
        cid = self.chat(mode="bypass"); missing = str(self.shared / "missing.txt")
        self.script = [call("read_file", path=missing) for _ in range(8)] + [say("never")]
        chat = self.run_to_end(cid)
        self.assertEqual(1, sum(1 for m in chat["messages"] if m.get("failures")))
        self.assertTrue(chat["messages"][-1].get("failLimit")); self.assertIn("6 tool calls failed", chat["messages"][-1]["error"])
        self.assertEqual(6, sum(1 for m in chat["messages"] if m.get("role") == "tool"))

    def test_a_success_resets_the_count(self):
        cid = self.chat(mode="bypass"); missing = str(self.shared / "missing.txt")
        self.script = [call("read_file", path=missing), call("read_file", path=missing), call("list_directory", path=str(self.shared)),
                       call("read_file", path=missing), call("read_file", path=missing), say("done")]
        chat = self.run_to_end(cid)
        self.assertFalse(any(m.get("failures") for m in chat["messages"])); self.assertEqual("done", chat["messages"][-1]["content"])


class StepLimitTests(SubtaskTestCase):
    def test_limits_are_separate_and_subtasks_fall_back_to_the_main_limit(self):
        self.assertEqual((0, 50), (server.step_limit(False, {"maxSteps": 0, "maxSubtaskSteps": 50}), server.step_limit(True, {"maxSteps": 0, "maxSubtaskSteps": 50})))
        self.assertEqual(0, server.step_limit(True, {"maxSteps": 0}))
        self.assertEqual(100, server.step_limit(True, {}))

    def test_a_subtask_at_its_limit_reports_its_progress_to_the_main_chat(self):
        server.load_config.return_value = {"apiKey": "k", "maxSteps": 0, "maxSubtaskSteps": 2}
        cid = self.parent()
        self.child_script = {"long job": steps(call("list_directory", path=str(self.shared)), call("list_directory", path=str(self.shared)),
                                               say("REPORT: listed the folder twice; next: write the page"))}
        self.script = [call("start_subtask", task="long job", title="Long"), say("ok")]
        chat = self.run_to_end(cid)
        result = next(m for m in chat["messages"] if m.get("tool_name") == "start_subtask")["content"]
        self.assertIn("used all its steps", result); self.assertIn("REPORT: listed the folder twice", result)
        self.assertIn("at most 2 steps", self.requests[0]["messages"][0]["content"])  # the main chat knows the subtask limit
        child_first = next(r for r in self.requests if "You are a subtask helper" in r["messages"][0]["content"])
        self.assertIn("at most 2 steps", child_first["messages"][0]["content"])
        wrap = next(r for r in self.requests if "You have used the 2 steps" in json.dumps(r["messages"]))
        self.assertNotIn("tools", wrap)


class LiveLimitTests(RunTestCase):  # 1.22.1: a limit changed in Settings applies to a reply that is already running
    def test_a_new_limit_applies_at_the_next_step(self):
        cfg = {"apiKey": "k", "maxSteps": 0}; server.load_config.return_value = cfg
        first = call("list_directory", path=str(self.shared)); read = first.readline
        def readline():  # the user saves a limit of 2 while the first step is streaming
            cfg["maxSteps"] = 2; return read()
        first.readline = readline
        cid = self.chat()
        self.script = [first] + [call("list_directory", path=str(self.shared)) for _ in range(4)] + [say("never")]
        chat = self.run_to_end(cid)
        self.assertTrue(chat["messages"][-1].get("stepLimit")); self.assertIn("Paused after 2 steps", chat["messages"][-1]["error"])
        self.assertEqual(2, sum(1 for m in chat["messages"] if m.get("role") == "tool"))

    def test_raising_it_lets_a_running_reply_go_on(self):
        cfg = {"apiKey": "k", "maxSteps": 1}; server.load_config.return_value = cfg
        first = call("list_directory", path=str(self.shared)); read = first.readline
        def readline():
            cfg["maxSteps"] = 0; return read()
        first.readline = readline
        cid = self.chat(); self.script = [first, call("list_directory", path=str(self.shared)), say("done")]
        self.assertEqual("done", self.run_to_end(cid)["messages"][-1]["content"])


class StalledStream:
    """A response that sends one line, then goes silent until the socket times out."""
    def __init__(self): self.lines = [json.dumps({"message": {"content": "par"}}).encode() + b"\n"]
    def readline(self):
        if self.lines: return self.lines.pop(0)
        raise TimeoutError("timed out")
    def close(self): pass
    def __enter__(self): return self
    def __exit__(self, *a): self.close()


class StallTests(RunTestCase):  # 1.22.2: a silent model request is tried again after STALL_SECONDS, not after 10 minutes
    def setUp(self):
        super().setUp()
        p = mock.patch.object(runs, "RETRY_DELAYS", (0.01, 0.01)); p.start(); self.addCleanup(p.stop)

    def test_the_request_uses_the_stall_timeout(self):
        cid = self.chat(); self.script = [say("hi")]; self.run_to_end(cid)
        self.assertEqual(runs.STALL_SECONDS, server.upstream.call_args.kwargs.get("timeout"))
        self.assertLessEqual(runs.STALL_SECONDS, 180)

    def test_no_answer_at_all_is_retried(self):
        cid = self.chat(); self.script = [TimeoutError("timed out"), say("second try")]
        chat = self.run_to_end(cid)
        self.assertEqual("second try", chat["messages"][-1]["content"])
        self.assertTrue(any(e["kind"] == "retry" and e["code"] == "stall" for e in __import__("diagnostics").events(server.data_root())))

    def test_a_stream_that_goes_silent_is_restarted_clean(self):
        cid = self.chat(); self.script = [StalledStream(), say("complete answer")]
        chat = self.run_to_end(cid)
        self.assertEqual("complete answer", chat["messages"][-1]["content"])  # the half-streamed "par" was dropped
        self.assertTrue(any(e["kind"] == "retry" and e["code"] == "stall" for e in __import__("diagnostics").events(server.data_root())))


class WorkingFilesTests(SubtaskTestCase):
    def setUp(self):
        super().setUp()
        (self.shared / ".openay").mkdir(); (self.shared / ".openay" / "plan.md").write_text("1. Build the API (check: npm test)", encoding="utf-8")

    def test_the_main_chat_is_told_to_keep_them_and_sees_them(self):
        cid = self.chat(); self.script = [say("ok")]; self.run_to_end(cid)
        system = self.requests[0]["messages"][0]["content"]
        self.assertIn("Working files", system); self.assertIn("Build the API", system); self.assertIn("progress.md", system)

    def test_off_in_settings(self):
        server.load_config.return_value = {"apiKey": "k", "workingFiles": False}
        cid = self.chat(); self.script = [say("ok")]; self.run_to_end(cid)
        self.assertNotIn("Build the API", self.requests[0]["messages"][0]["content"])

    def test_a_subtask_reads_them_but_cannot_change_them(self):
        cid = self.parent(mode="bypass")
        self.child_script = {"job": steps(call("write_file", path=str(self.shared / ".openay" / "progress.md"), content="mine"), say("done"))}
        self.script = [call("start_subtask", task="job", title="Job"), say("ok")]
        self.run_to_end(cid)
        child = [r for r in self.requests if "You are a subtask helper" in r["messages"][0]["content"]]
        self.assertIn("Build the API", child[0]["messages"][0]["content"]); self.assertIn("read-only for you", child[0]["messages"][0]["content"])
        self.assertIn("kept by the main chat", json.dumps(child[1]["messages"]))
        self.assertFalse((self.shared / ".openay" / "progress.md").exists())

    def test_subtasks_get_commands_and_git_but_not_memory_saving(self):
        cid = self.parent(mode="bypass")
        self.script = [call("start_subtask", task="job", title="Job"), say("ok")]
        self.run_to_end(cid)
        tools = {t["function"]["name"] for t in next(r for r in self.requests if "You are a subtask helper" in r["messages"][0]["content"])["tools"]}
        self.assertTrue({"run_command", "start_process", "git_status", "git_commit"} <= tools)
        self.assertFalse({"save_memory", "start_subtask", "ask_user"} & tools)


class AskUserTests(RunTestCase):
    def test_the_answer_comes_back_as_the_tool_result(self):
        cid = self.chat()
        self.script = [call("ask_user", question="Which database?", options=["Postgres", "SQLite"]), say("ok")]
        server.ENGINE.start(cid, {"text": "go"})
        run = self.wait(cid, lambda r: r.approval is not None)
        self.assertEqual(("question", ["Postgres", "SQLite"]), (run.approval["kind"], run.approval["data"]["options"]))
        self.assertFalse(server.ENGINE.decide(cid, run.approval["id"], True, ""))  # an empty answer isn't one
        self.assertTrue(server.ENGINE.decide(cid, run.approval["id"], True, "SQLite"))
        self.wait(cid)
        tool = next(m for m in server.load_chat(cid)["messages"] if m.get("tool_name") == "ask_user")
        self.assertEqual("The user answered: SQLite", tool["content"]); self.assertNotIn("_question", tool)

    def test_a_message_typed_in_the_chat_answers_it(self):
        cid = self.chat()
        self.script = [call("ask_user", question="Which database?"), say("ok")]
        server.ENGINE.start(cid, {"text": "go"})
        self.wait(cid, lambda r: r.approval is not None)
        self.assertEqual("answered", server.ENGINE.steer(cid, "MySQL please"))
        self.wait(cid)
        self.assertIn("MySQL please", next(m for m in server.load_chat(cid)["messages"] if m.get("tool_name") == "ask_user")["content"])

    def test_skipping_lets_it_carry_on(self):
        cid = self.chat()
        self.script = [call("ask_user", question="Colour?"), say("ok")]
        server.ENGINE.start(cid, {"text": "go"})
        run = self.wait(cid, lambda r: r.approval is not None)
        server.ENGINE.decide(cid, run.approval["id"], False); self.wait(cid)
        self.assertIn("didn't answer", next(m for m in server.load_chat(cid)["messages"] if m.get("tool_name") == "ask_user")["content"])


FAKE_PRETTIER = """const fs = require("fs"); const f = process.argv[process.argv.length - 1];
fs.writeFileSync(f, fs.readFileSync(f, "utf8").replace(/ +/g, " ") + "// formatted\\n");
"""


@unittest.skipUnless(shutil.which("node"), "Node.js isn't installed")
class FormatterTests(RunTestCase):
    def setUp(self):
        super().setUp()
        self.proj = self.shared / "web"; (self.proj / "node_modules" / "prettier" / "bin").mkdir(parents=True)
        (self.proj / "node_modules" / "prettier" / "bin" / "prettier.cjs").write_text(FAKE_PRETTIER, encoding="utf-8")
        (self.proj / ".prettierrc").write_text("{}", encoding="utf-8")

    def write(self, cid, name, text):
        undo.set_context(cid, "r1")
        try: return server.run_tool(server.saved_tool_config(cid), "write_file", {"path": str(self.proj / name), "content": text})
        finally: undo.set_context(None, None)

    def test_the_projects_formatter_runs_after_a_write_and_undo_still_works(self):
        cid = self.chat()
        out = self.write(cid, "a.js", "let  x  =  1;\n")
        self.assertIn("Formatted with Prettier", out)
        self.assertEqual("let x = 1;\n// formatted\n", (self.proj / "a.js").read_text(encoding="utf-8"))
        self.assertTrue(all(s["ok"] for s in undo.plan(server.data_root(), cid, "r1")))  # recorded after formatting

    def test_off_in_settings_and_files_it_doesnt_handle(self):
        cid = self.chat()
        server.load_config.return_value = {"apiKey": "k", "formatAfterEdits": False}
        self.assertNotIn("Formatted", self.write(cid, "b.js", "let  y;\n"))
        server.load_config.return_value = {"apiKey": "k"}
        self.assertNotIn("Formatted", self.write(cid, "notes.txt", "a  b\n"))
        self.assertIsNone(formatters.find(str(self.shared / "other.js"), str(self.shared)))  # no Prettier config there


class ChangesTests(RunTestCase):
    def test_a_chat_and_its_last_reply(self):
        cid = self.chat(mode="bypass"); old = self.shared / "old.txt"; old.write_text("one\ntwo\n", encoding="utf-8")
        cfg = server.saved_tool_config(cid)
        undo.set_context(cid, "r1"); server.run_tool(cfg, "edit_file", {"path": str(old), "old_text": "two", "new_text": "TWO"})
        undo.set_context(cid, "r2"); server.run_tool(cfg, "write_file", {"path": str(self.shared / "new.txt"), "content": "hello\n"})
        undo.set_context(None, None)
        every = server.chat_changes(cid, "chat")
        self.assertEqual([("new.txt", "added", 1, 0), ("old.txt", "modified", 1, 1)],
                         [(os.path.basename(f["path"]), f["status"], f["added"], f["removed"]) for f in every["files"]])
        self.assertIn("+TWO", next(f for f in every["files"] if f["path"].endswith("old.txt"))["diff"])
        self.assertEqual(["new.txt"], [os.path.basename(f["path"]) for f in server.chat_changes(cid, "reply")["files"]])

    def test_subtask_changes_count_for_the_main_chats_reply(self):
        cid = self.chat(); kid = server.create_subtask_chat(cid, "Helper")
        undo.set_context(kid, "k1", "main-run")
        server.run_tool(server.saved_tool_config(kid), "write_file", {"path": str(self.shared / "k.txt"), "content": "from the helper\n"})
        undo.set_context(None, None)
        self.assertEqual(["k.txt"], [os.path.basename(f["path"]) for f in server.chat_changes(cid, "reply")["files"]])

    def test_a_file_changed_back_is_not_listed(self):
        cid = self.chat(); f = self.shared / "same.txt"; f.write_text("x\n", encoding="utf-8")
        undo.set_context(cid, "r1"); server.run_tool(server.saved_tool_config(cid), "write_file", {"path": str(f), "content": "y\n"})
        undo.set_context(None, None); f.write_text("x\n", encoding="utf-8")
        self.assertEqual([], server.chat_changes(cid)["files"])

    @unittest.skipUnless(shutil.which("git"), "Git isn't installed")
    def test_uncommitted_git_changes(self):
        repo = self.shared
        run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL)  # noqa: E731
        run("init", "-q"); run("config", "user.name", "T"); run("config", "user.email", "t@example.invalid"); run("config", "commit.gpgsign", "false")
        (repo / "a.txt").write_bytes(b"one\r\ntwo\r\n"); run("add", "-A"); run("commit", "-qm", "base")
        (repo / "a.txt").write_bytes(b"one\r\nTWO\r\n"); (repo / "b.txt").write_text("new\n", encoding="utf-8")
        out = server.git_changes(self.chat())
        self.assertEqual([("a.txt", "modified", 1, 1), ("b.txt", "added", 1, 0)],
                         [(os.path.basename(f["path"]), f["status"], f["added"], f["removed"]) for f in out["files"]])


class WindowTests(unittest.TestCase):
    def test_the_window_has_the_new_pieces(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / "index.html").read_text(encoding="utf-8"); js = (root / "app.js").read_text(encoding="utf-8") + (root / "features.js").read_text(encoding="utf-8")
        for needle in ('id="tabChanges"', 'id="changesPane"', 'id="maxSubSteps"', 'id="workingFiles"', 'id="formatAfterEdits"'):
            self.assertIn(needle, html)
        for needle in ("questionCard", "answerQuestion", "renderChanges", "failLimit", "maxSubtaskSteps"):
            self.assertIn(needle, js)
        self.assertIn('"formatters.py"', (root / "package.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
