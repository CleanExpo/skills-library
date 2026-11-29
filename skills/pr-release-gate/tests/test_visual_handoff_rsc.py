"""UNI-3506: visual_handoff.py ignores ONLY a Next.js RSC prefetch the browser cancelled.

Observed on RestoreAssist 21/11/2026: every signed-in page failed with 26-31 "failed
requests", each a sidebar `?_rsc=` prefetch Chromium aborted (`net::ERR_ABORTED`). An
untouched control page failed the same way, so the check could not tell a real fault from
navigation noise.

The ignore is an allow-list of one shape: failure text exactly `net::ERR_ABORTED`, on a
same-origin request that carries the `_rsc` query key or the `rsc` / `next-router-prefetch`
header. Everything else still fails, and the ignored ones are counted in the report.

These tests drive the real `check()` through a fake page that fires the same events
Playwright fires, so no browser is needed.
"""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
try:
    import playwright.sync_api  # noqa: F401
except ImportError:  # CI python has no Playwright; check() does not use it directly
    pkg = types.ModuleType("playwright")
    api = types.ModuleType("playwright.sync_api")
    api.sync_playwright = lambda: None
    sys.modules.update({"playwright": pkg, "playwright.sync_api": api})
import visual_handoff as vh  # noqa: E402

BASE = "http://localhost:3853"
ABORTED = "net::ERR_ABORTED"


class Req:
    def __init__(self, url, failure=None, headers=None, resource_type="fetch"):
        self.url, self.failure, self.resource_type = url, failure, resource_type
        self.headers = headers or {}


class Resp:
    def __init__(self, url, status, resource_type="fetch"):
        self.url, self.status, self.request = url, status, Req(url, resource_type=resource_type)


class FakePage:
    """Fires the queued requestfailed / response events during goto, like Playwright. The
    main frame's `load` fires first: sidebar prefetches are cancelled after load, and since
    GP-702 an RSC abort before load is not exempt (see test_visual_handoff_gp702.py)."""

    def __init__(self, failed=(), responses=()):
        self.handlers, self.failed, self.responses = {}, list(failed), list(responses)

    def on(self, event, fn):
        self.handlers.setdefault(event, []).append(fn)

    def goto(self, url, **_):
        for fn in self.handlers.get("load", []):
            fn(self)
        for r in self.failed:
            for fn in self.handlers.get("requestfailed", []):
                fn(r)
        for r in self.responses:
            for fn in self.handlers.get("response", []):
                fn(r)
        return Resp(url, 200, "document")

    def wait_for_timeout(self, _ms):
        pass

    def evaluate(self, _js):
        return {"brokenImages": [], "videos": [], "iframes": []}

    def screenshot(self, path, **_):
        Path(path).write_bytes(b"")


def run(failed=(), responses=()):
    with tempfile.TemporaryDirectory() as out:
        issues = []
        r = vh.check(FakePage(failed, responses), BASE, "/dashboard/help", "desktop", out, issues, 0)
        return r, issues


class RscAbortIgnored(unittest.TestCase):
    def test_aborted_rsc_query_prefetches_pass_and_are_counted(self):
        reqs = [Req(f"{BASE}/dashboard/{p}?_rsc=abc{i}", ABORTED) for i, p in
                enumerate(("addons", "clients", "team"))]
        r, issues = run(reqs)
        self.assertTrue(r["pass"], r["problems"])
        self.assertEqual(issues, [])
        self.assertEqual(r["ignoredRscAborts"], 3)
        self.assertEqual(r["failedRequests"], [])

    def test_aborted_request_with_rsc_header_passes(self):
        for h in ({"rsc": "1"}, {"RSC": "1"}, {"next-router-prefetch": "1"}):
            with self.subTest(h=h):
                r, _ = run([Req(f"{BASE}/dashboard/clients", ABORTED, h)])
                self.assertTrue(r["pass"], r["problems"])
                self.assertEqual(r["ignoredRscAborts"], 1)

    def test_count_reaches_the_report_problems_line_only_as_a_note(self):
        r, _ = run([Req(f"{BASE}/a?_rsc=1", ABORTED)])
        self.assertEqual(r["problems"], [])
        self.assertEqual(vh.ignored_note(r), "ignored 1 cancelled Next.js RSC prefetch(es)")


class EverythingElseStillFails(unittest.TestCase):
    def assertFails(self, failed=(), responses=()):
        r, issues = run(failed, responses)
        self.assertFalse(r["pass"])
        self.assertTrue(issues)
        self.assertEqual(r.get("ignoredRscAborts", 0), 0)
        return r

    def test_non_rsc_abort_still_fails(self):
        self.assertFails([Req(f"{BASE}/api/settings", ABORTED)])
        self.assertFails([Req(f"{BASE}/_next/static/chunks/app.js", ABORTED, resource_type="script")])

    def test_rsc_request_with_another_error_still_fails(self):
        for err in ("net::ERR_CONNECTION_REFUSED", "net::ERR_FAILED", "net::ERR_ABORTED extra", ""):
            with self.subTest(err=err):
                self.assertFails([Req(f"{BASE}/dashboard/clients?_rsc=x", err or None)])

    def test_rsc_shaped_abort_from_another_origin_still_fails_when_it_is_an_image(self):
        self.assertFails([Req("https://cdn.test/a.png?_rsc=x", ABORTED, resource_type="image")])

    def test_a_query_value_that_merely_mentions_rsc_is_not_an_rsc_request(self):
        self.assertFails([Req(f"{BASE}/search?q=_rsc", ABORTED)])
        self.assertFails([Req(f"{BASE}/search?x_rsc=1", ABORTED)])

    def test_rsc_header_with_another_value_is_not_an_rsc_request(self):
        self.assertFails([Req(f"{BASE}/dashboard/clients", ABORTED, {"rsc": "0"})])

    def test_http_500_still_fails_even_on_an_rsc_request(self):
        self.assertFails(responses=[Resp(f"{BASE}/api/settings", 500)])
        self.assertFails(responses=[Resp(f"{BASE}/dashboard/clients?_rsc=x", 500)])

    def test_one_real_failure_among_ignored_aborts_still_fails(self):
        r, _ = run([Req(f"{BASE}/a?_rsc=1", ABORTED), Req(f"{BASE}/api/x", ABORTED)])
        self.assertFalse(r["pass"])
        self.assertEqual(r["ignoredRscAborts"], 1)
        self.assertEqual(len(r["failedRequests"]), 1)


if __name__ == "__main__":
    unittest.main()
