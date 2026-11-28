"""1.20.1: messages sent while a reply runs can carry pictures and documents.

Run with:  python -m unittest discover -s tests -v
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import runs  # noqa: E402
import server  # noqa: E402
from test_release_116 import Gate  # noqa: E402
from test_runs import RunTestCase, call, say  # noqa: E402


class SteerAttachmentTests(RunTestCase):
    def test_a_picture_and_a_document_sent_during_a_step_reach_the_model(self):
        cid = self.chat()
        gate = Gate(call("list_directory", path=str(self.shared)))
        self.script = [gate, say("Got the logo.")]
        server.ENGINE.start(cid, {"text": "design the header"})
        self.wait(cid, lambda r: len(self.requests) >= 1)
        doc = {"name": "brand.txt", "text": "Founded 1776", "note": ""}
        self.assertTrue(server.ENGINE.steer(cid, "This is the logo.", ["aGVsbG8="], [doc]))
        gate.open(); self.wait(cid)
        sent = next(m for m in server.load_chat(cid)["messages"] if m.get("sentWhileRunning"))
        self.assertEqual(["aGVsbG8="], sent["images"]); self.assertEqual("brand.txt", sent["attachments"][0]["name"])
        later = json.dumps(self.requests[1]["messages"])
        self.assertIn("aGVsbG8=", later); self.assertIn("Founded 1776", later)

    def test_a_picture_alone_is_a_message(self):
        cid = self.chat()
        gate = Gate(say("first"))
        self.script = [gate, say("second")]
        server.ENGINE.start(cid, {"text": "hi"})
        self.wait(cid, lambda r: len(self.requests) >= 1)
        self.assertTrue(server.ENGINE.steer(cid, "", ["aGk="]))
        gate.open(); self.wait(cid)
        self.assertEqual(2, len(self.requests))

    def test_the_same_limits_as_any_message(self):
        cid = self.chat()
        gate = Gate(say("x")); self.script = [gate, say("y")]
        server.ENGINE.start(cid, {"text": "hi"}); self.wait(cid, lambda r: len(self.requests) >= 1)
        try:
            with self.assertRaises(runs.RunError): server.ENGINE.steer(cid, "too many", ["aGk="] * (runs.MAX_IMAGES + 1))
            with self.assertRaises(runs.RunError): server.ENGINE.steer(cid, "", [], [])
        finally:
            gate.open(); self.wait(cid)


if __name__ == "__main__":
    unittest.main()
