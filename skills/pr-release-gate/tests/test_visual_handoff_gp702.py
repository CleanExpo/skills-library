"""GP-702: visual_handoff.py exempts only a cancelled Next.js prefetch, after the main document.

Recorded on 21/11/2026 (GP-689, CARSI #1202):
- Production build, /gp689-preview desktop: FAIL on 32 failed requests, every one a sidebar
  `/admin...?_rsc=` fetch that Chromium cancelled with net::ERR_ABORTED (the RECORDED_* lists
  below are copied from ~/visual-handoff/GP-689-prod/report.json).
- Dev mode: 3 console errors per view from the dev-only Reticle overlay socket on
  ws://localhost:4400 (copied from ~/visual-handoff/GP-689/report.json).

The rule is an allow-list. A failed request is benign only when ALL hold: same origin;
net::ERR_ABORTED exactly; a Next.js prefetch (`_rsc` key, `rsc: 1` / `next-router-prefetch`
header, or `purpose` / `sec-purpose: prefetch`); sent as fetch/xhr/other; and the abort fired
after the main frame's document response arrived. Not after `load`: on a Next.js 16.4.2
production build with `load` held back 3 s by a slow image, every prefetch abort fired at about
0.06 s, after the document response (0.01 s) and before `load` (3.02 s). Overlay noise is ignored only when the caller names its
exact origin. These tests drive the real check() through a fake page that fires events in the
order Playwright fires them, so no browser is needed.
"""
import contextlib
import io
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

BASE = "http://localhost:3691"
ABORTED = "net::ERR_ABORTED"

_PATHS = ("business-coaching", "coaching-actions", "coaching-knowledge", "coaching-learning-paths",
          "coaching-monthly-review", "coaching-questions", "contacts", "iicrc-cec", "marketing",
          "practical-assessments", "yearly-membership")
RECORDED_PROD_ABORTS = (
    [f"{BASE}/admin/{p}?_rsc={h}" for p in _PATHS for h in ("Tbn-HB0TBPqk3pUm", "s4bE5EvFNyVlwNYO")]
    + [f"{BASE}/admin/courses/6011d465-1981-487b-84e3-a53b10a2bd07?_rsc=hU87Eq1xn82CDIJ0",
       f"{BASE}/admin/courses/6011d465-1981-487b-84e3-a53b10a2bd07?_rsc=s4bE5EvFNyVlwNYO",
       f"{BASE}/admin/courses?_rsc=s4bE5EvFNyVlwNYO", f"{BASE}/admin/courses?_rsc=spjrVHXND_ckftt-",
       f"{BASE}/admin/discounts?_rsc=rxys1z_7TCeB61d1", f"{BASE}/admin/discounts?_rsc=s4bE5EvFNyVlwNYO",
       f"{BASE}/admin/users?_rsc=TnU7Xs7NsdzLnoOX", f"{BASE}/admin/users?_rsc=s4bE5EvFNyVlwNYO",
       f"{BASE}/admin?_rsc=pV56QmXHhV0ah4lA", f"{BASE}/admin?_rsc=s4bE5EvFNyVlwNYO"])
RETICLE = ("WebSocket connection to 'ws://localhost:4400/reticle' failed: "
           "Error in connection establishment: net::ERR_CONNECTION_REFUSED")


MAIN_FRAME, CHILD_FRAME = object(), object()


class Req:
    def __init__(self, url, failure=ABORTED, headers=None, resource_type="fetch", frame=MAIN_FRAME,
                 navigation=False):
        self.url, self.failure, self.resource_type = url, failure, resource_type
        self.headers, self.frame, self._nav = headers or {}, frame, navigation

    def is_navigation_request(self):
        return self._nav


class Resp:
    def __init__(self, url, status, resource_type="fetch", frame=MAIN_FRAME, navigation=False):
        self.url, self.status = url, status
        self.request = Req(url, None, resource_type=resource_type, frame=frame, navigation=navigation)


def doc_response(url=f"{BASE}/gp689-preview", frame=MAIN_FRAME):
    return Resp(url, 200, "document", frame=frame, navigation=True)


class Msg:
    def __init__(self, text, type_="error", url=f"{BASE}/_next/static/chunks/main-app.js"):
        self.text, self.type, self.location = text, type_, {"url": url}


