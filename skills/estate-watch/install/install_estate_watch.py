#!/usr/bin/env python3
"""Install estate-watch on this Mac: a live copy of the script and a daily launchd agent.

    python3 install_estate_watch.py            # copy, write the plist, (re)load the agent
    python3 install_estate_watch.py --no-load  # copy and write only
    python3 install_estate_watch.py --home DIR # install under another home (tests)

The live copy goes to ~/bin/estate-watch/estate_watch.py and the agent to
~/Library/LaunchAgents/com.unite.estate-watch.plist.

Idempotent: a file whose bytes already match is left alone. Before any file is replaced its
prior bytes are kept as <file>.bak-estate-watch-<timestamp>. The agent runs
`estate_watch.py all` at 06:30 every day and once at load. launchd runs a missed calendar
job when the Mac next wakes (man launchd.plist, StartCalendarInterval). Output goes to
~/session-handoffs/queue/log/estate-watch.log.

The plist is embedded here, not shipped as a .plist file, so the review lane sees one
reviewable code file.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import tempfile
import sys
import time
from xml.sax.saxutils import escape

LABEL = "com.unite.estate-watch"
SRC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
sys.path.insert(0, os.path.join(SRC_DIR, "..", "..", "..", "hooks", "lib"))
from hook_entry import home  # noqa: E402  the one home rule (UNI-3643)

HOME = str(home())
MODULES = ("estate_watch.py", "ew_common.py", "ew_red.py", "ew_keys.py", "ew_decisions.py")

PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>{label}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>{script}</string>
    <string>all</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>{home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>HOME</key>
    <string>{home}</string>
  </dict>
  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key>
    <integer>6</integer>
    <key>Minute</key>
    <integer>30</integer>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>ProcessType</key>
  <string>Background</string>
  <key>WorkingDirectory</key>
  <string>{home}/session-handoffs</string>
  <key>StandardOutPath</key>
  <string>{log}</string>
  <key>StandardErrorPath</key>
  <string>{log}</string>
</dict>
</plist>
"""


def quiet(text: str) -> str:
    """Why launchctl failed, as a known reason; its own words are never printed (ew_common.why)."""
    sys.path.insert(0, SRC_DIR)
    from ew_common import why
    return why(text)


def put(path: str, data: bytes, stamp: str) -> str:
    """Write data to path; keep the prior bytes as a .bak. Returns 'unchanged' or 'written'."""
    if os.path.exists(path):
        with open(path, "rb") as fh:
            if fh.read() == data:
                return "unchanged"
        bak, n = "%s.bak-estate-watch-%s" % (path, stamp), 1
        while os.path.exists(bak):                     # two installs in one second keep both
            bak, n = "%s.bak-estate-watch-%s-%d" % (path, stamp, n), n + 1
        shutil.copy2(path, bak)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + ".",
                               suffix=".tmp")
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    return "written"


def plist_text(home: str) -> str:
    return PLIST.format(label=LABEL, home=escape(home),
                        script=escape(os.path.join(home, "bin", "estate-watch", "estate_watch.py")),
                        log=escape(os.path.join(home, "session-handoffs", "queue", "log",
                                                "estate-watch.log")))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default=HOME)
    ap.add_argument("--no-load", action="store_true")
    a = ap.parse_args(argv)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    plist = os.path.join(a.home, "Library", "LaunchAgents", LABEL + ".plist")
    os.makedirs(os.path.join(a.home, "session-handoffs", "queue", "log"), exist_ok=True)
    for name in MODULES:
        with open(os.path.join(SRC_DIR, name), "rb") as fh:
            data = fh.read()
        dest = os.path.join(a.home, "bin", "estate-watch", name)
        r = put(dest, data, stamp)
        os.chmod(dest, 0o755 if name == "estate_watch.py" else 0o644)
        print("script %s: %s" % (r, dest))
    r2 = put(plist, plist_text(a.home).encode(), stamp)
    print("plist %s: %s" % (r2, plist))
    if a.no_load:
        return 0
    try:
        rc = subprocess.run(["plutil", "-lint", plist], capture_output=True).returncode
    except OSError:
        rc = 127
    if rc != 0:
        print("plist failed plutil -lint; not loaded", file=sys.stderr)
        return 1
    domain = "gui/%d" % os.getuid()
    subprocess.run(["launchctl", "bootout", "%s/%s" % (domain, LABEL)], capture_output=True)
    p = subprocess.run(["launchctl", "bootstrap", domain, plist], capture_output=True, text=True)
    print("launchctl bootstrap exit %d %s" % (p.returncode, quiet(p.stderr)))
    return p.returncode


if __name__ == "__main__":
    sys.exit(main())
