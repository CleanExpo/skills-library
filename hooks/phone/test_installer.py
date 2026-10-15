#!/usr/bin/env python3
"""Proves the phone-gate installer never leaves a machine half-gated.

Found by independent review bound to 1b083a1c, 31/08/2026 — two P0s:

  P0-INSTALLER-PRESERVES-KNOWN-FAIL-OPEN-RUNTIME (install-phone-gate.py:67)
      Copy-if-absent. Pre-populating only pretooluse_gate.py with the old
      return-1-on-Deny version gave "installed 4 file(s) ... (kept 1 existing)":
      the one file this branch exists to fix was the one file preserved, and its
      four companions were updated around it. Mixed versions, silently.
      shutil.copy2 also follows symlinks, so a symlinked target writes through.

  P0-FRESH-INSTALL-IS-DELIBERATELY-INERT (install-phone-gate.py:76)
      Files installed, PreToolUse never registered. The reviewer overruled the
      documented trade: "documentation does not turn an absent PreToolUse
      registration into a consent boundary."

THE RESOLUTION, decided by the founder 31/08/2026: preflight, then
all-or-nothing. The installer probes the backend on THIS machine and either
installs everything and registers the hook (ACTIVE), or touches nothing at all
and says why (absent). The INERT state — files present, boundary absent — stops
being reachable, which is the state the reviewer objected to.

So the assertions here are about a STATE MACHINE, not about a copy loop:

    reachable   -> 5 matching files AND exactly one registration   => ACTIVE
    unreachable -> nothing written, settings.json byte-identical   => refused
    never       -> files present without a registration            => INERT

ISOLATION. HOME is a temp dir and PICEO_BACKEND_URL a loopback stub, so nothing
here touches the real ~/.claude/settings.json, ~/.claude/hooks/phone/ or the
live Railway backend.

Run: python3 hooks/phone/test_installer.py
"""
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = pathlib.Path(__file__).resolve().parent
INSTALLER = HERE / "install" / "install-phone-gate.py"
RUNTIME = ("_common.py", "pretooluse_gate.py", "posttooluse_progress.py",
           "session_lifecycle.py", "tier_classifier.py")

sys.path.insert(0, str(HERE))
from check_phone_gate_active import classify  # noqa: E402

STALE = "# stale runtime left by an older install\n"


class Stub(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        self._send(200, {"token": "stub-token"}) if self.path == "/api/login" \
            else self._send(404, {})

    def do_GET(self):
        self._send(404, {})

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), Stub)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


def digest(p):
    return hashlib.sha256(pathlib.Path(p).read_bytes()).hexdigest()


def install(home, *, reachable=True):
    env = dict(os.environ)
    env.update({
        "HOME": home,
        # Windows Path.home() reads USERPROFILE, not HOME. Without this the installer
        # wrote the REAL settings.json (15/10/2026: an unquoted phone-gate entry that
        # blocked every tool call in the session).
        "USERPROFILE": home,
        "PICEO_ALLOW_LOCAL_BACKEND": "1",
        "TAO_PASSWORD": "stub",
        # An unreachable backend is a CLOSED port, not a missing variable: the
        # point is a machine where the companion is simply not running.
        "PICEO_BACKEND_URL": f"http://127.0.0.1:{PORT if reachable else 1}",
    })
    r = subprocess.run([sys.executable, str(INSTALLER)], text=True,
                       capture_output=True, timeout=120, env=env)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def dest(home):
    return pathlib.Path(home) / ".claude" / "hooks" / "phone"


def registrations(home):
    return [c for c in _regs(home) if "pretooluse_gate.py" in c]


def _regs(home):
    from check_phone_gate_active import registered_commands
    return registered_commands(pathlib.Path(home))


failures = []


def check(ok, label, detail=""):
    print(f"{'OK ' if ok else 'BAD'} | {label}")
    if not ok:
        failures.append(f"{label}: {detail}")


