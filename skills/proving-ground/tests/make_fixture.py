#!/usr/bin/env python3
"""Regenerate the sample walkthrough fixture by really driving the sample app in a browser.

    python3 tests/make_fixture.py

Needs Playwright for Python with Chromium (`pip install playwright && playwright install
chromium`). The lab itself never needs it: this script exists so the fixture under
assets/sample-world/walkthrough/ can be rebuilt and is honest evidence about the sample app,
including its one planted defect (a double submit creates two accounts) and its one known gap
(saving incomplete readings says "Saved").

Each step writes one line in the same shape RestoreAssist's e2e/walkthrough/recorder.ts
writes, so the fixture also checks that the lab reads that shape. The library keeps
results.jsonl and not the screenshots (see the .gitignore beside it); run this to get them
back when you want the sample console to show real screens.
"""
import datetime
import functools
import http.server
import json
import os
import shutil
import threading
import time

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "assets", "sample-world", "app")
OUT = os.path.join(ROOT, "assets", "sample-world", "walkthrough")
RUN_ID = "run-sample-0001"


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def serve():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=APP))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


class Recorder:
    def __init__(self):
        shutil.rmtree(os.path.join(OUT, "shots"), ignore_errors=True)
        os.makedirs(os.path.join(OUT, "shots"))
        self.lines = []

    def step(self, page, step_id, title, body, cell=None, persona=""):
        seen, errors = [], []
        on_resp = lambda r: seen.append(r.status)
        on_err = lambda m: errors.append(m.text) if m.type == "error" else None
        page.on("response", on_resp)
        page.on("console", on_err)
        started = time.time()
        try:
            result = body()
        except Exception as e:                       # a step never throws; a failure is recorded
            result = {"outcome": "FAIL", "note": f"threw: {str(e)[:300]}"}
        page.wait_for_timeout(120)
        page.remove_listener("response", on_resp)
        page.remove_listener("console", on_err)
        rel = f"shots/{step_id}.jpg"
        page.screenshot(path=os.path.join(OUT, rel), type="jpeg", quality=72)
        line = {"step": step_id, "runId": RUN_ID, "title": title, "persona": persona}
        line.update(result)
        line.update({"screenshot": rel, "pageUrl": page.url.split("/", 3)[-1], "consoleErrors": errors,
                     "badResponses": [], "requests": [], "unattributed": [], "observed": len(seen),
                     "ms": int((time.time() - started) * 1000),
                     "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")})
        if cell:
            line["cell"] = cell
        self.lines.append(line)

    def save(self):
        with open(os.path.join(OUT, "results.jsonl"), "w", encoding="utf-8") as f:
            for line in self.lines:
                f.write(json.dumps(line) + "\n")


def fill_signup(page, number):
    page.fill("#biz", "Example Drying Co")
    page.fill("#num", number)
    page.fill("#email", "owner@sample-job-desk.invalid")


