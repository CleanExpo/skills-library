#!/usr/bin/env python3
"""Idempotently install the forge fresh-evidence Stop hook on this machine.

Copies 04_evidence_gate.py into ~/.claude/hooks/Stop/ and registers it in
settings.json after 03_quality_gate (or at the end of the first Stop group).
Safe to re-run: does nothing if already installed. Run by bootstrap.sh, or直接:
  python3 ~/.claude/skills/forge/install/install-evidence-gate.py
"""
import json, os, shutil, subprocess, sys

HOME = os.environ["HOME"]
INSTALL_DIR = os.path.join(HOME, ".claude", "skills", "forge", "install")
SRC = os.path.join(INSTALL_DIR, "04_evidence_gate.py")
HOOKS_DIR = os.path.join(HOME, ".claude", "hooks")
DST_DIR = os.path.join(HOOKS_DIR, "Stop")
DST = os.path.join(DST_DIR, "04_evidence_gate.py")
# The gate imports hook_failure from the hooks dir above it. Installing the gate
# without it leaves a working hook whose failures go to stderr, which nothing reads —
# a gate that could not run then looks exactly like one that passed. That is the
# failure this gate exists to prevent, so the installer ships both or neither.
DEP_SRC = os.path.join(INSTALL_DIR, "hook_failure.py")
DEP_DST = os.path.join(HOOKS_DIR, "hook_failure.py")
SETTINGS = os.path.join(HOME, ".claude", "settings.json")
CMD = f"/usr/bin/env python3 {DST}"

def main():
    if not os.path.exists(SRC):
        print(f"skip: source hook not found at {SRC}"); return 0
    os.makedirs(DST_DIR, exist_ok=True)
    shutil.copyfile(SRC, DST)
    os.chmod(DST, 0o755)

    if os.path.exists(DEP_SRC):
        shutil.copyfile(DEP_SRC, DEP_DST)
        os.chmod(DEP_DST, 0o755)
    else:
        print(f"warn: {DEP_SRC} missing — gate will fall back to stderr for failures")

    # Prove the installed gate imports the real module rather than its stderr
    # fallback. Asserting the file was copied is not the same as proving the import
    # resolves from where the hook actually runs, and the fallback is silent by
    # design, so nothing downstream would report the difference.
    #
    # Two ways this probe could pass while the real hook is broken, both found by
    # independent review 2026-08-29 and both closed here:
    #   1. SKIP_EVIDENCE_GATE=1 in the installer's environment makes the gate return
    #      before it ever touches hook_failure, so a broken import yields empty stderr
    #      and the probe reads as a pass. The bypass is stripped for the probe only.
    #   2. sys.executable is not necessarily the interpreter the hook runs under —
    #      CMD invokes `/usr/bin/env python3`. Installing from a virtualenv would
    #      probe a different Python with a different sys.path than production.
    # The probe now runs the exact command string registered in settings.json.
    probe_env = {k: v for k, v in os.environ.items() if k != "SKIP_EVIDENCE_GATE"}
    probe = subprocess.run(
        ["/usr/bin/env", "python3", DST], input="{}", capture_output=True, text=True,
        timeout=30, env=probe_env,
    )
    if "[hook-failure:no-module]" in probe.stderr or "[hook-skip:no-module]" in probe.stderr:
        print("FAIL: installed gate cannot import hook_failure — failures would go unlogged")
        return 1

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
