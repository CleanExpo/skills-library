#!/usr/bin/env python3
"""Idempotently install the forge fresh-evidence Stop hook on this machine.

Copies 04_evidence_gate.py into ~/.claude/hooks/Stop/ and registers it in
settings.json after 03_quality_gate (or at the end of the first Stop group).
Safe to re-run: does nothing if already installed. Run by bootstrap.sh, or直接:
  python3 ~/.claude/skills/forge/install/install-evidence-gate.py
"""
import json, os, shutil, sys

HOME = os.environ["HOME"]
SRC = os.path.join(HOME, ".claude", "skills", "forge", "install", "04_evidence_gate.py")
DST_DIR = os.path.join(HOME, ".claude", "hooks", "Stop")
DST = os.path.join(DST_DIR, "04_evidence_gate.py")
SETTINGS = os.path.join(HOME, ".claude", "settings.json")
CMD = f"/usr/bin/env python3 {DST}"

def main():
    if not os.path.exists(SRC):
        print(f"skip: source hook not found at {SRC}"); return 0
    os.makedirs(DST_DIR, exist_ok=True)
    shutil.copyfile(SRC, DST)
    os.chmod(DST, 0o755)

    if not os.path.exists(SETTINGS):
        print("note: no settings.json — hook copied but not registered (register manually)"); return 0
    s = json.load(open(SETTINGS))
    stop = s.setdefault("hooks", {}).setdefault("Stop", [])
    existing = [h.get("command", "") for grp in stop for h in grp.get("hooks", [])]
    if any("04_evidence_gate.py" in c for c in existing):
        print("already installed + registered — no change"); return 0
    entry = {"type": "command", "command": CMD}
    if stop and stop[0].get("hooks") is not None:
        hooks = stop[0]["hooks"]
        idx = next((i for i, h in enumerate(hooks) if "03_quality_gate" in h.get("command", "")), len(hooks) - 1)
        hooks.insert(idx + 1, entry)
    else:
        stop.append({"hooks": [entry]})
    json.dump(s, open(SETTINGS, "w"), indent=2)
    json.load(open(SETTINGS))  # validity check
    print("installed + registered 04_evidence_gate.py after 03_quality_gate")
    return 0

if __name__ == "__main__":
    sys.exit(main())