def main():
    srv, base = serve()
    rec = Recorder()
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        owner = browser.new_context(viewport={"width": 1180, "height": 760}).new_page()

        def s1():
            owner.goto(base + "/index.html")
            ok = owner.locator("#start").is_visible() and "$49" in owner.inner_text("main")
            return {"outcome": "PASS" if ok else "FAIL", "note": "pricing and the Start free trial button are shown"}
        rec.step(owner, "S1", "Pricing page", s1, persona="owner")

        def s2_bad():
            owner.goto(base + "/signup.html")
            fill_signup(owner, "5182475355")                       # ten digits
            owner.click("#submit")
            said = owner.inner_text("#msg")
            kept = owner.input_value("#biz") == "Example Drying Co" and owner.input_value("#num") == "5182475355"
            ok = "11 digits" in said and kept
            return {"outcome": "PASS" if ok else "FAIL",
                    "note": f"message: {said!r}; typed values kept: {kept}"}
        rec.step(owner, "S2-bad", "Sign up with a digit missing", s2_bad, cell="S2/bad_number", persona="owner")

        def s2_double():
            owner.goto(base + "/signup.html")
            owner.evaluate("sessionStorage.clear(); window.__stay = true")
            fill_signup(owner, "51824753556")
            owner.click("#submit")
            owner.click("#submit")
            owner.wait_for_timeout(900)
            n = owner.evaluate("JSON.parse(sessionStorage.getItem('accounts') || '[]').length")
            return {"outcome": "PASS" if n == 1 else "FAIL",
                    "note": f"two presses of Create account made {n} account(s); exactly 1 is correct"}
        rec.step(owner, "S2-double", "Press Create account twice", s2_double, cell="S2/double_submit", persona="owner")

        def s2():
            owner.goto(base + "/signup.html")
            owner.evaluate("sessionStorage.clear()")
            fill_signup(owner, "51824753556")
            owner.click("#submit")
            owner.wait_for_url("**/job.html")
            n = owner.evaluate("JSON.parse(sessionStorage.getItem('accounts') || '[]').length")
            return {"outcome": "PASS" if n == 1 else "FAIL", "note": f"account created ({n}); landed on the first-job screen"}
        rec.step(owner, "S2", "Sign up as a new business", s2, persona="owner")

        def s3():
            owner.fill("#cust", "A. Customer")
            owner.fill("#addr", "14 Example Street")
            owner.click("#create")
            owner.wait_for_url("**/subscribe.html")
            return {"outcome": "PASS", "note": "job created; moved on to Subscribe"}
        rec.step(owner, "S3", "Create the first job", s3, persona="owner")

        def s4():
            off = owner.locator("#pay").is_disabled()
            return {"outcome": "UNMEASURED",
                    "note": "payments are not configured in this environment" + ("; the button is disabled" if off else "")}
        rec.step(owner, "S4", "Subscribe", s4, cell="S4/pay", persona="owner")

        tech = browser.new_context(viewport={"width": 390, "height": 760}, is_mobile=True).new_page()

        def t2():
            tech.goto(base + "/field.html")
            for i, v in enumerate(("14.2", "15.0", "13.8"), 1):
                tech.fill(f"#r{i}", v)
            tech.click("#save")
            tech.wait_for_function("document.getElementById('msg').textContent !== ''")
            said = tech.inner_text("#msg")
            return {"outcome": "PASS" if said == "Saved." else "FAIL", "note": f"three readings saved; message: {said!r}"}
        rec.step(tech, "T2", "Capture readings", t2, persona="tech")

        def t2_incomplete():
            tech.goto(base + "/field.html")
            tech.fill("#r1", "14.2")
            tech.click("#save")
            tech.wait_for_function("document.getElementById('msg').textContent !== ''")
            said = tech.inner_text("#msg")
            names_missing = "missing" in said.lower() or "reading 2" in said.lower()
            return {"outcome": "PASS" if names_missing else "EXPECTED-BY-CODE", "gap": "G1",
                    "note": f"saved 1 of 3 readings; the app said {said!r} and did not name what is missing"}
        rec.step(tech, "T2-incomplete", "Save with readings missing", t2_incomplete, cell="T2/incomplete", persona="tech")

        def t3():
            tech.goto(base + "/field.html")
            tech.click("#photo")
            tech.click("#photo")
            n = tech.locator(".thumb").count()
            return {"outcome": "PASS" if n == 2 else "FAIL", "note": f"{n} photos added and shown"}
        rec.step(tech, "T3", "Add photos", t3, persona="tech")

        def t3_upload():
            with tech.expect_response("**/created.json?photo=*") as info:
                tech.click("#photo")
            status = info.value.status
            return {"outcome": "PASS" if status == 200 else "FAIL", "status": status,
                    "note": f"upload answered {status} on a steady connection"}
        rec.step(tech, "T3-upload", "Upload on a steady connection", t3_upload, persona="tech")

        def t4():
            tech.click("#send")
            tech.wait_for_function("document.getElementById('msg').textContent.includes('submitted')")
            return {"outcome": "PASS", "note": "job submitted; confirmation shown"}
        rec.step(tech, "T4", "Submit the job", t4, persona="tech")
        browser.close()
    rec.save()
    srv.shutdown()
    for line in rec.lines:
        print(f"{line['step']:14} {line['outcome']:17} {line['note'][:90]}")


if __name__ == "__main__":
    main()
