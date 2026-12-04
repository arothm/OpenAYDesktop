"""1.22.4: the app's font is Rubik (Arabic, Latin and Latin Extended), bundled with the app, replacing Tajawal.

Run with:  python -m unittest discover -s tests -v
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
NAMES = ["rubik-%s-%d-normal.woff2" % (s, w) for w in (400, 500, 600, 700) for s in ("arabic", "latin-ext", "latin")]


class FontTests(unittest.TestCase):
    def test_everything_uses_rubik_except_code(self):
        css = (ROOT / "styles.css").read_text(encoding="utf-8")
        self.assertEqual(12, css.count('font-family: "Rubik"'))
        self.assertIn('--font: "Rubik",', css); self.assertIn('--font-display: "Rubik",', css)
        self.assertNotIn("Rubik", css.split("--mono:")[1].split(";")[0])  # code, paths and the terminal stay monospaced
        self.assertNotIn("fonts.googleapis", css)  # served by the app itself: works offline, and the CSP allows only 'self'
        self.assertNotIn("Tajawal", css)

    def test_the_files_are_bundled_served_and_licensed(self):
        for name in NAMES:
            self.assertIn(name, server.VENDOR_FILES); self.assertEqual("font/woff2", server.VENDOR_FILES[name]["type"])
            data = (ROOT / "vendor" / name).read_bytes(); self.assertTrue(data.startswith(b"wOF2")); self.assertLess(len(data), 60_000)
            self.assertIn(name, (ROOT / "vendor" / "README.md").read_text(encoding="utf-8"))
        data, kind = server.vendor_file("rubik-latin-600-normal.woff2"); self.assertEqual("font/woff2", kind); self.assertTrue(data.startswith(b"wOF2"))
        self.assertIn("SIL OPEN FONT LICENSE", (ROOT / "vendor" / "LICENSES" / "rubik-ofl.txt").read_text(encoding="utf-8").upper())
        self.assertIn("Rubik", (ROOT / "vendor" / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8"))
        self.assertFalse(any("tajawal" in n for n in server.VENDOR_FILES)); self.assertEqual([], list((ROOT / "vendor").glob("tajawal-*")))


if __name__ == "__main__":
    unittest.main()
