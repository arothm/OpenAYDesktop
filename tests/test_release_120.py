"""1.20: MCP connectors (mcp.py, the connector settings in server.py, and connector tools in replies).

Run with:  python -m unittest discover -s tests -v
"""

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mcp  # noqa: E402
import server  # noqa: E402
from test_runs import RunTestCase, call, say  # noqa: E402

FAKE = str(Path(__file__).resolve().parent / "fake_mcp_server.py")


def fake_connector(**extra):
    return dict({"id": "kfake", "name": "Fake", "type": "stdio", "command": sys.executable, "args": [FAKE], "env": {}, "headers": {},
                 "enabled": True, "trust": "ask", "trusted": False}, **extra)


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self._old = server.CONFIG_PATH, server.DATA_DIR
        server.CONFIG_PATH = os.path.join(self.temp.name, "config.json"); server.DATA_DIR = self.temp.name

    def tearDown(self):
        mcp.stop_all(); server.CONFIG_PATH, server.DATA_DIR = self._old; self.temp.cleanup()

    def test_secrets_are_masked_and_kept_when_unchanged(self):
        c = server.save_connector({"name": "GitHub", "command": "npx", "args": ["-y", "server-github"], "env": {"GITHUB_TOKEN": "ghp_supersecret1234"}})
        shown = server.public_connectors()[0]
        self.assertEqual("••••1234", shown["env"]["GITHUB_TOKEN"]); self.assertNotIn("supersecret", json.dumps(server.public_config(server.load_config())))
        server.save_connector(dict(shown, name="GitHub 2"))  # saved from the window with the masked value
        self.assertEqual("ghp_supersecret1234", server.connector(c["id"])["env"]["GITHUB_TOKEN"])

    def test_validation(self):
        for bad in ({"name": ""}, {"name": "x", "command": ""}, {"name": "x", "type": "http", "url": "ftp://a"}, {"name": "x", "command": "npx", "env": {"bad key": "v"}}):
            with self.assertRaises(ValueError): server.save_connector(bad)

    def test_import_the_usual_json(self):
        added = server.import_connectors(json.dumps({"mcpServers": {"files": {"command": "npx", "args": ["-y", "server-filesystem", "C:\\work"]},
                                                                    "remote": {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer t"}}}}))
        self.assertEqual(["files", "remote"], added)
        kinds = {c["name"]: c["type"] for c in server.connectors()}
        self.assertEqual({"files": "stdio", "remote": "http"}, kinds)
        with self.assertRaises(ValueError): server.import_connectors("not json")

    def test_a_test_lists_the_tools(self):
        c = server.save_connector({"name": "Fake", "command": sys.executable, "args": [FAKE]})
        r = server.test_connector(c["id"])
        self.assertTrue(r["ok"]); self.assertEqual(["echo", "add_note", "picture"], [t["name"] for t in r["tools"]]); self.assertTrue(r["tools"][0]["readOnly"])
        bad = server.save_connector({"name": "Broken", "command": sys.executable, "args": ["no_such_file.py"]})
        r = server.test_connector(bad["id"]); self.assertFalse(r["ok"]); self.assertIn("ended", r["error"])


class ConnectorToolTests(RunTestCase):
    def setUp(self):
        super().setUp()
        self.use(fake_connector())

    def tearDown(self):
        mcp.stop_all(); super().tearDown()

    def use(self, c, **cfg):
        server.load_config.return_value = dict({"apiKey": "k", "connectors": [c]}, **cfg)

    def chat_with(self, **caps):
        cid = self.chat(**caps); server.update_permissions(cid, {"connectors": ["kfake"]}); return cid

    def names(self, cid, plan=False):
        return {s["function"]["name"] for s in server.tool_specs(server.saved_tool_config(cid), plan=plan)[0]}

    def test_tools_appear_only_in_chats_that_have_the_connector(self):
        self.assertFalse({n for n in self.names(self.chat()) if n.startswith("mcp_")})
        cid = self.chat_with()
        self.assertTrue({"mcp_fake_echo", "mcp_fake_add_note", "mcp_fake_picture"} <= self.names(cid))
        self.assertEqual({"mcp_fake_echo", "mcp_fake_picture"}, {n for n in self.names(cid, plan=True) if n.startswith("mcp_")})  # plan: read-only only

    def test_read_only_tools_run_and_others_ask(self):
        cid = self.chat_with(mode="manual")
        self.script = [call("mcp_fake_echo", text="hi"), say("ok")]
        chat = self.run_to_end(cid)  # read-only: no approval
        self.assertEqual("echo: hi", next(m for m in chat["messages"] if m.get("tool_name") == "mcp_fake_echo")["content"])
        self.script = [call("mcp_fake_add_note", note="x"), say("ok")]
        server.ENGINE.start(cid, {"text": "go"}); run = self.wait(cid, lambda r: r.approval)
        self.assertIn("Fake", run.approval["data"]["title"]); self.assertIn("add_note", run.approval["data"]["detail"])
        server.ENGINE.decide(cid, run.approval["id"], True); self.wait(cid)
        self.assertIn("saved 1 notes", server.load_chat(cid)["messages"][-2]["content"])

    def test_never_ask_and_bypass(self):
        self.use(fake_connector(trust="allow"))
        cid = self.chat_with(mode="auto")
        self.script = [call("mcp_fake_add_note", note="x"), say("ok")]
        self.run_to_end(cid)  # fails if it asks
        self.use(fake_connector())
        cid = self.chat_with(mode="bypass")
        self.script = [call("mcp_fake_add_note", note="y"), say("ok")]
        self.run_to_end(cid)

    def test_results_count_as_web_content_unless_trusted(self):
        cid = self.chat_with()
        self.script = [call("mcp_fake_echo", text="a"), say("ok")]; self.run_to_end(cid)
        self.assertTrue(server.load_chat(cid).get("untrusted"))
        self.use(fake_connector(trusted=True))
        cid = self.chat_with()
        self.script = [call("mcp_fake_echo", text="a"), say("ok")]; self.run_to_end(cid)
        self.assertFalse(server.load_chat(cid).get("untrusted"))

    def test_images_reach_models_that_see(self):
        cid = self.chat_with()
        self.script = [call("mcp_fake_picture"), say("ok")]
        chat = self.run_to_end(cid)
        self.assertTrue(any(m.get("images") == ["aGk="] for m in chat["messages"]))

    def test_subtasks_inherit_and_defaults_apply(self):
        cid = self.chat_with()
        kid = server.create_subtask_chat(cid, "Helper")
        self.assertEqual(["kfake"], server.load_chat(kid)["connectors"])
        server.load_config.return_value = {"apiKey": "k", "connectors": [fake_connector()], "sessionDefaults": {"connectors": ["kfake", "gone"]}}
        self.assertEqual(["kfake"], server.load_chat(self.chat())["connectors"])

    def test_an_unavailable_connector_is_explained_to_the_model(self):
        self.use(fake_connector(args=["no_such_file.py"]))
        cid = self.chat_with()
        specs, where = server.tool_specs(server.saved_tool_config(cid))
        self.assertFalse({s["function"]["name"] for s in specs if s["function"]["name"].startswith("mcp_")})
        self.assertIn("Fake connector is unavailable", where)


class HttpTransportTests(unittest.TestCase):
    """A Streamable HTTP server: JSON for initialize, an event stream for tools/call, a session id."""

    def setUp(self):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_POST(self):
                msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((msg.get("method"), self.headers.get("Mcp-Session-Id"), self.headers.get("Authorization")))
                if "id" not in msg:
                    self.send_response(202); self.end_headers(); return
                if msg["method"] == "initialize":
                    body = {"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-06-18", "serverInfo": {"name": "web"}}}
                    data = json.dumps(body).encode(); self.send_response(200); self.send_header("Content-Type", "application/json")
                    self.send_header("Mcp-Session-Id", "sess-1"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data); return
                result = {"tools": [{"name": "time", "inputSchema": {"type": "object"}}]} if msg["method"] == "tools/list" else {"content": [{"type": "text", "text": "12:00"}]}
                events = "event: message\ndata: %s\n\nevent: message\ndata: %s\n\n" % (
                    json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}), json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}))
                data = events.encode(); self.send_response(200); self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

            def do_DELETE(self):
                self.send_response(200); self.end_headers()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H); self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        mcp.stop_all(); self.httpd.shutdown()

    def test_tools_over_http(self):
        cfg = {"id": "kweb", "name": "Web", "type": "http", "url": "http://127.0.0.1:%d/mcp" % self.httpd.server_address[1], "headers": {"Authorization": "Bearer t"}}
        s = mcp.server_for(cfg)
        self.assertEqual(["time"], [t["name"] for t in s.list_tools()])
        self.assertEqual("12:00", mcp.result_parts(s.call("time", {}))[0])
        self.assertEqual(("initialize", None, "Bearer t"), self.seen[0])
        self.assertTrue(all(sid == "sess-1" for m, sid, _ in self.seen[1:]))  # the session id is sent back


if __name__ == "__main__":
    unittest.main()
