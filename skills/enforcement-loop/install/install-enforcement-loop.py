#!/usr/bin/env python3
"""Idempotently install the four-layer enforcement loop on this machine.

WHY THIS EXISTS. The reviewer/veto/rewrite loop (Pi-CEO Board directive
2026-05-15) lives in ~/.claude/hooks/, which is gitignored and does NOT sync
between machines. That is the root cause of the 2026-07-16 failure: the loop
ran on the Mac Mini (8,357+ verdicts) yet was absent/partial on the MacBook,
so the only thing checking the controller was the controller. This installer
ships the loop through the SYNCED skills/ tree and wires it into the local
settings.json — the same pattern as install-evidence-gate.py and
install-standards-egress-gate.py. bootstrap.sh runs it on every machine.

COPY-IF-ABSENT. Never overwrites an existing hook file. A machine already
running a (possibly newer, battle-tested) copy of the loop keeps its own
version; only a machine MISSING a hook receives the vendored baseline. So this
can never clobber the Mini's canonical hooks. Settings wiring is idempotent
(matches on script basename) and backs up settings.json before any write.

Layers installed:
  L1  discipline/decision_rights_matrix.py  (UserPromptSubmit — inject matrix + violations + pending rewrite)
  L3+4 discipline/violation_log.py          (Stop — log discipline violations to controller-violations.jsonl)
  L6  Stop/03_quality_gate.py               (Stop — fork 3 reviewers, minority-veto -> pending-rewrite.json)
  reviewer.py + founder_voice_critique.py copied to disk (spawned/CLI-invoked, not settings-wired).
Evidence gate + standards egress gate keep their own installers.
"""
import json
import os
import shutil
import sys

# Where the home folder is has one owner. It stops when HOME and the Windows profile differ (UNI-3643).
sys.path.insert(0, os.path.normpath(os.path.join(os.path.realpath(__file__), *[os.pardir] * 4, "hooks", "lib")))
from user_home import user_home  # noqa: E402

HOME = user_home()
SRC = os.path.dirname(os.path.abspath(__file__))
HOOKS = os.path.join(HOME, ".claude", "hooks")
SETTINGS = os.path.join(HOME, ".claude", "settings.json")

# vendored file -> destination subdir under ~/.claude/hooks/
FILES = {
    "reviewer.py": "discipline",
    "decision_rights_matrix.py": "discipline",
    "violation_log.py": "discipline",
    "founder_voice_critique.py": "discipline",
    "03_quality_gate.py": "Stop",
}

# hook registrations: (event, command-relative-path under ~/.claude/)
WIRING = [
    ("Stop", "hooks/Stop/03_quality_gate.py"),
    ("Stop", "hooks/discipline/violation_log.py"),
    ("UserPromptSubmit", "hooks/discipline/decision_rights_matrix.py"),
]


def copy_if_absent():
    copied, kept = [], []
    for fname, sub in FILES.items():
        dstdir = os.path.join(HOOKS, sub)
        os.makedirs(dstdir, exist_ok=True)
        dst = os.path.join(dstdir, fname)
        if os.path.exists(dst):
            kept.append(fname)
            continue
        shutil.copyfile(os.path.join(SRC, fname), dst)
        os.chmod(dst, 0o755)
        copied.append(fname)
    return copied, kept


def wire_settings():
    if not os.path.exists(SETTINGS):
        print("note: no settings.json — hooks copied but not registered (register manually)")
        return False
    try:
        with open(SETTINGS) as f:
            s = json.load(f)
    except Exception as e:  # noqa: BLE001
        print(f"note: settings.json unreadable ({e}) — hooks copied, not registered")
        return False

    hooks = s.setdefault("hooks", {})
    changed = False
    for event, relpath in WIRING:
        basename = os.path.basename(relpath)
        groups = hooks.setdefault(event, [])
        already = any(basename in h.get("command", "")
                      for g in groups for h in g.get("hooks", []))
        if already:
            continue
        cmd = f"/usr/bin/env python3 $HOME/.claude/{relpath}"
        # Append to the first matcher-less group (shared bucket), else create one.
        target = next((g for g in groups if "matcher" not in g), None)
        if target is None:
            target = {"hooks": []}
            groups.append(target)
        target.setdefault("hooks", []).append({"type": "command", "command": cmd})
        changed = True

    if changed:
        shutil.copyfile(SETTINGS, SETTINGS + ".bak-enforcement-loop")
        with open(SETTINGS, "w") as f:
            json.dump(s, f, indent=2)
    return changed


def main() -> int:
    copied, kept = copy_if_absent()
    changed = wire_settings()
    print(f"enforcement-loop: copied={copied or 'none'} | kept-existing={kept or 'none'} | "
          f"settings={'updated' if changed else 'already wired'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