class FakePage:
    """Fires events in Playwright's order: `pre_doc` responses and `before` failures before the
    main document's response; the main document response; `pre_load` failures (hydrated and
    prefetching while a slow image holds `load` back); other `responses`; the main frame's
    `load`; console messages and `after` failures; then `at_close` failures while the capture
    finishes (screenshot is the last call check() makes on the page)."""

    main_frame = MAIN_FRAME

    def __init__(self, before=(), pre_load=(), after=(), at_close=(), console=(), responses=(),
                 pre_doc=()):
        self.handlers = {}
        self.before, self.pre_load = list(before), list(pre_load)
        self.after, self.at_close = list(after), list(at_close)
        self.console, self.responses, self.pre_doc = list(console), list(responses), list(pre_doc)

    def on(self, event, fn):
        self.handlers.setdefault(event, []).append(fn)

    def fire(self, event, *args):
        for fn in self.handlers.get(event, []):
            fn(*args)

    def goto(self, url, **_):
        for r in self.pre_doc:
            self.fire("response", r)
        for r in self.before:
            self.fire("requestfailed", r)
        self.fire("response", doc_response(url))
        for r in self.pre_load:
            self.fire("requestfailed", r)
        for r in self.responses:
            self.fire("response", r)
        self.fire("load", self)
        for m in self.console:
            self.fire("console", m)
        for r in self.after:
            self.fire("requestfailed", r)
        return Resp(url, 200)

    def wait_for_timeout(self, _ms):
        pass

    def evaluate(self, _js):
        return {"brokenImages": [], "videos": [], "iframes": []}

    def screenshot(self, path, **_):
        Path(path).write_bytes(b"")
        for r in self.at_close:
            self.fire("requestfailed", r)


def run(dev_origins=(), **events):
    with tempfile.TemporaryDirectory() as out:
        issues = []
        extra = (dev_origins,) if dev_origins else ()  # default call shape when nothing is opted in
        r = vh.check(FakePage(**events), BASE, "/gp689-preview", "desktop", out, issues, 0, *extra)
        return r, issues


class RecordedProdPrefetchAbortsPass(unittest.TestCase):
    def test_the_32_recorded_gp689_aborts_after_load_pass_and_are_counted(self):
        self.assertEqual(len(RECORDED_PROD_ABORTS), 32)
        r, issues = run(after=[Req(u) for u in RECORDED_PROD_ABORTS])
        self.assertTrue(r["pass"], r["problems"])
        self.assertEqual(issues, [])
        self.assertEqual(r["ignoredRscAborts"], 32)

    def test_aborts_after_the_document_but_before_a_delayed_load_pass(self):
        r, _ = run(pre_load=[Req(u) for u in RECORDED_PROD_ABORTS])
        self.assertTrue(r["pass"], r["problems"])
        self.assertEqual(r["ignoredRscAborts"], 32)

    def test_aborts_at_page_close_pass(self):
        r, _ = run(at_close=[Req(u) for u in RECORDED_PROD_ABORTS[:4]])
        self.assertTrue(r["pass"], r["problems"])

    def test_header_only_prefetch_signals_pass_after_load(self):
        for h in ({"rsc": "1"}, {"next-router-prefetch": "1"}, {"purpose": "prefetch"},
                  {"Sec-Purpose": "prefetch;prerender"}):
            with self.subTest(h=h):
                r, _ = run(after=[Req(f"{BASE}/admin/users", headers=h)])
                self.assertTrue(r["pass"], r["problems"])
                self.assertEqual(r["ignoredRscAborts"], 1)


