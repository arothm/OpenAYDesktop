"""1.22.3: from the social app test. A reply's instruction text stays the same for its whole run (Ollama's cache),
browser_eval reports a page reload instead of failing, skill files are listed with their titles, and the Tajawal font.

Run with:  python -m unittest discover -s tests -v
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402
import skills  # noqa: E402
from test_phase4 import SubtaskTestCase  # noqa: E402
from test_release_119 import FakeWindow, wait_for  # noqa: E402
from test_runs import RunTestCase, call, say  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class StableInstructionsTests(SubtaskTestCase):
    def test_files_the_model_changes_mid_reply_dont_change_its_later_requests(self):
        cid = self.chat(mode="bypass")
        plan = self.shared / ".openay" / "plan.md"
        self.script = [call("write_file", path=str(plan), content="1. Build the feed"),
                       call("write_file", path=str(self.shared / "AGENTS.md"), content="Run npm test before finishing."),
                       say("done")]
        self.run_to_end(cid)
        systems = [r["messages"][0]["content"] for r in self.requests]
        self.assertEqual(1, len(set(systems)), "the start of every request in one reply stays the same")
        self.assertNotIn("Build the feed", systems[0])
        self.script = [say("next")]; self.run_to_end(cid, text="and now?")
        latest = self.requests[-1]["messages"][0]["content"]  # the next reply reads them as they are now
        self.assertIn("Build the feed", latest); self.assertIn("Run npm test before finishing.", latest)

    def test_a_subtask_started_later_reads_the_files_as_they_are_then(self):
        cid = self.parent(mode="bypass")
        self.script = [call("write_file", path=str(self.shared / ".openay" / "plan.md"), content="1. Profiles page"),
                       call("start_subtask", task="build profiles", title="Profiles"), say("ok")]
        self.run_to_end(cid)
        child = next(r for r in self.requests if "You are a subtask helper" in r["messages"][0]["content"])
        self.assertIn("1. Profiles page", child["messages"][0]["content"])


class EvalReloadTests(RunTestCase):
    def setUp(self):
        super().setUp()
        server.BROWSER.last_poll = 0; server.BROWSER.url = ""
        self.host = FakeWindow({"eval": {"value": None, "reloaded": True}})
        wait_for(server.BROWSER.window_open, 3)

    def tearDown(self):
        self.host.stop.set(); self.host.thread.join(2); super().tearDown()

    def test_a_reload_during_the_script_is_reported_not_failed(self):
        cid = self.chat(); self.script = [call("browser_eval", script="location.reload(); return 1;"), say("done")]
        tool = next(m for m in self.run_to_end(cid)["messages"] if m.get("tool_name") == "browser_eval")
        self.assertFalse(tool.get("isError")); self.assertIn("reloaded", tool["content"]); self.assertIn("new browser_eval", tool["content"])

    def test_electron_waits_for_the_new_page(self):
        js = (ROOT / "electron" / "main.js").read_text(encoding="utf-8")
        self.assertIn("WebFrame was removed", js); self.assertIn("reloaded: true", js); self.assertIn("evalReload", js)


class SkillTitleTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.root = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def write(self, name, text):
        p = self.root / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text, encoding="utf-8"); return str(p)

    def test_titles(self):
        self.assertEqual("Web – HTML", skills.file_title(self.write("a.md", "\n# Web – HTML\n\nRules for markup.")))
        self.assertEqual("React", skills.file_title(self.write("b.md", "---\ntitle: Front matter title\n---\n## React\nUse hooks.")))
        self.assertEqual("Front matter title", skills.file_title(self.write("c.md", "---\ntitle: Front matter title\n---\nPlain text only.")))
        self.assertEqual("Plain first line", skills.file_title(self.write("d.txt", "\nPlain first line\nsecond")))
        self.assertEqual("", skills.file_title(self.write("e.py", "# a Python comment")))
        long = skills.file_title(self.write("f.md", "# " + "word " * 40))
        self.assertLessEqual(len(long), skills.TITLE_CHARS); self.assertTrue(long.endswith("…"))

    def test_the_listing_shows_them_and_the_skill_text_is_unchanged(self):
        s = {"id": "rules", "name": "Rules", "path": str(self.root), "body": "Read the references you need.", "description": "",
             "files": [{"path": "references/react.md", "size": 7682, "title": "React"}, {"path": "scripts/check.py", "size": 900, "title": ""}]}
        block = skills._folder_block(str(self.root), s, True, False, 100_000)
        self.assertIn("references/react.md (7.5 KB: React)", block.replace("7.50 KB", "7.5 KB"))
        self.assertIn("scripts/check.py (", block); self.assertIn("Read the references you need.", block)

    def test_package_files_reads_titles(self):
        p = self.write("references/git.md", "# Git\nCommit often.")
        files = skills.package_files(str(self.root))
        self.assertEqual([{"path": "references/git.md", "size": os.path.getsize(p), "title": "Git"}], files)


class FontTests(unittest.TestCase):
    NAMES = ["tajawal-%s-%d-normal.woff2" % (s, w) for w in (400, 500, 700, 800) for s in ("arabic", "latin")]

    def test_everything_uses_tajawal_except_code(self):
        css = (ROOT / "styles.css").read_text(encoding="utf-8")
        self.assertEqual(8, css.count('font-family: "Tajawal"'))
        self.assertIn('--font: "Tajawal",', css); self.assertIn('--font-display: "Tajawal",', css)
        self.assertNotIn("Tajawal", css.split("--mono:")[1].split(";")[0])  # code, paths and the terminal stay monospaced
        self.assertNotIn("fonts.googleapis", css)  # served by the app itself: works offline, and the CSP allows only 'self'

    def test_the_files_are_bundled_served_and_licensed(self):
        for name in self.NAMES:
            self.assertIn(name, server.VENDOR_FILES); self.assertEqual("font/woff2", server.VENDOR_FILES[name]["type"])
            data = (ROOT / "vendor" / name).read_bytes(); self.assertTrue(data.startswith(b"wOF2")); self.assertLess(len(data), 50_000)
            self.assertIn(name, (ROOT / "vendor" / "README.md").read_text(encoding="utf-8"))
        data, kind = server.vendor_file("tajawal-latin-400-normal.woff2"); self.assertEqual("font/woff2", kind); self.assertTrue(data.startswith(b"wOF2"))
        self.assertIn("SIL OPEN FONT LICENSE", (ROOT / "vendor" / "LICENSES" / "tajawal-ofl.txt").read_text(encoding="utf-8"))
        self.assertIn("Tajawal", (ROOT / "vendor" / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8"))
        self.assertIn('"vendor/**"', (ROOT / "package.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
