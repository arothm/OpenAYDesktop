"""1.18: messages between main chats, the task list, subtasks paused at the step limit, and the new settings.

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
from test_release_116 import Gate  # noqa: E402
from test_runs import RunTestCase, call, say  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def names(chat_id):
    return {s["function"]["name"] for s in server.tool_specs(server.saved_tool_config(chat_id))[0]}


class ChatMessageTests(RunTestCase):
    """The fake model answers a request that carries another chat's message from self.target_script."""

    def setUp(self):
        super().setUp()
        self.target_script = []
        original = server.upstream.side_effect

        def route(path, body, timeout=600):
            first = next((m for m in body.get("messages", []) if m.get("role") != "system"), {})
            if "[Message from the chat" in str(first.get("content")):  # a reply that another chat's message started
                self.requests.append(json.loads(json.dumps(body)))
                return self.target_script.pop(0) if self.target_script else say("(target)")
            return original(path, body, timeout)
        server.upstream.side_effect = route
        server.load_config.return_value = {"apiKey": "k", "chatMessages": True}

    def test_off_by_default_and_never_for_subtasks(self):
        server.load_config.return_value = {"apiKey": "k"}
        self.assertFalse({"list_chats", "message_chat"} & names(self.chat()))
        server.load_config.return_value = {"apiKey": "k", "chatMessages": True}
        a = self.chat(); self.assertTrue({"list_chats", "message_chat"} <= names(a))
        kid = server.create_subtask_chat(a, "Helper"); self.assertFalse({"list_chats", "message_chat"} & names(kid))

    def test_list_shows_other_chats_only(self):
        a, b = self.chat(), self.chat()
        server.update_permissions(b, {}); server.ENGINE  # noqa: B018
        self.script = [call("list_chats"), say("ok")]
        chat = self.run_to_end(a)
        out = next(m for m in chat["messages"] if m.get("tool_name") == "list_chats")["content"]
        self.assertIn(b, out); self.assertNotIn(a, out)

    def test_a_message_to_an_idle_chat_waits_for_its_next_reply(self):
        a, b = self.chat(), self.chat()
        self.script = [call("message_chat", chat=b, message="The API moved to /v2."), say("sent")]
        self.run_to_end(a)
        got = server.load_chat(b)["messages"][-1]
        self.assertTrue(got["auto"]); self.assertEqual(a, got["fromChat"]["id"]); self.assertIn("The API moved to /v2.", got["content"])
        self.assertFalse(server.ENGINE.busy(b))

    def test_start_reply_starts_it_and_that_reply_cant_start_another(self):
        a, b = self.chat(), self.chat()
        gate = Gate(call("message_chat", chat=a, message="Thanks, done.", start_reply=True))  # b answers after a has finished
        self.target_script = [gate, say("replied")]
        self.script = [call("message_chat", chat=b, message="Please update the docs.", start_reply=True), say("asked")]
        self.run_to_end(a)
        gate.open(); self.wait(b, lambda r: not r.alive)
        b_chat = server.load_chat(b)
        self.assertTrue(b_chat["messages"][0]["fromChat"]); self.assertEqual("replied", b_chat["messages"][-1]["content"])
        answer = next(m for m in b_chat["messages"] if m.get("tool_name") == "message_chat")["content"]
        self.assertIn("can't start another", answer)
        self.assertFalse(server.ENGINE.busy(a))  # no ping-pong: a got the message, without a new reply
        self.assertIn("Thanks, done.", server.load_chat(a)["messages"][-1]["content"])

    def test_a_replying_chat_reads_it_before_its_next_step(self):
        a, b = self.chat(), self.chat()
        gate = Gate(call("list_directory", path=str(self.shared)))
        self.script = [gate, say("b done")]
        server.ENGINE.start(b, {"text": "work"})
        self.wait(b, lambda r: len(self.requests) >= 1)
        run_b = server.ENGINE.runs[b]
        sender = runs.Run.__new__(runs.Run)  # call message_chat as chat a, without running a's own reply
        sender.__dict__.update(engine=server.ENGINE, srv=server, chat_id=a, chat=server.load_chat(a), sent=0, from_chat=False, think=None)
        sender.update = lambda *x, **k: None
        out = runs.Run.message_chat(sender, 0, {"chat": b, "message": "Stop after this step."})
        self.assertIn("reads your message before its next step", out)
        gate.open(); self.wait(b, lambda r: not r.alive)
        self.assertTrue(any(m.get("fromChat") and "Stop after this step." in m["content"] for m in server.load_chat(b)["messages"]))
        self.assertIs(run_b, server.ENGINE.runs[b])

    def test_web_content_travels_with_the_message(self):
        a, b = self.chat(), self.chat()
        server.mark_untrusted(a, "page: x", [])
        self.script = [call("message_chat", chat=b, message="hi"), say("sent")]
        self.run_to_end(a)
        self.assertTrue(server.load_chat(b).get("untrusted"))


class TaskListTests(RunTestCase):
    def test_the_task_list_is_saved_shown_and_kept_from_window_saves(self):
        cid = self.chat()
        tasks = [{"title": "Read the code", "status": "done"}, {"title": "Fix the bug", "status": "in_progress"}, "Write tests", {"title": " ", "status": "x"}]
        self.script = [call("update_tasks", tasks=tasks), say("ok")]
        ch = server.ENGINE.channel(cid)
        chat = self.run_to_end(cid)
        self.assertEqual([("Read the code", "done"), ("Fix the bug", "in_progress"), ("Write tests", "pending")],
                         [(t["title"], t["status"]) for t in chat["tasks"]["items"]])
        self.assertTrue(any(e.get("type") == "tasks" for _, e in ch.events))
        stale = server.load_chat(cid); stale.pop("_path"); stale.pop("tasks")
        server.save_browser_chat(cid, stale)
        self.assertEqual(3, len(server.load_chat(cid)["tasks"]["items"]))  # server-owned
        self.assertIn("update_tasks", server.READ_ONLY_TOOLS)

    def test_too_many_tasks_are_refused(self):
        cid = self.chat()
        self.script = [call("update_tasks", tasks=["t%d" % i for i in range(runs.MAX_TASKS + 1)]), say("ok")]
        chat = self.run_to_end(cid)
        self.assertTrue(next(m for m in chat["messages"] if m.get("tool_name") == "update_tasks")["isError"])


class StepLimitSubtaskTests(test_phase4.SubtaskTestCase):
    def test_the_parent_is_told_how_to_continue_a_paused_subtask(self):
        server.load_config.return_value = {"apiKey": "k", "maxSteps": 2}
        cid = self.parent()
        self.child_script = {"long job": lambda: call("list_directory", path=str(self.shared))}
        self.script = [call("start_subtask", task="long job", title="Long"), say("ok")]
        chat = self.run_to_end(cid)
        result = next(m for m in chat["messages"] if m.get("tool_name") == "start_subtask")
        self.assertIn("paused at the step limit", result["content"]); self.assertIn("message_subtask", result["content"])
        self.assertFalse(result.get("isError"))


class WindowTests(unittest.TestCase):
    def test_hints_moved_to_the_shortcuts_page(self):
        html = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertNotIn('class="kbd"', html); self.assertNotIn("w-hint", html)
        self.assertIn('id="secKeys"', html); self.assertIn('id="tasksPane"', html); self.assertIn('id="chatMessages"', html)
        self.assertIn('id="notifyOn"', html)
        self.assertIn("ipcMain.handle(\"notify\"", (ROOT / "electron" / "main.js").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