class EveryOtherFailureStillFails(unittest.TestCase):
    def assertFails(self, **events):
        r, issues = run(**events)
        self.assertFalse(r["pass"])
        self.assertTrue(issues)
        self.assertEqual(r.get("ignoredRscAborts", 0), 0)
        return r

    def test_a_prefetch_aborted_before_the_main_document_response_still_fails(self):
        self.assertFails(before=[Req(RECORDED_PROD_ABORTS[0])])

    def test_a_child_frame_document_does_not_count_as_the_main_document(self):
        self.assertFails(pre_doc=[doc_response(f"{BASE}/embed", frame=CHILD_FRAME),
                                  Resp(f"{BASE}/x.js", 200, "script", navigation=True)],
                         before=[Req(RECORDED_PROD_ABORTS[0])])

    def test_an_aborted_document_still_fails_even_with_rsc_markers(self):
        self.assertFails(after=[Req(f"{BASE}/admin?_rsc=x", resource_type="document")])
        self.assertFails(after=[Req(f"{BASE}/admin", headers={"rsc": "1"}, resource_type="document")])
        self.assertFails(before=[Req(f"{BASE}/gp689-preview", resource_type="document")])

    def test_an_aborted_main_asset_still_fails_even_with_rsc_markers(self):
        for rt in ("script", "stylesheet", "font"):
            with self.subTest(rt=rt):
                self.assertFails(after=[Req(f"{BASE}/_next/static/chunks/app.js?_rsc=x", resource_type=rt)])

    def test_a_non_prefetch_fetch_abort_after_load_still_fails(self):
        self.assertFails(after=[Req(f"{BASE}/api/admin/users")])
        self.assertFails(after=[Req(f"{BASE}/api/x", headers={"purpose": "prefetching"})])

    def test_a_prefetch_failing_any_other_way_still_fails(self):
        self.assertFails(after=[Req(RECORDED_PROD_ABORTS[0], failure="net::ERR_CONNECTION_REFUSED")])

    def test_a_planted_500_and_a_broken_image_still_fail(self):
        r, issues = run(after=[Req(u) for u in RECORDED_PROD_ABORTS],
                        responses=[Resp(f"{BASE}/api/admin/users", 500, "fetch")])
        self.assertFalse(r["pass"])
        self.assertEqual(r["failedRequests"], [f"HTTP 500 {BASE}/api/admin/users"])
        self.assertFails(after=[Req(f"{BASE}/logo.png", failure="net::ERR_FAILED", resource_type="image")])

    def test_failed_request_fails_closed_when_the_caller_does_not_say_the_document_arrived(self):
        self.assertEqual(vh.failed_request(RECORDED_PROD_ABORTS[0], "fetch", ABORTED, {}, "localhost:3691"),
                         "fail")


class DevOverlayNoiseIsOptIn(unittest.TestCase):
    RECORDED = [Msg(RETICLE)] * 3

    def test_without_the_flag_the_recorded_reticle_errors_still_fail(self):
        r, _ = run(console=self.RECORDED)
        self.assertFalse(r["pass"])
        self.assertEqual(len(r["consoleErrors"]), 3)

    def test_with_the_exact_origin_named_they_pass_and_are_counted(self):
        r, _ = run(console=self.RECORDED, dev_origins=frozenset({vh.normalise_origin("ws://localhost:4400")}))
        self.assertTrue(r["pass"], r["problems"])
        self.assertEqual(r["ignoredDevOverlayErrors"], 3)
        self.assertIn("3 opted-in dev overlay", vh.ignored_note(r))

    def test_a_different_origin_or_another_error_still_fails_with_the_flag_set(self):
        allowed = frozenset({vh.normalise_origin("ws://localhost:4400")})
        for text in (RETICLE.replace("4400", "44000"), RETICLE.replace("4400", "4401"),
                     RETICLE.replace("ws://localhost", "wss://localhost"),
                     RETICLE.replace("localhost", "evil.test"),
                     "Uncaught TypeError: x is undefined",
                     "Something mentions WebSocket connection to 'ws://localhost:4400/reticle' failed"):
            with self.subTest(text=text):
                r, _ = run(console=[Msg(text)], dev_origins=allowed)
                self.assertFalse(r["pass"])

    def test_the_flag_needs_an_exact_origin(self):
        self.assertEqual(vh.normalise_origin("WS://LocalHost:4400/"), "ws://localhost:4400")
        for bad in ("localhost:4400", "ws://localhost", "ws://localhost:4400/reticle", "ftp://h:1",
                    "ws://localhost:notaport", ""):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    vh.normalise_origin(bad)

    def test_the_cli_rejects_a_bad_origin(self):
        argv = sys.argv
        sys.argv = ["visual_handoff.py", "--base", BASE, "--routes", "/", "--allow-dev-overlay-origin", "localhost"]
        try:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
                vh.main()
            self.assertEqual(e.exception.code, 2)
        finally:
            sys.argv = argv


if __name__ == "__main__":
    unittest.main()