# ---------------------------------------------------------------- 1. POSITIVE
# CONTROL. If a reachable backend does not produce ACTIVE, every refusal
# assertion below passes for free — a refusing installer refuses everything.
with tempfile.TemporaryDirectory() as home:
    rc, out = install(home, reachable=True)
    check(rc == 0, "[positive control] reachable backend -> exit 0", f"exit {rc}: {out[-300:]}")
    same = [n for n in RUNTIME
            if (dest(home) / n).is_file() and digest(dest(home) / n) == digest(HERE / n)]
    check(len(same) == 5, "reachable -> all 5 runtime files match source",
          f"only {len(same)}/5 match: {sorted(set(RUNTIME) - set(same))}")
    check(len(registrations(home)) == 1, "reachable -> exactly one PreToolUse registration",
          f"got {len(registrations(home))}")
    verdict, detail = classify(pathlib.Path(home))
    check(verdict == "ACTIVE", "reachable -> check_phone_gate_active reports ACTIVE",
          f"got {verdict}: {detail}")

    # Idempotent: a second bootstrap must not stack a duplicate registration.
    install(home, reachable=True)
    check(len(registrations(home)) == 1, "second run -> still exactly one registration",
          f"got {len(registrations(home))}")

# ------------------------------------------------------- 2. STALE RUNTIME FILE
# The exact P0: the file this branch fixes is the one copy-if-absent preserves.
with tempfile.TemporaryDirectory() as home:
    dest(home).mkdir(parents=True)
    (dest(home) / "pretooluse_gate.py").write_text(STALE)
    rc, out = install(home, reachable=True)
    got = digest(dest(home) / "pretooluse_gate.py") if (dest(home) / "pretooluse_gate.py").is_file() else None
    check(got == digest(HERE / "pretooluse_gate.py"),
          "stale pretooluse_gate.py -> replaced with the reviewed version",
          "the known-fail-open runtime survived the install")

# ------------------------------------------------------------------ 3. SYMLINK
# copy2 follows a symlink and writes through it, so a symlinked target is a
# write primitive pointed anywhere the attacker likes.
with tempfile.TemporaryDirectory() as home:
    dest(home).mkdir(parents=True)
    outside = pathlib.Path(home) / "outside.py"
    outside.write_text("# must not be written through\n")
    (dest(home) / "_common.py").symlink_to(outside)
    rc, out = install(home, reachable=True)
    check(rc != 0, "symlinked target -> installer REFUSES (non-zero exit)", f"exit {rc}")
    check(outside.read_text() == "# must not be written through\n",
          "symlinked target -> the symlink's target is untouched",
          "the installer wrote through a symlink")

# --------------------------------------------------- 4. UNREACHABLE -> NOTHING
with tempfile.TemporaryDirectory() as home:
    (pathlib.Path(home) / ".claude").mkdir(parents=True)
    settings = pathlib.Path(home) / ".claude" / "settings.json"
    settings.write_text('{"model": "opus"}')
    before = settings.read_bytes()
    rc, out = install(home, reachable=False)
    check(rc != 0, "unreachable backend -> installer refuses (non-zero exit)", f"exit {rc}")
    present = [n for n in RUNTIME if (dest(home) / n).exists()]
    check(not present, "unreachable backend -> NOT ONE runtime file written",
          f"wrote {present} — that is the INERT state the reviewer rejected")
    check(settings.read_bytes() == before,
          "unreachable backend -> settings.json byte-identical", "settings were modified")
    verdict, detail = classify(pathlib.Path(home))
    check(verdict == "absent", "unreachable backend -> verdict is absent, never INERT",
          f"got {verdict}: {detail}")

# ----------------------------------- 5. ALL-OR-NOTHING OVER AN EXISTING INSTALL
# A refused install must not partially update a machine that already has files.
with tempfile.TemporaryDirectory() as home:
    dest(home).mkdir(parents=True)
    for n in RUNTIME:
        (dest(home) / n).write_text(STALE)
    rc, out = install(home, reachable=False)
    untouched = [n for n in RUNTIME if (dest(home) / n).read_text() == STALE]
    check(len(untouched) == 5,
          "refused install over an existing tree -> no file partially updated",
          f"{5 - len(untouched)} file(s) changed under a refusal — mixed versions")

srv.shutdown()
for f in failures:
    print("FAIL " + f)
print(f"{'PASS' if not failures else 'FAIL'}: installer state machine "
      f"({len(failures)} failing assertion(s))")
sys.exit(1 if failures else 0)
