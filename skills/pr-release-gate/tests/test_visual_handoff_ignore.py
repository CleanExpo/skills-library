"""RA-8310: visual_handoff.py ignores console errors whose source URL is on IGNORE.

Chromium words a failed load as "Failed to load resource: ... 404" and keeps the URL
only in the message location, so a text-only test let an ignored URL fail the check.
The decision is a pure function so no browser is needed here.
"""
import sys
import types
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import playwright.sync_api  # noqa: F401
except ImportError:  # CI python has no Playwright; the function under test does not use it
    pkg = types.ModuleType("playwright")
    api = types.ModuleType("playwright.sync_api")
    api.sync_playwright = lambda: None
    sys.modules.update({"playwright": pkg, "playwright.sync_api": api})
import visual_handoff as vh  # noqa: E402

FAILED = "Failed to load resource: the server responded with a status of 404 (Not Found)"


class ConsoleIgnoreTests(unittest.TestCase):
    def test_a_failed_load_from_an_ignored_url_is_ignored(self):
        for url in ("https://x.test/favicon.ico", "https://x.test/_vercel/insights/script.js",
                    "https://x.test/_next/hmr?x=1"):
            with self.subTest(url=url):
                self.assertTrue(vh.console_error_ignored(FAILED, url))

    def test_a_failed_load_from_another_url_is_kept(self):
        self.assertFalse(vh.console_error_ignored(FAILED, "https://x.test/app.js"))

    def test_text_that_names_an_ignored_url_is_still_ignored(self):
        self.assertTrue(vh.console_error_ignored("GET /favicon.ico 404", ""))

    def test_a_missing_or_empty_location_does_not_crash_or_hide_the_error(self):
        for url in (None, ""):
            with self.subTest(url=url):
                self.assertFalse(vh.console_error_ignored(FAILED, url))

    def test_the_location_dict_playwright_returns_is_read(self):
        self.assertEqual(vh.message_url({"url": "https://x.test/a", "lineNumber": 0}), "https://x.test/a")
        for bad in (None, {}, {"url": None}, "oops"):
            with self.subTest(bad=bad):
                self.assertEqual(vh.message_url(bad), "")


if __name__ == "__main__":
    unittest.main()
